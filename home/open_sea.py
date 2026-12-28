"""Open areas: one large sea or land area that holds several separate spaces.

The author marks a sea region as *open sea* or a land region as *open land*
and chooses how many small numbered circles it holds. Each circle is its own
province for the rule engine, so several units can stand in the same area.
Every circle borders exactly the regions (and named/unnamed coasts) that border
the area itself, so a unit next to the area may enter any free circle and leave
from a circle to any of those neighbours. Circles are not adjacent to each
other, and the area itself is only scenery: it keeps its colour but has no
movement connections.

Open sea circles are sea spaces for fleets. Open land circles copy the land
region's terrain: armies always, fleets too when the land region has a single
coast. A land region with several named coasts cannot be open land, because a
circle cannot hold the separate coasts.

Geometry is never changed. Circle positions are derived from the region shape
(or frozen in a snapshot), so existing map versions, setups and parties keep
their own rules. The circles are placed as one compact numbered cluster in the
middle of the area.
"""
from copy import deepcopy
from functools import lru_cache
import math
import re

from django.utils.translation import gettext

MIN_SLOTS = 2
MAX_SLOTS = 12
SEA = "sea"
LAND = "land"
SEPARATORS = {SEA: "--os", LAND: "--ol"}
# Kept for older imports: the open-sea separator.
SLOT_SEPARATOR = SEPARATORS[SEA]
CONFIG_KEYS = {SEA: "open_sea", LAND: "open_land"}
EXPORT_KEYS = {SEA: "open_seas", LAND: "open_lands"}
_SLOT_PATTERN = re.compile(r"^(?P<parent>.+)--o(?P<kind>[sl])(?P<number>[1-9]\d*)$")
_PATTERN_KINDS = {"s": SEA, "l": LAND}
# Circle size relative to the larger map side; units are drawn at about the
# same size, so neighbouring circles keep their units apart.
RADIUS_DIVISOR = 56
SPACING = 2.35


def slot_id(parent_id, index, kind=SEA):
    return f"{parent_id}{SEPARATORS[kind]}{index}"


def slot_number(location):
    """The circle number of a slot location, or None for any other location."""
    match = _SLOT_PATTERN.match(str(location or ""))
    return int(match["number"]) if match else None


def _count(value):
    count = value.get("slots") if isinstance(value, dict) else None
    return count if type(count) is int and MIN_SLOTS <= count <= MAX_SLOTS else 0


def configured_area(region):
    """(kind, circles) chosen in the editor, or (None, 0) for an ordinary region."""
    terrain = region.get("terrain")
    if terrain == "sea" and _count(region.get("open_sea")):
        return SEA, _count(region["open_sea"])
    if terrain in {"land", "coast"} and _count(region.get("open_land")):
        return LAND, _count(region["open_land"])
    return None, 0


def configured_slots(region):
    """Number of circles chosen in the editor, or 0 for an ordinary region."""
    return configured_area(region)[1]


def validate_open_area(value, kind, region_kind):
    """Editor input: None/0 removes the option; otherwise 2–12 circles."""
    if value in (None, 0, False):
        return None
    if type(value) is not int or not MIN_SLOTS <= value <= MAX_SLOTS:
        if kind == LAND:
            raise ValueError(gettext('Et åpent landområde må ha mellom %(minimum)s og %(maximum)s sirkler.') % {"minimum": MIN_SLOTS, "maximum": MAX_SLOTS})
        raise ValueError(gettext('Et åpent hav må ha mellom %(minimum)s og %(maximum)s sirkler.') % {"minimum": MIN_SLOTS, "maximum": MAX_SLOTS})
    if kind == SEA and region_kind != "sea":
        raise ValueError(gettext('Bare sjøregioner kan være åpent hav.'))
    if kind == LAND and region_kind not in {"land", "coast"}:
        raise ValueError(gettext('Bare landregioner kan være åpent land.'))
    return {"slots": value}


def validate_open_sea(value, terrain):
    return validate_open_area(value, SEA, terrain)


def _found(rules):
    """{parent_id: (kind, [slot ids])} for editor data or an exported rule snapshot."""
    exported = [(kind, rules.get(key)) for kind, key in EXPORT_KEYS.items()]
    if any(isinstance(value, dict) for _, value in exported):
        return {parent: (kind, list(slots)) for kind, value in exported if isinstance(value, dict)
                for parent, slots in value.items() if isinstance(slots, list)}
    regions = rules.get("regions", [])
    result = {}
    if any("--o" in str(region.get("id", "")) for region in regions):
        # An exported region list without its top-level metadata.
        ids = {region.get("id") for region in regions}
        numbered = {}
        for region in regions:
            match = _SLOT_PATTERN.match(str(region.get("id", "")))
            if match and match["parent"] in ids:
                key = (match["parent"], _PATTERN_KINDS[match["kind"]])
                numbered.setdefault(key, []).append((int(match["number"]), region["id"]))
        result = {parent: (kind, [item for _, item in sorted(items)]) for (parent, kind), items in numbered.items()}
    for region in regions:
        kind, count = configured_area(region)
        if region.get("id") not in result and count:
            result[region["id"]] = (kind, [slot_id(region["id"], index, kind) for index in range(1, count + 1)])
    return result


def parents(rules):
    """{parent_id: [slot ids]} for open seas and open land areas."""
    return {parent: slots for parent, (_, slots) in _found(rules).items()}


def kinds(rules):
    """{parent_id: "sea" | "land"}."""
    return {parent: kind for parent, (kind, _) in _found(rules).items()}


def slot_ids(rules):
    return {slot for slots in parents(rules).values() for slot in slots}


def _row_counts(count):
    """Rows for a compact cluster, widest rows in the middle (2 → 2, 7 → 2-3-2)."""
    rows = max(1, round(math.sqrt(count)))
    base, extra = divmod(count, rows)
    counts = [base] * rows
    middle = (rows - 1) / 2
    for index in sorted(range(rows), key=lambda row: (abs(row - middle), row))[:extra]:
        counts[index] += 1
    return counts


def _pattern(count, step, transpose=False):
    """Relative circle centres of a honeycomb-like cluster around (0, 0)."""
    counts = _row_counts(count)
    row_step = step * .9
    points = []
    for row, items in enumerate(counts):
        y = (row - (len(counts) - 1) / 2) * row_step
        for column in range(items):
            x = (column - (items - 1) / 2) * step
            points.append((y, x) if transpose else (x, y))
    return points


def _fits(safe, center, offsets):
    import shapely
    import numpy
    xs = numpy.array([center[0] + dx for dx, _ in offsets])
    ys = numpy.array([center[1] + dy for _, dy in offsets])
    return bool(shapely.contains_xy(safe, xs, ys).all())


def _cluster(part, count, radius):
    """Place one compact cluster as near the middle of ``part`` as possible."""
    from shapely.ops import polylabel
    safe = part.buffer(-radius * 1.12)
    if safe.is_empty:
        return None
    # The visual middle: the centre of mass when it lies well inside the
    # area, otherwise the point farthest from every edge (rings, bays, arcs).
    pole = polylabel(part, tolerance=max(.5, math.sqrt(part.area) / 200))
    centroid = part.centroid
    middle = centroid if part.contains(centroid) and part.boundary.distance(centroid) >= part.boundary.distance(pole) * .6 else pole
    step = radius * SPACING
    patterns = [_pattern(count, step), _pattern(count, step, transpose=True)]
    # Search outward from the visual middle until the whole cluster fits.
    search = max(step / 2, 1.0)
    left, top, right, bottom = part.bounds
    reach = max(right - left, bottom - top)
    rings = int(reach / search) + 1
    for ring in range(min(rings, 60)):
        offsets = [(0, 0)] if ring == 0 else [
            (ring * search * math.cos(angle), ring * search * math.sin(angle))
            for angle in (index * 2 * math.pi / (8 * ring) for index in range(8 * ring))]
        for dx, dy in offsets:
            center = (middle.x + dx, middle.y + dy)
            for pattern in patterns:
                if _fits(safe, center, pattern):
                    return [(center[0] + x, center[1] + y) for x, y in pattern]
    return None


def _spread(shape, count, radius):
    """Last resort for very thin areas: circles at separate inner points."""
    import numpy
    import shapely
    from shapely.ops import polylabel
    inner = shape.buffer(-radius * 1.1)
    if inner.is_empty:
        inner = shape
    parts = [part for part in (inner.geoms if inner.geom_type == "MultiPolygon" else [inner])
             if part.geom_type == "Polygon" and not part.is_empty]
    largest = max(parts, key=lambda part: part.area)
    first = polylabel(largest, tolerance=max(.5, math.sqrt(largest.area) / 100))
    left, top, right, bottom = inner.bounds
    step = max(radius * .6, math.sqrt(max(inner.area, 1) / 900))
    xs, ys = numpy.meshgrid(numpy.arange(left, right + step, step), numpy.arange(top, bottom + step, step))
    xs, ys = xs.ravel(), ys.ravel()
    inside = shapely.contains_xy(inner, xs, ys)
    candidates = numpy.column_stack((xs[inside], ys[inside]))
    chosen = [(first.x, first.y)]
    if len(candidates):
        # Nearest free points to the middle keep even this fallback grouped.
        distance = numpy.hypot(candidates[:, 0] - first.x, candidates[:, 1] - first.y)
        order = numpy.argsort(distance)
        for index in order:
            point = (float(candidates[index, 0]), float(candidates[index, 1]))
            if all(math.dist(point, other) >= radius * 2.2 for other in chosen):
                chosen.append(point)
            if len(chosen) == count:
                break
    while len(chosen) < count:
        x, y = chosen[-1]
        chosen.append((x + radius * 2.2, y))
    return chosen


@lru_cache(maxsize=512)
def _layout(shape, count, size):
    """A compact numbered cluster of ``count`` circles in the middle of the area."""
    parts = [part for part in (shape.geoms if shape.geom_type == "MultiPolygon" else [shape])
             if part.geom_type == "Polygon" and not part.is_empty]
    largest = max(parts, key=lambda part: part.area)
    radius = max(2.0, size / RADIUS_DIVISOR)
    # Never more than a fraction of the area itself, so small areas keep room.
    radius = min(radius, max(1.0, math.sqrt(largest.area / (count * 9))))
    chosen = None
    for _ in range(10):
        chosen = _cluster(largest, count, radius)
        if chosen:
            break
        radius *= .8
    if not chosen:
        radius = max(1.0, radius)
        chosen = _spread(shape, count, radius)
        gap = min((math.dist(a, b) for index, a in enumerate(chosen) for b in chosen[index + 1:]), default=radius * 3)
        radius = max(.5, min(radius, gap / 2.3))
    # Number in reading order (top to bottom, left to right).
    ordered = sorted(chosen, key=lambda point: (round(point[1] / (radius * 1.2)), point[0]))
    return tuple((round(x, 2), round(y, 2), round(radius, 2)) for x, y in ordered)


def open_sea_slots(rules, geometry, *, analysis=None):
    """{parent_id: [{id, name, index, kind, x, y, r}]} for drawing and unit anchors."""
    found = _found(rules)
    if not found:
        return {}
    frozen = geometry.get("open_sea_layout", {}) if isinstance(geometry, dict) else {}
    names = {region["id"]: region.get("name") or region["id"] for region in rules.get("regions", [])}
    size = max(float(geometry.get("width", 1) or 1), float(geometry.get("height", 1) or 1))
    result = {}
    for parent, (kind, slots) in found.items():
        layout = frozen.get(parent)
        if not (isinstance(layout, list) and len(layout) == len(slots)):
            if analysis is None:
                from .map_symbols import geometry_analysis
                analysis = geometry_analysis(geometry)
            shape = analysis.shapes.get(parent)
            if shape is None or shape.is_empty:
                continue
            layout = [{"x": x, "y": y, "r": r} for x, y, r in _layout(shape, len(slots), size)]
        result[parent] = [{"id": slot, "parent": parent, "index": index, "kind": kind,
                           "name": f"{names.get(parent, parent)} {index}",
                           "x": float(point["x"]), "y": float(point["y"]), "r": float(point["r"])}
                          for index, (slot, point) in enumerate(zip(slots, layout), 1)]
    return result


open_area_slots = open_sea_slots


def cluster_zone(slots):
    """Bounding disc of one cluster plus a margin, used to keep the name apart."""
    if not slots:
        return None
    from shapely.geometry import Point
    from shapely.ops import unary_union
    return unary_union([Point(slot["x"], slot["y"]).buffer(slot["r"] * 1.6, 12) for slot in slots]).convex_hull


def frozen_layout(rules, geometry, *, analysis=None):
    """Positions to store in a visual snapshot, so later code changes never move them."""
    return {parent: [{"x": slot["x"], "y": slot["y"], "r": slot["r"]} for slot in slots]
            for parent, slots in open_sea_slots(rules, geometry, analysis=analysis).items()}


def circle_path(x, y, r):
    return (f"M {x - r:.2f} {y:.2f} A {r:.2f} {r:.2f} 0 1 0 {x + r:.2f} {y:.2f} "
            f"A {r:.2f} {r:.2f} 0 1 0 {x - r:.2f} {y:.2f} Z")


def expand_for_export(data):
    """Return rule data where each open area is replaced by its circles.

    The area region stays visible without connections. Each circle gets every
    connection the area had (only fleet connections for an open sea); circles
    do not touch each other.
    """
    if any(isinstance(data.get(key), dict) for key in EXPORT_KEYS.values()):
        # Already an exported rule snapshot: its circles exist as regions.
        return data, parents(data)
    found = _found(data)
    if not found:
        return data, {}
    data = deepcopy(data)
    existing = {region.get("id") for region in data.get("regions", [])}
    for parent, (_, slots) in found.items():
        clash = existing & set(slots)
        if clash:
            raise ValueError(gettext('Region-ID-en %(region_id)s er reservert for sirklene i et åpent område. Gi regionen en annen ID.') % {"region_id": sorted(clash)[0]})
    regions = []
    for region in data.get("regions", []):
        regions.append(region)
        kind, slots = found.get(region.get("id"), (None, None))
        if not slots:
            continue
        name = region.get("name") or region["id"]
        if kind == LAND and region.get("coasts"):
            raise ValueError(gettext('«%(name)s» er et åpent landområde med flere separate kyster. Slå sammen kystene til én, eller velg vanlig land.') % {"name": name})
        region["supply_center"] = False
        terrain = "sea" if kind == SEA else region.get("terrain", "land")
        for index, slot in enumerate(slots, 1):
            regions.append({"id": slot, "name": f"{name} {index}", "terrain": terrain, "supply_center": False})
    data["regions"] = regions
    seas = {parent for parent, (kind, _) in found.items() if kind == SEA}

    def endpoints(location):
        base = location.split("/")[0]
        return found[base][1] if base == location and base in found else [location]

    merged = {}
    for edge in data.get("connections", []):
        touches_sea = {edge.get("from"), edge.get("to")} & seas
        modes = [mode for mode in edge.get("modes", []) if mode == "fleet" or not touches_sea]
        if not modes:
            continue
        for source in endpoints(edge["from"]):
            for target in endpoints(edge["to"]):
                if source == target:
                    continue
                key = tuple(sorted((source, target)))
                if key not in merged:
                    merged[key] = {"from": source, "to": target, "modes": []}
                merged[key]["modes"].extend(mode for mode in modes if mode not in merged[key]["modes"])
    data["connections"] = [item for item in merged.values() if item["modes"]]
    for kind, key in EXPORT_KEYS.items():
        selected = {parent: slots for parent, (item_kind, slots) in found.items() if item_kind == kind}
        if selected:
            data[key] = selected
    return data, parents(data)


def export_metadata(data):
    """The display-only metadata keys of an exported rule set."""
    return {key: deepcopy(data[key]) for key in EXPORT_KEYS.values() if isinstance(data.get(key), dict)}


def engine_board(board):
    """Only the fields the strict Go adapter accepts."""
    if not any(key in board for key in EXPORT_KEYS.values()):
        return board
    return {key: value for key, value in board.items() if key not in EXPORT_KEYS.values()}
