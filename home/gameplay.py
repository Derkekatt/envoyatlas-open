"""One transactional GoDip phase pipeline for ordinary and administrator test games."""
from django.utils.translation import gettext, gettext_lazy, gettext_noop
from copy import deepcopy
from collections import Counter
import hashlib
import json
import logging

from django.db import OperationalError, connection, transaction
from django.db.models import F
from django.utils import timezone

from .engine_runtime import resolve_position
from .models import Party, PartyEvent, PartyOrder, PhaseRecord

logger = logging.getLogger(__name__)
KINDS = {"Movement": {"hold", "move", "move_via_convoy", "support_hold", "support_move", "convoy", "core"},
         "Retreat": {"retreat", "disband"}, "Adjustment": {"build", "disband"}}


class PhaseEngineError(ValueError):
    """An engine failure must roll back the entire transition before logging."""


def _resolve(party, position, orders, *, validate=False):
    try:
        from .coring import engine_orders, engine_rights
        return resolve_position(party.map_snapshot, party.setup_rules, position,
                                engine_orders(party, orders), validate=validate, **engine_rights(party))
    except (ValueError, OSError) as error:
        raise PhaseEngineError(str(error)) from error


def phase_key(party):
    value = [party.started_at.isoformat() if party.started_at else "", party.position_data.get("phase", {})]
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _active_nations(party):
    active = set(party.participants.filter(surrendered_at__isnull=True).exclude(nation=None).values_list("nation", flat=True))
    if party.is_test:
        active.update(party.test_seats.filter(surrendered_at__isnull=True).values_list("nation", flat=True))
    return active


def _legal_candidate(party, order):
    checked = _resolve(party, party.position_data, [order], validate=True)
    return checked.get("validations", {}).get(order["from"]) == "OK"


def phase_action_nations(party):
    """Countries with choices; the engine remains authoritative for retreats/builds.

    A dislodged unit with no legal retreat is removed automatically. A positive
    center balance with no free owned home is not a reason to wait for builds.
    Movement itself is never skipped, including a completely empty position.
    """
    phase = party.position_data.get("phase", {}).get("type")
    if phase == "StartUnits":
        from .party_rules import party_rules
        return {nation for nation, config in party_rules(party)["start_units"]["nations"].items() if config.get("count", 0)}
    if phase == "Movement":
        return {unit["nation"] for unit in party.position_data.get("units", {}).values()}
    cached = party.phase_meta.get("actions", {})
    if cached.get("phase_key") == phase_key(party):
        return set(cached.get("nations", []))
    if phase == "Retreat":
        result = set()
        for source, unit in party.position_data.get("dislodged", {}).items():
            if unit["nation"] in result:
                continue
            # Restrict candidates to graph neighbours; validate real retreat
            # restrictions, including attackers, bounces and named coasts.
            neighbours = set()
            for edge in party.map_snapshot.get("connections", []):
                if unit["type"].lower() not in edge.get("modes", []):
                    continue
                if edge["from"] == source:
                    neighbours.add(edge["to"])
                if edge["to"] == source:
                    neighbours.add(edge["from"])
            for target in sorted(neighbours):
                if _legal_candidate(party, {"kind": "retreat", "from": source, "to": target}):
                    result.add(unit["nation"])
                    break
        return result
    if phase == "Adjustment":
        units = Counter(unit["nation"] for unit in party.position_data.get("units", {}).values())
        centers = Counter(party.position_data.get("supply_centers", {}).values())
        result = {nation for nation in party.setup_rules.get("nations", []) if units[nation] > centers[nation]}
        for nation in party.setup_rules.get("nations", []):
            if centers[nation] <= units[nation]:
                continue
            for source, unit in order_sources(party, nation).items():
                if unit.get("type") != "build" or "/" in source:
                    continue
                if _legal_candidate(party, {"kind": "build", "from": source, "unit_type": "Army"}):
                    result.add(nation)
                    break
        return result
    return set()


def readiness(party):
    from .party_rules import party_rules
    key = phase_key(party)
    required = phase_action_nations(party) & _active_nations(party) if party.status == "running" else set()
    stored = party.phase_meta.get("readiness", {})
    ready = set(stored.get("nations", {})) & required if stored.get("phase_key") == key else set()
    enabled = party_rules(party).get("phase", {}).get("early_finish") is True
    return {"phase_key": key, "ready_nations": sorted(ready), "required_nations": sorted(required),
            "all_ready": bool(required) and ready == required, "early_finish_enabled": enabled}


def release_waiting_phase(party, now):
    """After a surrender, under the party lock: is anyone active left to act?

    If no active country has anything to do in the current phase, the phase
    goes to the worker at once instead of waiting for its deadline. The
    surrendered countries get the usual defaults (units hold, an unordered
    retreat disbands, unused builds lapse). Returns True when the deadline
    was moved; the caller saves ``phase_deadline``.
    """
    if party.status != "running" or not party.phase_deadline or party.phase_deadline <= now:
        return False
    if phase_action_nations(party) & _active_nations(party):
        return False
    party.phase_deadline = now
    return True


def revoke_ready(party, nation):
    """Called while holding the party write lock, before saving phase_meta."""
    party.phase_meta = deepcopy(party.phase_meta)
    stored = party.phase_meta.get("readiness", {})
    if stored.get("phase_key") == phase_key(party):
        stored.setdefault("nations", {}).pop(nation, None)


def set_ready(party_id, user, nation, expected_phase, *, ready=True, test_admin=False, now=None):
    with transaction.atomic():
        party = lock_party(party_id)
        now = now or timezone.now()
        authorize_nation(party, user, nation, test_admin=test_admin)
        if party.status != "running" or party.result.get("finished_at"):
            raise ValueError(gettext('Partiet er ikke åpent for klarmelding.'))
        if expected_phase != phase_key(party):
            raise ValueError(gettext('Fasen er endret. Last siden på nytt før du melder deg klar.'))
        if not party.phase_deadline or party.phase_deadline <= now:
            raise ValueError(gettext('Fristen er utløpt. Klarmeldingen ble ikke endret.'))
        if not isinstance(ready, bool):
            raise ValueError(gettext('Klarmeldingen må være sann eller usann.'))
        if ready and nation not in phase_action_nations(party):
            raise ValueError(gettext('Landet har ingen handlinger i denne fasen.'))
        if ready and party.position_data.get("phase", {}).get("type") == "StartUnits":
            from .party_rules import validate_start_selection
            validate_start_selection(party, nation, party.start_selections.get(nation))
        party.phase_meta = deepcopy(party.phase_meta)
        stored = party.phase_meta.get("readiness", {})
        if stored.get("phase_key") != expected_phase:
            stored = {"phase_key": expected_phase, "nations": {}}
        if ready:
            stored["nations"][nation] = now.isoformat()
        else:
            stored["nations"].pop(nation, None)
        party.phase_meta["readiness"] = stored
        party.save(update_fields=["phase_meta", "updated_at"])
        return readiness(party)


def lock_party(party_id):
    if not Party.objects.filter(pk=party_id).update(admission_revision=F("admission_revision") + 1):
        raise ValueError(gettext('Partiet finnes ikke.'))
    # The rules use map_snapshot. The drawn map is only read if someone asks for it.
    return Party.objects.defer("geometry_snapshot").get(pk=party_id)


def is_practice(party):
    """A game against the computer (practice.py): its owner is an ordinary participant."""
    return bool(party.is_test and hasattr(party, "practice"))


def controls_every_country(party, user=None):
    """A solo practice game (practice_models.py), and ``user`` is the one who plays it."""
    return is_practice(party) and party.practice.solo and (user is None or party.practice.user_id == user.pk)


def controls_nation(party, user, nation):
    """May this player act for this country? Not for administrators' test games."""
    if controls_every_country(party, user):
        return nation in {row["id"] for row in party.setup_snapshot.get("nations", [])}
    return party.participants.filter(user=user, nation=nation, surrendered_at__isnull=True).exists()


def authorize_nation(party, user, nation, *, test_admin=False):
    if party.is_test and not is_practice(party):
        if not (test_admin and user.is_active and user.is_staff):
            raise PermissionError(gettext('Bare administrator kan styre et testparti.'))
        if not party.test_seats.filter(nation=nation, surrendered_at__isnull=True).exists():
            raise ValueError(gettext('Landet må ha en aktiv testplass og ikke ha overgitt seg.'))
    elif test_admin:
        raise PermissionError(gettext('Testverktøy kan ikke brukes i vanlige partier.'))
    elif not controls_nation(party, user, nation):
        raise PermissionError(gettext('Du kan bare gi ordre for ditt eget aktive land.'))


def order_sources(party, nation):
    phase = party.position_data.get("phase", {}).get("type")
    positions = party.position_data.get("dislodged" if phase == "Retreat" else "units", {})
    regions = {r["id"]: r for r in party.map_snapshot["regions"]}
    result = {key: value for key, value in positions.items() if value["nation"] == nation and regions.get(key.split("/")[0], {}).get("terrain") != "blocked"}
    if phase == "Adjustment":
        centers = party.position_data.get("supply_centers", {})
        balance = sum(owner == nation for owner in centers.values()) - len(result)
        if balance <= 0:
            return result if balance < 0 else {}
        result = {}
        occupied = {key.split("/")[0] for key in party.position_data.get("units", {})}
        regions = {r["id"]: r for r in party.map_snapshot["regions"]}
        from .coring import build_homes
        for base in sorted(build_homes(party, nation)):
            if base in occupied or centers.get(base) != nation or regions.get(base, {}).get("terrain") not in {"land", "coast"}:
                continue
            result.setdefault(base, {"nation": nation, "type": "build"})
            for coast in regions[base].get("coasts", []):
                result[base + "/" + coast] = {"nation": nation, "type": "build"}
    return result


def save_order(party_id, user, nation, order, expected_phase, *, test_admin=False, now=None):
    with transaction.atomic():
        party = lock_party(party_id)
        now = now or timezone.now()
        authorize_nation(party, user, nation, test_admin=test_admin)
        if party.status != "running" or party.result.get("finished_at"):
            raise ValueError(gettext('Partiet er ikke åpent for ordre.'))
        if expected_phase != phase_key(party):
            raise ValueError(gettext('Fasen er endret. Last siden på nytt før du sender ordre.'))
        if party.phase_deadline is None or party.phase_deadline <= now:
            raise ValueError(gettext('Ordrefristen er utløpt. Ingen ordre ble endret.'))
        phase = party.position_data.get("phase", {}).get("type")
        if phase not in KINDS or not isinstance(order, dict) or order.get("kind") not in KINDS[phase]:
            raise ValueError(gettext('Velg en ordre som passer til denne fasen.'))
        source = order.get("from")
        if source not in order_sources(party, nation):
            raise PermissionError(gettext('Ordren må gjelde din egen enhet eller et tillatt hjemmesenter.'))
        fields = {"kind", "from", "to", "supported_from", "target", "unit_type"}
        clean = {key: value for key, value in order.items() if key in fields and value != ""}
        if any(not isinstance(value, str) or len(value) > 200 for value in clean.values()):
            raise ValueError(gettext('Ordrefeltene må være gyldige tekstverdier.'))
        if clean["kind"] == "core":
            from .coring import validate_core
            validate_core(party, nation, source)
            clean = {"kind": "core", "from": source}
        regions = {item["id"]: item for item in party.map_snapshot["regions"]}
        unit_type = clean.get("unit_type") if clean["kind"] == "build" else order_sources(party, nation)[source]["type"]
        destination = source if clean["kind"] == "build" else clean.get("to", "")
        if clean["kind"] in {"move", "move_via_convoy", "retreat", "build"}:
            base = destination.split("/")[0]
            if unit_type == "Fleet" and regions.get(base, {}).get("coasts") and "/" not in destination:
                raise ValueError(gettext('Velg riktig separat kyst for flåten.'))
            if unit_type == "Army" and "/" in destination:
                raise ValueError(gettext('En hær bruker hele regionen, uten flåtekyst.'))
        if phase == "Adjustment":
            unit_count = sum(unit["nation"] == nation for unit in party.position_data.get("units", {}).values())
            sc_count = sum(owner == nation for owner in party.position_data.get("supply_centers", {}).values())
            allowed = abs(sc_count - unit_count)
            other = party.phase_orders.filter(phase_key=phase_key(party), nation=nation).exclude(province=source.split("/")[0]).count()
            if other >= allowed:
                raise ValueError((gettext('Landet kan bare gi %(allowed)s ordre om bygging eller fjerning i denne fasen. Endre eller slett en eksisterende ordre først.') % {'allowed': allowed}))
        checked = _resolve(party, party.position_data, [clean], validate=True)
        problem = checked.get("validations", {}).get(source)
        if problem != "OK":
            raise ValueError(gettext('GoDip avviser ordren: ') + str(problem or gettext('ukjent valideringsfeil')))
        PartyOrder.objects.update_or_create(party=party, phase_key=phase_key(party), province=source.split("/")[0],
            defaults={"nation": nation, "order": clean, "submitted_by": user})
        revoke_ready(party, nation)
        party.save(update_fields=["phase_meta", "updated_at"])
        return clean


def delete_order(party_id, user, nation, province, expected_phase, *, test_admin=False):
    with transaction.atomic():
        party = lock_party(party_id)
        authorize_nation(party, user, nation, test_admin=test_admin)
        if party.status != "running" or expected_phase != phase_key(party) or not party.phase_deadline or party.phase_deadline <= timezone.now():
            raise ValueError(gettext('Fasen eller fristen er endret. Ordren ble beholdt.'))
        PartyOrder.objects.filter(party=party, phase_key=expected_phase, nation=nation, province=province).delete()
        revoke_ready(party, nation)
        party.save(update_fields=["phase_meta", "updated_at"])


def process_phase(party_id, *, now=None, test_admin=None, force=False, expected_phase=None, moderator=None, game_master=None,
                  finish_battles=""):
    """``finish_battles`` is only for home/battles.py, which has checked who asks."""
    try:
        return _process_phase(party_id, now=now, test_admin=test_admin, force=force, expected_phase=expected_phase,
                              moderator=moderator, game_master=game_master, finish_battles=finish_battles)
    except PhaseEngineError as error:
        # The atomic block has exited: neither position, history nor deadline
        # changed. Keep the error outside that rollback so a retry is safe.
        logger.exception(gettext('GoDip phase failed for %s'), party_id)
        PartyEvent.objects.create(party_id=party_id, kind="phase_error", message=str(error)[:1500])
        raise


def locked_orders(party, key):
    """Every order of the phase about to be processed, the players' and the computer's."""
    from .computer_seats import phase_orders
    orders = [row.order for row in party.phase_orders.filter(phase_key=key).order_by("province")]
    computer = phase_orders(party, key)
    return sorted(orders + computer, key=lambda order: order["from"].split("/")[0]) if computer else orders


def _process_phase(party_id, *, now=None, test_admin=None, force=False, expected_phase=None, moderator=None, game_master=None,
                   finish_battles=""):
    with transaction.atomic():
        party = lock_party(party_id)
        now = now or timezone.now()
        can_moderate = bool(moderator and moderator.is_authenticated and moderator.is_active and moderator.is_superuser)
        from . import battles
        from .computer_seats import META as COMPUTER, computer_nations
        from .game_master import is_game_master
        can_lead = bool(game_master is not None and is_game_master(party, game_master))
        if force and not (can_moderate or can_lead or (party.is_test and test_admin and test_admin.is_active and test_admin.is_staff)):
            raise PermissionError(gettext('Bare administrator kan fremtvinge en fase i et testparti.'))
        if party.status != "running" or party.result.get("finished_at"):
            return False
        key = phase_key(party)
        if expected_phase is not None and expected_phase != key:
            return False
        if not force and not finish_battles and (party.phase_deadline is None or party.phase_deadline > now):
            state = readiness(party)
            if not (party.phase_deadline and state["early_finish_enabled"] and state["all_ready"]):
                return False
        if party.position_data.get("phase", {}).get("type") == "StartUnits":
            from .party_rules import resolve_start_units
            before = deepcopy(party.position_data)
            before["territories"] = deepcopy(party.territories)
            try:
                resolve_start_units(party, now=now)
            except (ValueError, OSError) as error:
                raise PhaseEngineError(str(error)) from error
            party.phase_meta = deepcopy(party.phase_meta)
            for part in ("readiness", "actions", COMPUTER):
                party.phase_meta.pop(part, None)
            party.save(update_fields=["phase_meta", "updated_at"])
            choices = [{"nation": nation, "units": deepcopy(units)} for nation, units in sorted(party.start_selections.items())]
            after = deepcopy(party.position_data)
            after["territories"] = deepcopy(party.territories)
            PhaseRecord.objects.get_or_create(party=party, phase_key=key,
                defaults={"before": before, "after": after, "orders": choices})
            PartyEvent.objects.create(party=party, kind="start_units", message=gettext_noop('Startenhetsfasen er behandlet med innsendte valg eller deterministisk standard.'))
            return True
        if PhaseRecord.objects.filter(party=party, phase_key=key).exists():
            return False
        # The optional rule «the game master decides the battles»: the phase
        # stops here until they are decided. An administrator who processes
        # the phase uses the ordinary rules.
        fought = None
        if battles.applies(party):
            fought = battles.fight_phase(party, now=now, finish=finish_battles or ("rules" if can_moderate and force else ""))
            if fought is None:
                party.save(update_fields=["phase_meta", "phase_deadline", "updated_at"])
                return True
        # Activity is read before the orders are resolved: the optional rule
        # "surrender after N rounds without orders", and every player's
        # commitment score (home/commitment.py).
        from .commitment import record_round
        from .inactivity import phase_activity, record_phase_activity, surrender_inactive
        activity = phase_activity(party, key)
        inactive = record_phase_activity(party, activity)
        record_round(party, key, activity, now=now)
        # GoDip deliberately returns even empty retreat/adjustment phases. Run
        # those through the same engine, recording every transition, without
        # imposing an otherwise pointless timer on the players. The same goes
        # for a phase where only surrendered countries or the computer
        # (home/computer_seats.py) have choices.
        skipped = False
        skip_reason = ""
        for _ in range(4):
            key = phase_key(party)
            before = deepcopy(party.position_data)
            before["territories"] = deepcopy(party.territories)
            from .coring import coring_enabled, coring_snapshot, record_coring_result
            if coring_enabled(party):
                before["coring"] = coring_snapshot(party)
            if fought:
                orders, result, decided = fought
            else:
                orders, decided = locked_orders(party, key), []
                result = _resolve(party, before, orders)
            fought = None
            record_coring_result(party, before, result, orders)
            party.position_data = result
            party.phase_meta = deepcopy(party.phase_meta)
            for part in ("readiness", "actions", COMPUTER, battles.META):
                party.phase_meta.pop(part, None)
            from .party_rules import record_phase_result
            record_phase_result(party, previous_phase=before["phase"], now=now)
            recorded = deepcopy(result)
            recorded["territories"] = deepcopy(party.territories)
            if decided:
                recorded[battles.META] = decided
            if skipped:
                recorded["processing"] = {"skipped": True, "reason": gettext(skip_reason)}
            PhaseRecord.objects.create(party=party, phase_key=key, before=before, after=recorded, orders=deepcopy(orders))
            PartyEvent.objects.create(party=party, kind="phase_skip" if skipped else "phase",
                message=(gettext_noop('Automatisk tom fase: ') if skipped else gettext_noop('GoDip behandlet ')) + json.dumps(before["phase"], ensure_ascii=False))
            if party.status != "running" or result["phase"]["type"] not in {"Retreat", "Adjustment"}:
                break
            nations = phase_action_nations(party)
            party.phase_meta["actions"] = {"phase_key": phase_key(party), "nations": sorted(nations)}
            if nations & _active_nations(party):
                break
            skipped = True
            skip_reason = (gettext_noop('Ingen spillere hadde valg i fasen. Datamaskinen valgte for landene sine.') if nations & computer_nations(party)
                           else gettext_noop('Bare land som har overgitt seg, hadde valg i fasen. Standardvalgene ble brukt.') if nations
                           else gettext_noop('Ingen lovlige valg eller påkrevde handlinger i fasen.'))
        else:
            raise PhaseEngineError(gettext('GoDip fant ikke neste ordinære fase. Tidligere stilling er beholdt.'))
        from .party_timing import phase_duration
        party.phase_deadline = now + phase_duration(party, party.position_data["phase"]["type"]) if party.status == "running" else None
        # After the deadline is set: a surrender can still end the game or,
        # when nobody active is left to act, move the deadline to now.
        surrender_inactive(party, inactive, now=now)
        # A country without a player that lost its last unit and centre no
        # longer needs a substitute, and a finished game needs none at all.
        from .substitutes import refresh
        refresh(party, now=now)
        party.save(update_fields=["position_data", "phase_deadline", "territories", "movement_count", "phase_meta", "result", "status", "start_selections", "updated_at"])
        return True


def process_due_parties(*, now=None):
    now = now or timezone.now()
    counts = {"processed": 0, "errors": 0}
    from django.db.models import Q
    from .battles import overdue
    candidates = Party.objects.filter(status="running").filter(Q(phase_deadline__lte=now) |
        Q(rules__phase__early_finish=True, phase_meta__readiness__isnull=False))
    try:
        party_ids = list(candidates.values_list("id", flat=True))
        abandoned = overdue(now)
    except OperationalError as error:
        # SQLite's candidate read may itself meet the administrator's writer,
        # before the per-party lock. Keep the worker alive for its next tick.
        if connection.vendor == "sqlite" and any(word in str(error).lower() for word in ("locked", "busy")):
            return counts
        raise
    for party_id in party_ids + abandoned:
        try:
            counts["processed"] += bool(process_phase(party_id, now=now, finish_battles="overdue" if party_id in abandoned else ""))
        except OperationalError:
            # Another worker owns the transaction; retry on its next tick.
            continue
        except (ValueError, OSError) as error:
            counts["errors"] += 1
            if not isinstance(error, PhaseEngineError):
                logger.exception(gettext('Phase failed for %s'), party_id)
                PartyEvent.objects.create(party_id=party_id, kind="phase_error", message=str(error)[:1500])
    return counts
