"""The computer in the empty seats of an ordinary game (27 December 2026).

Off by default. The organiser may switch it on when creating the game
(``rules["computer"]["enabled"]``). When the game then starts with free seats,
at the registration deadline or by the organiser's own start, the computer
(home/computer_player.py) plays the countries nobody took, instead of the
game waiting for more players or making those countries neutral. The countries
are frozen at the start in ``rules["computer"]["nations"]``.

Most people come here to play against people, so every page that describes the
game says when it is on, the common chat names the countries at the start, and
«Finn parti» can leave such games out.

* At least two people are still needed; one person alone uses «Øv mot
  datamaskinen» (home/practice.py).
* A computer country has no admission row. It is therefore never waited for,
  never missed for inactivity, never offered to a substitute and never in a
  private conversation.
* Not with fog of war: the computer looks at the whole board.
* The computer chooses early in each phase, in the game worker and without
  holding the game's lock (``prepare``). It never reads the players' orders.
  Its own orders wait in ``Party.phase_meta["computer"]``, which no page or
  API shows, and appear in the history like every other order once the phase
  is processed.
* A phase is never stopped by the computer: orders that are missing are made
  when the phase is processed, and if that fails its units simply hold.
"""
from copy import deepcopy
import logging
import random
import secrets
import time

from django.db import OperationalError, transaction
from django.utils.translation import gettext, gettext_lazy, gettext_noop

from . import computer_player
from .practice_models import LEVELS, LEVEL_TEXTS

logger = logging.getLogger(__name__)
META = "computer"
DEFAULT_LEVEL = "normal"
# The worker also looks after deadlines, notices and Discord. A tick that has
# used this long lets the remaining games wait for the next one.
SECONDS_PER_TICK = 8


# The rule ------------------------------------------------------------------

def _section(source):
    from .models import Party
    rules = source.rules if isinstance(source, Party) else source
    section = rules.get("computer") if isinstance(rules, dict) else None
    return section if isinstance(section, dict) else {}


def computer_enabled(source):
    """Is it switched on, for a party or a rules dict? Older parties: no."""
    return _section(source).get("enabled") is True


def computer_level(source):
    level = _section(source).get("level")
    return level if level in dict(LEVELS) else DEFAULT_LEVEL


def computer_nations(source):
    """The countries the computer plays: none before the start."""
    section = _section(source)
    nations = section.get("nations") if section.get("enabled") is True else None
    return {nation for nation in nations if isinstance(nation, str)} if isinstance(nations, list) else set()


def computer_names(party):
    """The names of the computer's countries, in the setup's order."""
    nations = computer_nations(party)
    return [row.get("name", row["id"]) for row in (party.setup_snapshot or {}).get("nations", []) if row["id"] in nations]


def validate_rule(rules, nations):
    """Called by party_rules.validate_rules."""
    section = rules.get("computer", {})
    if not isinstance(section, dict) or type(section.get("enabled", False)) is not bool or section.get("level", DEFAULT_LEVEL) not in dict(LEVELS):
        raise ValueError(gettext('Velg om datamaskinen skal ta tomme plasser, og hvor god den skal være.'))
    if not set(section.get("nations", [])) <= set(nations):
        raise ValueError(gettext('Datamaskinen kan bare spille land som finnes i startoppsettet.'))
    if section.get("enabled") and rules.get("fog", {}).get("mode"):
        raise ValueError(fog_problem())


def fog_problem():
    return gettext('Datamaskinen kan ikke være med når tåke i krigen er på, fordi den ser hele kartet. Slå av en av dem.')


def computer_info(source, *, show_names=True):
    """Label and explanation for summaries, cards and the copied settings.

    ``show_names=False`` leaves the countries out, for a password game whose
    map is still hidden from the reader.
    """
    if not computer_enabled(source):
        return {"key": "off", "label": gettext('Av – bare mennesker spiller'), "heading": "", "level": "", "names": [],
                "description": gettext('Datamaskinen styrer ingen land.')}
    level = str(dict(LEVELS)[computer_level(source)])
    from .models import Party
    started = isinstance(source, Party) and source.status not in {"waiting", "cancelled"}
    if started and not computer_nations(source):
        return {"key": "unused", "label": gettext('Ikke brukt – bare mennesker spiller'), "heading": "", "level": level, "names": [],
                "description": gettext('Valget var på, men alle landene hadde en spiller da partiet startet.')}
    names = computer_names(source) if started and show_names else []
    if names:
        label = gettext('På – spiller %(names)s') % {"names": ", ".join(names)}
        heading = gettext('Datamaskinen spiller i dette partiet: %(names)s') % {"names": ", ".join(names)}
    elif started:
        label = gettext('På – spiller landene som var ledige ved start')
        heading = gettext('Datamaskinen spiller noen av landene i dette partiet')
    else:
        label = gettext('På – spiller landene som er ledige ved start')
        heading = gettext('Datamaskinen kan bli med i dette partiet: Den spiller landene som ikke har en spiller når partiet starter')
    return {"key": "on", "label": label, "heading": heading, "level": level, "names": names, "description": gettext(
        'Nivå: %(level)s. Datamaskinen gir ordre i hver runde, men skriver ikke i chatten og inngår ingen avtaler. Den kan vinne partiet, men regnes ikke som motspiller når alle andre har overgitt seg. Er ingen spillere igjen på kartet, avsluttes partiet uten vinner.')
        % {"level": level}}


def start_notice(party):
    """The notice in the common chat when the game starts with the computer."""
    names = computer_names(party)
    return gettext_noop('Datamaskinen spiller %(names)s i dette partiet. Den gir ordre i hver runde, men skriver ikke i chatten og inngår ingen avtaler.') % {
        "names": ", ".join(names)} if names else ""


def changed_notice(enabled):
    """The notice to players who joined before the organiser changed it."""
    return (gettext_noop('Arrangøren har slått på datamaskinen. Den spiller landene som ikke har en spiller når partiet starter.') if enabled
            else gettext_noop('Arrangøren har slått av datamaskinen. Bare mennesker spiller i dette partiet.'))


# The computer's choices ----------------------------------------------------

def _rng():
    return random.Random(secrets.randbits(64))


def start_units(party, nations, *, rng=None):
    """{country: units} for a game where the players choose army or fleet."""
    from .open_sea import engine_board
    from .party_rules import party_rules, validate_start_selection
    places = {nation: config for nation, config in party_rules(party)["start_units"]["nations"].items() if nation in nations}
    chosen = computer_player.choose_start_units(computer_player.Board(engine_board(party.map_snapshot)),
                                                party.setup_rules.get("supply_centers", {}), places, rng or _rng())
    return {nation: validate_start_selection(party, nation, units)
            for nation, units in chosen.items() if len(units) == places[nation]["count"]}


def start_units_or_default(party):
    """For the start of an ordinary game: a failure leaves the usual default (armies)."""
    try:
        return start_units(party, computer_nations(party))
    except Exception:
        logger.exception("Datamaskinen fikk ikke valgt startenheter i parti %s", party.pk)
        return {}


def turn(party, nations, level, *, rng=None):
    """{country: [orders]} for ``nations`` in the current phase, from the position alone."""
    from .coring import build_homes, engine_rights
    from .engine_runtime import resolve_position, simulate_position
    from .open_sea import engine_board
    rng = rng or _rng()
    position, rules = party.position_data, party.setup_rules
    board = computer_player.Board(engine_board(party.map_snapshot))
    phase = position["phase"]["type"]
    if phase == "Retreat":
        return computer_player.choose_retreats(board, position, nations, rng, lambda orders: resolve_position(
            party.map_snapshot, rules, position, orders, validate=True, **engine_rights(party))["order_validations"])
    if phase == "Adjustment":
        return computer_player.choose_adjustments(board, position, nations, lambda country: build_homes(party, country), rng)
    if phase != "Movement":
        return {}
    try:
        return computer_player.choose_movement(board, position, nations, rng, level=level,
            simulate=lambda batch: simulate_position(party.map_snapshot, rules, position, batch))
    except ValueError:
        # The game must never stop because the computer could not think ahead.
        logger.exception("Datamaskinspilleren kunne ikke simulere fasen i %s", party.pk)
        return computer_player.choose_movement(board, position, nations, rng, level=level)


def _orders(party):
    """The legal orders of all the computer's countries. Never raises."""
    from .coring import engine_orders, engine_rights
    from .engine_runtime import resolve_position
    from .gameplay import phase_action_nations
    try:
        nations = computer_nations(party) & phase_action_nations(party)
        if not nations:
            return []
        orders = [order for rows in turn(party, nations, computer_level(party)).values() for order in rows]
        if not orders:
            return []
        answers = resolve_position(party.map_snapshot, party.setup_rules, party.position_data, engine_orders(party, orders),
                                   validate=True, **engine_rights(party))["order_validations"]
        return [order for order, answer in zip(orders, answers) if answer == "OK"]
    except Exception:
        # People are waiting for this phase. Without orders the computer's
        # units hold, its retreats disband and its builds lapse.
        logger.exception("Datamaskinen fikk ikke gitt ordre i parti %s", party.pk)
        return []


def phase_orders(party, key):
    """The computer's orders for the phase about to be processed (under the party lock)."""
    if not computer_nations(party):
        return []
    stored = (party.phase_meta or {}).get(META)
    if isinstance(stored, dict) and stored.get("phase_key") == key and isinstance(stored.get("orders"), list):
        return deepcopy(stored["orders"])
    return _orders(party)


def prepare(*, seconds=SECONDS_PER_TICK):
    """Called by the game worker before the deadlines: choose for new phases.

    Thinking takes from a tenth of a second to a few seconds, so it is done
    without the lock on a position that cannot change without a new phase key.
    The game with the nearest deadline goes first. Returns how many were done.
    """
    from .gameplay import lock_party, phase_key
    from .models import Party
    waiting = Party.objects.filter(status="running", is_test=False, rules__computer__enabled=True,
                                   rules__computer__nations__0__isnull=False, phase_meta__computer__isnull=True)
    began, done = time.monotonic(), 0
    try:
        party_ids = list(waiting.order_by("phase_deadline").values_list("pk", flat=True))
    except OperationalError:
        # SQLite while someone else writes; the next tick tries again.
        return 0
    for party_id in party_ids:
        if time.monotonic() - began >= seconds:
            break
        try:
            party = Party.objects.get(pk=party_id)
            key = phase_key(party)
            orders = _orders(party)
            with transaction.atomic():
                locked = lock_party(party_id)
                if locked.status != "running" or phase_key(locked) != key:
                    continue
                locked.phase_meta = {**deepcopy(locked.phase_meta), META: {"phase_key": key, "orders": orders}}
                locked.save(update_fields=["phase_meta"])
            done += 1
        except (OperationalError, Party.DoesNotExist, ValueError):
            # Busy or just deleted: the next tick, or the deadline, handles it.
            continue
    return done
