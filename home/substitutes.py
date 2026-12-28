"""Substitutes: a new player takes over a country someone left (21 December 2026).

The organiser chooses when creating the party (``rules["substitutes"]["mode"]``):

* ``"off"``: a country without its player stays that way, as before;
* ``"open"``: anyone may take it over (the default for new parties);
* ``"discord"``: the same, and the site also posts the open country in the
  official Discord server's «🔁・looking-for-substitute» channel (its ID is set
  on Administrasjon → Lenker til fellesskapet).

Parties created before this round count as ``"off"``: their players were
never told that the chat follows the country.

A country is open when its player has surrendered in any way (by their own
choice, automatically for inactivity, or taken out by the game master or an
administrator), the party is still running and the country still has units
or supply centres. Anyone signed in who is not (and never was) in the party
and passes the party's own admission (password, commitment, not its game
master) may take it over. The first one gets it.

Taking over moves the existing admission row to the new account, so the
country keeps its party-local identity: orders, readiness and the chat alias.
The country's chat memberships follow, so the new player can read what was
said to the country, and the old player loses access. Fog of war needs
nothing extra: everything is filtered by country, so the new player sees
exactly what the country sees. The party chat only says that the country has
a new player, so an anonymous party stays anonymous. Games played in Discord
are left out for now: the bot would have to move private channels too.

The open countries are kept in ``Party.phase_meta["substitutes"]`` and
refreshed under the party lock whenever a country surrenders, is taken over
or a phase is processed:

* ``open``: the open countries, in the setup's order;
* ``seeking``: whether any is open (used by «Finn parti»);
* ``openings``: how many times each country has been opened (Discord job keys);
* ``former``: accounts that played a country here and were replaced.
"""
from copy import deepcopy

from django.contrib.auth.hashers import check_password
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.translation import gettext, gettext_lazy, gettext_noop

MODES = ("off", "open", "discord")
DEFAULT_MODE = "open"

LABELS = {
    "off": (gettext_lazy('Ingen innbyttere'),
            gettext_lazy('Et land der spilleren har overgitt seg eller er tatt ut, blir stående uten spiller resten av partiet.')),
    "open": (gettext_lazy('Tillat innbyttere'),
             gettext_lazy('Andre kan ta over et land som spilleren har forlatt, og spille videre derfra. Partiet vises da under «Finn parti».')),
    "discord": (gettext_lazy('Tillat innbyttere og lys ut på Discord'),
                gettext_lazy('Som over, og når et land blir ledig, kommer det i tillegg en melding i kanalen «looking-for-substitute» på EnvoyAtlas-serveren på Discord.')),
}


def substitute_mode(source):
    """The mode of a party (or of a rules dict); "off" for anything unknown."""
    from .models import Party
    if isinstance(source, Party):
        from .party_rules import party_rules
        source = party_rules(source)
    section = source.get("substitutes") if isinstance(source, dict) else None
    mode = section.get("mode") if isinstance(section, dict) else None
    return mode if mode in MODES else "off"


def substitutes_info(rules):
    """Label and explanation for summaries, cards and the copied settings."""
    mode = substitute_mode(rules)
    label, description = LABELS[mode]
    if mode != "off":
        description = str(description) + " " + gettext(
            'Innbytteren får landet slik det står, med enhetene, ordrene og chattene i partiet. Med tåke i krigen ser innbytteren bare det landet ser.')
    return {"key": mode, "label": str(label), "description": str(description)}


def _discord_game(party):
    from .discord_models import DiscordGame
    return DiscordGame.objects.filter(party=party).exists()


def available(party):
    """Can this party have substitutes at all right now?"""
    return (party.status == "running" and not party.is_test and substitute_mode(party) != "off"
            and not _discord_game(party))


def _alive(party):
    """Countries that still have a unit or own a supply centre."""
    position = party.position_data or {}
    alive = {unit.get("nation") for unit in (position.get("units") or {}).values() if isinstance(unit, dict)}
    alive.update(owner for owner in (position.get("supply_centers") or {}).values() if owner)
    return alive


def compute_open(party):
    """The countries a new player may take over now, in the setup's order."""
    if not available(party):
        return []
    left = set(party.participants.filter(surrendered_at__isnull=False).exclude(nation=None).values_list("nation", flat=True))
    alive = _alive(party)
    return [row["id"] for row in party.setup_snapshot.get("nations", []) if row["id"] in left and row["id"] in alive]


def _meta(party):
    meta = (party.phase_meta or {}).get("substitutes")
    return meta if isinstance(meta, dict) else {}


def open_nations(party):
    """The stored open countries (refreshed under the lock; cheap to read)."""
    return [nation for nation in _meta(party).get("open", []) if isinstance(nation, str)]


def is_former(party, user):
    return bool(user and user.is_authenticated and user.pk in _meta(party).get("former", []))


def seeking_q():
    """Parties «Finn parti» offers to substitutes."""
    return Q(status="running", phase_meta__substitutes__seeking=True, is_test=False)


def _names(party):
    return {row["id"]: row.get("name", row["id"]) for row in party.setup_snapshot.get("nations", [])}


def _discord_channel():
    """The configured substitute channel, or "" when the bot cannot post there."""
    from . import discord_api
    if not discord_api.enabled():
        return ""
    from .site_email import email_configuration
    return str(getattr(email_configuration(), "discord_substitute_channel", "") or "")


def refresh(party, *, now=None, taken=()):
    """Recompute the open countries (under the party lock; the caller saves
    ``phase_meta``). Countries that just opened are announced on Discord when
    the party asks for it, and their posts are closed when they are taken or
    no longer open."""
    meta = deepcopy(_meta(party))
    previous = [nation for nation in meta.get("open", []) if isinstance(nation, str)]
    current = compute_open(party)
    openings = {key: value for key, value in (meta.get("openings") or {}).items() if isinstance(value, int)}
    announce = substitute_mode(party) == "discord"
    channel = _discord_channel() if announce else ""
    from .discord_jobs import enqueue
    for nation in current:
        if nation not in previous:
            openings[nation] = openings.get(nation, 0) + 1
            if channel:
                enqueue("substitute_post", {"party": str(party.pk), "nation": nation, "opening": openings[nation]},
                        key=f"substitute-post:{party.pk}:{nation}:{openings[nation]}")
    from .discord_models import DiscordJob
    for nation in previous:
        post = f"substitute-post:{party.pk}:{nation}:{openings.get(nation, 0)}"
        if nation not in current and DiscordJob.objects.filter(key=post).exists():
            enqueue("substitute_close", {"party": str(party.pk), "nation": nation, "post": post, "taken": nation in taken},
                    key=post.replace("substitute-post:", "substitute-close:", 1))
    if not (meta or current or openings):
        return []
    meta.update(open=current, seeking=bool(current), openings=openings)
    party.phase_meta = deepcopy(party.phase_meta or {})
    party.phase_meta["substitutes"] = meta
    return current


def take_over_problem(party, user):
    """Why this account may not take over a country here, or "" (no password check)."""
    if not available(party) or not open_nations(party):
        return gettext('Ingen land i dette partiet venter på en innbytter nå.')
    if party.participants.filter(user=user).exists():
        return gettext('Du er allerede med i dette partiet.')
    if is_former(party, user):
        return gettext('Du har spilt et land i dette partiet før og kan ikke ta over et nytt.')
    from .game_master import game_master_enabled
    if game_master_enabled(party) and party.owner_id == user.pk:
        return gettext('Du er spilleder i dette partiet og kan ikke spille selv.')
    from .account_security import active_restriction
    if active_restriction(user):
        return gettext('Kontoen er sperret og kan ikke ta over et land.')
    from .commitment import admission_problem
    return admission_problem(party, user)


def take_over(party_id, user, nation, *, password="", unlock_marker="", now=None):
    """Give ``nation`` to ``user`` (the first one wins). Returns the admission row."""
    from .chat_models import ChatConversation, ChatInvitation, ChatMembership, PartyChatState
    from .party_rules import log_event
    from .party_service import _write_lock, admission_marker_valid, post_party_notice
    now = now or timezone.now()
    with transaction.atomic():
        party = _write_lock(party_id)
        problem = take_over_problem(party, user)
        if problem:
            raise ValueError(problem)
        if (party.access == "password" and not admission_marker_valid(party, unlock_marker)
                and not check_password(password, party.password_hash)):
            raise ValueError(gettext('Feil partipassord.'))
        if nation not in compute_open(party):
            raise ValueError(gettext('Landet er ikke ledig lenger. Kanskje noen andre tok det først.'))
        participant = party.participants.select_related("user").get(nation=nation)
        previous = participant.user
        # The country's chats follow it. Messages keep their sender and the
        # country they were written as, so nothing is rewritten. A private
        # conversation is found by its two accounts, so its key follows too:
        # the same two countries keep one conversation.
        for conversation in ChatConversation.objects.filter(party=party, kind="private", memberships__user=previous).distinct():
            accounts = [user.pk if part == str(previous.pk) else int(part) for part in (conversation.private_key or "").split(":") if part]
            conversation.private_key = ":".join(str(pk) for pk in sorted(accounts))
            conversation.save(update_fields=["private_key"])
        ChatMembership.objects.filter(conversation__party=party, user=previous).update(user=user)
        ChatInvitation.objects.filter(conversation__party=party, user=previous, status="pending").update(status="revoked", responded_at=now)
        from django.db.models import F
        from .chat_service import _retention_days
        state, _ = PartyChatState.objects.get_or_create(party=party, defaults={"retention_days": _retention_days()})
        PartyChatState.objects.filter(pk=state.pk).update(revision=F("revision") + 1)
        participant.user = user
        participant.surrendered_at = None
        participant.joined_at = now
        participant.save(update_fields=["user", "surrendered_at", "joined_at"])
        meta = deepcopy(_meta(party))
        meta["former"] = sorted(set(meta.get("former", [])) | {previous.pk})
        party.phase_meta = deepcopy(party.phase_meta or {})
        party.phase_meta["substitutes"] = meta
        # A fresh start for the missed-round count of this country.
        inactivity = dict(party.phase_meta.get("inactivity") or {})
        inactivity.pop(nation, None)
        party.phase_meta["inactivity"] = inactivity
        log_event(party, "substitute", now, nation=nation)
        refresh(party, now=now, taken={nation})
        party.save(update_fields=["phase_meta", "result", "updated_at"])
        post_party_notice(party, "substitute", gettext_noop('%(nation)s har fått en ny spiller.') % {"nation": _names(party).get(nation, nation)}, now=now)
        return participant


def discord_text(party, nation, *, closed=None):
    """The Discord post (in the active language): open, or closed ("taken"/"closed")."""
    from django.urls import reverse
    from .discord_ui import site
    name, country = party.name, _names(party).get(nation, nation)
    if closed == "taken":
        return gettext('✅ **%(party)s**: %(nation)s har fått en ny spiller. Takk!') % {"party": name, "nation": country}
    if closed:
        return gettext('⏹️ **%(party)s**: %(nation)s trenger ikke innbytter lenger.') % {"party": name, "nation": country}
    from .party_settings_text import settings_text
    from .play_screen import display_phase, phase_label
    lines = [gettext('🔁 **%(party)s** trenger en innbytter for **%(nation)s**.') % {"party": name, "nation": country}]
    phase = display_phase(party, (party.position_data or {}).get("phase", {}))
    if phase:
        lines.append(gettext('Fase nå: %(phase)s') % {"phase": phase_label(phase)})
    if party.phase_deadline:
        lines.append(gettext('Frist: <t:%(time)s:R>') % {"time": int(party.phase_deadline.timestamp())})
    # The same summary as «Kopier innstillinger», without its first and last
    # line (name and link; the button below carries the link).
    lines.extend(settings_text(party, show_map=party.access != "password").splitlines()[1:-1])
    lines.append(gettext('Åpne lenken og trykk «Ta over landet»: %(url)s') % {"url": site(reverse("party_lobby", kwargs={"party_id": party.pk}))})
    return "\n".join(str(line) for line in lines)
