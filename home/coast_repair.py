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
removed or renamed here.
"""
from django.utils.translation import gettext

from .connections import _analysis as physical_graph, logical_coast_groups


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
        grouped = {code: sorted(key for key, value in mapping.items() if value == code) for code in region["coasts"]}
        state.setdefault("coast_groups", {})[region_id] = {code: ids for code, ids in grouped.items() if len(ids) > 1}
        repaired.append({"region_id": region_id, "name": name, "coasts": list(region["coasts"]), "assignments": dict(mapping),
                         "message": gettext('%(name)s: kystdelene er koblet til flåtekystene på nytt etter endringer i kartet. Kontroller kystene i steg 4.') % {"name": name}})
    return repaired
