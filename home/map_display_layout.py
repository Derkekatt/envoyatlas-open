"""Where the game views draw units, supply centres and names, so they do not
cover each other while staying in a sensible place inside their province.

Display only (game, spectators and map previews). Saved map data, locked map
versions and every position the map author placed by hand stay as they are.

- Units keep their anchors: an army in the thick middle of the province, a
  fleet by its coast. Orders and arrows start and end at the same points.
- A supply centre the author did not place by hand moves out from under the
  units: beside the army (below to the right when there is room), inside the
  province and clear of the fleet points.
- The name is fitted into what is left of the province (map_symbols).

Sizes are natural sizes in map units, taken from a typical province of this
map. The browser scales them with the zoom, within readable screen limits
(map-labels.js), so symbols grow when zooming in and shrink when zooming out.
"""
import math
import statistics
from functools import lru_cache

from shapely.geometry import Point

from .map_symbols import _interior_coordinates

# Shares of a typical province's inner radius (the largest circle inside it).
UNIT_SHARE = .95
SC_SHARE = .42      # of the unit diameter
LABEL_SHARE = .62   # natural font size, of the unit diameter
GAP_SHARE = .18     # free space around a unit, of the unit diameter
# The whole map is usually seen about this many CSS pixels across. There the
# browser's smallest sizes (16 px units, 8 px supply centres) can be larger
# than the natural sizes, so the layout keeps room for them as well.
OVERVIEW_PIXELS = 800
UNIT_MIN_PIXELS, SC_MIN_PIXELS = 16, 8
# Down-right first, then the other directions (SVG y grows downwards).
DIRECTIONS = (45, 0, 90, 135, -45, 180, -90, -135, 22.5, 67.5, 112.5, 157.5, -22.5, -67.5, -112.5, -157.5)
# The mirror image, up-left first: where an army goes beside a supply centre.
UNIT_DIRECTIONS = tuple((degrees + 360) % 360 - 180 for degrees in DIRECTIONS)


@lru_cache(maxsize=4096)
def _clearance(shape):
    x, y = _interior_coordinates(shape)
    return shape.boundary.distance(Point(x, y))


def symbol_sizes(analysis, regions, *, width=None, height=None):
    """Natural diameters in map units: unit, supply centre, name and gap.

    ``layout_unit`` and ``layout_sc`` are the sizes the layout keeps room for:
    the natural size, or the smallest screen size seen on the whole map.
    """
    values = []
    for region in regions:
        if region.get("terrain") not in {"land", "coast"}:
            continue
        shape = analysis.shapes.get(region["id"])
        if shape is not None and not shape.is_empty:
            values.append(_clearance(shape))
    typical = statistics.median(values) if values else 20.
    unit = max(1., typical * UNIT_SHARE)
    overview = max(float(width or 0), float(height or 0)) / OVERVIEW_PIXELS
    return {"unit": round(unit, 2), "sc": round(unit * SC_SHARE, 2),
            "label": round(unit * LABEL_SHARE, 2), "gap": round(unit * GAP_SHARE, 2),
            "layout_unit": round(max(unit, UNIT_MIN_PIXELS * overview), 2),
            "layout_sc": round(max(unit * SC_SHARE, SC_MIN_PIXELS * overview), 2)}


@lru_cache(maxsize=4096)
def supply_centre_point(shape, preferred, obstacles, radius):
    """A point for a supply centre of ``radius`` that keeps clear of ``obstacles``.

    ``obstacles`` are (x, y, r) circles, the army first. The centre goes right
    beside the army, on the first free point of rings around it (down-right
    first): unit and centre then form one group, and the name gets the rest
    of the province instead of a space cut in two. Next comes the preferred
    point if it is free; in a province too small for both, the point with the
    least overlap, nearest the army, inside the province.
    """
    if not obstacles:
        return preferred

    def inside(point, room):
        return shape.contains(point) and shape.boundary.distance(point) >= room

    def free(point):
        return all(math.hypot(point.x - x, point.y - y) >= r + radius for x, y, r in obstacles)

    origin = Point(preferred)
    ax, ay, ar = obstacles[0]
    rings = []
    for step in (1., 1.3, 1.7, 2.3, 3.):
        distance = (ar + radius) * step + .01
        for degrees in DIRECTIONS:
            angle = math.radians(degrees)
            rings.append(Point(ax + math.cos(angle) * distance, ay + math.sin(angle) * distance))
    for point in rings:
        if inside(point, radius * 1.1) and free(point):
            return round(point.x, 2), round(point.y, 2)
    if inside(origin, radius) and free(origin):
        return preferred
    left, top, right, bottom = shape.bounds
    step = max(radius * .8, max(right - left, bottom - top) / 16)
    grid = [Point(left + step * (i + .5), top + step * (j + .5))
            for i in range(int((right - left) / step) + 1) for j in range(int((bottom - top) / step) + 1)]
    army = Point(ax, ay)
    best, score = None, None
    for point in rings + grid:
        if not inside(point, radius * .8):
            continue
        gap = min(math.hypot(point.x - x, point.y - y) - r - radius for x, y, r in obstacles)
        value = (min(gap, 0.), -point.distance(army))
        if score is None or value > score:
            best, score = point, value
    return (round(best.x, 2), round(best.y, 2)) if best is not None else preferred


@lru_cache(maxsize=4096)
def army_point(shape, army, sc, radius, sc_room):
    """Move an automatic army anchor off a supply centre placed by hand.

    Imported maps usually have every supply centre at its city, where the
    army anchor also wants to be. The army then goes beside the centre: on
    rings around it, up-left first (the mirror of where an automatic centre
    goes), where most of the unit fits inside the province. Unchanged when it
    is already clear, or when the province has no room for that.
    """
    ax, ay = army
    sx, sy = sc
    need = radius + sc_room
    if math.hypot(ax - sx, ay - sy) >= need:
        return army
    for step in (1., 1.25, 1.6, 2.1):
        # A hundredth extra, so rounding to two decimals stays clear.
        distance = need * step + .01
        for degrees in UNIT_DIRECTIONS:
            angle = math.radians(degrees)
            point = Point(sx + math.cos(angle) * distance, sy + math.sin(angle) * distance)
            if shape.contains(point) and shape.boundary.distance(point) >= radius * .8:
                return round(point.x, 2), round(point.y, 2)
    return army


@lru_cache(maxsize=4096)
def fleet_point(shape, fleet, sc, radius, sc_room):
    """Move an automatic fleet anchor off a supply centre placed by hand.

    The fleet stays as close as possible to where it was, by its coast: the
    nearest point around the centre where it is clear of it and still mostly
    inside the province.
    """
    fx, fy = fleet
    sx, sy = sc
    need = radius + sc_room
    if math.hypot(fx - sx, fy - sy) >= need:
        return fleet
    best = None
    for step in (1., 1.25, 1.6):
        distance = need * step + .01
        for degrees in range(0, 360, 15):
            angle = math.radians(degrees)
            point = Point(sx + math.cos(angle) * distance, sy + math.sin(angle) * distance)
            if shape.contains(point) and shape.boundary.distance(point) >= radius * .45:
                gap = math.hypot(point.x - fx, point.y - fy)
                if best is None or gap < best[0]:
                    best = (gap, point)
        if best is not None:
            return round(best[1].x, 2), round(best[1].y, 2)
    return fleet


def display_anchor_context(map_rules, geometry, *, analysis=None, coast_display=None):
    """Unit anchors for the game views: map_layout.unit_anchor_context, with
    automatic armies moved off supply centres placed by hand.

    An army placed by hand in the map editor never moves. Fleets stay by
    their coast. Every game view uses these anchors for units and orders.
    """
    from .map_layout import unit_anchor_context
    from .map_symbols import geometry_analysis, symbol_context, valid_position
    analysis = analysis if analysis is not None else geometry_analysis(geometry)
    regions = map_rules.get("regions", [])
    anchors = unit_anchor_context(map_rules, geometry, analysis=analysis, coast_display=coast_display)
    symbols = symbol_context(geometry, regions, analysis=analysis)
    sizes = symbol_sizes(analysis, regions, width=geometry.get("width"), height=geometry.get("height"))
    radius = round(sizes["layout_unit"] / 2, 2)
    sc_room = round(sizes["layout_sc"] / 2 + sizes["gap"], 2)
    result = dict(anchors)
    for region in regions:
        region_id = region["id"]
        info, anchor, shape = symbols.get(region_id), anchors.get(region_id), analysis.shapes.get(region_id)
        if not (region.get("supply_center") and info and info.get("sc_manual") and anchor and shape is not None and not shape.is_empty):
            continue
        properties = analysis.properties.get(region_id, {})
        sc = (round(float(info["sc_x"]), 2), round(float(info["sc_y"]), 2))
        moved = dict(anchor)
        if not valid_position(shape, properties.get("unit_position") or {}):
            old = (round(float(anchor["x"]), 2), round(float(anchor["y"]), 2))
            new = army_point(shape, old, sc, radius, sc_room)
            if new != old:
                moved.update(x=new[0], y=new[1])
                if region.get("terrain") != "coast":
                    moved.update(fleet_x=new[0], fleet_y=new[1])
        if region.get("terrain") == "coast" and "fleet_x" in anchor and not valid_position(shape, properties.get("fleet_position") or {}):
            old = (round(float(anchor["fleet_x"]), 2), round(float(anchor["fleet_y"]), 2))
            new = fleet_point(shape, old, sc, radius, sc_room)
            if new != old:
                moved.update(fleet_x=new[0], fleet_y=new[1])
        if moved != anchor:
            result[region_id] = moved
    return result


def display_positions(regions, analysis, symbols, anchors, *, width=None, height=None):
    """Per province: the supply centre to draw and the circles a name avoids.

    Returns ``(sizes, layout)`` where ``layout[id] = {"sc": (x, y) or None,
    "obstacles": ((x, y, r), ...)}``. ``symbols`` comes from
    map_symbols.symbol_context and ``anchors`` from map_layout.unit_anchor_context.
    """
    sizes = symbol_sizes(analysis, regions, width=width, height=height)
    unit_room = sizes["layout_unit"] / 2 + sizes["gap"]
    sc_radius = sizes["layout_sc"] / 2
    coast_points = {}
    for key, anchor in anchors.items():
        if "/" in key and anchor.get("base"):
            coast_points.setdefault(anchor["base"], []).append((float(anchor["x"]), float(anchor["y"])))
    layout = {}
    for region in regions:
        region_id = region["id"]
        shape = analysis.shapes.get(region_id)
        anchor = anchors.get(region_id)
        if shape is None or shape.is_empty or not anchor:
            continue
        points = [(float(anchor["x"]), float(anchor["y"]))]
        if region.get("terrain") == "coast":
            points.append((float(anchor.get("fleet_x", anchor["x"])), float(anchor.get("fleet_y", anchor["y"]))))
        points.extend(coast_points.get(region_id, []))
        unique = []
        for x, y in points:
            if all(math.hypot(x - other_x, y - other_y) > unit_room * .5 for other_x, other_y in unique):
                unique.append((x, y))
        obstacles = tuple((round(x, 2), round(y, 2), round(unit_room, 2)) for x, y in unique)
        sc = None
        info = symbols.get(region_id)
        if region.get("supply_center") and info:
            if info.get("sc_manual"):
                sc = (float(info["sc_x"]), float(info["sc_y"]))
            else:
                sc = supply_centre_point(shape, (round(float(info["sc_default_x"]), 2), round(float(info["sc_default_y"]), 2)),
                                         obstacles, round(sc_radius, 2))
            obstacles += ((round(sc[0], 2), round(sc[1], 2), round(sc_radius + sizes["gap"], 2)),)
        layout[region_id] = {"sc": sc, "obstacles": obstacles}
    return sizes, layout
