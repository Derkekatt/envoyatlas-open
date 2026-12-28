"""The game master ("spilleder"): an organiser who leads a game without playing.

The organiser chooses the role when creating the game (party rule
``game_master.enabled``, locked at the start) and can then never take a seat
in it. While the game runs, the game master can:

- extend the current phase's deadline;
- process the current phase now, with the normal rules and default orders;
- take a player out of the game (the player surrenders, as on their own);
- with another optional rule, say who wins the battles (home/battles.py).

Each action is announced to everyone in the game's events and common chat.
The game master never sees secret orders or private chats; the tools only
exist while the organiser is not a player.
"""
from datetime import timedelta

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext, gettext_noop

UNITS = {"minutes": 60, "hours": 3600, "days": 86400}
MAX_EXTENSION_SECONDS = 7 * 86400


def game_master_enabled(party):
    from .party_rules import party_rules
    return not party.is_test and party_rules(party).get("game_master", {}).get("enabled") is True


def is_game_master(party, user):
    """The organiser of a game-master game who has no seat in it."""
    return bool(user and user.is_authenticated and user.is_active and party.owner_id == user.pk
                and game_master_enabled(party) and not party.participants.filter(user=user).exists())


def _locked(party_id, user, expected_phase):
    from .gameplay import lock_party, phase_key
    party = lock_party(party_id)
    if not is_game_master(party, user):
        raise PermissionError(gettext('Bare spillederen i dette partiet kan gjøre dette.'))
    if party.status != "running" or party.result.get("finished_at"):
        raise ValueError(gettext('Partiet er ikke i gang.'))
    if expected_phase != phase_key(party):
        raise ValueError(gettext('Fasen er endret. Last siden på nytt og prøv igjen.'))
    return party


def _refuse_while_battles_wait(party):
    """The orders are locked: a new deadline would open them again."""
    from .battles import pending
    if pending(party):
        raise ValueError(gettext('Ordrene er låst. Avgjør slagene og fullfør runden på spillkartet.'))


def _deadline_text(value):
    # Digits only, so the stored notice reads the same in both languages.
    return timezone.localtime(value).strftime("%d.%m.%Y %H:%M")


def extend_deadline(party_id, user, *, amount, unit, expected_phase, now=None):
    try:
        amount = int(amount)
    except (TypeError, ValueError):
        raise ValueError(gettext('Velg hvor mye fristen skal forlenges.')) from None
    if unit not in UNITS or amount < 1 or amount * UNITS[unit] > MAX_EXTENSION_SECONDS:
        raise ValueError(gettext('Fristen kan forlenges med fra ett minutt til sju dager om gangen.'))
    now = now or timezone.now()
    from .party_rules import log_event
    from .party_service import post_party_notice
    with transaction.atomic():
        party = _locked(party_id, user, expected_phase)
        _refuse_while_battles_wait(party)
        seconds = amount * UNITS[unit]
        party.phase_deadline = max(party.phase_deadline or now, now) + timedelta(seconds=seconds)
        log_event(party, "game_master_extend", now, seconds=seconds, deadline=party.phase_deadline.isoformat())
        party.save(update_fields=["phase_deadline", "result", "updated_at"])
        post_party_notice(party, "game_master", gettext_noop('Spillederen forlenget fristen. Ny frist: %(deadline)s (Europe/Oslo).') % {
            "deadline": _deadline_text(party.phase_deadline)}, now=now)
        return party


def end_phase_now(party_id, user, *, expected_phase, now=None):
    """Process the current phase at once, through the normal pipeline."""
    from .gameplay import process_phase
    from .models import Party
    from .party_service import post_party_notice
    party = Party.objects.get(pk=party_id)
    if not is_game_master(party, user):
        raise PermissionError(gettext('Bare spillederen i dette partiet kan gjøre dette.'))
    _refuse_while_battles_wait(party)
    if not process_phase(party_id, now=now, force=True, game_master=user, expected_phase=expected_phase):
        raise ValueError(gettext('Fasen er allerede behandlet eller endret. Last siden på nytt.'))
    party.refresh_from_db()
    from .battles import pending
    post_party_notice(party, "game_master", gettext_noop('Spillederen låste ordrene før fristen.') if pending(party)
                      else gettext_noop('Spillederen behandlet fasen før fristen.'), now=now)
    return party


def remove_player(party_id, user, *, participant_id, reason, expected_phase, now=None):
    reason = str(reason or "").strip()
    if not reason or len(reason) > 500:
        raise ValueError(gettext('Skriv en begrunnelse på 1–500 tegn. Alle i partiet ser den.'))
    now = now or timezone.now()
    from .party_service import SURRENDER_FIELDS, apply_surrender, post_party_notice
    with transaction.atomic():
        party = _locked(party_id, user, expected_phase)
        target = (party.participants.filter(pk=participant_id, surrendered_at__isnull=True).exclude(nation=None).first()
                  if str(participant_id or "").isdigit() else None)
        if not target:
            raise ValueError(gettext('Velg en spiller som fortsatt er med i partiet.'))
        apply_surrender(party, target, now=now, cause="game_master")
        party.save(update_fields=SURRENDER_FIELDS)
        names = {row["id"]: row.get("name", row["id"]) for row in party.setup_snapshot.get("nations", [])}
        post_party_notice(party, "game_master", gettext_noop('Spillederen tok %(nation)s ut av partiet. Begrunnelse: %(reason)s') % {
            "nation": names.get(target.nation, target.nation), "reason": reason}, now=now)
        return party
