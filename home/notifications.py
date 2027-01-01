"""Notifications by e-mail, push and Discord: what, to whom, and when (8 December 2026).

The game worker calls tick() every few seconds. It notices new phases, starts
and finished games by looking at the games themselves, so every way a phase
can move on is covered: the deadline, everyone ready, the game master or an
administrator. Chat messages and invitations add their notification directly.

Notifications never contain chat text or orders: they are often read on a
locked phone screen, and negotiations in Diplomacy are secret.
"""
from datetime import timedelta
from email.utils import formataddr
import logging

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import F, OuterRef, Subquery
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext, gettext_lazy

from .local_time import instant, norwegian_with_offset
from .notification_models import Notification, NotificationMarker, NotificationSettings, PushSubscription

logger = logging.getLogger(__name__)

# Kind: (label, e-mail by default, push by default).
KINDS = {
    "game_start": (gettext_lazy('Partiet starter'), True, True),
    "new_phase": (gettext_lazy('Ny fase der du skal gi ordre'), False, True),
    "deadline": (gettext_lazy('Fristen nærmer seg og du har ikke levert alle ordre'), True, True),
    # The optional rule in home/battles.py: the game waits until the game master has answered.
    "battles": (gettext_lazy('Slag du skal avgjøre som spilleder'), True, True),
    "game_end": (gettext_lazy('Partiet er ferdig'), True, True),
    "chat": (gettext_lazy('Uleste meldinger i partichatten'), False, True),
    "social": (gettext_lazy('Venneforespørsler og invitasjoner til partier'), True, True),
}
CHANNELS = ("email", "push", "discord")
# Discord (for accounts linked to Discord): on for game events by default.
# In a game played on Discord, the game's own channels announce new phases.
DISCORD_DEFAULTS = {"game_start": True, "new_phase": True, "deadline": True, "battles": True, "game_end": True, "chat": False, "social": True}
FRESH = timedelta(minutes=30)
CHAT_DELAY = timedelta(minutes=2)
EMAIL_WAIT = timedelta(hours=6)
KEEP = timedelta(days=30)


def choices_for(user):
    stored = {}
    row = NotificationSettings.objects.filter(user=user).first()
    if row and isinstance(row.choices, dict):
        stored = row.choices
    result = {}
    for kind, (_label, email, push) in KINDS.items():
        saved = stored.get(kind) if isinstance(stored.get(kind), dict) else {}
        result[kind] = {"email": saved.get("email", email) is True, "push": saved.get("push", push) is True,
                        "discord": saved.get("discord", DISCORD_DEFAULTS[kind]) is True}
    return result


def save_choices(user, values, *, language=None, channels=CHANNELS):
    """Save the shown channels; a channel not on the form keeps its choices."""
    current = choices_for(user)
    choices = {kind: {channel: bool(values.get(kind, {}).get(channel)) if channel in channels else current[kind][channel]
                      for channel in CHANNELS} for kind in KINDS}
    row, _ = NotificationSettings.objects.get_or_create(user=user)
    row.choices = choices
    if language:
        row.language = _language(language)
    row.save()
    return choices


def _language(code):
    return "en-gb" if str(code or "").lower().startswith("en") else "nb"


def remember_language(user, code):
    """The language e-mails and push texts use, from the person's last visit."""
    if not getattr(user, "is_authenticated", False):
        return
    language = _language(code)
    updated = NotificationSettings.objects.filter(user=user).exclude(language=language).update(language=language)
    if not updated and not NotificationSettings.objects.filter(user=user).exists():
        try:
            NotificationSettings.objects.create(user=user, language=language)
        except IntegrityError:
            pass


def enqueue(user, kind, key, *, party=None, data=None, send_after=None):
    if kind not in KINDS and kind != "test":
        raise ValueError("unknown notification kind")
    try:
        with transaction.atomic():
            return Notification.objects.create(user=user, kind=kind, key=key[:200], party=party, data=data or {},
                                               send_after=send_after or timezone.now())
    except IntegrityError:
        return None


def _mark(key):
    try:
        with transaction.atomic():
            NotificationMarker.objects.create(key=key[:200])
        return True
    except IntegrityError:
        return False


# Finding what happened ---------------------------------------------------------

def _players(party, *, active_only=True):
    rows = party.participants.exclude(nation=None).select_related("user")
    if active_only:
        rows = rows.filter(surrendered_at__isnull=True)
    return [row for row in rows if row.user.is_active]


def _running():
    """Running games with ``phase_began``, for the checks every ten seconds.

    Without the locked map: read for every running game at once it would soon
    be more than the game worker's memory, and then no deadline is kept. A
    game that needs its map after all reads it alone (Django does that).
    """
    from .models import Party, PhaseRecord
    latest = PhaseRecord.objects.filter(party=OuterRef("pk")).order_by("-processed_at").values("processed_at")[:1]
    return (Party.objects.filter(status="running", is_test=False).defer("map_snapshot", "geometry_snapshot")
            .annotate(phase_began=Coalesce(Subquery(latest), F("started_at"))))


def detect_party_events(now):
    """New phases, starts and finished games, each notified once."""
    from .gameplay import phase_action_nations, phase_key
    from .models import Party
    for party in _running().filter(started_at__isnull=False, phase_began__gte=now - FRESH):
        key = phase_key(party)
        if not _mark(f"phase:{party.pk}:{key}"):
            continue
        first = not party.phase_history.exists()
        if first:
            for seat in _players(party):
                enqueue(seat.user, "game_start", f"start:{party.pk}:{seat.user_id}", party=party)
            continue
        acting = phase_action_nations(party)
        for seat in _players(party):
            if seat.nation in acting:
                enqueue(seat.user, "new_phase", f"phase:{party.pk}:{key}:{seat.user_id}", party=party, data={"phase_key": key})
    recent = now - FRESH
    for party in Party.objects.filter(status="finished", is_test=False, updated_at__gte=recent).defer("map_snapshot", "geometry_snapshot"):
        finished = (party.result or {}).get("finished_at")
        if not finished or not _mark(f"end:{party.pk}"):
            continue
        from django.utils.dateparse import parse_datetime
        moment = parse_datetime(finished)
        if not moment or now - moment > FRESH:
            continue
        for seat in _players(party, active_only=False):
            enqueue(seat.user, "game_end", f"end:{party.pk}:{seat.user_id}", party=party)


LONGEST_REMINDER = timedelta(hours=3)


def reminder_window(duration):
    """How long before the deadline the reminder comes: a sixth of the phase,
    at least 10 minutes and at most 3 hours (24-hour phases: 3 hours)."""
    return min(max(duration / 6, timedelta(minutes=10)), LONGEST_REMINDER)


def schedule_deadline_reminders(now):
    from .gameplay import phase_action_nations, phase_key, readiness
    from .gameplay_models import PartyOrder
    for party in _running().filter(phase_deadline__gt=now, phase_deadline__lte=now + LONGEST_REMINDER, phase_began__isnull=False):
        if now < party.phase_deadline - reminder_window(party.phase_deadline - party.phase_began):
            continue
        key = phase_key(party)
        if not _mark(f"deadline:{party.pk}:{key}"):
            continue
        acting = phase_action_nations(party)
        ready = set(readiness(party)["ready_nations"])
        movement = party.position_data.get("phase", {}).get("type") == "Movement"
        units = {}
        for unit in party.position_data.get("units", {}).values():
            units[unit.get("nation")] = units.get(unit.get("nation"), 0) + 1
        for seat in _players(party):
            if seat.nation not in acting or seat.nation in ready:
                continue
            given = PartyOrder.objects.filter(party=party, phase_key=key, nation=seat.nation).count()
            needed = units.get(seat.nation, 0) if movement else 1
            if given < max(needed, 1):
                enqueue(seat.user, "deadline", f"deadline:{party.pk}:{key}:{seat.user_id}", party=party,
                        data={"phase_key": key, "given": given, "needed": needed})


def chat_message_sent(conversation, message, sender, now):
    """After a delay, remind members who have not read the new message."""
    from .chat_models import ChatMembership
    members = ChatMembership.objects.filter(conversation=conversation, left_at__isnull=True).exclude(user=sender).select_related("user")
    for member in members:
        # One notice per unread streak: the key changes when the member reads.
        enqueue(member.user, "chat", f"chat:{conversation.pk}:{member.user_id}:{member.last_read_id}",
                party=conversation.party, data={"conversation": str(conversation.pk), "message_id": message.pk},
                send_after=now + CHAT_DELAY)


def friend_requested(row):
    enqueue(row.recipient, "social", f"friend:{row.pk}:{int(row.updated_at.timestamp())}", data={"sender": row.sender_id})


def party_invited(row):
    enqueue(row.recipient, "social", f"invite:{row.pk}:{int(row.updated_at.timestamp())}", party=row.party,
            data={"sender": row.sender_id, "invitation": True})


# Writing the text ------------------------------------------------------------

def _absolute(path):
    return settings.ACCOUNT_SITE_URL.rstrip("/") + path


def _sender(user_id, party=None):
    from django.contrib.auth import get_user_model
    from .profiles import public_profile
    user = get_user_model().objects.filter(pk=user_id).first()
    return public_profile(user, party=party)["display_name"] if user else gettext('En spiller')


def render(notification, written=norwegian_with_offset):
    """Title, text and address, in the language of the person who gets it.

    ``written`` says how the deadline is written: Discord has its own way."""
    from .play_screen import phase_label
    party = notification.party
    name = party.name if party else ""
    phase = phase_label((party.position_data or {}).get("phase")) if party else ""
    deadline = written(party.phase_deadline) if party and party.phase_deadline else ""
    kind = notification.kind
    if kind == "game_start":
        return (gettext('«%(name)s» har startet') % {"name": name},
                gettext('Første fase: %(phase)s. Frist: %(deadline)s.') % {"phase": phase, "deadline": deadline},
                reverse("party_play", args=[party.pk]))
    if kind == "new_phase":
        return (gettext('Ny fase i «%(name)s»') % {"name": name},
                gettext('%(phase)s. Frist: %(deadline)s.') % {"phase": phase, "deadline": deadline},
                reverse("party_play", args=[party.pk]))
    if kind == "deadline":
        return (gettext('Fristen nærmer seg i «%(name)s»') % {"name": name},
                gettext('Du har ikke levert alle ordre for %(phase)s. Frist: %(deadline)s.') % {"phase": phase, "deadline": deadline},
                reverse("party_play", args=[party.pk]))
    if kind == "battles":
        return (gettext('Slagene i «%(name)s» venter på deg') % {"name": name},
                gettext('Ordrene for %(phase)s er låst. Velg hvem som vant hvert slag, så flyttes kartet.') % {"phase": phase},
                reverse("party_play", args=[party.pk]))
    if kind == "game_end":
        from .party_results import result_summary, winner_labels
        return (gettext('«%(name)s» er ferdig') % {"name": name}, result_summary(winner_labels(party)),
                reverse("party_lobby", args=[party.pk]))
    if kind == "chat":
        return (gettext('Ny melding i «%(name)s»') % {"name": name},
                gettext('Du har uleste meldinger i partichatten.'), reverse("party_chat", args=[party.pk]))
    if kind == "social":
        sender = _sender(notification.data.get("sender"))
        if notification.data.get("invitation") and party:
            return (gettext('Invitasjon til «%(name)s»') % {"name": name},
                    gettext('%(sender)s har invitert deg til partiet.') % {"sender": sender}, reverse("friends"))
        return (gettext('Ny venneforespørsel'), gettext('%(sender)s vil bli venn med deg.') % {"sender": sender}, reverse("friends"))
    return (gettext('Varsler fra EnvoyAtlas virker'), gettext('Dette er en prøve. Du får varsler på denne enheten.'),
            reverse("account_notifications"))


def _own_time(notification, text, language):
    """What a device needs to show the deadline in its own time (service_worker.js)."""
    party = notification.party
    written = norwegian_with_offset(party.phase_deadline) if party and party.phase_deadline else ""
    if not written or written not in text:
        return {}
    return {"language": language, "deadline": {"text": written, "at": instant(party.phase_deadline), "label": gettext('(din tid)')}}


# Sending ---------------------------------------------------------------------

def _orders_missing(notification):
    """The reminder may have waited for room in the hour's e-mail: look again."""
    from .gameplay_models import PartyOrder
    party, key = notification.party, notification.data.get("phase_key")
    seat = party.participants.filter(user=notification.user, surrendered_at__isnull=True).first()
    ready = party.phase_meta.get("readiness") or {}
    if seat is None or (ready.get("phase_key") == key and seat.nation in ready.get("nations", {})):
        return False
    given = PartyOrder.objects.filter(party=party, phase_key=key, nation=seat.nation).count()
    return given < max(notification.data.get("needed") or 0, 1)


def still_relevant(notification):
    party = notification.party
    if notification.kind in {"game_start", "new_phase", "deadline", "battles", "game_end"} and party is None:
        return False
    if notification.kind in {"new_phase", "deadline", "battles"}:
        from .gameplay import phase_key
        if party.status != "running" or phase_key(party) != notification.data.get("phase_key"):
            return False
    if notification.kind == "deadline" and not _orders_missing(notification):
        return False
    if notification.kind == "chat":
        from .chat_models import ChatMembership
        member = ChatMembership.objects.filter(conversation_id=notification.data.get("conversation"),
                                               user=notification.user, left_at__isnull=True).first()
        if not member or member.last_read_id >= int(notification.data.get("message_id") or 0):
            return False
    return True


def send_email(user, subject, body):
    from django.core.mail import EmailMessage
    from .account_security import consume_limit
    from .site_email import delivery_mode, email_configuration
    if delivery_mode() not in {"provider", "test"} or not user.email:
        return "off"
    # A separate budget: notices must never use up the one for login codes.
    if not consume_limit("mail:notify", "site", limit=settings.NOTIFICATION_EMAILS_PER_HOUR, seconds=3600):
        return "waiting"  # deliver() tries again when the hour is over
    if not consume_limit("mail:notify-recipient", user.email.casefold(),
                         limit=settings.NOTIFICATION_EMAILS_PER_RECIPIENT_HOUR, seconds=3600):
        return "limited"
    config = email_configuration()
    sender = formataddr((config.from_name or config.site_name, config.from_email)) if config.from_email else settings.DEFAULT_FROM_EMAIL
    try:
        EmailMessage(subject=subject, body=body, from_email=sender, to=[user.email]).send(fail_silently=False)
    except Exception:
        logger.warning("Notification e-mail failed")
        return "failed"
    return "sent"


def send_push(user, payload, *, now):
    from .web_push import PushError, enabled, send
    if not enabled():
        return "off"
    subscriptions = list(PushSubscription.objects.filter(user=user))
    if not subscriptions:
        return "none"
    delivered = False
    for row in subscriptions:
        try:
            status = send(row.endpoint, row.p256dh, row.auth, payload)
        except PushError:
            status = 0
        if status in {404, 410}:
            row.delete()
        elif 200 <= status < 300:
            delivered = True
            PushSubscription.objects.filter(pk=row.pk).update(last_used_at=now, failures=0)
        else:
            # Give up on a device that keeps failing (removed app, old browser).
            if row.failures + 1 >= 10:
                row.delete()
            else:
                PushSubscription.objects.filter(pk=row.pk).update(failures=row.failures + 1)
    return "sent" if delivered else "failed"


def _email_allowed(user):
    from .account_models import AccountSecurity
    return bool(user.email) and AccountSecurity.objects.filter(user=user, email_verified_at__isnull=False).exists()


def deliver(now, *, limit=25, budget_seconds=20):
    import time
    from .account_security import limit_opens
    started = time.monotonic()
    due = list(Notification.objects.filter(processed_at__isnull=True, send_after__lte=now)
               .select_related("user", "party").defer("party__map_snapshot", "party__geometry_snapshot")
               .order_by("send_after", "pk")[:limit])
    for notification in due:
        # Slow push services or e-mail must not hold up the next deadlines:
        # what is left waits for the next round.
        if time.monotonic() - started > budget_seconds:
            break
        # Claimed first: a crash may lose a notice, never send it twice.
        if not Notification.objects.filter(pk=notification.pk, processed_at__isnull=True).update(processed_at=now):
            continue
        user = notification.user
        waited = notification.email_status == "waiting"  # push and Discord have had it
        if not user.is_active or not still_relevant(notification):
            Notification.objects.filter(pk=notification.pk).update(
                email_status="skipped", **({} if waited else {"push_status": "skipped", "discord_status": "skipped"}))
            continue
        wanted = choices_for(user).get(notification.kind, {"email": False, "push": True, "discord": False})
        row = NotificationSettings.objects.filter(user=user).first()
        language = row.language if row else "nb"
        with translation.override(language):
            title, text, path = render(notification)
            own_time = _own_time(notification, text, language)
            footer = gettext('Endre varslene dine: %(url)s') % {"url": _absolute(reverse("account_notifications"))}
            email_status = (send_email(user, title, f"{text}\n\n{_absolute(path)}\n\n{footer}\n")
                            if wanted["email"] and _email_allowed(user) else "off")
        later = {}
        if email_status == "waiting":
            # The whole site's e-mail for this hour is used up; one game with a
            # hundred countries does that when it starts. The rest wait for the next.
            if now - notification.created_at < EMAIL_WAIT:
                opens = limit_opens("mail:notify", "site") or now
                later = {"processed_at": None, "send_after": max(opens, now + timedelta(minutes=1))}
            else:
                email_status = "limited"
        if waited:
            Notification.objects.filter(pk=notification.pk).update(email_status=email_status, **later)
            continue
        push_status = (send_push(user, {"title": title, "body": text, "url": path, "tag": notification.kind, **own_time}, now=now)
                       if wanted["push"] or notification.kind == "test" else "off")
        discord_status = "off"
        if notification.kind != "test":
            try:
                from .discord_jobs import notification_status
                discord_status = notification_status(notification, wanted.get("discord"))
            except Exception:
                logger.exception("Discord notification failed")
                discord_status = "failed"
        Notification.objects.filter(pk=notification.pk).update(email_status=email_status, push_status=push_status,
                                                               discord_status=discord_status, **later)


def purge(now):
    Notification.objects.filter(created_at__lt=now - KEEP).delete()
    NotificationMarker.objects.filter(created_at__lt=now - KEEP).delete()


def tick(now=None):
    """One round for the game worker; a failure here never stops the game."""
    now = now or timezone.now()
    for step in (detect_party_events, schedule_deadline_reminders, deliver):
        try:
            step(now)
        except Exception:
            logger.exception("Notification step %s failed", step.__name__)
    if now.minute == 0 and now.second < 15:
        purge(now)
