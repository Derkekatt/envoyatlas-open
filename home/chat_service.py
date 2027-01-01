"""Authorised, incremental party chat with admission-scoped history windows.

Never obtain chat permissions from organizer/staff flags, game test seats or
client-supplied nations. A deleted/re-created party admission is a new identity
for membership purposes, even when the underlying account has not changed.
"""
from .local_time import norwegian_with_offset, notice_times
from .system_messages import render_system_message
from django.utils.translation import gettext, gettext_lazy, gettext_noop
from collections import defaultdict
from datetime import timedelta
import time
import uuid

from django.conf import settings
from django.db import transaction
from django.db.models import Count, F, Max, OuterRef, Q, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone, translation
from django.utils.dateparse import parse_datetime

from .models import Party, PartyParticipant
from .chat_models import (ChatConversation, ChatInvitation, ChatMembership,
                          ChatMessage, ChatSendQuota, PartyChatState)


class ChatError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def participant_for(party, user):
    if not user.is_authenticated:
        raise ChatError(gettext('Logg inn for å bruke partichatten.'), 403)
    from .account_security import active_restriction
    restriction = active_restriction(user)
    if restriction:
        raise ChatError(gettext('Kontoen er sperret. ') + restriction.reason + gettext(' Kontakt support.'), 403)
    if party.is_test:
        raise ChatError(gettext('Partichat brukes av vanlige spillere i vanlige partier; testplasser gir ingen chattilgang.'), 403)
    participant = PartyParticipant.objects.filter(party=party, user=user).select_related("user").first()
    if not participant:
        raise ChatError(gettext('Bare faktiske deltakere i dette partiet har tilgang til chatten.'), 403)
    return participant


# Which conversations players may write in, per chat choice («press») of
# the party (16 December 2026). Messages from the game and the game master
# are system messages and are never stopped by this.
PRESS_KINDS = {"full": {"common", "private", "group"}, "private": {"private"},
               "public": {"common"}, "none": set()}


def chat_press(party):
    from .party_rules import press_mode
    return press_mode(party.rules or {})


def press_refusal(press, kind):
    """Why a player may not write in this kind of conversation, or ""."""
    if kind in PRESS_KINDS[press]:
        return ""
    if press == "none":
        return gettext('Dette partiet spilles uten chat (no press / gunboat). Du kan lese beskjeder fra spillet, men ikke skrive.')
    if press == "public":
        return gettext('Dette partiet bruker public press: alle meldinger skrives i felles partichat, der alle ser dem.')
    if kind == "group":
        return gettext('Dette partiet bruker private press: bare samtaler mellom to spillere er tillatt, ikke grupper.')
    return gettext('Dette partiet bruker private press: meldinger sendes én og én i private samtaler, ikke i felles partichat.')


def _retention_days():
    return max(1, min(int(getattr(settings, "CHAT_RETENTION_DAYS", 30)), 3650))


def update_chat_lifecycle(party, *, now=None):
    """Call at the finish/cancel transition. A chat read never extends the clock."""
    now = now or timezone.now()
    state, _ = PartyChatState.objects.get_or_create(party=party, defaults={"retention_days": _retention_days()})
    if party.status in {"finished", "cancelled"} and not state.closed_at:
        # Exact transition callers pass `now`. Legacy finished parties also
        # carry their original ending time in result; old cancellations do not.
        recorded = parse_datetime(str((party.result or {}).get("finished_at", "")))
        ended = recorded or now
        days = _retention_days()
        PartyChatState.objects.filter(pk=state.pk, closed_at__isnull=True).update(
            closed_at=ended, delete_at=ended + timedelta(days=days), retention_days=days)
        state.refresh_from_db()
    return state


def _purge_state(state, now):
    if state.purged_at or not state.delete_at or state.delete_at > now:
        return False
    # Retain only operational metadata/idempotency keys, never message text,
    # historical personal labels or search snippets. Backups have their own
    # retention policy and must expire separately (documented in README).
    ChatMessage.objects.filter(conversation__party_id=state.party_id).update(text="", sender_nation="", sender=None)
    ChatInvitation.objects.filter(conversation__party_id=state.party_id, status="pending").update(status="expired", responded_at=now)
    state.purged_at = now
    state.save(update_fields=["purged_at"])
    return True


def purge_due_chats(*, now=None):
    now = now or timezone.now()
    # Discover older ended parties once, without writing game state. New
    # endings are registered immediately by the gameplay/cancellation hooks.
    for party in Party.objects.only(*PARTY_FIELDS).filter(status__in=["finished", "cancelled"]).filter(
            Q(chat_state__isnull=True) | Q(chat_state__closed_at__isnull=True)).iterator():
        update_chat_lifecycle(party, now=now)
    count = 0
    for state_id in PartyChatState.objects.filter(delete_at__lte=now, purged_at__isnull=True).values_list("pk", flat=True):
        with transaction.atomic():
            PartyChatState.objects.filter(pk=state_id).update(revision=F("revision") + 1)
            count += _purge_state(PartyChatState.objects.get(pk=state_id), now)
    return count


# What the chat reads of a game. Every open game asks the chat for news every
# six seconds, and the rest (the locked map above all) can be megabytes.
PARTY_FIELDS = ("name", "status", "is_test", "rules", "result", "setup_snapshot")


def _party(party_id):
    try:
        return Party.objects.only(*PARTY_FIELDS).get(pk=party_id)
    except (Party.DoesNotExist, ValueError, TypeError):
        raise ChatError(gettext('Partiet finnes ikke.'), 404)


def _alias(participant):
    return f"p{participant.pk}" if participant else None


class _People(dict):
    """The participants of one game by user ID, read once per answer.

    The same few people are members, senders and participants all through an
    answer, so each of them is also described once.
    """

    def __init__(self, party):
        rows = PartyParticipant.objects.filter(party=party).select_related("user__public_profile")
        super().__init__((row.user_id, row) for row in rows)
        self.party, self._shown = party, {}

    def profile(self, user, nation):
        key = (user.pk, nation)
        if key not in self._shown:
            person = self.get(user.pk)
            self._shown[key] = _profile(self.party, person.user if person else user, nation, participant=person)
        return dict(self._shown[key])


def _people(party):
    return _People(party)


def _profile(party, user, nation=None, *, participant=None):
    from .profiles import chat_is_anonymous, public_profile
    if participant is None and user:
        participant = PartyParticipant.objects.filter(party=party, user=user).first()
    # Anonymous chat: the sender is shown only by country (party rule).
    anonymous = chat_is_anonymous(party)
    shown_nation = nation or (participant.nation if participant else None)
    profile = dict(public_profile(user, party=party, nation=shown_nation if anonymous else nation, anonymous=anonymous)) if user else {
        "display_name": gettext('Tidligere deltaker'), "avatar_url": "", "active": None}
    profile["anonymous"] = anonymous
    # Chat selectors are party-local aliases, never global account IDs. This
    # also prevents linking identities across anonymous parties.
    profile.pop("username", None)
    profile.pop("email", None)
    profile["user_id"] = _alias(participant)
    profile["nation_id"] = nation or (participant.nation if participant else None)
    nations = {row["id"]: row.get("name", row["id"]) for row in party.setup_snapshot.get("nations", [])}
    profile["nation_name"] = nations.get(profile["nation_id"], gettext('Land ikke valgt'))
    # Reports use the existing party-local admission alias. A player report
    # must not reveal a global account ID in an anonymous party.
    if participant:
        from django.urls import reverse
        profile["report_url"] = reverse("report_create", args=["player", _alias(participant)]) + f"?party={party.pk}"
        if user and not anonymous:
            profile["profile_url"] = reverse("player_profile", args=[user.pk])
    return profile


def _latest_id(conversation):
    return conversation.messages.aggregate(value=Max("id"))["value"] or 0


def _ensure_common(party, participant):
    common, _ = ChatConversation.objects.get_or_create(party=party, kind="common", defaults={"name": gettext('Felles partichat')})
    membership = common.memberships.filter(user=participant.user).first()
    if not membership or membership.participant_id != participant.pk or membership.left_at:
        membership, _ = ChatMembership.objects.update_or_create(conversation=common, user=participant.user, defaults={
            "participant_id": participant.pk, "role": "member", "joined_at": participant.joined_at,
            "joined_after_id": 0, "last_read_id": 0, "left_at": None})
    return common


def _membership(party, conversation_id, participant):
    if ChatConversation.objects.filter(pk=conversation_id, party=party, kind="common").exists():
        _ensure_common(party, participant)
    membership = ChatMembership.objects.filter(conversation_id=conversation_id, conversation__party=party,
        user=participant.user, participant_id=participant.pk, left_at__isnull=True).select_related("conversation").first()
    if not membership:
        raise ChatError(gettext('Du har ikke tilgang til denne samtalen.'), 403)
    membership.conversation.party = party  # Already read, without the map.
    return membership


def _window(conversation, joined_after_id, joined_at):
    """The one rule for which messages a member may see: from joining on.

    Used with a membership's own values, and with OuterRef for many at once.
    """
    return ChatMessage.objects.filter(conversation=conversation, id__gt=joined_after_id, sent_at__gte=joined_at).exclude(text="")


def _visible(membership):
    return _window(membership.conversation_id, membership.joined_after_id, membership.joined_at)


def _message_data(message, party, people):
    person = people.get(message.sender_id)
    from django.urls import reverse
    text = render_system_message(message.text) if message.kind == "system" else message.text
    times = notice_times(text) if message.kind == "system" else []
    return {"id": message.pk, "client_id": str(message.client_id) if message.client_id else None,
            "report_url": reverse("report_create", args=["message", message.pk]) if message.kind == "message" else "",
            "kind": message.kind, "text": text, "sent_at": message.sent_at.isoformat(), **({"times": times} if times else {}),
            "sender": people.profile(message.sender, message.sender_nation or (person.nation if person else None)) if message.sender_id else None}


def _active_members(conversation, people):
    return [row for row in conversation.memberships.select_related("user").filter(left_at__isnull=True)
            if row.user_id in people and row.participant_id == people[row.user_id].pk]


def _conversations(memberships, party, people):
    """What the viewer sees of the conversations these memberships are for.

    Three queries however many conversations there are: the memberships with
    their news, everyone who is in them, and the last messages.
    """
    window = _window(OuterRef("conversation"), OuterRef("joined_after_id"), OuterRef("joined_at"))
    unread = window.filter(id__gt=OuterRef("last_read_id")).exclude(sender=OuterRef("user"))
    memberships = list(memberships.select_related("conversation").order_by("pk").annotate(
        last_visible_id=Subquery(window.order_by("-id").values("pk")[:1]),
        unread=Coalesce(Subquery(unread.order_by().values("conversation").annotate(count=Count("pk")).values("count")), 0)))
    members = defaultdict(list)
    for row in ChatMembership.objects.filter(conversation__in=[row.conversation_id for row in memberships], left_at__isnull=True).order_by("pk"):
        if row.user_id in people and row.participant_id == people[row.user_id].pk:
            members[row.conversation_id].append(row)
    last = ChatMessage.objects.select_related("sender__public_profile").in_bulk(
        [row.last_visible_id for row in memberships if row.last_visible_id])
    return [_conversation_data(row, party, people, members[row.conversation_id], last.get(row.last_visible_id)) for row in memberships]


def _conversation_data(membership, party, people, active, last):
    conversation = membership.conversation
    members = [{**people.profile(people[row.user_id].user, people[row.user_id].nation), "role": row.role} for row in active]
    press = chat_press(party)
    name = conversation.name
    if conversation.kind == "common":
        name = gettext('Felles partichat')
    if conversation.kind == "private":
        name = next((row["display_name"] for row in members if row["user_id"] != _alias(people.get(membership.user_id))), gettext('Privat samtale'))
    return {"id": str(conversation.pk), "kind": conversation.kind, "name": name,
            # The party's chat choice decides where players may write.
            "writable": conversation.kind in PRESS_KINDS[press], "closed_reason": press_refusal(press, conversation.kind),
            "members": members, "can_manage": conversation.kind == "group" and membership.role == "admin",
            "unread": membership.unread,
            "last_message": _message_data(last, party, people) if last else None,
            # Never leak the date of messages before a new membership window.
            "updated_at": (last.sent_at if last else membership.joined_at).isoformat()}


# How long a page may wait for what comes without a message: who is online, a
# new name or picture, the game's rules.
QUIET_SECONDS = 30


def _mark(party, participant, state):
    """A new value whenever this person's chat may have something new.

    Whatever is written to a chat changes the revision (``act`` and
    ``_system``); the rest is at most QUIET_SECONDS late.
    """
    moment = int(time.time()) + participant.pk  # Not everybody in the same second.
    return f"{participant.pk}.{state.revision}.{party.status}.{translation.get_language()}.{moment // QUIET_SECONDS}"


def overview(party_id, user, *, seen=""):
    """Everything the chat shows but the messages. A page that has it already
    says which (``seen``), and hears only that nothing is new: every open
    game asks each six seconds, and mostly nothing is."""
    party = _party(party_id)
    participant = participant_for(party, user)
    state = update_chat_lifecycle(party)
    if state.delete_at and state.delete_at <= timezone.now() and not state.purged_at:
        with transaction.atomic():
            PartyChatState.objects.filter(pk=state.pk).update(revision=F("revision") + 1)
            state.refresh_from_db()
            _purge_state(state, timezone.now())
    # Read before the rest: what is written meanwhile then counts as new.
    mark = _mark(party, participant, state)
    if seen == mark:
        return {"unchanged": True}
    _ensure_common(party, participant)
    people = _people(party)
    conversations = _conversations(ChatMembership.objects.filter(user=user, participant_id=participant.pk, conversation__party=party,
                                                                 left_at__isnull=True), party, people)
    conversations.sort(key=lambda row: (row["kind"] == "common", row["updated_at"]), reverse=True)
    # Group invitations are gone: a group administrator adds participants
    # directly, and anyone can leave a group (see _add_members).
    from .party_rules import press_info
    press = press_info(party.rules or {})
    return {"mark": mark, "party": {"id": str(party.pk), "name": party.name,
            "writable": party.status in {"waiting", "running"} and not state.closed_at,
            "press": press["key"], "press_label": press["label"], "press_description": press["description"],
            "can_private": "private" in PRESS_KINDS[press["key"]], "can_group": "group" in PRESS_KINDS[press["key"]],
            "retention_days": state.retention_days if state.closed_at else _retention_days(),
            "delete_at": state.delete_at.isoformat() if state.delete_at else None,
            "purged": bool(state.purged_at)}, "me": {"user_id": _alias(participant)},
            "participants": [people.profile(row.user, row.nation) for row in people.values()],
            "conversations": conversations}


def _cursor(value):
    if value in (None, ""):
        return None
    try:
        result = int(value)
        if result < 0:
            raise ValueError
        return result
    except (TypeError, ValueError):
        raise ChatError(gettext('Ugyldig meldingsmarkør.'))


def messages(party_id, conversation_id, user, *, before=None, after=None, query="", message_id=None):
    party = _party(party_id)
    participant = participant_for(party, user)
    membership = _membership(party, conversation_id, participant)
    state = update_chat_lifecycle(party)
    if state.delete_at and state.delete_at <= timezone.now():
        # The scheduler also does this; an overdue direct GET never leaks text
        # if the worker was temporarily stopped.
        with transaction.atomic():
            PartyChatState.objects.filter(pk=state.pk).update(revision=F("revision") + 1)
            state.refresh_from_db()
            _purge_state(state, timezone.now())
    people = _people(party)
    visible = _visible(membership).select_related("sender__public_profile")
    if message_id is not None:
        message = visible.filter(pk=message_id).first()
        if not message:
            raise ChatError(gettext('Meldingen finnes ikke i din tilgjengelige historikk.'), 404)
        return {"message": _message_data(message, party, people)}
    before, after = _cursor(before), _cursor(after)
    if before is not None and after is not None:
        raise ChatError(gettext('Velg enten eldre eller nyere meldinger.'))
    if query:
        if not isinstance(query, str) or len(query) > 100:
            raise ChatError(gettext('Søket kan ha høyst 100 tegn.'))
        visible = visible.filter(text__icontains=query)
    if before is not None:
        visible = visible.filter(id__lt=before)
    if after is not None:
        visible = visible.filter(id__gt=after)
    rows = list(visible.order_by("id" if after is not None else "-id")[:51])
    more = len(rows) > 50
    rows = rows[:50]
    if after is None:
        rows.reverse()
    return {"messages": [_message_data(row, party, people) for row in rows], "has_more": more,
            "conversation": _conversations(ChatMembership.objects.filter(pk=membership.pk), party, people)[0]}


def _system(conversation, text, *, now, actor=None):
    ChatMessage.objects.create(conversation=conversation, kind="system", text=text, sent_at=now,
                              sender=actor.user if actor else None, sender_nation=(actor.nation or "") if actor else "")
    ChatConversation.objects.filter(pk=conversation.pk).update(updated_at=now)
    PartyChatState.objects.filter(party_id=conversation.party_id).update(revision=F("revision") + 1)


def _title(value):
    if not isinstance(value, str) or not value.strip() or len(value.strip()) > 100:
        raise ChatError(gettext('Skriv et gruppenavn på 1–100 tegn.'))
    return value.strip()


def _selected_people(party, values, *, current=None):
    if not isinstance(values, list) or not values or len(values) > 100:
        raise ChatError(gettext('Velg minst én deltaker fra dette partiet.'))
    wanted = set()
    for value in values:
        value = str(value)
        if not value.startswith("p") or not value[1:].isdigit():
            raise ChatError(gettext('Velg deltakere fra listen i dette partiet.'))
        wanted.add(int(value[1:]))
    selected = list(PartyParticipant.objects.filter(party=party, pk__in=wanted).select_related("user").order_by("pk"))
    if len(selected) != len(wanted) or (current and current.pk in wanted):
        raise ChatError(gettext('Velg andre deltakere i samme parti.'))
    return selected


def _blocked(user, other):
    from .social_models import UserBlock
    return UserBlock.objects.filter(Q(user=user, blocked=other) | Q(user=other, blocked=user)).exists()


def _member_label(party, participant):
    """The name used in group notices: the country, or the public name before
    a country is assigned. Never an account name in an anonymous party."""
    profile = _profile(party, participant.user, participant.nation, participant=participant)
    return profile["nation_name"] if participant.nation else profile["display_name"]


def _add_members(conversation, adder, selected, *, now):
    """Add participants to a group at once; there is no invitation to accept.

    Anyone added can leave the group again. ChatInvitation rows are kept as a
    small log ("added" and "left") for the limits below; they never grant
    access themselves. A participant who left a group on their own cannot be
    put back into it for 24 hours, and one person can add the same participant
    to at most five groups an hour. Blocking stops adding in both directions.
    """
    added = []
    for participant in selected:
        if _blocked(adder.user, participant.user):
            raise ChatError(gettext('Denne kontaktforespørselen er ikke tillatt.'), 403)
        if conversation.memberships.filter(user=participant.user, participant_id=participant.pk, left_at__isnull=True).exists():
            continue
        name = _member_label(conversation.party, participant)
        if conversation.invitations.filter(user=participant.user, status="left", created_at__gt=now - timedelta(hours=24)).exists():
            raise ChatError(gettext('%(name)s forlot denne gruppen for under et døgn siden og kan ikke legges til igjen ennå.') % {"name": name}, 429)
        if ChatInvitation.objects.filter(inviter=adder.user, user=participant.user,
                created_at__gt=now - timedelta(hours=1)).count() >= 5:
            raise ChatError(gettext('Du har lagt til samme deltaker i mange grupper den siste timen. Prøv igjen senere.'), 429)
        ChatInvitation.objects.create(conversation=conversation, user=participant.user, participant_id=participant.pk,
                                      inviter=adder.user, status="added", created_at=now, responded_at=now)
        _join(conversation, participant, now=now)
        added.append(name)
    return added


def _join(conversation, participant, *, now, role="member"):
    return ChatMembership.objects.update_or_create(conversation=conversation, user=participant.user,
        defaults={"participant_id": participant.pk, "role": role, "joined_at": now,
            "joined_after_id": _latest_id(conversation), "last_read_id": _latest_id(conversation), "left_at": None})[0]


def _handoff(conversation, *, now, announce=True):
    people = _people(conversation.party)
    remaining = _active_members(conversation, people)
    if remaining and not any(row.role == "admin" for row in remaining):
        next_admin = min(remaining, key=lambda row: (row.joined_at, row.pk))
        next_admin.role = "admin"
        next_admin.save(update_fields=["role"])
        if announce:
            _system(conversation, gettext_noop('Overtok administratorrollen automatisk.'), now=now, actor=people[next_admin.user_id])


@transaction.atomic
def revoke_party_memberships(party, user, *, now=None):
    """Use inside the party-leave transaction, before deleting its admission."""
    now = now or timezone.now()
    state, _ = PartyChatState.objects.get_or_create(party=party, defaults={"retention_days": _retention_days()})
    PartyChatState.objects.filter(pk=state.pk).update(revision=F("revision") + 1)
    rows = list(ChatMembership.objects.filter(conversation__party=party, user=user, left_at__isnull=True).select_related("conversation"))
    for membership in rows:
        membership.left_at = now
        membership.save(update_fields=["left_at"])
        if membership.conversation.kind == "group":
            actor = PartyParticipant.objects.filter(party=party, user=user).first()
            _system(membership.conversation, gettext_noop('Forlot partiet og gruppen.'), now=now, actor=actor)
            _handoff(membership.conversation, now=now)
    ChatInvitation.objects.filter(conversation__party=party, user=user, status="pending").update(status="revoked", responded_at=now)


def _quota(user, *, now):
    quota, _ = ChatSendQuota.objects.get_or_create(user=user, defaults={"window_started_at": now})
    # UPDATE obtains a real SQLite write lock; select_for_update also protects
    # the global-user counter across independent parties on PostgreSQL.
    ChatSendQuota.objects.filter(pk=quota.pk).update(count=F("count") + 1)
    quota = ChatSendQuota.objects.select_for_update().get(pk=quota.pk)
    if now - quota.window_started_at >= timedelta(seconds=60):
        quota.window_started_at, quota.count = now, 1
        quota.save(update_fields=["window_started_at", "count"])
    if quota.count > int(getattr(settings, "CHAT_MESSAGES_PER_MINUTE", 30)):
        raise ChatError(gettext('Du sender meldinger for raskt. Vent litt og prøv igjen.'), 429)


def act(party_id, user, payload, *, now=None):
    """One transaction serialises membership changes, sending and idempotency."""
    if not isinstance(payload, dict):
        raise ChatError(gettext('Ugyldig chathandling.'))
    now = now or timezone.now()
    with transaction.atomic():
        # Prepare one chat-only lock row; the game phase/order state is not
        # touched by chat. An SQLite busy error is returned as retryable 409.
        party = _party(party_id)
        participant = participant_for(party, user)
        state = update_chat_lifecycle(party, now=now)
        PartyChatState.objects.filter(pk=state.pk).update(revision=F("revision") + 1)
        state = PartyChatState.objects.select_for_update().get(pk=state.pk)
        # Re-read admission and party after the lock: no request may use stale
        # privileges after leaving, removal or a party finish.
        party.refresh_from_db()
        participant = participant_for(party, user)
        if _purge_state(state, now):
            state.refresh_from_db()
        action = payload.get("action")
        # Group invitations ("accept"/"decline") no longer exist: added
        # participants are members at once and can leave instead.
        if action not in {"create", "send", "read", "leave", "rename", "add", "invite", "remove", "grant_admin"}:
            raise ChatError(gettext('Ukjent chathandling.'))
        if action not in {"read", "leave"} and (party.status not in {"waiting", "running"} or state.closed_at or state.purged_at):
            raise ChatError(gettext('Partichatten er skrivebeskyttet etter at partiet er avsluttet.'), 403)
        _ensure_common(party, participant)
        result = {}
        press = chat_press(party)
        if action == "create":
            selected = _selected_people(party, payload.get("user_ids"), current=participant)
            refusal = press_refusal(press, "private" if len(selected) == 1 else "group")
            if refusal:
                raise ChatError(refusal, 403)
            if len(selected) == 1:
                other = selected[0]
                if _blocked(user, other.user):
                    raise ChatError(gettext('Denne kontaktforespørselen er ikke tillatt.'), 403)
                key = ":".join(str(pk) for pk in sorted([user.pk, other.user_id]))
                conversation, created = ChatConversation.objects.get_or_create(party=party, private_key=key,
                    defaults={"kind": "private", "created_by": user, "created_at": now, "updated_at": now})
                for member in [participant, other]:
                    old = conversation.memberships.filter(user=member.user).first()
                    if not old or old.left_at or old.participant_id != member.pk:
                        _join(conversation, member, now=now)
                result["created"] = created
            else:
                name = _title(payload.get("name") or gettext('Ny gruppe'))
                if ChatConversation.objects.filter(party=party, kind="group", created_by=user,
                        created_at__gt=now - timedelta(hours=1)).count() >= 10:
                    raise ChatError(gettext('Du har opprettet mange grupper. Prøv igjen senere.'), 429)
                conversation = ChatConversation.objects.create(party=party, kind="group", name=name, created_by=user,
                                                               created_at=now, updated_at=now)
                _join(conversation, participant, now=now, role="admin")
                added = _add_members(conversation, participant, selected, now=now)
                # Written after the members joined, so everyone sees who is in.
                _system(conversation, gettext_noop('Opprettet gruppen med %(names)s.') % {"names": ", ".join(added)}, now=now, actor=participant)
                result["created"] = True
            result["conversation_id"] = str(conversation.pk)
        else:
            membership = _membership(party, payload.get("conversation_id"), participant)
            conversation = membership.conversation
            if action == "send":
                refusal = press_refusal(press, conversation.kind)
                if refusal:
                    raise ChatError(refusal, 403)
                from .moderation_service import active_chat_timeout
                timeout = active_chat_timeout(user, party)
                if timeout:
                    scope = gettext('dette partiet') if timeout.party_id else gettext('hele nettsiden')
                    until = norwegian_with_offset(timeout.expires_at) if timeout.expires_at else gettext('til tiltaket oppheves')
                    raise ChatError((gettext('Chat-timeout i %(scope)s til %(until)s. Begrunnelse: %(reason)s. Du kan fortsatt legge spillordre. Kontakt support ved spørsmål.') % {'scope': scope, 'until': until, 'reason': timeout.reason}), 403)
                text = payload.get("text")
                if not isinstance(text, str) or not text.strip() or len(text) > 4000 or "\x00" in text:
                    raise ChatError(gettext('En melding må inneholde 1–4000 tegn og kan ikke inneholde nulltegn.'))
                try:
                    text.encode("utf-8")
                except UnicodeEncodeError:
                    raise ChatError(gettext('Meldingen inneholder ugyldige teksttegn.'))
                try:
                    client_id = uuid.UUID(str(payload.get("client_id")))
                except (ValueError, TypeError, AttributeError):
                    raise ChatError(gettext('Meldingen mangler en gyldig sendings-ID. Prøv igjen.'))
                old = conversation.messages.filter(sender=user, client_id=client_id).first()
                if old:
                    if not _visible(membership).filter(pk=old.pk).exists():
                        raise ChatError(gettext('Sendings-ID-en tilhører et tidligere medlemskap. Send en ny melding.'), 409)
                    if old.text != text:
                        raise ChatError(gettext('Sendings-ID-en er allerede brukt til en annen melding.'), 409)
                    result["message"] = _message_data(old, party, _people(party))
                    result["duplicate"] = True
                else:
                    if conversation.kind == "private":
                        for other in _active_members(conversation, _people(party)):
                            if other.user_id != user.pk and _blocked(user, other.user):
                                raise ChatError(gettext('Denne kontakten er blokkert.'), 403)
                    _quota(user, now=now)
                    message = ChatMessage.objects.create(conversation=conversation, sender=user,
                        sender_nation=participant.nation or "", text=text, client_id=client_id, sent_at=now)
                    ChatConversation.objects.filter(pk=conversation.pk).update(updated_at=now)
                    # Somebody may have written a moment before, and that is not read yet.
                    if not _visible(membership).filter(id__gt=membership.last_read_id, id__lt=message.pk).exclude(sender=user).exists():
                        membership.last_read_id = message.pk
                        membership.save(update_fields=["last_read_id"])
                    # Members who have not read it within a few minutes get a notice.
                    from .notifications import chat_message_sent
                    chat_message_sent(conversation, message, user, now)
                    result["message"] = _message_data(message, party, _people(party))
                    result["duplicate"] = False
            elif action == "read":
                cursor = _cursor(payload.get("message_id"))
                message = _visible(membership).filter(pk=cursor).first()
                if not message:
                    raise ChatError(gettext('Meldingen finnes ikke i din tilgjengelige historikk.'), 404)
                membership.last_read_id = max(membership.last_read_id, message.pk)
                membership.save(update_fields=["last_read_id"])
            elif action == "leave":
                if conversation.kind != "group":
                    raise ChatError(gettext('Bare grupper har utmelding. Felles- og privatchat følger partimedlemskapet.'))
                membership.left_at = now
                membership.save(update_fields=["left_at"])
                # Remembered for a day, so nobody can put this participant
                # straight back into the group they chose to leave.
                ChatInvitation.objects.create(conversation=conversation, user=user, participant_id=participant.pk,
                                              inviter=None, status="left", created_at=now, responded_at=now)
                if not state.closed_at:
                    _system(conversation, gettext_noop('Forlot gruppen.'), now=now, actor=participant)
                _handoff(conversation, now=now, announce=not state.closed_at)
            elif action in {"rename", "add", "invite", "remove", "grant_admin"}:
                if conversation.kind != "group" or membership.role != "admin":
                    raise ChatError(gettext('Bare gruppeadministratorer kan endre denne gruppen.'), 403)
                if action == "rename":
                    conversation.name = _title(payload.get("name"))
                    conversation.updated_at = now
                    conversation.save(update_fields=["name", "updated_at"])
                    _system(conversation, gettext_noop('Endret gruppenavnet.'), now=now, actor=participant)
                elif action in {"add", "invite"}:
                    # "invite" is the old name of the action, kept for a page
                    # that was open during an update.
                    refusal = press_refusal(press, "group")
                    if refusal:
                        raise ChatError(refusal, 403)
                    added = _add_members(conversation, participant, _selected_people(party, payload.get("user_ids"), current=participant), now=now)
                    if added:
                        _system(conversation, gettext_noop('La til %(names)s i gruppen.') % {"names": ", ".join(added)}, now=now, actor=participant)
                    result["added"] = len(added)
                else:
                    target = _selected_people(party, [payload.get("user_id")], current=participant)[0]
                    target_membership = _membership(party, conversation.pk, target)
                    if action == "remove":
                        target_membership.left_at = now
                        target_membership.save(update_fields=["left_at"])
                        target_nation = _profile(party, target.user, target.nation, participant=target)["nation_name"]
                        _system(conversation, (gettext_noop('Fjernet %(target_nation)s fra gruppen.') % {'target_nation': target_nation}), now=now, actor=participant)
                        _handoff(conversation, now=now)
                    else:
                        target_membership.role = "admin"
                        target_membership.save(update_fields=["role"])
                        target_nation = _profile(party, target.user, target.nation, participant=target)["nation_name"]
                        _system(conversation, (gettext_noop('Ga administratorrollen til %(target_nation)s.') % {'target_nation': target_nation}), now=now, actor=participant)
            else:
                raise ChatError(gettext('Ukjent chathandling.'))
        return result
