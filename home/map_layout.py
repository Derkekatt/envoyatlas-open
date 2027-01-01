"""Shared visual anchors and editable label metadata; no movement rules here."""
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy
from functools import lru_cache
import math
import re

from shapely.geometry import LineString, Point, box
from shapely.ops import linemerge, nearest_points, unary_union

from .heavy_maps import heavy_map
from .map_symbols import automatic_position, geometry_analysis, valid_position


# ``canals`` holds the drawn route of each existing canal. Moving it is a
# visual change; the merged coast stays the movement rule.
VISUAL_FIELDS = frozenset({"unit_position", "fleet_position", "coast_positions", "label_position",
                          "label_font_size", "label_rotation", "coast_label_styles", "canals"})


@lru_cache(maxsize=2048)
def shore_lines(path):
    """Read separate SVG shore segments without bridging islands across water."""
    lines = []
    for section in re.split(r"[Mm]", path or ""):
        values = [float(value) for value in re.findall(r"[-+]?(?:\d*\.)?\d+(?:[eE][-+]?\d+)?", section)]
        pairs = list(zip(values[::2], values[1::2]))
        if len(pairs) > 1:
            lines.append(LineString(pairs))
    return unary_union(lines) if lines else None


@lru_cache(maxsize=2048)
def coast_land(shape, shore):
    """Only the actual land parts touching this fleet coast are eligible."""
    if shore is None or shore.is_empty:
        return shape
    parts = [part for part in _polygon_parts(shape)
             if part.boundary.intersection(shore).length > 0]
    return unary_union(parts) if parts else shape


def _inner_near(part, point, inset):
    """The point of ``part.buffer(-inset)`` nearest to ``point``, or None.

    Eroding a whole large region (Holy Roman Empire 1789, North America) cost
    seconds per coast. Only a window around the sample is eroded here, and the
    answer is the exact one: the clipped region lies inside the region, so its
    eroded interior lies inside the true one, and every true interior point
    within ``window - inset`` of the sample is also in the clipped interior.
    A nearer answer than that is therefore the true nearest point. If there is
    none, None tells the caller to erode the whole region as before.
    """
    window = inset * 4
    clipped = part.intersection(box(point.x - window, point.y - window, point.x + window, point.y + window))
    if clipped.is_empty:
        return None
    inner = clipped.buffer(-inset)
    if inner.is_empty:
        return None
    nearest = nearest_points(inner, point)[0]
    return nearest if nearest.distance(point) <= window - inset else None


def _inner_candidates(part, samples, inset):
    """Nearest eroded-interior point for each sample; [] when nothing is left."""
    local = [_inner_near(part, point, inset) for point in samples]
    if all(point is not None for point in local):
        return [(point, index) for index, point in enumerate(local)]
    inner = part.buffer(-inset)
    if inner.is_empty:
        return []
    return [(nearest_points(inner, point)[0], index) for index, point in enumerate(samples)]


@lru_cache(maxsize=2048)
def _shore_coordinates(shape, shore):
    if shore is None or shore.is_empty:
        point = automatic_position(shape)
        return point["x"], point["y"]
    parts = _polygon_parts(shape)
    # Prefer a substantial land part, rather than a tiny decorative island.
    touching = [part for part in parts if part.boundary.intersection(shore).length > 0]
    part = max(touching, key=lambda item: item.area) if touching else min(parts, key=lambda item: item.distance(shore))
    contact = shore.intersection(part.boundary)
    segments = _line_parts(contact)
    if len(segments) > 1:
        # Polygon intersection often splits one shore at every shared vertex.
        # Join consecutive pieces before choosing its middle; never join across
        # water, holes or separate land parts.
        segments = _line_parts(linemerge(segments))
    if not segments:
        # A shore along the water inside a region (home/inner_shores.py) is cut
        # off where the water ends, so its ends are rounded off the border line.
        close = _line_parts(part.boundary.intersection(shore.buffer(1e-5)))
        segments = close if sum(line.length for line in close) > shore.length / 2 else []
    if not segments:
        # A stale or merely point-touching shore is not a real coastline.
        # Keep the marker inside its actual land rather than inventing a path.
        fallback = automatic_position(part)
        return fallback["x"], fallback["y"]
    contact = max(segments, key=lambda item: item.length)
    center = automatic_position(part)
    radius = part.boundary.distance(Point(center["x"], center["y"]))
    # In map coordinates: visible clearance on normal provinces, proportionally
    # smaller on tiny/narrow islands. Eroding the whole polygon also respects
    # holes and its other borders, unlike moving towards a representative point.
    inset = min(14., max(1.5, math.sqrt(part.area) * .065), radius * .45)
    samples = [contact.interpolate(fraction, normalized=True)
               for fraction in (.5, .35, .65, .2, .8)]
    for _ in range(12):
        candidates = _inner_candidates(part, samples, inset)
        if candidates:
            candidates = [(point, index) for point, index in candidates
                          if part.contains(point)]
            if candidates:
                # Prefer the middle of a substantial shore, provided it can
                # actually reach the inset. A thin peninsula must not send its
                # fleet far inland towards an unrelated coast's interior.
                close = [(point, index) for point, index in candidates
                         if point.distance(contact) <= inset * 1.6]
                if close:
                    position, _ = min(close, key=lambda item: item[1])
                    return position.x, position.y
        inset *= .5
    return center["x"], center["y"]


def _polygon_parts(shape):
    if shape.geom_type == "Polygon":
        return [shape]
    return [part for child in getattr(shape, "geoms", ())
            for part in _polygon_parts(child) if not part.is_empty]


def _line_parts(shape):
    if shape.geom_type in {"LineString", "LinearRing"} and shape.length > 0:
        return [shape]
    return [part for child in getattr(shape, "geoms", ())
            for part in _line_parts(child)]


def near_shore(shape, shore):
    x, y = _shore_coordinates(shape, shore)
    return {"x": x, "y": y}


@lru_cache(maxsize=8)
def _sea_geometry(shapes):
    return unary_union(shapes)


def _clear_anchor(shape, props, *, supply_center=False):
    from .water_areas import land_part
    # An amphibious region (21 Dec 2026): the army stands on its land.
    shape = land_part(shape, props)
    manual = props.get("unit_position") or props.get("unit_position_auto")
    if valid_position(shape, manual or {}):
        return deepcopy(manual)
    label = props.get("label_position")
    avoid = []
    if supply_center:
        sc = props.get("sc_position") or props.get("sc_position_auto") or automatic_position(shape)
        if valid_position(shape, sc):
            avoid.append((float(sc["x"]), float(sc["y"])))
    if label and len(label) == 2 and valid_position(shape, {"x": label[0], "y": label[1]}):
        avoid.append(tuple(float(value) for value in label))
    x, y = _army_coordinates(shape, tuple(avoid))
    return {"x": x, "y": y}


@lru_cache(maxsize=2048)
def _army_coordinates(shape, avoid):
    """Keep the thick interior primary; collisions cannot push to a thin edge."""
    center = automatic_position(shape)
    origin = Point(center["x"], center["y"])
    if not avoid:
        return origin.x, origin.y
    part = next((part for part in _polygon_parts(shape) if part.contains(origin)), shape)
    radius = part.boundary.distance(origin)
    # The old .24*bounding-box shift could traverse a long thin projection.
    # Restrict alternatives to 14% of the pole's clearance, retaining at least
    # 85% even with floating-point/tolerance noise, and prefer nearby mass.
    candidates = [origin]
    candidates.extend(Point(origin.x + math.cos(index * math.pi / 6) * radius * .14,
                            origin.y + math.sin(index * math.pi / 6) * radius * .14)
                      for index in range(12))
    centroid = part.centroid
    if centroid.distance(origin) <= radius * .14:
        candidates.append(centroid)
    safe = [point for point in candidates
            if part.contains(point) and part.boundary.distance(point) >= radius * .85]
    position = max(safe or [origin], key=lambda point: (
        min((point.x - x) ** 2 + (point.y - y) ** 2 for x, y in avoid),
        part.boundary.distance(point), -point.distance(part.centroid)))
    return position.x, position.y


def unit_anchor_context(map_rules, geometry, *, analysis=None, coast_display=None, manual=True):
    """Common coordinates for editor, setup, party preview and live game."""
    with heavy_map(geometry):
        return _unit_anchor_context(map_rules, geometry, analysis=analysis, coast_display=coast_display, manual=manual)


def _unit_anchor_context(map_rules, geometry, *, analysis, coast_display, manual):
    from .coast_names import coast_display_context
    analysis = analysis if analysis is not None else geometry_analysis(geometry)
    coasts = coast_display if coast_display is not None else coast_display_context(map_rules, geometry)
    seas = _sea_geometry(tuple(analysis.shapes[region["id"]] for region in map_rules.get("regions", [])
                        if region.get("terrain") == "sea" and region["id"] in analysis.shapes))
    locations, inner = {}, None
    for region in map_rules.get("regions", []):
        base = region["id"]
        shape = analysis.shapes.get(base)
        if shape is None or shape.is_empty:
            continue
        props = analysis.properties.get(base, {})
        if not manual:
            props = {key: value for key, value in props.items() if key not in {
                "unit_position", "fleet_position", "coast_positions", "unit_position_auto", "fleet_position_auto", "coast_positions_auto"}}
        army = _clear_anchor(shape, props, supply_center=bool(region.get("supply_center")))
        shore = shape.boundary.intersection(seas.boundary) if region.get("terrain") == "coast" and not seas.is_empty else None
        if region.get("terrain") == "coast" and (shore is None or shore.length == 0):
            # Its only shore may lie along the water inside an amphibious region.
            if inner is None:
                from .inner_shores import inner_shore_lines
                inner = inner_shore_lines(map_rules, geometry, analysis)
            shore = inner.get(base, shore)
        fleet_point = props.get("fleet_position") or props.get("fleet_position_auto")
        fleet = deepcopy(fleet_point) if valid_position(coast_land(shape, shore), fleet_point or {}) else near_shore(shape, shore) if region.get("terrain") == "coast" else army
        locations[base] = {"id": base, "base": base, "name": region.get("name", base), "terrain": region.get("terrain", "land"),
                           "coast": None, **army, "fleet_x": fleet["x"], "fleet_y": fleet["y"], "path": analysis.svg_paths[base]}
        for code, info in coasts.get(base, {}).items():
            coast_shore = shore_lines(info.get("path"))
            coast_point = props.get("coast_positions", {}).get(code) or props.get("coast_positions_auto", {}).get(code)
            point = deepcopy(coast_point) if valid_position(coast_land(shape, coast_shore), coast_point or {}) else near_shore(shape, coast_shore)
            info.update(point)
            location = base + "/" + code
            name = region.get("name", base)
            if info.get("show_label", True):
                name += " / " + info.get("name", code)
            locations[location] = {"id": location, "base": base, "name": name,
                                   "terrain": "coast", "coast": code, "path": info.get("path", ""), **point}
    from .open_sea import circle_path, open_sea_slots
    terrains = {region["id"]: region.get("terrain", "land") for region in map_rules.get("regions", [])}
    for slots in open_sea_slots(map_rules, geometry, analysis=analysis).values():
        for slot in slots:
            # Each open-area circle is its own space with a fixed anchor.
            terrain = "sea" if slot["kind"] == "sea" else terrains.get(slot["id"], terrains.get(slot["parent"], "land"))
            locations[slot["id"]] = {"id": slot["id"], "base": slot["id"], "name": slot["name"], "terrain": terrain,
                                     "coast": None, "x": slot["x"], "y": slot["y"], "fleet_x": slot["x"], "fleet_y": slot["y"],
                                     "path": circle_path(slot["x"], slot["y"], slot["r"]), "open_sea_parent": slot["parent"],
                                     "open_area_kind": slot["kind"]}
    return locations


def _number(value, minimum, maximum, message):
    if type(value) not in {int, float} or not math.isfinite(value) or not minimum <= value <= maximum:
        raise ValueError(message)
    return float(value)


def apply_visual_change(properties, change, shape, region, coast_display, *, fleet_shape=None, map_size=(0, 0)):
    """Validate a patch before its map draft is saved. None restores automatic."""
    def position(value, allowed=shape):
        if not isinstance(value, dict) or not valid_position(allowed, value):
            raise ValueError(gettext('Plasseringen må ligge inne i riktig region eller kystdel, utenfor sjø og hull.'))
        return {"x": float(value["x"]), "y": float(value["y"])}
    for key in VISUAL_FIELDS & change.keys():
        value = change[key]
        if key == "canals":
            # Never None: a canal's drawing is moved here, not removed.
            from .canal_routes import apply_canal_change
            apply_canal_change(properties, value, shape, map_size=map_size)
            continue
        if region.get("terrain") == "blocked" and key in {"unit_position", "fleet_position", "coast_positions"} and value is not None:
            raise ValueError(gettext('Blokkerte områder har ingen enhets- eller flåteplassering. Regionnavnet kan fortsatt flyttes.'))
        if value is None:
            if key == "label_position" and "sc_position_auto" not in properties:
                properties["sc_position_auto"] = automatic_position(shape, properties.get("label_position"))
            properties.pop(key, None)
            if key == "label_position":
                properties.pop("label_position_manual", None)
            continue
        if key in {"unit_position", "fleet_position"}:
            if key == "fleet_position" and region.get("terrain") == "land":
                raise ValueError(gettext('Innland har ingen flåteplassering.'))
            properties[key] = position(value, fleet_shape if key == "fleet_position" and fleet_shape is not None else shape)
        elif key == "label_position":
            if not isinstance(value, list) or len(value) != 2:
                raise ValueError(gettext('Navneplasseringen må inneholde x og y.'))
            point = position({"x": value[0], "y": value[1]})
            # Labels, SC and units have independent anchors. Preserve the old
            # automatic SC location when the former shared label anchor moves.
            if "sc_position_auto" not in properties:
                properties["sc_position_auto"] = automatic_position(shape, properties.get("label_position"))
            properties.update(label_position=[point["x"], point["y"]], label_position_manual=True)
        elif key in {"label_font_size", "label_rotation"}:
            properties[key] = _number(value, 6 if key == "label_font_size" else -45, 60 if key == "label_font_size" else 45,
                                     gettext('Tekststørrelse må være 6–60 kartpiksler; rotasjon må være mellom −45° og 45°.'))
        elif key in {"coast_positions", "coast_label_styles"}:
            # The editor sends every saved marker. One from a coast that has since
            # been joined with another must not stop the author from moving the rest.
            known, saved = region.get("coasts", []), properties.get(key) or {}
            if not isinstance(value, dict) or any(code not in known and code not in saved for code in value):
                raise ValueError(gettext('Plasseringen viser til en ukjent flåtekyst. Lagre kystvalgene først.'))
            output = {}
            for code, item in value.items():
                if code not in known:
                    continue
                allowed = coast_land(shape, shore_lines(coast_display.get(code, {}).get("path")))
                if key == "coast_positions":
                    output[code] = position(item, allowed)
                else:
                    if not isinstance(item, dict) or set(item) - {"position", "font_size", "rotation"}:
                        raise ValueError(gettext('Ugyldige navnevalg for flåtekysten.'))
                    output[code] = {}
                    if "position" in item:
                        output[code]["position"] = position(item["position"], allowed)
                    if "font_size" in item:
                        output[code]["font_size"] = _number(item["font_size"], 6, 60, gettext('Kystnavnets størrelse må være 6–60 kartpiksler.'))
                    if "rotation" in item:
                        output[code]["rotation"] = _number(item["rotation"], -45, 45, gettext('Kystnavnets rotasjon må være mellom −45° og 45°.'))
            properties[key] = output
