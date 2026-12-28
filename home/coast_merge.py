"""Explicit fleet-coast mergers on a map draft, never frozen game rules."""
from copy import deepcopy
import hashlib
import json

from django.core import signing
from django.utils.translation import gettext

from .coast_names import coast_name
from .connections import _analysis, _key, recompute_connections
from .map_symbols import geometry_analysis


TOKEN_SALT = "home.coast-merge.v1"
REFERENCE_FIELDS = frozenset({"homes", "home_centers", "supply_centers", "territories", "start_setup", "units", "setups", "setup", "start_setups"})
LOCATION_FIELDS = frozenset({"region", "region_id", "province", "location", "from", "to", "source", "target", "destination", "unit_location"})
TEXT_FIELDS = frozenset({"name", "description", "note", "notes", "label", "text", "coast_names"})


def _digest(data, geometry, region_id, coasts, target, canal=False):
    content = [data, geometry, region_id, sorted(coasts), target] + (["canal"] if canal else [])
    return hashlib.sha256(json.dumps(content, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def verify_merge_token(token, expected):
    try:
        return isinstance(token, str) and signing.loads(token, salt=TOKEN_SALT, max_age=1800) == expected
    except (signing.BadSignature, TypeError, ValueError):
        return False


def _issue(conflicts, code, message, **extra):
    conflicts.append(dict(code=code, message=message, **extra))


def _known_references(value, mapping, conflicts, path):
    """Rewrite identifiers, retaining names and other player-authored text."""
    if isinstance(value, list):
        result = [mapping.get(item, item) if isinstance(item, str) else _known_references(item, mapping, conflicts, path + "[]") for item in value]
        seen = {}
        for original, rewritten in zip(value, result):
            old_location = original if isinstance(original, str) else next((original.get(key) for key in LOCATION_FIELDS if isinstance(original, dict) and isinstance(original.get(key), str)), None)
            new_location = rewritten if isinstance(rewritten, str) else next((rewritten.get(key) for key in LOCATION_FIELDS if isinstance(rewritten, dict) and isinstance(rewritten.get(key), str)), None)
            if new_location in seen and seen[new_location] != old_location:
                _issue(conflicts, "coast_reference_collision", gettext('Sammenslåingen gir motstridende tilordninger i %(field)s. Avklar disse dataene før kystene kombineres.') % {"field": path}, field=path)
            elif new_location is not None:
                seen[new_location] = old_location
        return result
    if not isinstance(value, dict):
        return deepcopy(value)
    result = {}
    for key, item in value.items():
        new_key = mapping.get(key, key)
        if key in TEXT_FIELDS:
            rewritten = deepcopy(item)
        elif key in LOCATION_FIELDS and isinstance(item, str):
            rewritten = mapping.get(item, item)
        elif isinstance(item, (list, dict)):
            rewritten = _known_references(item, mapping, conflicts, path + "." + str(key))
        else:
            rewritten = deepcopy(item)
        if new_key in result and result[new_key] != rewritten:
            _issue(conflicts, "coast_reference_collision", gettext('Sammenslåingen gir motstridende tilordninger i %(field)s. Avklar disse dataene før kystene kombineres.') % {"field": path}, field=path)
        else:
            result[new_key] = rewritten
    return result


def _find_unknown(value, removed, path="", *, skip=frozenset()):
    """Unknown identifier-shaped metadata is never silently discarded."""
    if isinstance(value, str):
        return [path] if value in removed else []
    if isinstance(value, list):
        return [found for index, item in enumerate(value) for found in _find_unknown(item, removed, path + f"[{index}]")]
    if not isinstance(value, dict):
        return []
    result = []
    for key, item in value.items():
        if key in skip or key in TEXT_FIELDS:
            continue
        child = path + "." + str(key) if path else str(key)
        if key in removed:
            result.append(child)
        result.extend(_find_unknown(item, removed, child))
    return result


def _merge_edges(edges, mapping, conflicts):
    result, seen = [], {}
    for original in edges:
        edge = deepcopy(original)
        if not isinstance(edge, dict) or not isinstance(edge.get("from"), str) or not isinstance(edge.get("to"), str) or not isinstance(edge.get("modes"), list):
            _issue(conflicts, "invalid_coast_edge", gettext('En lagret forbindelse har ugyldig format. Rett forbindelsen før kystene kombineres.'))
            continue
        edge["from"], edge["to"] = sorted((mapping.get(edge["from"], edge["from"]), mapping.get(edge["to"], edge["to"])))
        pair = edge["from"], edge["to"]
        if pair in seen:
            previous = seen[pair]
            extra = {key: value for key, value in edge.items() if key not in {"from", "to", "modes"}}
            if any(key in previous and previous[key] != value for key, value in extra.items()):
                _issue(conflicts, "coast_edge_metadata_collision", gettext('To forbindelser som blir slått sammen har ulike tilordnede data: %(source)s – %(target)s. Avklar konflikten først.') % {"source": pair[0], "target": pair[1]}, **{"from": pair[0], "to": pair[1]})
            else:
                previous.update(extra)
                previous["modes"] = sorted(set(previous["modes"]) | set(edge["modes"]))
        else:
            seen[pair] = edge
            result.append(edge)
    return result


def _merge_overrides(overrides, mapping, conflicts):
    result, seen = [], {}
    for original in overrides:
        override = deepcopy(original)
        if not isinstance(override, dict) or not all(isinstance(override.get(field), str) for field in ("from", "to", "mode", "action")):
            _issue(conflicts, "invalid_coast_override", gettext('En manuell forbindelseskorrigering er ugyldig. Rett korrigeringen før kystene kombineres.'))
            continue
        override["from"], override["to"] = sorted((mapping.get(override["from"], override["from"]), mapping.get(override["to"], override["to"])))
        key = _key(override["from"], override["to"], override["mode"])
        if key in seen:
            previous = seen[key]
            if previous["action"] != override["action"]:
                _issue(conflicts, "coast_override_collision", gettext('En forbindelse er både lagt til og fjernet manuelt etter sammenslåingen: %(source)s – %(target)s. Velg én korrigering før kystene kombineres.') % {"source": key[0], "target": key[1]}, **{"from": key[0], "to": key[1], "mode": key[2]})
            elif any(field in previous and previous[field] != value for field, value in override.items()):
                _issue(conflicts, "coast_override_metadata_collision", gettext('Manuelle forbindelseskorrigeringer har motstridende ekstra data. Avklar dem før kystene kombineres.'))
            else:
                previous.update(override)
        else:
            seen[key] = override
            result.append(override)
    return result


def canal_path(shape, first_lines, second_lines):
    """A visible canal across the land between two shore sections.

    Straight when that stays inside the region; otherwise the shortest route
    over the region's land (it used to bend through the region's middle).
    Purely visual: the merged coast is the movement rule, exactly like Kiel
    or Constantinople on the classic board. The author can move it later.
    """
    from .canal_routes import automatic_canal
    return automatic_canal(shape, first_lines, second_lines)


def plan_coast_merge(map_data, geometry_data, region_id, coasts, target_coast, *, analysis=None, canal=False):
    """Preview a copy; the endpoint alone decides whether to persist it."""
    regions = {region["id"]: region for region in map_data.get("regions", [])}
    region = regions.get(region_id)
    if region is None or region.get("terrain") != "coast":
        raise ValueError(gettext('Velg en kystregion før du kombinerer flåtekyster.'))
    existing = region.get("coasts", [])
    if (not isinstance(coasts, list) or len(coasts) < 2 or
            any(not isinstance(code, str) or code not in existing for code in coasts) or
            len(set(coasts)) != len(coasts) or target_coast not in coasts):
        raise ValueError(gettext('Velg minst to forskjellige flåtekyster og hvilken av dem som skal beholdes.'))
    if canal is not False and (canal is not True or len(coasts) != 2):
        raise ValueError(gettext('En kanal kobler nøyaktig to kyster. Velg to kyster.'))
    data, geometry = deepcopy(map_data), deepcopy(geometry_data)
    analysis = analysis if analysis is not None else geometry_analysis(geometry_data)
    physical = _analysis(map_data, geometry_data, analysis)
    components = physical["components"].get(region_id, ())
    expected = {part["id"] for part in components}
    state = data.setdefault("connection_state", {})
    assignments = state.get("coast_assignments", {}).get(region_id, {})
    conflicts, warnings = [], []
    if (not expected or not isinstance(assignments, dict) or set(assignments) != expected or
            set(assignments.values()) != set(existing)):
        _issue(conflicts, "coast_assignment_review_required", gettext('Kystdelene passer ikke til de lagrede kystvalgene. Kontroller kystinndelingen og geometrien før kystene kombineres.'))
    remaining = [code for code in existing if code not in coasts or code == target_coast]
    collapsed = len(remaining) == 1
    destination = region_id if collapsed else region_id + "/" + target_coast
    mapping = {region_id + "/" + code: destination for code in coasts}
    removed = list(existing) if collapsed else [code for code in coasts if code != target_coast]
    removed_locations = {region_id + "/" + code for code in removed}
    target_region = next(item for item in data["regions"] if item["id"] == region_id)
    target_region["coasts"] = [] if collapsed else remaining
    if collapsed:
        target_region.pop("coast_names", None)
    elif "coast_names" in target_region:
        target_region["coast_names"] = {code: name for code, name in target_region["coast_names"].items() if code in remaining}
    new_assignments = {part: target_coast if code in coasts else code for part, code in assignments.items()}
    state.setdefault("coast_assignments", {})[region_id] = {} if collapsed else new_assignments
    groups = {code: ids for code, ids in state.get("coast_groups", {}).get(region_id, {}).items() if code in remaining}
    target_parts = sorted(part for part, assigned in new_assignments.items() if assigned == target_coast)
    if len(target_parts) > 1:
        groups[target_coast] = target_parts
    state.setdefault("coast_groups", {})[region_id] = {"": sorted(expected)} if collapsed else groups
    if "authored_connections" not in state:
        state["authored_connections"] = [deepcopy(edge) for edge in data.get("connections", []) if not edge.get("geometry_generated") and not edge.get("manual_override")]
    state["authored_connections"] = _merge_edges(state["authored_connections"], mapping, conflicts)
    state["overrides"] = _merge_overrides(state.get("overrides", []), mapping, conflicts)
    for collection in ("authored_connections", "overrides"):
        for index, edge in enumerate(state[collection]):
            for field in _find_unknown(edge, removed_locations, f"connection_state.{collection}[{index}]", skip={"from", "to", "mode", "modes", "action"}):
                _issue(conflicts, "unsupported_coast_reference", gettext('Ekstra kartdata viser til en kyst som fjernes: %(field)s. Avklar tilordningen før sammenslåing.') % {"field": field}, field=field)
    for field in _find_unknown(state, removed_locations, "connection_state", skip={"authored_connections", "overrides", "coast_assignments", "coast_groups", "conflicts", "warnings"}):
        _issue(conflicts, "unsupported_coast_reference", gettext('Ekstra kartdata viser til en kyst som fjernes: %(field)s. Avklar tilordningen før sammenslåing.') % {"field": field}, field=field)
    for field in REFERENCE_FIELDS & data.keys():
        data[field] = _known_references(data[field], mapping, conflicts, field)
        for unresolved in _find_unknown(data[field], removed_locations, field):
            _issue(conflicts, "unsupported_coast_reference", gettext('Ekstra kartdata viser til en kyst som fjernes: %(field)s. Avklar tilordningen før sammenslåing.') % {"field": unresolved}, field=unresolved)
    known = {"regions", "connections", "connection_state", *REFERENCE_FIELDS}
    for field in _find_unknown(data, removed_locations, skip=known):
        _issue(conflicts, "unsupported_coast_reference", gettext('Ekstra kartdata viser til en kyst som fjernes: %(field)s. Avklar tilordningen før sammenslåing.') % {"field": field}, field=field)
    for other_region in data["regions"]:
        for field in _find_unknown(other_region, removed_locations, "regions." + other_region["id"], skip={"coasts"}):
            _issue(conflicts, "unsupported_coast_reference", gettext('Ekstra kartdata viser til en kyst som fjernes: %(field)s. Avklar tilordningen før sammenslåing.') % {"field": field}, field=field)
    properties = next((item.setdefault("properties", {}) for item in geometry.get("objects", {}).get("regions", {}).get("geometries", []) if item.get("id") == region_id), None)
    if properties is None:
        _issue(conflicts, "missing_coast_geometry", gettext('Regionen mangler lagret geometri. Kystene kan ikke kombineres.'))
    else:
        point = properties.get("coast_positions", {}).get(target_coast)
        if collapsed:
            # The author explicitly chooses this marker in the confirmation.
            # Preserve its visible default as a fixed point too, rather than
            # unexpectedly moving it when the two shore sets are combined.
            from .coast_names import snapshot_coast_metadata
            from .map_layout import unit_anchor_context
            visual = snapshot_coast_metadata(map_data, geometry_data, analysis=analysis)
            anchor = unit_anchor_context(map_data, visual, analysis=geometry_analysis(visual)).get(region_id + "/" + target_coast)
            if anchor:
                point = {"x": anchor["x"], "y": anchor["y"]}
        if collapsed and point:
            previous = properties.get("fleet_position")
            if previous and previous != point:
                warnings.append(gettext('Det tidligere flåtemerket ved (%(old_x)s, %(old_y)s) erstattes med merket fra valgt kyst ved (%(new_x)s, %(new_y)s) når du godtar sammenslåingen. Andre plasseringer beholdes.') % {
                    "old_x": previous.get("x"), "old_y": previous.get("y"), "new_x": point["x"], "new_y": point["y"]})
            properties["fleet_position"] = deepcopy(point)
        for field in ("coast_positions", "coast_positions_auto", "coast_label_styles", "coast_names", "coast_paths", "coast_component_ids"):
            stored = properties.get(field)
            if isinstance(stored, dict):
                properties[field] = {code: value for code, value in stored.items() if code not in removed}
                if not properties[field]:
                    properties.pop(field, None)
        for field in _find_unknown(properties, removed_locations, "geometry." + region_id):
            _issue(conflicts, "unsupported_coast_reference", gettext('Ekstra kartdata viser til en kyst som fjernes: %(field)s. Avklar tilordningen før sammenslåing.') % {"field": field}, field=field)
    if canal and properties is not None:
        lines = {code: [part["line"] for part in components if assignments.get(part["id"]) == code] for code in coasts}
        shape = analysis.shapes.get(region_id)
        if shape is None or not all(lines.values()):
            _issue(conflicts, "canal_without_shore", gettext('Kanalen trenger en kystlinje på begge sider. Kontroller kystinndelingen først.'))
        else:
            path = canal_path(shape, lines[coasts[0]], lines[coasts[1]])
            properties["canals"] = [item for item in properties.get("canals", []) if isinstance(item, dict)] + [{"path": path}]
            warnings.append(gettext('En kanal tegnes over land mellom de to kystene. En flåte kan seile inn fra den ene siden og ut på den andre, som Kiel på det klassiske kartet.'))
            warnings.append(gettext('Du kan styre hvor kanalen går etterpå: velg «Kanal» under «Rediger» i plasseringsverktøyet og dra punktene.'))
    if "connection_metadata" in geometry:
        geometry["connection_metadata"].update(overrides=deepcopy(state["overrides"]), coast_groups=deepcopy(state["coast_groups"]))
    warnings.append(gettext('En flåte på den kombinerte kysten kan bruke forbindelsene fra alle kystdelene. Kontroller at dette er riktig kartregel; geometrien endres ikke.'))
    if collapsed:
        warnings.append(gettext('Regionen får ett vanlig flåtemerke og trenger ikke eget kystnavn. Kystnavnene og plasseringene for kyster som fjernes tas ut av dette utkastet.'))
    else:
        warnings.append(gettext('Navnet og flåtemerket til valgt målkyst beholdes. Navn og merker for kyst-ID-er som fjernes tas ut av dette utkastet.'))
    warnings.append(gettext('Lagrede startoppsett, ferdige kartversjoner og pågående partier beholder de opprinnelige kystene.'))
    data = recompute_connections(data, geometry)
    # Other unresolved regions remain editable. Only new merger-related
    # conflicts block this local operation.
    old_codes = {(item.get("code"), item.get("region_id"), item.get("from"), item.get("to"), item.get("mode")) for item in recompute_connections(map_data, geometry_data, analysis=analysis)["connection_state"]["conflicts"]}
    for item in data["connection_state"]["conflicts"]:
        signature = tuple(item.get(key) for key in ("code", "region_id", "from", "to", "mode"))
        if signature not in old_codes:
            conflicts.append(deepcopy(item))
    digest = _digest(map_data, geometry_data, region_id, coasts, target_coast, canal)
    summary = dict(can_apply=not conflicts, token=signing.dumps(digest, salt=TOKEN_SALT),
                   region_id=region_id, region_name=region.get("name") or region_id,
                   source_coasts=[{"id": code, "name": coast_name(region, code)} for code in coasts],
                   target_coast=target_coast, remaining_coasts=[{"id": code, "name": coast_name(region, code)} for code in remaining] if not collapsed else [],
                   collapsed=collapsed, removed_coasts=removed, retained_location=destination, canal=bool(canal),
                   canal_path=(properties or {}).get("canals", [{}])[-1].get("path", "") if canal and properties else "",
                   connections_changed=sum(any(edge.get(key) in mapping and edge.get(key) != mapping[edge[key]] for key in ("from", "to")) for edge in map_data.get("connections", [])),
                   conflicts=conflicts, warnings=warnings)
    return {"map_data": data, "geometry_data": geometry, "summary": summary, "fingerprint": digest}
