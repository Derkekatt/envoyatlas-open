"""Fleet-coast display metadata, separate from stable rule-engine locations."""
import re
from copy import deepcopy

from django.utils.translation import gettext


def validate_coast_names(coasts, names):
    """Validate display names independently of coast IDs and movement rules."""
    minimum = 1 if len(coasts) > 1 else 0
    if (not isinstance(names, dict) or set(names) != set(coasts) or
            any(not isinstance(name, str) or not minimum <= len(name.strip()) <= 100 for name in names.values())):
        if len(coasts) == 1:
            raise ValueError(gettext('Kystnavnet må være tekst på høyst 100 tegn. En enkelt flåtekyst trenger ikke eget navn.'))
        raise ValueError(gettext('Gi hver flåtekyst et visningsnavn mellom 1 og 100 tegn.'))
    normalized = [name.strip().casefold() for name in names.values()]
    if len(normalized) != len(set(normalized)):
        raise ValueError(gettext('Separate flåtekyster i samme region trenger ulike visningsnavn.'))
    return {code: names[code].strip() for code in coasts}


def coast_name(region, code):
    names = region.get("coast_names", {})
    name = names.get(code) if isinstance(names, dict) else None
    return name.strip() if isinstance(name, str) and name.strip() else code


def shown_coast_name(name):
    """Words for a shore nobody has named, in the reader's language (27 December 2026).

    Only for text on its way to a reader: the stored name stays the technical ID
    (kyst1), so it is never frozen into a map version in one language. The
    browser does the same with window.mapCoastName in map-labels.js.
    """
    number = re.fullmatch(r"kyst(\d+)", name)
    return gettext("Kyst %(number)s") % {"number": number[1]} if number else name


def snapshot_coast_metadata(map_data, geometry, *, analysis=None):
    """Copy labels/shore paths into visual snapshots, never GoDip rule fields.

    Existing setups and parties keep their frozen metadata. This only reads the
    exact approved map data supplied by snapshot_map, never a newer draft.
    """
    from .heavy_maps import heavy_map
    with heavy_map(geometry):
        return _snapshot_coast_metadata(map_data, geometry, analysis=analysis)


def _snapshot_coast_metadata(map_data, geometry, *, analysis):
    from .connections import _analysis
    from .map_symbols import geometry_analysis, json_copy
    result = json_copy(geometry)
    state = map_data.get("connection_state", {})
    result["connection_metadata"] = {"overrides": deepcopy(state.get("overrides", [])),
                                     "coast_groups": deepcopy(state.get("coast_groups", {}))}
    coastal = {region["id"]: region for region in map_data.get("regions", []) if region.get("coasts")}
    analysis = analysis if analysis is not None else geometry_analysis(geometry)
    physical = _analysis(map_data, geometry, analysis) if coastal else None
    assignments = map_data.get("connection_state", {}).get("coast_assignments", {})
    for shape in result.get("objects", {}).get("regions", {}).get("geometries", []):
        region = coastal.get(shape.get("id"))
        if not region:
            continue
        properties = shape.setdefault("properties", {})
        properties["coast_names"] = {code: coast_name(region, code) for code in region["coasts"]}
        mapping = assignments.get(region["id"], {})
        paths, component_ids = {}, {}
        for component in physical["components"].get(region["id"], ()):
            code = mapping.get(component["id"])
            if code in region["coasts"]:
                paths[code] = (paths.get(code, "") + " " + component["path"]).strip()
                component_ids.setdefault(code, []).append(component["id"])
        if paths:
            properties["coast_paths"] = paths
            properties["coast_component_ids"] = component_ids
    # Defaults belong to this immutable visual snapshot, never to GoDip's rule
    # graph. Explicit anchors remain separate and take precedence everywhere.
    from .map_layout import unit_anchor_context
    anchors = unit_anchor_context(map_data, result, analysis=analysis, manual=False)
    # Group named-coast anchors once: comparing every region with every
    # location was quadratic and dominated large maps.
    coast_points = {}
    for location, point in anchors.items():
        base, separator, code = location.partition("/")
        if separator:
            coast_points.setdefault(base, {})[code] = {"x": point["x"], "y": point["y"]}
    for item in result.get("objects", {}).get("regions", {}).get("geometries", []):
        if item["id"] not in anchors:
            continue
        props = item.setdefault("properties", {})
        anchor = anchors[item["id"]]
        props["unit_position_auto"] = {"x": anchor["x"], "y": anchor["y"]}
        props["fleet_position_auto"] = {"x": anchor["fleet_x"], "y": anchor["fleet_y"]}
        props["coast_positions_auto"] = coast_points.get(item["id"], {})
    from .open_sea import frozen_layout
    layout = frozen_layout(map_data, geometry, analysis=analysis)
    if layout:
        result["open_sea_layout"] = layout
    else:
        result.pop("open_sea_layout", None)
    return result


def coast_display_context(map_rules, geometry):
    """JSON-ready names/paths for placement, builds and movement controls."""
    from .heavy_maps import heavy_map
    with heavy_map(geometry):
        return _coast_display_context(map_rules, geometry)


def _coast_display_context(map_rules, geometry):
    properties = {shape.get("id"): shape.get("properties", {})
                  for shape in geometry.get("objects", {}).get("regions", {}).get("geometries", [])}
    result = {}
    from .map_layout import coast_land, near_shore, shore_lines
    from .map_symbols import geometry_analysis, valid_position
    analysis = geometry_analysis(geometry)
    for region in map_rules.get("regions", []):
        stored = properties.get(region["id"], {})
        names = stored.get("coast_names", {})
        paths = stored.get("coast_paths", {})
        result[region["id"]] = {}
        shape = analysis.shapes.get(region["id"])
        for code in region.get("coasts", []):
            # Older maps may retain one technical coast ID after their shores
            # were grouped. Keep that ID and its paths for saved units/orders,
            # but a sole fleet location does not need a visible coast name.
            item = {"name": names.get(code) or coast_name(region, code), "path": paths.get(code, ""),
                    "show_label": len(region.get("coasts", [])) > 1}
            if shape is not None and not shape.is_empty:
                allowed = coast_land(shape, shore_lines(item["path"]))
                manual = stored.get("coast_positions", {}).get(code)
                point = manual if valid_position(allowed, manual or {}) else near_shore(shape, shore_lines(item["path"]))
                style = stored.get("coast_label_styles", {}).get(code, {})
                label = style.get("position")
                if not valid_position(allowed, label or {}):
                    # Offset labels along their land part, away from the fleet.
                    label = near_shore(shape, shore_lines(item["path"]))
                    center = allowed.representative_point()
                    label = {"x": label["x"] * .65 + center.x * .35,
                             "y": label["y"] * .65 + center.y * .35}
                    if not valid_position(allowed, label):
                        label = {"x": center.x, "y": center.y}
                item.update(**point, label_x=label["x"], label_y=label["y"],
                            label_font_size=style.get("font_size", 10), label_rotation=style.get("rotation", 0),
                            label_manual=bool(style.get("position")), label_size_manual="font_size" in style)
            result[region["id"]][code] = item
    return result


def location_label(map_rules, geometry, location):
    """Human-readable location without ever changing its technical ID."""
    base, separator, code = location.partition("/")
    region = next((item for item in map_rules.get("regions", []) if item["id"] == base), None)
    if region is None:
        return location
    name = region.get("name") or base
    if separator and len(region.get("coasts", [])) > 1:
        stored = next((item.get("properties", {}) for item in geometry.get("objects", {}).get("regions", {}).get("geometries", [])
                       if item.get("id") == base), {})
        display_name = stored.get("coast_names", {}).get(code) or coast_name(region, code)
        return f"{name} / {shown_coast_name(display_name)}"
    return name
