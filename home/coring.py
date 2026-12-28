"""Optional two-movement coring, separate from immutable map and home data.

Only completed movement phases advance this state. The judge still adjudicates
ordinary holds/moves; this module records the additional, explicitly selected
building right without changing original homes or any movement connections.

The Imperial Diplomacy rule set adds a takeover: a completed core removes the
build right every other country had on that centre, including an original
home. Such a home is then "revoked" for its owner until that owner cores it
back. Graph homes stay unchanged; the engine receives the revocation list.

"Build anywhere" is the third alternative to the official home-centre rule:
every land or coast supply centre a country owns is a build site. The engine
receives every such centre as an extra home for every country; GoDip lets
only the current owner build there, on an empty centre, within its balance.
It cannot be combined with coring, which it makes unnecessary.
"""
from copy import deepcopy

from django.utils.translation import gettext


def coring_enabled(party):
    variants = party.rules.get("variants", {})
    return isinstance(variants, dict) and variants.get("coring") is True


def build_anywhere_enabled(party):
    variants = party.rules.get("variants", {})
    return isinstance(variants, dict) and variants.get("build_anywhere") is True and not coring_enabled(party)


def build_sites(party):
    """Every land or coast supply centre of the locked map."""
    return sorted(region["id"] for region in party.map_snapshot.get("regions", [])
                  if region.get("supply_center") and region.get("terrain") in {"land", "coast"})


def imperial_enabled(party):
    variants = party.rules.get("variants", {})
    return coring_enabled(party) and variants.get("imperial") is True


def coring_snapshot(party):
    state = deepcopy(party.phase_meta.get("coring", {}))
    state.setdefault("progress", {})
    state.setdefault("completed", {})
    state.setdefault("revoked", {})
    state.setdefault("last_results", [])
    return state


def revoked_homes(party):
    """Original homes whose build right another country took over (Imperial)."""
    if not imperial_enabled(party):
        return {}
    homes = party.setup_rules.get("homes", {})
    return {nation: sorted({place for place in places if isinstance(place, str)} & set(homes.get(nation, [])))
            for nation, places in coring_snapshot(party)["revoked"].items()
            if nation in homes and isinstance(places, list) and places}


def build_homes(party, nation):
    """Every centre where ``nation`` may build if it owns it and it is empty."""
    if build_anywhere_enabled(party):
        return set(build_sites(party))
    original = set(party.setup_rules.get("homes", {}).get(nation, [])) - set(revoked_homes(party).get(nation, []))
    return original | set(effective_cored_homes(party).get(nation, []))


def engine_rights(party):
    """Keyword arguments for the engine; empty for parties without coring."""
    rights = {}
    if build_anywhere_enabled(party):
        sites = build_sites(party)
        nations = [nation for nation in party.setup_rules.get("nations", []) if isinstance(nation, str)]
        return {"cored_homes": {nation: list(sites) for nation in nations}} if sites and nations else {}
    cored, revoked = effective_cored_homes(party), revoked_homes(party)
    if cored:
        rights["cored_homes"] = cored
    if revoked:
        rights["revoked_homes"] = revoked
    return rights


def effective_cored_homes(party):
    """Permanent earned rights, not SC ownership or replacements for homes."""
    if not coring_enabled(party):
        return {}
    valid = {region["id"] for region in party.map_snapshot.get("regions", [])
             if region.get("supply_center") and region.get("terrain") in {"land", "coast"}}
    nations = set(party.setup_rules.get("nations", []))
    return {nation: sorted({place for place in places if isinstance(place, str)} & valid) for nation, places in
            coring_snapshot(party)["completed"].items() if nation in nations and isinstance(places, list)}


def validate_core(party, nation, source):
    if not coring_enabled(party):
        raise ValueError(gettext("Coring er ikke aktivert i dette partiet."))
    if party.status != "running" or party.position_data.get("phase", {}).get("type") != "Movement":
        raise ValueError(gettext("Coring kan bare utføres i en bevegelsesfase."))
    unit = party.position_data.get("units", {}).get(source)
    if not unit or unit.get("nation") != nation or unit.get("type") not in {"Army", "Fleet"}:
        raise ValueError(gettext("Velg din egen hær eller flåte for coring."))
    base = source.split("/")[0]
    region = next((row for row in party.map_snapshot.get("regions", []) if row["id"] == base), {})
    if not region.get("supply_center") or region.get("terrain") not in {"land", "coast"}:
        raise ValueError(gettext("Coring krever et forsyningssenter på land eller kyst."))
    if party.position_data.get("supply_centers", {}).get(base) != nation:
        raise ValueError(gettext("Du må eie forsyningssenteret før du kan begynne med coring."))
    if base in build_homes(party, nation):
        raise ValueError(gettext("Forsyningssenteret er allerede en byggeplass for landet ditt."))


def can_core(party, nation, source):
    try:
        validate_core(party, nation, source)
        return True
    except ValueError:
        return False


def core_progress(party, nation, source):
    base = source.split("/")[0]
    if base in effective_cored_homes(party).get(nation, []):
        return 2
    entry = coring_snapshot(party)["progress"].get(base, {})
    if entry.get("nation") == nation and entry.get("location") == source:
        return min(1, max(0, entry.get("count", 0)))
    return 0


def public_core_context(party):
    state = coring_snapshot(party)
    return {"enabled": coring_enabled(party), "imperial": imperial_enabled(party),
            "completed": effective_cored_homes(party), "revoked": revoked_homes(party),
            "progress": [dict(entry, region=base, required=2) for base, entry in sorted(state["progress"].items())],
            "last_results": deepcopy(state["last_results"])}


def engine_orders(party, orders):
    """Do not use another player's secret order in candidate validation.

    The complete list is only supplied during actual adjudication. Core holds
    defend with strength one: support-to-hold directed at a coring unit becomes
    an ordinary hold for that supporter and is reported as unusable afterwards.
    """
    if not coring_enabled(party) or party.position_data.get("phase", {}).get("type") != "Movement":
        return deepcopy(orders)
    core_bases = {order["from"].split("/")[0] for order in orders if order.get("kind") == "core"}
    return [{"kind": "hold", "from": order["from"]} if
            order.get("kind") == "core" or order.get("kind") == "support_hold" and
            order.get("target", "").split("/")[0] in core_bases else deepcopy(order) for order in orders]


def _phase_number(phase):
    return phase.get("year", 0) * 2 + int(phase.get("season") in {"Fall", "Autumn"})


def record_coring_result(party, before, result, orders):
    """Called under the phase transaction, before increasing movement_count."""
    if not coring_enabled(party):
        return
    state = coring_snapshot(party)
    if before.get("phase", {}).get("type") != "Movement":
        # An adjustment can remove the unit that completed the first step.
        # Do not display that removed unit as still preparing a core.
        for base, entry in list(state["progress"].items()):
            unit = result.get("units", {}).get(entry["location"], {})
            reason = None
            if unit != {"nation": entry["nation"], "type": entry["unit_type"]}:
                reason = "unit_changed"
            elif result.get("supply_centers", {}).get(base) != entry["nation"]:
                reason = "ownership_lost"
            if reason:
                del state["progress"][base]
                state["last_results"] = [{"region": base, "location": entry["location"], "nation": entry["nation"],
                                          "status": "CoreInterrupted:" + reason, "count": 0}]
        party.phase_meta = deepcopy(party.phase_meta)
        party.phase_meta["coring"] = deepcopy(state)
        result["coring"] = deepcopy(state)
        return
    original_progress = state["progress"]
    next_progress, notices = {}, []
    core_orders = {order["from"].split("/")[0]: order for order in orders if order.get("kind") == "core"}
    attacking = [order for order in orders if order.get("kind") in {"move", "move_via_convoy"}]
    legal = {}
    # Candidate validation is performed against the original public position.
    # It rejects crafted/stale illegal orders; a bounced legal attack still cuts.
    if attacking and (core_orders or original_progress):
        from .gameplay import _resolve
        checked = _resolve(party, before, attacking, validate=True)
        legal = checked.get("validations", {})
    units_before, units_after = before.get("units", {}), result.get("units", {})
    movement = party.movement_count + 1
    phase_number = _phase_number(before["phase"])
    for base in sorted(set(original_progress) | set(core_orders)):
        order = core_orders.get(base)
        previous = original_progress.get(base, {})
        source = order["from"] if order else previous.get("location", base)
        unit = units_before.get(source, {})
        nation = unit.get("nation", previous.get("nation"))
        reason = None
        if not order:
            reason = "not_ordered"
        elif not unit or units_after.get(source) != unit:
            reason = "unit_changed"
        elif result.get("supply_centers", {}).get(base) != nation:
            reason = "ownership_lost"
        elif not can_core(party, nation, source):
            reason = "ineligible"
        elif any(attack.get("to", "").split("/")[0] == base and
                 units_before.get(attack["from"], {}).get("nation") not in {None, nation} and
                 legal.get(attack["from"]) == "OK" and
                 "MissingConvoyPath" not in str(result.get("resolutions", {}).get(attack["from"], ""))
                 for attack in attacking):
            reason = "attack"
        count = 0
        if reason is None:
            consecutive = (previous.get("nation") == nation and previous.get("location") == source and
                           previous.get("unit_type") == unit["type"] and previous.get("last_movement") == movement - 1 and
                           previous.get("last_phase") == phase_number - 1)
            count = 2 if consecutive else 1
            if count == 2:
                status = "CoreCompleted"
                own_original = base in party.setup_rules.get("homes", {}).get(nation, [])
                if imperial_enabled(party):
                    # The core takes the centre over: nobody else keeps a right.
                    for other in list(state["completed"]):
                        if other != nation and base in state["completed"][other]:
                            state["completed"][other] = sorted(set(state["completed"][other]) - {base})
                    for other, homes in party.setup_rules.get("homes", {}).items():
                        if other != nation and base in homes:
                            state["revoked"][other] = sorted(set(state["revoked"].get(other, [])) | {base})
                    if own_original:
                        # Coring a lost original home back restores that home.
                        state["revoked"][nation] = sorted(set(state["revoked"].get(nation, [])) - {base})
                if not own_original:
                    state["completed"][nation] = sorted(set(state["completed"].get(nation, [])) | {base})
            else:
                next_progress[base] = {"nation": nation, "location": source, "unit_type": unit["type"], "count": 1,
                                       "last_movement": movement, "last_phase": phase_number}
                status = "CoreProgress:1/2"
        else:
            status = "CoreInterrupted:" + reason
        notices.append({"region": base, "location": source, "nation": nation, "status": status, "count": count})
        if order:
            result.setdefault("resolutions", {})[source] = status
    for order in orders:
        if order.get("kind") == "support_hold" and order.get("target", "").split("/")[0] in core_orders:
            result.setdefault("resolutions", {})[order["from"]] = "CoreSupportNotAllowed"
    state["progress"], state["last_results"] = next_progress, notices
    party.phase_meta = deepcopy(party.phase_meta)
    party.phase_meta["coring"] = state
    result["coring"] = deepcopy(state)
