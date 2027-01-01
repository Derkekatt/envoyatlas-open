"""Direct movement graph owned by a map template, independent of setups.

Geographic borders, physical shores and playable fleet coasts are different
things. Harmless island shores can share a game coast; distinct mainland
coasts stay separate. An author must confirm other grouping, such as a canal.
"""
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy
from functools import lru_cache
from hashlib import sha256
import re
from types import SimpleNamespace

from shapely import normalize
from shapely.geometry import LineString, Point
from shapely.ops import linemerge, unary_union

from .map_symbols import geometry_analysis
from .coast_names import coast_name
from .terrain import SHARED_BORDER_EPSILON, analyze_geographic_neighbors


MODES = frozenset({"army", "fleet"})
COAST_ID = re.compile(r"[a-z0-9][a-z0-9_-]*\Z")


def _lines(geometry):
    if geometry is None or geometry.is_empty:
        return []
    if geometry.geom_type in {"LineString", "LinearRing"}:
        return [LineString(geometry.coords)] if geometry.length > SHARED_BORDER_EPSILON else []
    return [line for item in getattr(geometry, "geoms", ()) for line in _lines(item)]


def _points(geometry):
    if geometry is None or geometry.is_empty:
        return []
    if geometry.geom_type == "Point":
        return [geometry]
    if geometry.geom_type in {"LineString", "LinearRing"}:
        return [Point(geometry.coords[0]), Point(geometry.coords[-1])]
    return [point for item in getattr(geometry, "geoms", ()) for point in _points(item)]


def _path(line):
    coords = list(line.coords)
    return "M " + " L ".join(f"{x:.6f},{y:.6f}" for x, y in coords)


def _key(first, second, mode):
    return (*sorted((first, second)), mode)


def _conflict(code, message, **fields):
    return dict(code=code, message=message, **fields)


@lru_cache(maxsize=8)
def _physical_graph(shape_items, terrain_items, water_items=()):
    """Cache geometry work; names, overrides and selection do not decode again."""
    shapes, terrains = dict(shape_items), dict(terrain_items)
    neighbors = analyze_geographic_neighbors({}, analysis=SimpleNamespace(shapes=shapes))
    boundaries = {region_id: shape.boundary for region_id, shape in shape_items}
    sea_ids = {region_id for region_id, terrain in terrain_items if terrain == "sea" and region_id in shapes}
    all_sea = unary_union([shapes[region_id] for region_id in sorted(sea_ids)])
    sea_basins = list(all_sea.geoms) if all_sea.geom_type == "MultiPolygon" else [all_sea]
    components = {}
    for region_id, shape in shape_items:
        if terrains.get(region_id) != "coast":
            continue
        if all_sea.is_empty:
            components[region_id] = ()
            continue
        parts = list(shape.geoms) if shape.geom_type == "MultiPolygon" else [shape]
        items = []
        for part_index, part in enumerate(parts):
            if part.geom_type != "Polygon":
                continue
            # Ring by ring: a lake shore never silently joins an outer coast.
            for ring_index, ring in enumerate([part.exterior, *part.interiors]):
                contact = LineString(ring.coords).intersection(all_sea.boundary)
                lines = _lines(contact)
                if not lines:
                    continue
                joined = unary_union(lines)
                if joined.geom_type == "MultiLineString":
                    joined = linemerge(joined)
                for line in _lines(joined):
                    canonical = normalize(line.simplify(0))
                    component_id = "shore-" + sha256(canonical.wkb).hexdigest()[:16]
                    contacts = {}
                    for sea_id in sorted(sea_ids & neighbors.get(region_id, set())):
                        shared = line.intersection(boundaries[sea_id])
                        if shared.length > SHARED_BORDER_EPSILON:
                            contacts[sea_id] = shared
                    if contacts:
                        basin_contacts = {index: shared for index, basin in enumerate(sea_basins)
                                          if (shared := line.intersection(basin.boundary)).length > SHARED_BORDER_EPSILON}
                        items.append({"id": component_id, "line": line, "path": _path(line),
                                      "sea_contacts": contacts, "sea_ids": tuple(contacts),
                                      "basin_contacts": basin_contacts, "part_index": part_index, "part_area": part.area,
                                      "ring_index": ring_index})
        components[region_id] = tuple(sorted(items, key=lambda item: item["id"]))

    army = set()
    sea_edges = set()
    coastal_edges = set()
    for region_id in sorted(shapes):
        for other_id in sorted(neighbors.get(region_id, ())):
            if other_id <= region_id or other_id not in terrains or region_id not in terrains:
                continue
            first_terrain, second_terrain = terrains[region_id], terrains[other_id]
            if first_terrain in {"land", "coast"} and second_terrain in {"land", "coast"}:
                army.add(_key(region_id, other_id, "army"))
            if first_terrain == second_terrain == "sea":
                sea_edges.add(_key(region_id, other_id, "fleet"))
            if first_terrain != "coast" or second_terrain != "coast":
                continue
            shared_border = boundaries[region_id].intersection(boundaries[other_id])
            if shared_border.length <= SHARED_BORDER_EPSILON:
                continue
            for first in components.get(region_id, ()):
                for second in components.get(other_id, ()):
                    junctions = first["line"].intersection(second["line"])
                    if junctions.is_empty:
                        # Also a border with a line and a separate point cannot be compared with nothing (GEOS stops there).
                        continue
                    junctions = junctions.intersection(shared_border)
                    for point in _points(junctions):
                        # Union joins seas with a shared line but keeps two
                        # corner-touching basins separate, even under one ID.
                        first_basins = {key for key, line in first["basin_contacts"].items()
                                        if line.distance(point) <= SHARED_BORDER_EPSILON}
                        second_basins = {key for key, line in second["basin_contacts"].items()
                                         if line.distance(point) <= SHARED_BORDER_EPSILON}
                        connected = bool(first_basins & second_basins)
                        if connected:
                            coastal_edges.add((region_id, first["id"], other_id, second["id"]))
                            break
    graph = {"neighbors": {key: tuple(sorted(value)) for key, value in neighbors.items()},
             "components": components, "army": frozenset(army), "sea_edges": frozenset(sea_edges),
             "coastal_edges": frozenset(coastal_edges), "joined": {}}
    if water_items:
        from .inner_shores import with_inner_shores
        graph = with_inner_shores(graph, shape_items, water_items, frozenset(components))
    return graph


def _analysis(map_data, geometry_data, analysis):
    analysis = analysis if analysis is not None else geometry_analysis(geometry_data)
    shape_items = tuple(sorted(analysis.shapes.items()))
    terrains = tuple(sorted((region["id"], region.get("terrain")) for region in map_data.get("regions", [])))
    from .inner_shores import region_properties, saved_water
    coastal = [region_id for region_id, terrain in terrains if terrain == "coast"]
    return _physical_graph(shape_items, terrains, saved_water(coastal, region_properties(geometry_data, analysis)))


def logical_coast_groups(physical, region_id):
    """Group island decoration only when no fleet destination is added.

    Disconnected shores on one connected land polygon are always separate,
    even if both touch the same sea (Spain is the classic counterexample).
    An island with one exterior shore may share exactly one main shore when
    all its immediate sea/coastal destinations already exist at that shore.
    New or ambiguous reach requires the map author's explicit rule instead.
    Shores that water inside an amphibious region holds together are one coast.
    """
    components = physical["components"].get(region_id, ())
    if not components:
        return {"groups": [], "ambiguous": []}
    by_part = {}
    for component in components:
        by_part.setdefault(component["part_index"], []).append(component)
    primary = max(by_part, key=lambda key: (by_part[key][0]["part_area"], -key))

    def destinations(component):
        result = {("sea", sea_id) for sea_id in component["sea_ids"]}
        for first, first_component, second, second_component in physical["coastal_edges"]:
            if first == region_id and first_component == component["id"]:
                result.add((second, second_component))
            elif second == region_id and second_component == component["id"]:
                result.add((first, first_component))
        return result

    together = {key: min(ids) for ids in physical["joined"].get(region_id, ()) for key in ids}
    shores = {}
    for item in components:
        shores.setdefault(together.get(item["id"], item["id"]), []).append(item)
    groups, reach, islands, ambiguous = {}, {}, {}, []
    for key, items in shores.items():
        main = [item for item in items if item["part_index"] == primary]
        if not main:
            islands[key] = items
            continue
        groups[key] = [item["id"] for item in items]
        if any(item["ring_index"] == 0 for item in main):
            reach[key] = set().union(*map(destinations, items))
    for key, items in islands.items():
        candidates = []
        parts = {item["part_index"] for item in items}
        if all(item["ring_index"] == 0 for item in items) and len(items) == sum(len(by_part[part]) for part in parts):
            signature = set().union(*map(destinations, items))
            candidates = [anchor for anchor, reached in reach.items() if signature <= reached]
        ids = [item["id"] for item in items]
        if len(candidates) == 1:
            groups[candidates[0]].extend(ids)
        else:
            # Do not turn every ambiguous island into a new playable
            # coast automatically: completion asks the author first.
            groups[key] = ids
            ambiguous.extend(ids)
    return {"groups": [sorted(ids) for _, ids in sorted(groups.items())], "ambiguous": sorted(ambiguous)}


def shown_path(component):
    """The shore for the map views, with its part along the water inside a region."""
    return " ".join(path for path in (component["path"], component.get("water_path")) if path)


def _safe_coast_group(ids, logical):
    return any(set(ids) <= set(group) for group in logical["groups"])


def _one_confirmed_coast(group, components):
    """Whether the author has joined these shores into the plain, unnamed fleet location.

    Consent belongs to these exact shore IDs; changed geography must be
    reviewed rather than silently reconnected. Shores along the water inside
    an amphibious region were unknown before 29 December 2026, so a consent
    that covers every shore against a sea covers them too.
    """
    return bool(group) and group in (sorted(item["id"] for item in components),
                                     sorted(item["id"] for item in components if item["sea_ids"]))


def _logical_coast_proposal(region, components, logical, assignments):
    """Reuse an existing group's ID, preferring its largest land part."""
    used, mapping, names = set(), {}, {}
    by_id = {item["id"]: item for item in components}
    for index, ids in enumerate(logical["groups"], 1):
        candidates = sorted(ids, key=lambda key: (-by_id[key]["part_area"], -by_id[key]["line"].length, key))
        code = next((assignments[key] for key in candidates if assignments.get(key) in region.get("coasts", []) and assignments[key] not in used), None)
        if code is None:
            number = index
            while f"kyst{number}" in used or f"kyst{number}" in region.get("coasts", []):
                number += 1
            code = f"kyst{number}"
        used.add(code)
        names[code] = coast_name(region, code) if code in region.get("coasts", []) else (gettext('Kysten') if len(logical["groups"]) == 1 else gettext("Kyst %(number)s") % {"number": index})
        mapping.update({component_id: code for component_id in ids})
    return {"coasts": list(names), "assignments": mapping, "names": names}


def _coast_locations(regions, physical, state):
    locations, component_locations, conflicts, warnings = {}, {}, [], []
    assignments_by_region = state.get("coast_assignments", {})
    for region_id, region in regions.items():
        terrain = region.get("terrain")
        coasts = region.get("coasts", [])
        if not isinstance(coasts, list) or any(not isinstance(coast, str) or not COAST_ID.fullmatch(coast) for coast in coasts) or len(set(coasts)) != len(coasts):
            conflicts.append(_conflict("invalid_coasts", gettext('Kystkoder må være ulike og bruke små bokstaver, tall, bindestrek eller understrek.'), region_id=region_id))
            coasts = []
        locations[region_id] = dict(id=region_id, region_id=region_id, coast=None,
                                    name=region.get("name", region_id), terrain=terrain)
        if coasts and terrain != "coast":
            conflicts.append(_conflict("coasts_without_coastal_terrain", gettext('Regionen har separate flåtekyster, men er ikke merket som kyst.'), region_id=region_id))
        for coast in coasts:
            location_id = region_id + "/" + coast
            locations[location_id] = dict(id=location_id, region_id=region_id, coast=coast,
                                         name=f"{region.get('name', region_id)} / {coast_name(region, coast)}",
                                         coast_name=coast_name(region, coast), terrain="coast-part")
        items = physical["components"].get(region_id, ())
        logical = logical_coast_groups(physical, region_id)
        assignments = assignments_by_region.get(region_id, {})
        if not isinstance(assignments, dict):
            assignments = {}
            conflicts.append(_conflict("invalid_coast_assignments", gettext('Kysttilordningene er ugyldige.'), region_id=region_id))
        current_ids = {item["id"] for item in items}
        confirmed = state.get("coast_groups", {}).get(region_id, {})
        if not isinstance(confirmed, dict):
            confirmed = {}
        base_group = confirmed.get("")
        base_confirmed = not coasts and _one_confirmed_coast(base_group, items)
        if not coasts and base_group is not None and not base_confirmed:
            conflicts.append(_conflict("stale_single_coast_group", gettext('Den sammenslåtte kystens geometri har endret seg. Kontroller kystinndelingen på nytt før forbindelsene brukes.'), region_id=region_id))
        stale_ids = set(assignments) - current_ids
        if stale_ids:
            conflicts.append(_conflict("stale_coast_components", gettext('Geometrien eller terrenget har endret en tilordnet kystdel. Kontroller kystene på nytt.'), region_id=region_id, component_ids=sorted(stale_ids)))
        if len(logical["groups"]) > 1 and not coasts and not base_confirmed:
            conflicts.append(_conflict("separate_coasts_required", (gettext('Regionen har %(value1)s spillmessig atskilte eller uavklarte kyster. Definer flåtekystene før forbindelsene brukes.') % {'value1': len(logical['groups'])}), region_id=region_id))
        if logical["ambiguous"] and not coasts and not base_confirmed:
            conflicts.append(_conflict("island_coast_assignment_required", gettext('En separat landdel har nye flåtemål eller kan høre til flere hovedkyster. Velg hvilken flåtekyst den skal høre til, eller behold den separat; bare polygonantallet avgjør ikke kystinndelingen.'), region_id=region_id, component_ids=logical["ambiguous"]))
        if not items and terrain == "coast":
            warnings.append(_conflict("no_geographic_coast", gettext('Regionen er kyst, men ingen sammenhengende geografisk grense mot sjø er funnet.'), region_id=region_id))
        for index, first in enumerate(items):
            for second in items[index + 1:]:
                if (first["part_index"], first["ring_index"]) != (second["part_index"], second["ring_index"]):
                    continue
                distance = first["line"].distance(second["line"])
                if distance <= 2.000001 and first["basin_contacts"].keys() & second["basin_contacts"].keys():
                    warnings.append(_conflict("short_coast_separation", gettext("To kystdeler i samme sjøområde ligger bare %(distance).3g kartpunkt fra hverandre. Kontroller om en smal landgrense eller importrest deler kysten. De slås ikke sammen automatisk.") % {"distance": distance},
                                              region_id=region_id, component_ids=[first["id"], second["id"]]))
        used = []
        for item in items:
            if coasts:
                coast = assignments.get(item["id"])
                if coast not in coasts:
                    conflicts.append(_conflict("unassigned_coast_component", gettext('En kystdel mangler tilordning til en definert flåtekyst.'), region_id=region_id, component_id=item["id"]))
                    continue
                used.append(coast)
                component_locations[(region_id, item["id"])] = region_id + "/" + coast
            elif base_confirmed or len(logical["groups"]) == 1 and not logical["ambiguous"] and base_group is None:
                component_locations[(region_id, item["id"])] = region_id
        grouped = {coast: sorted(item["id"] for item in items if assignments.get(item["id"]) == coast)
                   for coast in set(used) if used.count(coast) > 1}
        unconfirmed = {coast for coast, ids in grouped.items() if confirmed.get(coast) != ids and not _safe_coast_group(ids, logical)}
        if unconfirmed:
            conflicts.append(_conflict("disconnected_coast_group", gettext('Kystdelene har ulike eller uavklarte bevegelsesmuligheter. Behold separate kyster, eller bekreft uttrykkelig kartregelen som lar én flåte bruke alle delene.'), region_id=region_id))
            for item in items:
                component_locations.pop((region_id, item["id"]), None)
        elif (base_confirmed and not _safe_coast_group(current_ids, logical)) or any(not _safe_coast_group(ids, logical) for ids in grouped.values()):
            warnings.append(_conflict("confirmed_coast_group", gettext('Kartbyggeren har bekreftet at atskilte kystdeler deler én flåtekyst, for eksempel gjennom en kanal. Flåten kan bruke forbindelsene ved alle disse delene.'), region_id=region_id))
        if coasts and any(len({assignments.get(key) for key in ids}) > 1 for ids in physical["joined"].get(region_id, ())):
            warnings.append(_conflict("water_coasts_can_share", gettext('Vannet inne i regionen binder sammen kyster med ulike navn. Velg regionen og trykk «Samle entydige øykyster» hvis en flåte skal kunne seile fra den ene kysten til den andre.'), region_id=region_id))
        elif coasts and any(len({assignments.get(key) for key in ids}) > 1 for ids in logical["groups"]):
            warnings.append(_conflict("island_coasts_can_share", gettext('Øydeler med samme direkte flåtemuligheter har fått egne kystvalg. Forhåndsvis «Samle entydige øykyster» i kartmalen for å bruke én kyst. Eksisterende ID-er og låste partier endres ikke automatisk.'), region_id=region_id))
        if coasts and set(coasts) - set(used):
            conflicts.append(_conflict("unused_coast_definition", gettext('En definert flåtekyst mangler en geografisk kystdel.'), region_id=region_id, coasts=sorted(set(coasts) - set(used))))
    return locations, component_locations, conflicts, warnings


def _suggestions(physical, component_locations):
    allowed = set(physical["army"]) | set(physical["sea_edges"])
    for region_id, components in physical["components"].items():
        for component in components:
            location = component_locations.get((region_id, component["id"]))
            if location:
                for sea_id in component["sea_ids"]:
                    allowed.add(_key(location, sea_id, "fleet"))
    for first_id, first_component, second_id, second_component in physical["coastal_edges"]:
        first = component_locations.get((first_id, first_component))
        second = component_locations.get((second_id, second_component))
        if first and second:
            allowed.add(_key(first, second, "fleet"))
    return allowed


def _edge_problem(first, second, mode, locations, regions, allowed):
    if first not in locations or second not in locations:
        return gettext('Forbindelsen viser til en region eller flåtekyst som ikke finnes.')
    if first == second or locations[first]["region_id"] == locations[second]["region_id"]:
        return gettext('En direkte forbindelse må gå mellom to ulike regioner.')
    if any(regions[locations[node]["region_id"]].get("terrain") == "blocked" for node in (first, second)):
        return gettext('Blokkerte områder kan ikke ha hær- eller flåteforbindelser.')
    if mode not in MODES:
        return gettext('Velg hær eller flåte for forbindelsen.')
    if mode == "army":
        if any(locations[node]["coast"] or locations[node]["terrain"] not in {"land", "coast"} for node in (first, second)):
            return gettext('Hærforbindelser må gå mellom land- eller kystregioner, uten et separat kystnavn.')
    else:
        for node in (first, second):
            location = locations[node]
            if location["terrain"] not in {"sea", "coast", "coast-part"}:
                return gettext('Flåteforbindelsen går til en innlandsregion.')
            if location["terrain"] == "coast" and regions[location["region_id"]].get("coasts"):
                return gettext('Velg den riktige separate flåtekysten, ikke regionen som helhet.')
    if _key(first, second, mode) not in allowed:
        return (gettext('Hærer krever en felles landgrense. Konvoier skal ikke lagres som faste hærforbindelser.')
                if mode == "army" else gettext('Flåteforbindelsen mangler en sammenhengende sjøgrense eller riktig sammenhengende kyst.'))
    return None


def archive_blocked_connections(map_data, region_id):
    """Explicitly suspend references after the user confirms blocking a region.

    The immutable snapshots of older map versions are outside this copied
    draft. Archived custom edges are never silently restored on unblocking.
    """
    result = deepcopy(map_data)
    state = result.setdefault("connection_state", {})

    def touches(edge):
        return any(isinstance(edge.get(field), str) and edge[field].split("/", 1)[0] == region_id for field in ("from", "to"))

    authored = state.get("authored_connections")
    if authored is None:
        authored = [edge for edge in result.get("connections", []) if not edge.get("geometry_generated") and not edge.get("manual_override")]
    removed_authored = [deepcopy(edge) for edge in authored if touches(edge)]
    removed_overrides = [deepcopy(edge) for edge in state.get("overrides", []) if touches(edge)]
    region = next((item for item in result.get("regions", []) if item.get("id") == region_id), None)
    if region is None:
        raise ValueError(gettext('Den blokkerte regionen finnes ikke på kartet.'))
    archived = {"authored_connections": removed_authored, "overrides": removed_overrides}
    for field in ("coasts", "coast_names"):
        if field in region:
            archived[field] = region.pop(field)
    for field in ("coast_assignments", "coast_groups"):
        if region_id in state.get(field, {}):
            archived[field] = state[field].pop(region_id)
    # Preserve earlier confirmations too; toggling blocked/land is not undo.
    previous = state.setdefault("blocked_archive", {}).get(region_id)
    if previous:
        archived["previous"] = previous
    state["blocked_archive"][region_id] = archived
    state["authored_connections"] = [edge for edge in authored if not touches(edge)]
    state["overrides"] = [edge for edge in state.get("overrides", []) if not touches(edge)]
    result["connections"] = [edge for edge in result.get("connections", []) if not touches(edge)]
    return result


def recompute_connections(map_data, geometry_data, *, analysis=None):
    """Return an independent map graph, keeping authored edges and corrections.

    Conflicts are explicit, not silently deleted; export must reject them.
    Only geometry_generated suggestions are replaced on recalculation.
    """
    return _resolved_connections(map_data, geometry_data, analysis=analysis)[0]


def _resolved_connections(map_data, geometry_data, *, analysis=None):
    """Resolve once for both saved rules and their request-local controls.

    No request data or translated messages enter a new cross-request cache.
    Public results remain independent copies; the physical vector cache alone
    is shared, as before.
    """
    analysis = analysis if analysis is not None else geometry_analysis(geometry_data)
    result = deepcopy(map_data)
    regions = {region["id"]: region for region in result.get("regions", [])}
    state = result.setdefault("connection_state", {})
    state["schema_version"] = 1
    state.setdefault("overrides", [])
    state.setdefault("coast_assignments", {})
    physical = _analysis(result, geometry_data, analysis)
    locations, component_locations, conflicts, warnings = _coast_locations(regions, physical, state)
    available_shapes = analysis.shapes
    for region_id, region in regions.items():
        shape = available_shapes.get(region_id)
        if shape is None or shape.is_empty:
            conflicts.append(_conflict("missing_region_geometry", gettext('Regionen mangler geometri. Forbindelsene kan ikke kontrolleres.'), region_id=region_id))
        elif region.get("terrain") == "sea" and shape.geom_type == "MultiPolygon":
            conflicts.append(_conflict("disconnected_sea_region", gettext('Sjøregionen har atskilte sjøflater. Gi hver atskilt sjøflate sin egen region-ID før direkte flåteforbindelser brukes.'), region_id=region_id))
    allowed = _suggestions(physical, component_locations)
    # A snapshot lets removing and later resetting an authored edge restore it.
    if "authored_connections" not in state:
        state["authored_connections"] = [deepcopy(edge) for edge in result.get("connections", [])
                                           if not edge.get("geometry_generated") and not edge.get("manual_override")]
    authored = deepcopy(state["authored_connections"])
    overrides = {}
    blocked_ids = {region_id for region_id, region in regions.items() if region.get("terrain") == "blocked"}

    def touches_blocked(first, second):
        return any(isinstance(node, str) and node.split("/", 1)[0] in blocked_ids for node in (first, second))

    for override in state["overrides"]:
        first, second, mode, action = (override.get(key) for key in ("from", "to", "mode", "action"))
        if not all(isinstance(value, str) for value in (first, second, mode, action)) or mode not in MODES or action not in {"add", "remove"}:
            conflicts.append(_conflict("invalid_override", gettext('En lagret manuell forbindelseskorrigering er ugyldig.')))
            continue
        overrides[_key(first, second, mode)] = action
        if touches_blocked(first, second):
            conflicts.append(_conflict("blocked_manual_connection", gettext('En manuell forbindelseskorrigering gjelder et blokkert område. Bekreft arkivering eller korriger forbindelsen; den brukes ikke til bevegelse.'), **override))
            continue
        if first.split("/", 1)[0] == second.split("/", 1)[0]:
            warnings.append(_conflict("collapsed_override", gettext('Korrigeringen gjelder nå to deler av samme region og påvirker ingen direkte trekk.'), **override))
            continue
        # Stale removals also need attention rather than vanishing after edits.
        suppresses_authored = action == "remove" and any(
            isinstance(edge.get("from"), str) and isinstance(edge.get("to"), str) and
            _key(edge["from"], edge["to"], mode) == _key(first, second, mode) and mode in edge.get("modes", [])
            for edge in authored)
        if (first not in locations or second not in locations) and not suppresses_authored:
            conflicts.append(_conflict("stale_override", gettext('En manuell korrigering viser til en fjernet region eller flåtekyst.'), **override))
        elif action == "add":
            problem = _edge_problem(first, second, mode, locations, regions, allowed)
            if problem:
                conflicts.append(_conflict("invalid_manual_connection", problem, **override))
    effective, occupied, authored_indices = [], set(), {}
    for edge in authored:
        first, second = edge.get("from"), edge.get("to")
        modes = edge.get("modes", [])
        if not isinstance(first, str) or not isinstance(second, str) or not isinstance(modes, list):
            conflicts.append(_conflict("invalid_authored_connection", gettext('En eksisterende forbindelse har ugyldig format.')))
            effective.append(edge)
            continue
        if first.split("/", 1)[0] == second.split("/", 1)[0]:
            warnings.append(_conflict("collapsed_authored_connection", gettext('En tidligere forbindelse er blitt intern i én region etter sammenslåing og brukes ikke som direkte trekk.'), **{"from": first, "to": second}))
            continue
        if any(not isinstance(mode, str) for mode in modes):
            conflicts.append(_conflict("invalid_authored_connection", gettext('En eksisterende forbindelse har ugyldige bevegelsestyper.'), **{"from": first, "to": second}))
            effective.append(edge)
            continue
        if touches_blocked(first, second):
            conflicts.append(_conflict("blocked_authored_connection", gettext('En lagret forbindelse gjelder et blokkert område. Bekreft arkivering eller korriger forbindelsen; den brukes ikke til bevegelse.'), **{"from": first, "to": second}))
            continue
        edge["modes"] = [mode for mode in modes if overrides.get(_key(first, second, mode)) != "remove"]
        if not edge["modes"]:
            continue
        for mode in edge["modes"]:
            problem = _edge_problem(first, second, mode, locations, regions, allowed)
            if problem:
                conflicts.append(_conflict("invalid_authored_connection", problem, **{"from": first, "to": second, "mode": mode}))
            occupied.add(_key(first, second, mode))
        pair = tuple(sorted((first, second)))
        if pair in authored_indices:
            old = effective[authored_indices[pair]]
            old_extra = {key: value for key, value in old.items() if key not in {"from", "to", "modes"}}
            new_extra = {key: value for key, value in edge.items() if key not in {"from", "to", "modes"}}
            collisions = [key for key in old_extra.keys() & new_extra.keys() if old_extra[key] != new_extra[key]]
            if collisions:
                conflicts.append(_conflict("connection_metadata_conflict", gettext('To forbindelser mellom de samme regionene har motstridende tilordnede data.'), **{"from": first, "to": second, "fields": sorted(collisions)}))
                effective.append(edge)
            else:
                old["modes"] = sorted(set(old["modes"]) | set(edge["modes"]))
                old.update(new_extra)
        else:
            authored_indices[pair] = len(effective)
            effective.append(edge)
    generated = {}
    for first, second, mode in sorted(allowed):
        if (first, second, mode) in occupied or overrides.get((first, second, mode)) == "remove":
            continue
        generated.setdefault((first, second), []).append(mode)
    for (first, second), modes in generated.items():
        effective.append({"from": first, "to": second, "modes": modes, "geometry_generated": True})
    # Manual additions are annotated separately, even when matching a suggestion.
    for key, action in overrides.items():
        if action != "add" or key in occupied:
            continue
        first, second, mode = key
        if touches_blocked(first, second):
            continue
        if first.split("/", 1)[0] == second.split("/", 1)[0]:
            continue
        found = next((edge for edge in effective if _key(edge.get("from", ""), edge.get("to", ""), mode) == key and mode in edge.get("modes", [])), None)
        if found:
            found.setdefault("manual_modes", []).append(mode)
        else:
            effective.append({"from": first, "to": second, "modes": [mode], "manual_override": True})
    result["connections"] = effective
    result["geographic_neighbors"] = {region_id: list(physical["neighbors"].get(region_id, ())) for region_id in regions}
    state["conflicts"] = conflicts
    state["warnings"] = warnings
    return result, physical, locations, component_locations


def map_connection_context(map_data, geometry_data, *, analysis=None):
    """JSON-ready editor controls; paths mark exact coast components on SVG."""
    analysis = analysis if analysis is not None else geometry_analysis(geometry_data)
    result, physical, locations, component_locations = _resolved_connections(map_data, geometry_data, analysis=analysis)
    regions = {region["id"]: region for region in result.get("regions", [])}
    state = result["connection_state"]
    armies = {region_id: set() for region_id in regions}
    fleets = {region_id: [] for region_id in regions}
    fleet_locations_by_region = {region_id: [] for region_id in regions}
    conflicts_by_region = {region_id: [] for region_id in regions}
    # Preserve edge/location/message order while avoiding a full scan for
    # every region. Separate coast nodes always remain separate endpoints.
    for edge in result["connections"]:
        first, second = edge.get("from"), edge.get("to")
        if first not in locations or second not in locations:
            continue
        for own, other in ((first, second), (second, first)):
            region_id = locations[own]["region_id"]
            if "army" in edge.get("modes", []):
                armies[region_id].add(locations[other]["region_id"])
            if "fleet" in edge.get("modes", []):
                fleets[region_id].append(dict(from_location=own, to=other, **locations[other]))
    for location in locations.values():
        region_id = location["region_id"]
        if location["terrain"] in {"sea", "coast-part"} or location["terrain"] == "coast" and not regions[region_id].get("coasts"):
            fleet_locations_by_region[region_id].append(location)
    for conflict in state["conflicts"]:
        ids = {conflict.get("region_id"), conflict.get("from", "").split("/", 1)[0], conflict.get("to", "").split("/", 1)[0]}
        for region_id in ids:
            if region_id in conflicts_by_region:
                conflicts_by_region[region_id].append(conflict)
    records = []
    for region_id, region in regions.items():
        components = []
        logical = logical_coast_groups(physical, region_id)
        proposal = _logical_coast_proposal(region, physical["components"].get(region_id, ()), logical,
                                            state.get("coast_assignments", {}).get(region_id, {}))
        group_ids = {key: ids[0] for ids in logical["groups"] for key in ids}
        for index, component in enumerate(physical["components"].get(region_id, ()), 1):
            component_id = component["id"]
            location = component_locations.get((region_id, component_id))
            components.append(dict(id=component_id, path=shown_path(component),
                                   sea_ids=list(component["sea_ids"]), water_ids=list(component.get("water_ids", ())),
                                   length=component["line"].length, part_index=component["part_index"],
                                   ring_index=component["ring_index"],
                                   suggested_coast=proposal["assignments"].get(component_id),
                                   suggested_coast_name=proposal["names"].get(proposal["assignments"].get(component_id)),
                                   logical_group=group_ids.get(component_id),
                                   coast=location.split("/", 1)[1] if location and "/" in location else None,
                                   coast_name=coast_name(region, location.split("/", 1)[1]) if location and "/" in location else ""))
        records.append(dict(id=region_id, name=region.get("name", region_id), terrain=region.get("terrain"),
                            geographic_neighbors=result["geographic_neighbors"][region_id], army_connections=sorted(armies[region_id]),
                            fleet_connections=fleets[region_id], fleet_locations=fleet_locations_by_region[region_id], coast_components=components,
                            logical_coast_groups=logical["groups"], ambiguous_island_coasts=logical["ambiguous"],
                            logical_coast_proposal=proposal,
                            coast_groups=deepcopy(state.get("coast_groups", {}).get(region_id, {})),
                            single_coast_confirmed=not region.get("coasts") and _one_confirmed_coast(state.get("coast_groups", {}).get(region_id, {}).get(""), physical["components"].get(region_id, ())),
                            coasts=region.get("coasts", []), coast_names=region.get("coast_names", {}), conflicts=conflicts_by_region[region_id]))
    return dict(regions=records, locations=list(locations.values()), connections=result["connections"],
                geographic_neighbors=result["geographic_neighbors"], overrides=state["overrides"],
                conflicts=state["conflicts"], warnings=state["warnings"], export_ready=not state["conflicts"])


def set_region_coasts(map_data, geometry_data, region_id, coasts, assignments, *, names=None, allow_disconnected=False, analysis=None):
    """Define game coasts; expanded reach needs geometry-bound author consent.

    Harmless island parts can share a coast without expanding its reach. An
    author can deliberately group other exact shore IDs as a variant rule.
    """
    analysis = analysis if analysis is not None else geometry_analysis(geometry_data)
    if not isinstance(coasts, list) or any(not isinstance(coast, str) or not COAST_ID.fullmatch(coast) for coast in coasts) or len(coasts) != len(set(coasts)):
        raise ValueError(gettext('Kystnavn må være unike og bruke små bokstaver, tall, bindestrek eller understrek.'))
    if not isinstance(assignments, dict) or any(not isinstance(key, str) or value not in coasts for key, value in assignments.items()):
        raise ValueError(gettext('Tilordne hver kystdel til et gyldig kystnavn.'))
    if type(allow_disconnected) is not bool:
        raise ValueError(gettext('Bekreft uttrykkelig dersom atskilte kystdeler skal dele flåtekyst.'))
    result = deepcopy(map_data)
    regions = {region["id"]: region for region in result.get("regions", [])}
    if region_id not in regions:
        raise ValueError(gettext('Regionen finnes ikke.'))
    if regions[region_id].get("terrain") != "coast" and (coasts or assignments):
        raise ValueError(gettext('Separate flåtekyster kan bare defineres for en kystregion.'))
    physical = _analysis(result, geometry_data, analysis)
    components = physical["components"].get(region_id, ())
    logical = logical_coast_groups(physical, region_id)
    expected = {item["id"] for item in components}
    if coasts:
        if set(assignments) != expected or set(assignments.values()) != set(coasts):
            raise ValueError(gettext('Alle nåværende kystdeler må tilordnes, og hvert kystnavn må brukes.'))
        groups = {coast: sorted(key for key, value in assignments.items() if value == coast)
                  for coast in coasts if list(assignments.values()).count(coast) > 1}
        previous = result.get("connection_state", {}).get("coast_groups", {}).get(region_id, {})
        if groups and not allow_disconnected and any(previous.get(coast) != ids and not _safe_coast_group(ids, logical) for coast, ids in groups.items()):
            raise ValueError(gettext('Kystdeler med ulike bevegelsesmuligheter trenger separate navn eller en uttrykkelig bekreftet kartregel.'))
    elif len(logical["groups"]) > 1 or logical["ambiguous"] or assignments:
        raise ValueError(gettext('Atskilt kystgeometri trenger separate flåtekystnavn.'))
    if names is not None:
        from .coast_names import validate_coast_names
        regions[region_id]["coast_names"] = validate_coast_names(coasts, names)
    elif "coast_names" in regions[region_id]:
        regions[region_id]["coast_names"] = {code: name for code, name in regions[region_id]["coast_names"].items() if code in coasts}
    regions[region_id]["coasts"] = list(coasts)
    state = result.setdefault("connection_state", {})
    state.setdefault("coast_assignments", {})[region_id] = dict(assignments)
    state.setdefault("coast_groups", {})[region_id] = groups if coasts else {}
    return recompute_connections(result, geometry_data, analysis=analysis)


def set_connection_override(map_data, geometry_data, first, second, mode, action, *, analysis=None):
    """Add/remove/reset one symmetric direct edge; invalid physical adds fail."""
    analysis = analysis if analysis is not None else geometry_analysis(geometry_data)
    if not all(isinstance(value, str) for value in (first, second, mode, action)) or mode not in MODES or action not in {"add", "remove", "auto"}:
        raise ValueError(gettext('Velg to regioner eller flåtekyster, hær/flåte og en gyldig handling.'))
    result = recompute_connections(map_data, geometry_data, analysis=analysis)
    key = _key(first, second, mode)
    if action != "auto":
        regions = {region["id"]: region for region in result.get("regions", [])}
        physical = _analysis(result, geometry_data, analysis)
        locations, component_locations, _, _ = _coast_locations(regions, physical, result["connection_state"])
        if action == "remove":
            exists = any(mode in edge.get("modes", []) and _key(edge.get("from", ""), edge.get("to", ""), mode) == key
                         for edge in result["connection_state"].get("authored_connections", []))
            exists = exists or any(mode in edge.get("modes", []) and _key(edge.get("from", ""), edge.get("to", ""), mode) == key
                                   for edge in result["connections"])
            if not exists and (first not in locations or second not in locations):
                raise ValueError(gettext('Forbindelsen som skal fjernes finnes ikke.'))
        elif first not in locations or second not in locations or first == second or locations[first]["region_id"] == locations[second]["region_id"]:
            raise ValueError(gettext('Velg to ulike regioner eller gyldige flåtekyster.'))
        if action == "add":
            problem = _edge_problem(first, second, mode, locations, regions, _suggestions(physical, component_locations))
            if problem:
                raise ValueError(problem)
    overrides = result["connection_state"]["overrides"]
    overrides[:] = [item for item in overrides if _key(item.get("from", ""), item.get("to", ""), item.get("mode", "")) != key]
    if action != "auto":
        overrides.append({"from": key[0], "to": key[1], "mode": mode, "action": action})
    return recompute_connections(result, geometry_data, analysis=analysis)


def coast_audit(map_rules, geometry, *, analysis=None):
    """Read-only coast review for templates and frozen setup/party snapshots.

    A short contact is evidence to inspect, never permission to drop a coast or
    change geometry. Frozen rule graphs keep their exact edges; this function
    only describes differences and can never update an ongoing game.
    """
    analysis = analysis if analysis is not None else geometry_analysis(geometry)
    physical = _analysis(map_rules, geometry, analysis)
    data = deepcopy(map_rules)
    properties = {item.get("id"): item.get("properties", {}) for item in
                  geometry.get("objects", {}).get("regions", {}).get("geometries", [])}
    state = data.setdefault("connection_state", {})
    metadata = geometry.get("connection_metadata", {})
    state.setdefault("overrides", deepcopy(metadata.get("overrides", [])))
    state.setdefault("coast_groups", deepcopy(metadata.get("coast_groups", {})))
    assignments = state.setdefault("coast_assignments", {})
    warnings = []

    def issue(code, message, ids, *, rebuild=False, manual=False, **extra):
        warnings.append(dict(code=code, message=message, region_ids=list(ids),
                             requires_rebuild=rebuild, requires_manual=manual, **extra))

    # Shores along the water inside amphibious regions (home/inner_shores.py)
    # were unknown before 29 December 2026. A copy locked earlier is not faulty
    # because it lacks them: the comparison of the graphs says what is new.
    inner = {item["id"] for items in physical["components"].values() for item in items if not item["sea_ids"]}

    def only_inner_shores(conflict):
        if conflict["code"] == "unassigned_coast_component":
            return conflict["component_id"] in inner
        if conflict["code"] == "separate_coasts_required":
            return sum(not inner.issuperset(ids) for ids in logical_coast_groups(physical, conflict["region_id"])["groups"]) < 2
        return False

    missing_metadata = set()
    for region in data.get("regions", []):
        region_id, name = region["id"], region.get("name") or region["id"]
        components = physical["components"].get(region_id, ())
        coasts = region.get("coasts", [])
        stored = properties.get(region_id, {})
        if coasts and region_id not in assignments:
            saved_ids = stored.get("coast_component_ids", {})
            paths = stored.get("coast_paths", {})
            mapping = {}
            for component in components:
                matches = [code for code in coasts if component["id"] in saved_ids.get(code, []) or
                           component["path"] in paths.get(code, "")]
                if len(matches) == 1:
                    mapping[component["id"]] = matches[0]
            if all(component["id"] in mapping for component in components if component["id"] not in inner):
                assignments[region_id] = mapping
            else:
                missing_metadata.add(region_id)
                issue("snapshot_coast_mapping_unavailable", (gettext('%(name)s: den låste kartkopien mangler entydig kobling mellom flåtekyster og geometri. Kontroller kartmalen; dette partiets kart endres ikke.') % {'name': name}), [region_id], manual=True)
        for component in components:
            # Coordinates are map units (native pixels on image imports). This
            # is only a conservative review hint, never a topology threshold.
            if component["line"].length <= 1.000001 and not component.get("water_ids"):
                issue("very_short_coast_contact", gettext("%(name)s: en kystkontakt er bare %(length)g kartpunkt lang. Den kan være en importrest. Kontroller markeringen før kyst eller forbindelse endres.") % {"name": name, "length": component["line"].length},
                      [region_id], manual=True, component_id=component["id"], path=component["path"])
        if len(components) > 1 and len(coasts) > 1 and all(re.fullmatch(r"(?:kyst|coast)\d+", code) for code in coasts):
            issue("automatic_coasts_need_review", (gettext('%(name)s: %(value2)s atskilte kystdeler har automatiske kystnavn. Kontroller øydeler, korte kontakter og eventuelle kanaler i kartredigereren.') % {'name': name, 'value2': len(components)}), [region_id], manual=True)
    current = recompute_connections(data, geometry, analysis=analysis)
    region_names = {region["id"]: region.get("name") or region["id"] for region in data.get("regions", [])}
    for warning in current["connection_state"]["warnings"]:
        if warning["code"] == "island_coasts_can_share":
            region_id = warning["region_id"]
            issue(warning["code"], region_names[region_id] + ": " + warning["message"], [region_id], rebuild=True)
        if warning["code"] == "short_coast_separation":
            region_id = warning["region_id"]
            issue(warning["code"], region_names[region_id] + ": " + warning["message"], [region_id], manual=True,
                  component_ids=warning["component_ids"])
    conflicts = current["connection_state"]["conflicts"]
    outdated = {conflict["region_id"] for conflict in conflicts if only_inner_shores(conflict)}
    for conflict in conflicts:
        ids = [conflict["region_id"]] if conflict.get("region_id") else list(dict.fromkeys(
            conflict[key].split("/", 1)[0] for key in ("from", "to") if conflict.get(key)))
        # Without a shore mapping we cannot judge any fleet edge touching that
        # province. Report the missing metadata, not dozens of false bad edges.
        # The same goes for a province whose new shore has no coast yet.
        if any(region_id in missing_metadata or region_id in outdated for region_id in ids):
            continue
        names = [next((region.get("name") or region_id for region in data.get("regions", []) if region["id"] == region_id), region_id)
                 for region_id in ids]
        issue(conflict["code"], (" / ".join(names) + ": " if names else "") + conflict["message"], ids, manual=True)
    if not missing_metadata:
        def edge_set(edges):
            return {_key(edge["from"], edge["to"], mode) for edge in edges for mode in edge.get("modes", [])}
        before, after = edge_set(map_rules.get("connections", [])), edge_set(current["connections"])
        if before != after or outdated:
            ids = sorted({location.split("/", 1)[0] for edge in before ^ after for location in edge[:2]} | outdated)
            issue("movement_graph_needs_recompute", gettext('Lagrede forbindelser avviker fra kontrollen mot geometrien. Beregn og kontroller en ny kartversjon; låste startoppsett og partier bruker fortsatt sine opprinnelige forbindelser.'), ids, rebuild=True)
    return warnings
