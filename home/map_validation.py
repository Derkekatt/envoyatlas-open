"""Read-only completion checks, using the editor's existing movement graph.

This module never imports a source image, rewrites geometry, changes the
author's terrain choices, or requires a starting setup. The caller decides
whether to save the prepared graph and an immutable approved map version.
"""
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy
import hashlib
import json
import math

from shapely.errors import GEOSException
from shapely.strtree import STRtree

from .connections import _analysis as physical_graph, logical_coast_groups, recompute_connections, shown_path
from .geometry_repair import playable_shape, shape_to_polygons
from .godip_export import ID_PATTERN, export_map
from .image_import import polygons_to_svg_path
from .map_symbols import geometry_analysis, valid_position


AREA_EPSILON = 1e-5
CHECK_ERRORS = (AttributeError, KeyError, TypeError, ValueError, IndexError, GEOSException)


def _issue(code, message, region_ids=(), *, shape=None, **extra):
    issue = {"code": code, "message": message, "region_ids": list(dict.fromkeys(region_ids))}
    if shape is not None and not shape.is_empty:
        issue["path"] = polygons_to_svg_path(shape_to_polygons(shape))
    issue.update(extra)
    return issue


def _valid_id(value):
    return isinstance(value, str) and bool(ID_PATTERN.fullmatch(value))


def _base_checks(map_data, geometry_data, analysis):
    errors, warnings = [], []
    regions = map_data.get("regions", [])
    by_id = {}
    if not isinstance(regions, list) or not regions:
        errors.append(_issue("missing_regions", gettext('Kartet må ha minst én region med navn og terreng.')))
        regions = regions if isinstance(regions, list) else []
    for region in regions:
        if not isinstance(region, dict):
            errors.append(_issue("invalid_region", gettext('En region har ugyldig dataformat.')))
            continue
        region_id = region.get("id")
        if not _valid_id(region_id):
            errors.append(_issue("invalid_region_id", (gettext('Regionen %(value1)s har en ugyldig stabil ID.') % {'value1': region.get('name', gettext('uten navn'))})))
            continue
        name = region.get("name")
        if region_id in by_id:
            errors.append(_issue("duplicate_region_id", (gettext('Region-ID %(region_id)s brukes mer enn én gang.') % {'region_id': region_id}), [region_id]))
        by_id[region_id] = region
        if not isinstance(name, str) or not name.strip():
            errors.append(_issue("missing_region_name", (gettext('Region %(region_id)s mangler navn.') % {'region_id': region_id}), [region_id]))
        if region.get("terrain") not in {"land", "coast", "sea", "blocked"}:
            errors.append(_issue("invalid_terrain", (gettext('%(value1)s: velg land, sjø, kyst eller blokkert område.') % {'value1': name or region_id}), [region_id]))
        if "region_kind" in region and region["region_kind"] not in {"land", "sea", "blocked"}:
            errors.append(_issue("invalid_region_kind", (gettext('%(value1)s: land/sjø-valget er ugyldig.') % {'value1': name or region_id}), [region_id]))
        if "coast_override" in region and region["coast_override"] not in {"auto", "coast", "inland"}:
            errors.append(_issue("invalid_coast_override", (gettext('%(value1)s: velg Automatisk, Tving kyst eller Tving innland.') % {'value1': name or region_id}), [region_id]))
        sc = region.get("supply_center", False)
        if type(sc) is not bool or (sc and region.get("terrain") in {"sea", "blocked"}):
            errors.append(_issue("invalid_supply_center", (gettext('%(value1)s: forsyningssenter må tilhøre land eller kyst.') % {'value1': name or region_id}), [region_id]))
        if region.get("terrain") == "blocked" and region.get("owner") not in (None, "", "Neutral"):
            errors.append(_issue("blocked_owner", (gettext('%(value1)s: blokkert område kan ikke ha en eier.') % {'value1': name or region_id}), [region_id]))
    if not _valid_id(map_data.get("id")):
        errors.append(_issue("invalid_map_id", gettext('Kartets identifikator er ugyldig. Kontakt support for å få hjelp.')))
    if map_data.get("schema_version", 1) != 1 or type(map_data.get("schema_version", 1)) is not int:
        errors.append(_issue("invalid_schema", gettext('Kartformatet støttes ikke. Bruk et annet kart eller kontakt support.')))
    if type(map_data.get("version")) is not int or map_data["version"] < 1:
        errors.append(_issue("invalid_version", gettext('Kartversjonen er ugyldig. Kontakt support for å få hjelp.')))
    bounds = None
    try:
        width, height = float(geometry_data["width"]), float(geometry_data["height"])
        if not all(math.isfinite(value) and value > 0 for value in (width, height)):
            raise ValueError(gettext('invalid dimensions'))
        bounds = playable_shape(geometry_data)
    except CHECK_ERRORS:
        errors.append(_issue("invalid_boundary", gettext('Kartets spillbare avgrensning må ha positiv størrelse og ligge innenfor kartet.')))
    if analysis is None:
        errors.append(_issue("geometry_decode", gettext('Kartgeometrien kan ikke leses. Kontroller regionformene før fullføring.')))
        return errors, warnings, by_id
    shapes = analysis.shapes
    for region_id, region in by_id.items():
        shape = shapes.get(region_id)
        name = region.get("name") or region_id
        if shape is None or shape.is_empty:
            errors.append(_issue("missing_geometry", (gettext('%(name)s mangler en regionflate.') % {'name': name}), [region_id]))
            continue
        if region_id in getattr(analysis, "invalid_ids", ()) or not shape.is_valid or shape.geom_type not in {"Polygon", "MultiPolygon"}:
            errors.append(_issue("invalid_geometry", (gettext('%(name)s har ugyldig geometri. Kontroller kryssende grenser eller hull.') % {'name': name}), [region_id], shape=shape))
        position = analysis.properties.get(region_id, {}).get("sc_position")
        if position is not None and (region.get("terrain") in {"sea", "blocked"} or not valid_position(shape, position)):
            # An inactive saved marker is harmless; it must not silently become
            # an invalid active supply-center position after approval.
            issues = errors if region.get("supply_center") else warnings
            issues.append(_issue("invalid_sc_position", (gettext('%(name)s: SC-plasseringen ligger utenfor landflaten eller i et hull. Tilbakestill eller flytt merket.') % {'name': name}), [region_id]))
        if bounds is not None:
            outside = shape.difference(bounds)
            if outside.area > AREA_EPSILON:
                errors.append(_issue("outside_boundary", (gettext('%(name)s har geometri utenfor spillbar avgrensning.') % {'name': name}), [region_id], shape=outside))
    unassigned = geometry_data.get("unassigned", [])
    extra_ids = set(shapes) - set(by_id)
    for item in unassigned if isinstance(unassigned, list) else []:
        region_id = item.get("id") if isinstance(item, dict) else None
        name = item.get("name") if isinstance(item, dict) else None
        label = str(name or gettext('Ufordelt område'))
        if not label.casefold().startswith(gettext('ufordelt område')):
            label = (gettext('Ufordelt område «%(label)s»') % {'label': label})
        issue = _issue("unassigned_area", (gettext('%(label)s må knyttes til en region eller bli en egen region.') % {'label': label}), [region_id] if region_id else [], shape=shapes.get(region_id))
        if "path" not in issue and isinstance(item, dict) and item.get("polygons"):
            # Older drafts may keep candidates separately from Topology's
            # region objects. Draw their original rings for diagnostics only;
            # do not repair, add or assign these polygons during validation.
            try:
                issue["path"] = polygons_to_svg_path(item["polygons"])
            except CHECK_ERRORS:
                pass
        errors.append(issue)
        extra_ids.discard(region_id)
    if unassigned and not isinstance(unassigned, list):
        errors.append(_issue("invalid_unassigned", gettext('Listen over ufordelte områder har ugyldig format.')))
    for region_id in sorted(extra_ids):
        errors.append(_issue("unassigned_geometry", (gettext('Flaten %(region_id)s tilhører ingen spillregion.') % {'region_id': region_id}), [region_id], shape=shapes[region_id]))
    shape_items = [(region_id, shape) for region_id, shape in shapes.items() if not shape.is_empty]
    if shape_items:
        tree = STRtree([shape for _, shape in shape_items])
        for index, (region_id, shape) in enumerate(shape_items):
            for other_index in tree.query(shape):
                if int(other_index) <= index:
                    continue
                other_id, other = shape_items[int(other_index)]
                intersection = shape.intersection(other)
                if intersection.area > AREA_EPSILON:
                    names = [by_id.get(item, {}).get("name") or item for item in (region_id, other_id)]
                    errors.append(_issue("overlap", (gettext('%(value1)s og %(value2)s overlapper.') % {'value1': names[0], 'value2': names[1]}), [region_id, other_id], shape=intersection))
    if bounds is not None:
        gap = bounds.difference(analysis.coverage)
        if gap.area > AREA_EPSILON:
            errors.append(_issue("coverage_gap", gettext('Det spillbare kartområdet har ufordelte flater eller glipper. Tildel de markerte flatene.'), shape=gap))
    geometry_ids = [item.get("id") for item in geometry_data.get("objects", {}).get("regions", {}).get("geometries", []) if isinstance(item, dict)]
    if len(geometry_ids) != len(set(geometry_ids)):
        duplicates = [item for item in set(geometry_ids) if geometry_ids.count(item) > 1 and isinstance(item, str)]
        errors.append(_issue("duplicate_geometry_id", gettext('Flere regionformer bruker samme region-ID.'), duplicates))
    _reference_checks(map_data, by_id, errors)
    for source in (map_data, geometry_data):
        for conflict in source.get("conflicts", []):
            if isinstance(conflict, dict):
                ids = conflict.get("region_ids", [conflict.get("region_id")])
                errors.append(_issue("data_conflict", str(conflict.get("message", gettext('Uavklart datakonflikt i kartet.'))), [item for item in ids if isinstance(item, str)]))
            elif conflict:
                errors.append(_issue("data_conflict", str(conflict)))
    return errors, warnings, by_id


def _reference_checks(data, regions, errors):
    """Check known legacy assignments if present, never require a setup."""
    locations = set(regions)
    for region_id, region in regions.items():
        coasts = region.get("coasts", [])
        if isinstance(coasts, list):
            locations.update(f"{region_id}/{coast}" for coast in coasts if isinstance(coast, str))

    def check(location, field):
        if not isinstance(location, str) or location not in locations:
            base = location.split("/", 1)[0] if isinstance(location, str) else None
            errors.append(_issue("invalid_reference", (gettext('%(field)s viser til en region eller kyst som ikke finnes: %(location)r.') % {'field': field, 'location': location}), [base] if base in regions else [], reference=location, field=field))
        elif regions[location.split("/", 1)[0]].get("terrain") == "blocked":
            base = location.split("/", 1)[0]
            errors.append(_issue("blocked_reference", (gettext('%(value1)s: blokkert område kan ikke ha eier, hjemsenter eller enheter (%(field)s).') % {'value1': regions[base].get('name') or base, 'field': field}), [base], reference=location, field=field))

    for key in ("homes", "home_centers", "supply_centers", "territories", "start_setup"):
        value = data.get(key, {})
        if isinstance(value, dict):
            for location in value:
                check(location, key)
    for unit in data.get("units", []) if isinstance(data.get("units", []), list) else []:
        if isinstance(unit, dict):
            check(unit.get("region", unit.get("location")), "units")
    state = data.get("connection_state", {})
    if isinstance(state, dict) and isinstance(state.get("coast_assignments", {}), dict):
        for region_id in state.get("coast_assignments", {}):
            if region_id not in regions:
                check(region_id, "coast_assignments")


def _named_issue(issue, regions):
    result = deepcopy(issue)
    ids = list(issue.get("region_ids", []))
    for field in ("region_id", "from", "to"):
        location = issue.get(field)
        if isinstance(location, str):
            ids.append(location.split("/", 1)[0])
    result["region_ids"] = list(dict.fromkeys(ids))
    names = [regions[region_id].get("name") or region_id for region_id in result["region_ids"] if region_id in regions]
    if names:
        result["message"] = f"{', '.join(names)}: {result.get('message', gettext('Uavklart forbindelse.'))}"
    return result


def _report(data, geometry, analysis, *, computed=None):
    errors, warnings, regions = _base_checks(data, geometry, analysis)
    unsafe_codes = {"missing_regions", "invalid_region", "invalid_region_id", "duplicate_region_id", "invalid_terrain", "geometry_decode"}
    if not any(item["code"] in unsafe_codes for item in errors):
        try:
            computed = computed if computed is not None else recompute_connections(data, geometry, analysis=analysis)
            state = computed["connection_state"]
            errors.extend(_named_issue(issue, regions) for issue in state.get("conflicts", []))
            warnings.extend(_named_issue(issue, regions) for issue in state.get("warnings", []))
            if not errors:
                # Canonical export checks IDs, modes and endpoints once more,
                # without invoking geometry or movement analysis a second time.
                export_map(computed)
            counts = {region_id: {"army": 0, "fleet": 0} for region_id in regions}
            for edge in computed.get("connections", []):
                for endpoint in (edge.get("from", ""), edge.get("to", "")):
                    base = endpoint.split("/", 1)[0]
                    if base in counts:
                        for mode in edge.get("modes", []):
                            if mode in counts[base]:
                                counts[base][mode] += 1
            for region_id, region in regions.items():
                terrain = region.get("terrain")
                if terrain == "blocked":
                    continue
                allowed = ["fleet"] if terrain == "sea" else ["army"] if terrain == "land" else ["army", "fleet"]
                missing = [mode for mode in allowed if not counts[region_id][mode]]
                if missing:
                    unit_names = gettext(" og ").join(gettext('hær') if mode == "army" else gettext('flåte') for mode in missing)
                    warnings.append(_issue("isolated_movement", (gettext('%(value1)s har ingen direkte forbindelse for %(unit_names)s. Dette hindrer ikke godkjenning av grunnkartet.') % {'value1': region.get('name') or region_id, 'unit_names': unit_names}), [region_id], modes=missing))
        except CHECK_ERRORS as error:
            errors.append(_issue("invalid_movement_data", (gettext('Bevegelsesdata kan ikke godkjennes: %(error)s') % {'error': error})))
    summaries = [{"id": region_id, "name": region.get("name") or region_id, "terrain": region.get("terrain"), "supply_center": region.get("supply_center", False)} for region_id, region in regions.items()]
    return {"valid": not errors, "errors": errors, "warnings": warnings, "regions": summaries}


def validation_report(map_data, geometry_data, *, analysis=None):
    """Read-only report; missing separate coast assignments remain errors."""
    try:
        analysis = analysis if analysis is not None else geometry_analysis(geometry_data)
    except CHECK_ERRORS:
        analysis = None
    try:
        return _report(map_data, geometry_data, analysis)
    except CHECK_ERRORS as error:
        return {"valid": False, "errors": [_issue("invalid_map_data", (gettext('Kartdata kan ikke kontrolleres: %(error)s') % {'error': error}))], "warnings": [], "regions": []}


def _referenced_coastal_regions(data, *, computed=True):
    """Existing authored/manual nodes may encode a user's coast intent.

    Without ``computed``, the connections the program made itself do not count.
    """
    state = data.get("connection_state", {})
    result = set()
    for edge in [*data.get("connections", []), *state.get("authored_connections", []), *state.get("overrides", [])]:
        if not isinstance(edge, dict) or not computed and edge.get("geometry_generated"):
            continue
        for key in ("from", "to"):
            value = edge.get(key)
            if isinstance(value, str) and "/" in value:
                result.add(value.split("/", 1)[0])
    for unit in data.get("units", []):
        if isinstance(unit, dict):
            value = unit.get("region", unit.get("location"))
            if isinstance(value, str) and "/" in value:
                result.add(value.split("/", 1)[0])
    return result


def coast_preparation_signature(map_data, geometry_data):
    """Invalidate coast preparation only for vectors and relevant rule choices.

    Name, SC and visual-anchor edits do not change physical shores. The saved
    signature lives in the editor state, never in a frozen map's rule graph.
    """
    state = map_data.get("connection_state", {})
    value = {
        "schema_version": 1,
        "geometry": {"arcs": geometry_data.get("arcs", []),
                     "transform": geometry_data.get("transform", {}),
                     "regions": [{key: item.get(key) for key in ("id", "type", "arcs")}
                                 for item in geometry_data.get("objects", {}).get("regions", {}).get("geometries", [])]},
        "regions": [{key: region.get(key) for key in ("id", "terrain", "region_kind", "coast_override", "coasts")}
                    for region in map_data.get("regions", [])],
        "assignments": state.get("coast_assignments", {}),
        "groups": state.get("coast_groups", {}),
        "authored": state.get("authored_connections", []),
        "overrides": state.get("overrides", []),
        "references": sorted(_referenced_coastal_regions(map_data)),
    }
    from .inner_shores import region_properties, saved_water
    water = saved_water((region.get("id") for region in value["regions"]), region_properties(geometry_data, None))
    if water:
        # Only then, so every other map stays as prepared as it was before 29 December 2026.
        value["water"] = water
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _follow_named_coast(state, region_id, code):
    """A plain fleet coast got a code: the author's corrections of its fleet connections go along."""
    for override in state.get("overrides", []):
        if isinstance(override, dict) and override.get("mode") == "fleet":
            for end in ("from", "to"):
                if override.get(end) == region_id:
                    override[end] = region_id + "/" + code


def prepare_coasts(map_data, geometry_data, *, analysis=None):
    """Prepare safe coast definitions on a copy, without full map validation.

    Physical island shores share a game coast when their direct fleet destinations
    are already available at exactly one main coast. Genuine mainland splits stay
    distinct. Ambiguous island membership requires an author decision. Existing
    coast IDs and assignments are never guessed away or renamed. A coast whose
    shore part got a new ID after a border or terrain change is re-attached to
    that part when the answer is clear (home/coast_repair.py).

    The water inside an amphibious region counts as sea here, also on maps made
    before 29 December 2026 (home/inner_shores.py). Land that meets it is coast,
    and two coasts that step 4 made itself are one when the water joins them.

    ``coast_proposals`` describes the coasts for step 6. ``changes`` is what the
    author should be told: something in the map as it was is now different.
    """
    result, proposals, changes = deepcopy(map_data), [], []
    analysis = analysis if analysis is not None else geometry_analysis(geometry_data)
    from .inner_shores import region_properties
    from .terrain import refresh_water_coasts
    for region in refresh_water_coasts(result, geometry_data, analysis=analysis):
        changes.append({"region_id": region["id"], "message": gettext('%(name)s: regionen møter vannet i en amfibisk region og er nå kyst.') % {"name": region.get("name") or region["id"]}})
    physical, properties = physical_graph(result, geometry_data, analysis), region_properties(geometry_data, analysis)
    referenced = _referenced_coastal_regions(result)
    state = result.setdefault("connection_state", {})
    assignments = state.setdefault("coast_assignments", {})

    def propose(region, message, *, changed=False):
        region_id, mapping = region["id"], assignments.get(region["id"]) or {}
        if changed:
            changes.append({"region_id": region_id, "message": message})
        components = sorted(physical["components"].get(region_id, ()), key=lambda component: component["id"])
        proposals.append({"region_id": region_id, "region_ids": [region_id], "name": region.get("name") or region_id,
                          "coasts": list(region.get("coasts", [])), "assignments": dict(mapping), "message": message,
                          "components": [{"id": item["id"], "path": shown_path(item), "sea_ids": list(item["sea_ids"]),
                                          "water_ids": list(item.get("water_ids", ())), "coast": mapping.get(item["id"])}
                                         for item in components]})

    from .coast_repair import add_inner_coasts, join_coasts_by_water, repair_stale_coasts
    repaired = {repair["region_id"]: repair["message"] for repair in repair_stale_coasts(result, geometry_data, analysis=analysis)}
    chosen = _referenced_coastal_regions(result, computed=False)
    for region in result.get("regions", []):
        region_id = region["id"]
        if region_id in repaired:
            propose(region, repaired[region_id], changed=True)
        # A manually combined, unnamed coast must not be split again on the
        # next visit to step four. Drift is reported by the connection check.
        if "" in state.get("coast_groups", {}).get(region_id, {}):
            continue
        components = physical["components"].get(region_id, ())
        name, coasts = region.get("name") or region_id, region.get("coasts", [])
        if region.get("terrain") != "coast":
            continue
        if assignments.get(region_id):
            placed = properties.get(region_id) or {}
            own_choice = (region_id in chosen or region.get("coast_names") or placed.get("coast_positions")
                          or placed.get("coast_label_styles"))
            if region_id in physical["joined"] and not own_choice and join_coasts_by_water(region, state, physical):
                propose(region, gettext('%(name)s: vannet inne i regionen binder sammen kyster til én flåtekyst.') % {"name": name}, changed=True)
            if any(not item["sea_ids"] for item in components) and add_inner_coasts(region, state, physical, used=coasts):
                propose(region, gettext('%(value1)s: %(value2)s spillmessige flåtekyster med entydig geometritilordning.') % {'value1': name, 'value2': len(region["coasts"])}, changed=True)
            continue
        logical = logical_coast_groups(physical, region_id)
        if logical["ambiguous"]:
            continue
        if len(logical["groups"]) > 1 and not coasts and region_id not in referenced:
            coasts = [f"kyst{index}" for index in range(1, len(logical["groups"]) + 1)]
            mapping = {component_id: code for ids, code in zip(logical["groups"], coasts) for component_id in ids}
            region["coasts"] = coasts
            assignments[region_id] = mapping
            against_sea = {mapping[item["id"]] for item in components if item["sea_ids"]}
            if len(against_sea) == 1:
                # Until now this was the region's only coast, and it had no code.
                _follow_named_coast(state, region_id, *against_sea)
        elif len(logical["groups"]) == 1 and isinstance(coasts, list) and len(coasts) == 1:
            mapping = {component["id"]: coasts[0] for component in components}
            assignments[region_id] = mapping
        elif len(components) > 1 and len(logical["groups"]) == 1 and not coasts and region_id not in referenced:
            mapping = {}
        else:
            continue
        if coasts:
            propose(region, gettext('%(value1)s: %(value2)s spillmessige flåtekyster med entydig geometritilordning.') % {'value1': name, 'value2': len(coasts)},
                    changed=len(coasts) > 1 and any(not item["sea_ids"] for item in components))
        elif region_id in physical["joined"]:
            propose(region, gettext('%(name)s: vannet inne i regionen binder sammen kyster til én flåtekyst.') % {"name": name})
        else:
            propose(region, gettext('%(value1)s: øydelene deler én flåtekyst uten ekstra kystvalg; ingen nye direkte flåtemål opprettes.') % {'value1': name})
    return {"map_data": result, "coast_proposals": proposals, "changes": changes}


def prepare_completion(map_data, geometry_data, *, analysis=None):
    """Prepare a copied graph and safe coast proposals, without saving."""
    result, proposals = deepcopy(map_data), []
    try:
        analysis = analysis if analysis is not None else geometry_analysis(geometry_data)
        prepared = prepare_coasts(result, geometry_data, analysis=analysis)
        result, proposals = prepared["map_data"], prepared["coast_proposals"]
        result = recompute_connections(result, geometry_data, analysis=analysis)
        report = _report(result, geometry_data, analysis, computed=result)
    except CHECK_ERRORS:
        # Malformed existing data must produce a report, never erase data or
        # prevent saving a draft because validation itself raised an exception.
        result, proposals = deepcopy(map_data), []
        report = validation_report(map_data, geometry_data, analysis=analysis)
    return {"map_data": result, "report": report, "coast_proposals": proposals}
