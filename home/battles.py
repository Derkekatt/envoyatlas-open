"""The game master decides the battles (27 December 2026).

Some groups fight the battles of Diplomacy out in another game, and the game
master says who won. With ``rules["battles"]["enabled"]`` the orders still
decide where units meet, but the phase then waits until every battle has an
answer. Supports are shown, and count only where the ordinary rules decide.

* Off by default. It needs a game master (home/game_master.py). In a solo
  practice game (home/practice.py) the player decides.
* When units meet in a movement phase, the locked orders and the answers so
  far are kept in ``Party.phase_meta["battles"]``. The game has no deadline in
  the meantime, which already stops every change of orders.
* Answers can be changed until the game master completes the round. Every
  change starts again from the locked orders (engine/godipbridge/battles.go),
  because one result can remove another battle or start a new one.
* Everyone in the game sees the battles and the saved answers. The orders of
  units that meet nobody stay secret until the round is completed.
* A game never stands still for good: after MAX_WAIT the ordinary rules
  decide what is left.
"""
from copy import deepcopy
from datetime import datetime, timedelta
import hashlib
import json

from django.db import transaction
from django.utils import timezone
from django.utils.translation import gettext, gettext_noop, ngettext

META = "battles"
MAX_WAIT = timedelta(days=30)
# In forms and requests: nobody won. "" means that the battle is not decided
# yet. Region IDs start with a letter or a digit.
NOBODY = "-"


# The rule ------------------------------------------------------------------

def battles_enabled(source):
    """Is it switched on, for a party or a rules dict? Older parties: no."""
    from .models import Party
    rules = source.rules if isinstance(source, Party) else source
    section = rules.get("battles") if isinstance(rules, dict) else None
    return isinstance(section, dict) and section.get("enabled") is True


def validate_rule(rules):
    """Called by party_rules.validate_rules."""
    section = rules.get("battles", {})
    if not isinstance(section, dict) or type(section.get("enabled", False)) is not bool:
        raise ValueError(gettext('Velg om spillederen skal avgjøre slagene.'))
    if section.get("enabled") and rules.get("fog", {}).get("mode"):
        raise ValueError(fog_problem())


def fog_problem():
    return gettext('Spillederen kan ikke avgjøre slagene når tåke i krigen er på, fordi alle i partiet ser slagene. Slå av en av dem.')


def battles_info(source):
    """For the rule summaries and the announcement before anybody joins."""
    return {"on": battles_enabled(source), "label": gettext('Spillederen avgjør slagene'), "description": gettext(
        'Støtte avgjør ikke hvem som vinner når enheter fra ulike land møtes. Ordrene låses som vanlig, og så velger spillederen vinneren av hvert slag, for eksempel fordi slagene utkjempes i et annet spill. Kartet flyttes når spillederen fullfører runden. Blir den ikke fullført innen 30 dager, avgjør de vanlige reglene slagene som gjenstår.')}


def changed_notice(enabled):
    """The notice to players who joined before the organiser changed it."""
    return (gettext_noop('Arrangøren har bestemt at spillederen avgjør slagene i dette partiet. Støtte avgjør da ikke hvem som vinner.') if enabled
            else gettext_noop('Arrangøren har bestemt at de vanlige reglene avgjør slagene i dette partiet.'))


def applies(party):
    """Does the phase that is processed now wait for its battles?"""
    from .game_master import game_master_enabled
    from .gameplay import controls_every_country
    return (battles_enabled(party) and party.position_data.get("phase", {}).get("type") == "Movement"
            and (game_master_enabled(party) or controls_every_country(party)))


def can_decide(party, user):
    from .game_master import is_game_master
    from .gameplay import controls_every_country
    return is_game_master(party, user) or controls_every_country(party, user)


# While battles wait --------------------------------------------------------

def pending(party):
    """What is stored while the current phase waits for its battles, or None.

    ``orders`` is every locked order, ``battles`` the engine's list with the
    winners so far (None while a battle is undecided).
    """
    from .gameplay import phase_key
    state = (party.phase_meta or {}).get(META)
    if party.status != "running" or not isinstance(state, dict) or state.get("phase_key") != phase_key(party):
        return None
    return state


def locked_message(party):
    """What a solo player reads after «Avgjør runden» when the round waits, otherwise ""."""
    return gettext('Ordrene er låst. Nå velger du hvem som vant slagene.') if pending(party) else ""


def undecided(battles):
    return sum(battle["winner"] is None for battle in battles)


def stamp(battles):
    """Changes when another window saved something since this one was drawn."""
    rows = [[battle["id"], _sides(battle), battle["winner"]] for battle in battles]
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:16]


def _sides(battle):
    return [[side["from"], side.get("to", "")] for side in battle["sides"]]


def _possible(battle, winner):
    return bool(battle.get("draw")) if winner == "" else any(side["from"] == winner for side in battle["sides"])


def _answers(battles):
    return {battle["id"]: {"winner": battle["winner"], "sides": _sides(battle), "by_rules": bool(battle.get("by_rules"))}
            for battle in battles if battle["winner"] is not None}


def _fight(party, orders, answers, *, rest=False, final=False):
    """Fight the phase again with the answers that still fit.

    Battles depend on each other, so the answers are used in the order the
    battles start. An answer falls away when its battle no longer takes place
    or has other units. ``final`` answers are known to fit and go in at once.
    """
    from .coring import engine_orders
    from .engine_runtime import decide_battles
    from .gameplay import PhaseEngineError
    given = engine_orders(party, orders)
    winners = {key: answer["winner"] for key, answer in answers.items()} if final else {}

    def ask(rest=False):
        try:
            return decide_battles(party.map_snapshot, party.setup_rules, party.position_data, given, winners, rest=rest)
        except (ValueError, OSError) as error:
            raise PhaseEngineError(str(error)) from error

    result = ask()
    while result["waiting"]:
        fits = {}
        for battle in result["battles"]:
            answer = answers.get(battle["id"])
            if battle["winner"] is None and answer and answer["sides"] == _sides(battle) and _possible(battle, answer["winner"]):
                fits[battle["id"]] = answer["winner"]
        if not fits:
            break
        winners.update(fits)
        result = ask()
    if rest and result["waiting"]:
        result = ask(rest=True)
    for battle in result["battles"]:
        if battle["id"] in winners and answers[battle["id"]]["by_rules"]:
            battle["by_rules"] = True
    return result


def _store(party, state, battles):
    """Keep the battles in the order they appeared, so the list does not jump."""
    places = {battle["id"]: index for index, battle in enumerate(state["battles"])}
    ordered = sorted(battles, key=lambda battle: places.get(battle["id"], len(places)))
    party.phase_meta = {**deepcopy(party.phase_meta or {}), META: {**state, "battles": ordered}}


def fight_phase(party, *, now, finish=""):
    """Called by the phase pipeline (gameplay.py), under the party lock.

    Returns (orders, result, battles) when the phase can be carried out, or
    None after storing that it waits. ``finish`` is "" when the phase is due,
    "answers" when the game master completes the round, and "rules" (an
    administrator) or "overdue" when the ordinary rules decide what is left.
    """
    from .gameplay import is_practice, locked_orders, phase_key
    waiting, key = pending(party), phase_key(party)
    state = waiting or {"phase_key": key, "since": now.isoformat(), "orders": locked_orders(party, key), "battles": []}
    result = _fight(party, state["orders"], _answers(state["battles"]), rest=finish in {"rules", "overdue"}, final=finish == "answers")
    if result["waiting"] and finish == "answers":
        raise ValueError(gettext('Alle slagene må være avgjort før runden kan fullføres.'))
    if result["battles"] and not finish:
        _store(party, state, result["battles"])
        party.phase_meta.pop("readiness", None)
        party.phase_deadline = None
        if waiting is None and not is_practice(party):
            _announce(party, party.phase_meta[META]["battles"], now)
        return None
    if finish == "overdue":
        from .party_service import post_party_notice
        post_party_notice(party, "battles", gettext_noop('Spillederen fullførte ikke runden i tide. De vanlige reglene avgjorde slagene som gjensto.'), now=now)
    fought = {battle["id"]: battle for battle in result.pop("battles")}
    del result["waiting"]
    shown = [battle["id"] for battle in state["battles"] if battle["id"] in fought]
    return state["orders"], result, [fought[key] for key in dict.fromkeys(shown + list(fought))]


def _announce(party, battles, now):
    from .notifications import enqueue
    from .party_service import post_party_notice
    post_party_notice(party, "battles", gettext_noop('Ordrene er låst. Nå avgjør spillederen slagene i denne runden: %(places)s.') % {
        "places": ", ".join(_short_name(party, battle) for battle in battles)}, now=now)
    key = party.phase_meta[META]["phase_key"]
    enqueue(party.owner, "battles", f"battles:{party.pk}:{key}", party=party, data={"phase_key": key})
    from . import discord_jobs
    from .discord_models import DiscordGame
    game = DiscordGame.objects.filter(party=party).first()
    if game:
        discord_jobs.enqueue("battles", {"game": game.pk, "phase": key}, key=f"battles:{game.pk}:{key}")


def decide(party_id, user, choices, *, expected_phase, expected_stamp, step="save", now=None):
    """Save the game master's choices, and complete the round when asked to.

    ``choices`` is what the screen showed: {battle ID: the winner's place,
    NOBODY or ""}. ``step`` is "save", "rules" (the ordinary rules decide the
    battles without a winner) or "complete". Returns the message to show.
    """
    from .gameplay import is_practice, lock_party, phase_key, process_phase
    if step not in {"save", "rules", "complete"} or not isinstance(choices, dict):
        raise ValueError(gettext('Ukjent spillhandling.'))
    with transaction.atomic():
        party = lock_party(party_id)
        if not can_decide(party, user):
            raise PermissionError(gettext('Bare spillederen kan avgjøre slagene.'))
        state = pending(party)
        if state is None or expected_phase != phase_key(party):
            raise ValueError(gettext('Fasen er endret. Last siden på nytt og prøv igjen.'))
        if expected_stamp != stamp(state["battles"]):
            raise ValueError(gettext('Slagene er endret i et annet vindu. Se over listen og prøv igjen.'))
        answers = _answers(state["battles"])
        for battle in state["battles"]:
            choice = choices.get(battle["id"])
            if choice is None:
                continue
            winner = "" if choice == NOBODY else choice
            if choice == "":
                answers.pop(battle["id"], None)
            elif not _possible(battle, winner):
                raise ValueError(gettext('Velg en av enhetene som er med i slaget.'))
            elif winner != battle["winner"]:
                answers[battle["id"]] = {"winner": winner, "sides": _sides(battle), "by_rules": False}
        battles = _fight(party, state["orders"], answers, rest=step == "rules")["battles"]
        _store(party, state, battles)
        party.save(update_fields=["phase_meta", "updated_at"])
        waiting = undecided(battles)
        if step == "complete" and not waiting:
            process_phase(party_id, now=now, expected_phase=expected_phase, finish_battles="answers")
    if is_practice(party):
        from .practice import played
        played(party_id, user)
    if not waiting:
        return gettext('Runden er fullført.') if step == "complete" else gettext('Resultatene er lagret. Fullfør runden når du vil at kartet skal flyttes.')
    left = ngettext('%(count)s slag er ikke avgjort ennå.', '%(count)s slag er ikke avgjort ennå.', waiting) % {"count": waiting}
    return (gettext('Resultatene er lagret, men runden er ikke fullført.') if step == "complete" else gettext('Resultatene er lagret.')) + " " + left


def overdue(now):
    """Games where the battles have waited too long, or the game master's account is closed."""
    from .models import Party
    waiting = Party.objects.filter(status="running", is_test=False, phase_deadline__isnull=True, rules__battles__enabled=True)
    result = []
    for party in waiting.select_related("owner").only("status", "phase_meta", "position_data", "started_at", "owner__is_active"):
        state = pending(party)
        if state and (not party.owner.is_active or now - datetime.fromisoformat(state["since"]) >= MAX_WAIT):
            result.append(party.pk)
    return result


# What the pages show -------------------------------------------------------

def screen(party, *, decides=False, record=None):
    """The battles of the waiting phase or of a finished one, or None.

    Texts are made here, so that the play screen (play-screen.js) and the page
    without a map (battles.html) say the same.
    """
    if record is not None:
        battles, decides = record.after.get(META), False
    else:
        state = pending(party)
        battles = state["battles"] if state else None
    if not battles:
        return None
    from .gameplay import is_practice
    names = {row["id"]: row for row in party.setup_snapshot.get("nations", [])}
    waiting = undecided(battles)
    if record is not None:
        text = gettext('Slik endte slagene i denne runden.')
    elif not decides:
        text = gettext('Ordrene er låst. Spillederen avgjør hvem som vinner slagene. Kartet flyttes når spillederen fullfører runden.')
    else:
        text = gettext('Ordrene er låst. Velg hvem som vant hvert slag. Et resultat kan gi nye slag. Kartet flyttes først når du fullfører runden, og til da kan du rette svarene.')
        if not is_practice(party):
            text += " " + gettext('Alle i partiet ser svarene du lagrer.')
    status = "" if record is not None else gettext('Alle slagene er avgjort.') if not waiting else (
        ngettext('%(count)s slag er ikke avgjort ennå.', '%(count)s slag er ikke avgjort ennå.', waiting) % {"count": waiting})
    return {"stamp": stamp(battles), "can_decide": decides, "undecided": waiting, "text": text, "status": status,
            "rows": [_row(party, battle, number, names) for number, battle in enumerate(battles, 1)],
            "orders": [] if record is not None else _arrows(battles)}


def _place(party, place):
    from .coast_names import location_label
    return location_label(party.map_snapshot, party.geometry_snapshot, place)


def _short_name(party, battle):
    return "–".join(_place(party, place) for place in battle["places"])


def _unit(party, side):
    return gettext('%(unit)s i %(location)s') % {
        "unit": gettext('Flåten') if side["type"] == "Fleet" else gettext('Hæren'), "location": _place(party, side["from"])}


def _row(party, battle, number, names):
    from .play_screen import order_text
    border, approach = battle["kind"] == "border", battle["kind"] == "approach"
    places = [_place(party, place) for place in battle["places"]]
    if border:
        title = gettext('Slaget mellom %(first)s og %(second)s') % {"first": places[0], "second": places[1]}
        note = gettext('Enhetene går mot hverandre. Vinneren går inn der taperen står. Vil andre inn der også, blir det et nytt slag.')
    elif approach:
        title = gettext('Slaget om veien inn i %(place)s') % {"place": places[0]}
        note = gettext('Enheten som står der, er på vei ut. Vinneren får gå inn hvis plassen blir ledig.')
    else:
        title, note = gettext('Slaget om %(place)s') % {"place": places[0]}, ""
    nobody = gettext('Ingen kommer fram, og begge blir stående') if border else gettext('Ingen vinner, og alle blir stående')
    sides, winners = [], {"": gettext('Ingen kom fram.') if border else gettext('Ingen vant.')}
    usual = gettext('Etter de vanlige reglene kommer ingen fram.') if border else gettext('Etter de vanlige reglene vinner ingen.')
    for side in battle["sides"]:
        nation, unit = names.get(side["nation"], {}).get("name", side["nation"]), _unit(party, side)
        if side.get("to"):
            order = {"kind": "move_via_convoy" if side.get("convoyed") else "move", "from": side["from"], "to": side["to"]}
            text = order_text(order, party.map_snapshot, party.geometry_snapshot, {side["from"]: side})
        else:
            text = gettext('%(unit)s forsvarer seg') % {"unit": unit}
        supports = [(gettext('%(unit)s (%(nation)s, støtten er brutt)') if support.get("cut") else gettext('%(unit)s (%(nation)s)')) % {
            "unit": _unit(party, support), "nation": names.get(support["nation"], {}).get("name", support["nation"])}
            for support in side.get("supports", [])]
        sides.append({"value": side["from"], "nation": nation, "color": names.get(side["nation"], {}).get("color", "#777777"), "text": text,
                      "supports": gettext('Støtte: %(units)s') % {"units": ", ".join(supports)} if supports else ""})
        winner = gettext('%(nation)s med %(unit)s') % {"nation": nation, "unit": unit[:1].lower() + unit[1:]}
        winners[side["from"]] = gettext('%(winner)s vant.') % {"winner": winner}
        if side["from"] == battle["usual"]:
            usual = gettext('Etter de vanlige reglene vinner %(winner)s.') % {"winner": winner}
    outcome = "" if battle["winner"] is None else winners[battle["winner"]]
    if outcome and battle.get("by_rules"):
        outcome += " " + gettext('Avgjort av de vanlige reglene.')
    return {"id": battle["id"], "number": number, "title": title, "note": note, "places": battle["places"], "sides": sides,
            "nobody": nobody if battle.get("draw") else "", "usual": usual, "outcome": outcome,
            "choice": "" if battle["winner"] is None else battle["winner"] or NOBODY}


def _arrows(battles):
    """The orders of the units that meet, for the map. Everything else stays secret."""
    rows = {}
    for battle in battles:
        for side in battle["sides"]:
            if side.get("to"):
                row = rows.setdefault(side["from"], {"nation_id": side["nation"], "order": {
                    "kind": "move_via_convoy" if side.get("convoyed") else "move", "from": side["from"], "to": side["to"]}})
                if battle["winner"] not in {None, side["from"]}:
                    row["succeeded"] = False
            for support in side.get("supports", []):
                aim = ({"kind": "support_move", "supported_from": side["from"], "to": side["to"]} if side.get("to")
                       else {"kind": "support_hold", "target": side["from"]})
                rows.setdefault(support["from"], {"nation_id": support["nation"], "order": {"from": support["from"], **aim}})
    return list(rows.values())
