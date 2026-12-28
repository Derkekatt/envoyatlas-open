"""«Øv mot datamaskinen»: start, play, restart and delete practice games.

A practice game has no deadline. The player gives orders on the ordinary play
screen; «Send ordrene og spill runden» lets the computer choose for the other
countries (home/computer_player.py) and processes the phase at once with the
shared pipeline in gameplay.py. Phases where the player has nothing to decide
are played on straight away.

The computer's orders are made without reading the player's saved orders, and
the player never sees the computer's orders before the phase is processed.

In a solo game (``PracticeGame.solo``) there is no computer: the player gives
the orders for every country, and the round is processed with them. The player
may also choose to say who wins the battles (home/battles.py).
"""
from datetime import timedelta
import secrets
import threading

from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext

from . import battles, computer_seats
from .gameplay import lock_party, phase_action_nations, phase_key, process_phase
from .models import Party, PartyEvent, PartyOrder, PartyParticipant, PracticeGame, TestSeat
from .practice_models import LEVELS, SOLO

MAX_GAMES = 3       # per user; each game holds its own copy of the map
KEEP_DAYS = 30      # a game nobody has played for this long is deleted
NO_DEADLINE = 365 * 86400
MAX_STEPS = 12      # phases played on without the player in one request
# One computer turn at a time per web process: it uses a whole processor core.
_thinking = threading.BoundedSemaphore(1)
# A web process answers two requests at a time, so nobody queues here for long:
# the play screen asks again by itself while the computer is busy.
WAIT_SECONDS = 1


class ComputerBusy(ValueError):
    """Another practice game has the computer; the same request works a little later."""


def player_nation(party):
    return party.participants.values_list("nation", flat=True).first()


def games_for(user):
    """The user's games for a list, without the heavy map data."""
    return (PracticeGame.objects.filter(user=user).select_related("party")
            .defer("party__map_snapshot", "party__geometry_snapshot", "party__setup_snapshot", "party__setup_rules"))


def start_practice(user, setup, nation, level, *, decide_battles=False):
    """A new game that starts at once. ``nation`` "" gives a random country.

    ``level`` is one of LEVELS, or SOLO: the player gives the orders for every
    country, and ``nation`` is only the one that is shown first. With
    ``decide_battles`` a solo player also says who wins the battles.
    """
    from .party_service import start_party
    from .test_game_service import new_private_party
    solo = level == SOLO
    if not solo and level not in dict(LEVELS):
        raise ValueError(gettext('Velg hvor god datamaskinen skal være.'))
    countries = {row["id"]: row["name"] for row in setup.setup_data.get("nations", [])}
    if len(countries) < 2:
        raise ValueError(gettext('Øving mot datamaskinen trenger et startoppsett med minst to land.'))
    if nation and nation not in countries:
        raise ValueError(gettext('Landet finnes ikke i startoppsettet. Velg et land fra listen.'))
    nation = nation or (next(iter(countries)) if solo else secrets.choice(sorted(countries)))
    with transaction.atomic():
        # The user's row is the lock: two quick clicks cannot pass the limit.
        get_user_model().objects.select_for_update().get(pk=user.pk)
        if PracticeGame.objects.filter(user=user).count() >= MAX_GAMES:
            raise ValueError(gettext('Du kan ha %(limit)s øvingspartier om gangen. Slett et av dem først.') % {"limit": MAX_GAMES})
        party = new_private_party(user, setup, name=setup.name)
        party.rules["timers"] = {phase: NO_DEADLINE for phase in ("movement", "retreat", "build", "start_units")}
        party.rules["phase"] = {**party.rules.get("phase", {}), "early_finish": False}
        party.rules["victory"] = _victory(party)
        party.rules["battles"] = {"enabled": solo and decide_battles}
        party.save(update_fields=["rules", "updated_at"])
        PracticeGame.objects.create(party=party, user=user, nation_name=countries[nation], level="normal" if solo else level, solo=solo)
        _take_seats(party, user, nation)
        PartyEvent.objects.create(party=party, kind="practice",
                                  message="Øvingsparti der spilleren styrer alle landene" if solo else "Øvingsparti mot datamaskinen")
        return start_party(party.pk, user)


def _victory(party):
    from .party_rules import default_rules
    victory = default_rules(party.map_snapshot, party.setup_snapshot)["victory"]
    if victory.get("sc"):
        # Nobody surrenders in a practice game, so the page need not mention it.
        victory["surrender"] = False
    return victory


def _take_seats(party, user, nation):
    PartyParticipant.objects.create(party=party, user=user, nation=nation)
    TestSeat.objects.bulk_create([TestSeat(party=party, nation=row["id"])
                                  for row in party.setup_snapshot["nations"] if row["id"] != nation])


def restart_practice(party_id, user):
    """The same map, country and level from the beginning."""
    from .party_service import start_party
    with transaction.atomic():
        party = _own_party(lock_party(party_id), user)
        nation = player_nation(party)
        party.status, party.result, party.position_data = "waiting", {}, {}
        party.phase_meta, party.start_selections, party.territories = {}, {}, {}
        party.movement_count, party.started_at, party.phase_deadline = 0, None, None
        party.rules = {**party.rules, "victory": _victory(party)}  # See continue_practice.
        party.phase_orders.all().delete()
        party.phase_history.all().delete()
        party.participants.all().delete()
        party.test_seats.all().delete()
        party.save()
        _take_seats(party, user, nation)
        PracticeGame.objects.filter(party=party).update(played_at=timezone.now())
        return start_party(party.pk, user)


def continue_practice(party_id, user):
    """Play on after the end of a solo game: from now on it has no victory condition."""
    with transaction.atomic():
        party = _own_party(lock_party(party_id), user)
        if not party.practice.solo or party.status != "finished":
            raise ValueError(gettext('Bare et avsluttet parti der du styrer alle landene, kan fortsette.'))
        party.rules = {**party.rules, "victory": {"sc": None, "territories": None, "full": False, "movement_limit": None, "surrender": True}}
        party.result = {key: value for key, value in party.result.items() if key == "events"}
        party.status, party.phase_deadline = "running", timezone.now() + timedelta(seconds=NO_DEADLINE)
        party.save(update_fields=["rules", "result", "status", "phase_deadline", "updated_at"])
        _play_on(party, user)
    PracticeGame.objects.filter(party=party_id).update(played_at=timezone.now())


def delete_practice(party_id, user):
    with transaction.atomic():
        _own_party(lock_party(party_id), user).delete()


def _own_party(party, user):
    if not PracticeGame.objects.filter(party=party, user=user).exists():
        raise PermissionError(gettext('Bare den som startet øvingspartiet, kan spille det.'))
    return party


def play_round(party_id, user, expected_phase):
    """Let the computer choose, process the phase, and play on to the player's next choice."""
    # Without a computer there is nothing to wait for.
    thinking = not PracticeGame.objects.filter(party_id=party_id, user=user, solo=True).exists()
    if thinking and not _thinking.acquire(timeout=WAIT_SECONDS):
        raise ComputerBusy(gettext('Datamaskinen er opptatt med andre øvingspartier. Prøv igjen om litt.'))
    try:
        # Read after the wait: the second of two quick clicks stops here,
        # before the computer has thought about a phase that is already over.
        party = _own_party(Party.objects.get(pk=party_id), user)
        if party.status != "running":
            raise ValueError(gettext('Øvingspartiet er ferdig. Start det på nytt for å spille igjen.'))
        if expected_phase != phase_key(party):
            raise ValueError(gettext('Fasen er endret. Last siden på nytt før du fortsetter.'))
        party = _play_on(_play_phase(party, user), user)
    finally:
        if thinking:
            _thinking.release()
    PracticeGame.objects.filter(party=party).update(played_at=timezone.now())
    return party


def _play_on(party, user):
    """Phases where the player has nothing to decide are played straight away."""
    for _ in range(MAX_STEPS):
        if party.status != "running" or _player_decides(party):
            break
        party = _play_phase(party, user)
    return party


def played(party_id, user):
    """After the battles of a round (home/battles.py): on to the player's next choice."""
    party = _play_on(Party.objects.get(pk=party_id), user)
    PracticeGame.objects.filter(party=party).update(played_at=timezone.now())


def _player_decides(party):
    if battles.pending(party):
        return True
    acting = phase_action_nations(party)
    return bool(acting) if party.practice.solo else player_nation(party) in acting


def _play_phase(party, user):
    # The computer thinks before the game is locked, on a position that cannot
    # change without a new phase key.
    key, nation, solo = phase_key(party), player_nation(party), party.practice.solo
    orders, start_units = ({}, {}) if solo else computer_choices(party, nation)
    with transaction.atomic():
        locked = lock_party(party.pk)
        if locked.status != "running" or phase_key(locked) != key:
            raise ValueError(gettext('Fasen er endret. Last siden på nytt før du fortsetter.'))
        if not solo:
            PartyOrder.objects.filter(party=locked, phase_key=key).exclude(nation=nation).delete()
        # submitted_by is required; the owner stands for the computer's orders too.
        PartyOrder.objects.bulk_create([PartyOrder(party=locked, phase_key=key, province=order["from"].split("/")[0],
                                                   nation=country, order=order, submitted_by=user)
                                        for country, rows in orders.items() for order in rows])
        locked.start_selections = {**locked.start_selections, **start_units}
        now = timezone.now()
        locked.phase_deadline = now
        locked.save(update_fields=["start_selections", "phase_deadline", "updated_at"])
        if not process_phase(locked.pk, now=now, expected_phase=key):
            raise ValueError(gettext('Fasen er endret. Last siden på nytt før du fortsetter.'))
        done = Party.objects.get(pk=party.pk)
        if done.status == "running" and not solo and _eliminated(done, nation):
            from .party_rules import _finish
            _finish(done, [], "eliminated", now)
            done.save(update_fields=["status", "result", "phase_deadline", "updated_at"])
        return done


def _eliminated(party, nation):
    position = party.position_data
    if position.get("phase", {}).get("type") == "StartUnits":
        return False
    pieces = [*position.get("units", {}).values(), *position.get("dislodged", {}).values()]
    return nation not in position.get("supply_centers", {}).values() and all(unit["nation"] != nation for unit in pieces)


def computer_choices(party, nation, *, rng=None):
    """({country: [orders]}, {country: start units}) for every country except ``nation``."""
    others = {country for country in party.setup_rules["nations"] if country != nation}
    if party.position_data["phase"]["type"] == "StartUnits":
        return {}, computer_seats.start_units(party, others, rng=rng)
    return computer_seats.turn(party, others, party.practice.level, rng=rng), {}


def purge_idle(*, now=None):
    """Called by the game worker: games nobody has played for KEEP_DAYS days."""
    limit = (now or timezone.now()) - timedelta(days=KEEP_DAYS)
    parties = list(PracticeGame.objects.filter(played_at__lt=limit).values_list("party_id", flat=True)[:50])
    if parties:
        Party.objects.filter(pk__in=parties, is_test=True).delete()
    return len(parties)
