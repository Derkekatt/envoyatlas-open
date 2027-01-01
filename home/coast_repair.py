"""Re-attach a fleet coast after the shoreline under it has changed.

A shore part's ID comes from the geometry. When a border or a neighbouring
sea changes, a part can get a new ID: its old fleet coast then has no shore
and the new part has no coast, and the map cannot be completed until the
author reassigns it. This module does that only where the answer is
unambiguous: exactly one coast has lost its shore and exactly one separate
shore has no coast, or the region has one named coast that the author chose
for all its shores, which then covers every shore it has now. The coast
keeps its ID and name, so connections and labels stay as they were.

Everything else is left for the author in step 4, as before: several
changed shores at once (a moved or rescaled map), a coast with no shore
left, an ambiguous island, an author-confirmed coast that spans separate
shores (a canal) or one plain coast chosen for all shores. Coasts are never
renamed here.

Since 29 December 2026 the water inside amphibious regions has shores too
(home/inner_shores.py). A map prepared earlier gets the coasts it would have
had: see ``join_coasts_by_water`` and ``add_inner_coasts``.
"""
import re

from django.utils.translation import gettext

from .connections import _analysis as physical_graph, logical_coast_groups

AUTOMATIC = re.compile(r"kyst(\d+)")     # The codes that prepare_coasts makes itself.


def _groups(mapping):
    """The shores of each coast that has more than one."""
    found = {}
    for key, code in sorted(mapping.items()):
        found.setdefault(code, []).append(key)
    return {code: ids for code, ids in found.items() if len(ids) > 1}


def _plan(region, state, physical):
    region_id, coasts = region["id"], region.get("coasts") or []
    if region.get("terrain") != "coast" or not coasts:
        return None
    saved = state.get("coast_assignments", {}).get(region_id)
    groups = state.get("coast_groups", {}).get(region_id) or {}
    if not isinstance(saved, dict) or not isinstance(groups, dict) or "" in groups:
        return None
    components = {item["id"] for item in physical["components"].get(region_id, ())}
    valid = {key: code for key, code in saved.items() if key in components and code in coasts}
    if not components or len(valid) == len(saved) == len(components):
        return None
    if len(coasts) == 1 and saved and set(saved.values()) == set(coasts):
        # The author chose one fleet coast for every shore of the region, so
        # every shore still belongs to it, however the shoreline has changed.
        return {key: coasts[0] for key in components}
    logical = logical_coast_groups(physical, region_id)
    if logical["ambiguous"]:
        return None
    mapping, missing, used = {}, [], set()
    for ids in logical["groups"]:
        codes = {valid[key] for key in ids if key in valid}
        if len(codes) > 1:
            return None
        if codes:
            code = codes.pop()
            if code in used:
                return None
            used.add(code)
            mapping.update({key: code for key in ids})
        else:
            missing.append(ids)
    unused = [code for code in coasts if code not in used]
    if unused and len(missing) > 1:
        # A new shore along the water inside a region is no candidate for the
        # coast that a shore against the sea has lost; it gets its own below.
        sea = {item["id"] for item in physical["components"][region_id] if item["sea_ids"]}
        missing = [ids for ids in missing if sea.intersection(ids)]
    if missing or unused:
        if len(missing) != 1 or len(unused) != 1:
            return None
        mapping.update({key: unused[0] for key in missing[0]})
    return mapping


def repair_stale_coasts(map_data, geometry_data, *, analysis=None):
    """Re-attach coasts in place on ``map_data``; return what was repaired.

    The caller recomputes connections afterwards, as for any coast change.
    """
    state = map_data.setdefault("connection_state", {})
    if not isinstance(state.get("coast_assignments"), dict):
        return []
    physical = physical_graph(map_data, geometry_data, analysis)
    repaired = []
    for region in map_data.get("regions", []):
        mapping = _plan(region, state, physical)
        if mapping is None:
            continue
        region_id, name = region["id"], region.get("name") or region["id"]
        state["coast_assignments"][region_id] = mapping
        state.setdefault("coast_groups", {})[region_id] = _groups(mapping)
        repaired.append({"region_id": region_id, "name": name, "coasts": list(region["coasts"]), "assignments": dict(mapping),
                         "message": gettext('%(name)s: kystdelene er koblet til flåtekystene på nytt etter endringer i kartet. Kontroller kystene i steg 4.') % {"name": name}})
    return repaired


def _saved(region, state):
    """The coast of each shore as saved, without damaged choices."""
    saved, coasts = state["coast_assignments"].get(region["id"]), region.get("coasts")
    if not isinstance(saved, dict) or not isinstance(coasts, list):
        return {}
    return {key: code for key, code in saved.items() if isinstance(code, str) and code in coasts}


def join_coasts_by_water(region, state, physical):
    """Make one coast of automatic coasts that the water inside the region holds together.

    Until 29 December 2026 step 4 saw only the land, so a region with a strait
    got «kyst1» and «kyst2», one on each side. Changes ``region`` and ``state``
    in place and says whether it did. The caller leaves out the regions where
    the author has named, placed or used the coasts.
    """
    region_id, mapping, removed = region["id"], _saved(region, state), set()
    for shores in physical["joined"].get(region_id, ()):
        codes = {mapping.get(key) for key in shores}
        if len(codes) < 2 or not all(code and AUTOMATIC.fullmatch(code) for code in codes):
            continue
        kept = min(codes, key=lambda code: int(AUTOMATIC.fullmatch(code)[1]))
        removed |= codes - {kept}
        mapping = {key: kept if code in codes else code for key, code in mapping.items()}
    if not removed:
        return False
    logical = logical_coast_groups(physical, region_id)
    if len(logical["groups"]) == 1 and not logical["ambiguous"]:
        # A sole coast needs no code: the fleet stands in the plain region.
        region["coasts"], mapping = [], {}
    else:
        region["coasts"] = [code for code in region["coasts"] if code not in removed]
    state["coast_assignments"][region_id] = mapping
    state.setdefault("coast_groups", {})[region_id] = _groups(mapping)
    return True


def add_inner_coasts(region, state, physical, *, used=()):
    """Give a new shore along the water inside a region a coast beside the ones the region has.

    Only where every coast has a shore and every shore against the sea a coast.
    ``used`` is codes that this map had until now: a start setup may still
    refer to them. Changes ``region`` and ``state`` in place, as above.
    """
    region_id, components = region["id"], physical["components"].get(region["id"], ())
    known, sea = {item["id"] for item in components}, {item["id"] for item in components if item["sea_ids"]}
    mapping = {key: code for key, code in _saved(region, state).items() if key in known}
    logical = logical_coast_groups(physical, region_id)
    missing = [ids for ids in logical["groups"] if not mapping.keys() & set(ids)]
    if (not mapping or not missing or logical["ambiguous"] or not sea <= mapping.keys()
            or set(mapping.values()) != set(region["coasts"])):
        return False
    coasts, number = list(region["coasts"]), 1
    for ids in missing:
        while f"kyst{number}" in {*coasts, *used}:
            number += 1
        coasts.append(f"kyst{number}")
        mapping.update({key: coasts[-1] for key in ids})
    region["coasts"] = coasts
    state["coast_assignments"][region_id] = mapping
    state.setdefault("coast_groups", {})[region_id] = _groups(mapping)
    return True
