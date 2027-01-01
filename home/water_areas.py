"""Water drawn inside an amphibious region (21 December 2026).

An amphibious region is one land region that also holds water, like Denmark
with the Danish straits or Constantinople with the Bosporus on the classic
board. Armies and fleets both use it, and its fleet coast is the movement rule.
The water is no region of its own: it is kept as an outline in the region's
geometry properties (``water_areas``), so every map view can still draw the
border between land and water inside the region. Where it lies along a border,
fleets can use it too (home/inner_shores.py).

Seen from the map as a whole, the water is one layer. After every change in
region editing each land region gets the part of that layer that lies inside
it. A split, a moved part or a merge therefore takes the water along without
any special case.
"""
from functools import lru_cache
import re

from shapely import make_valid
from shapely.geometry import GeometryCollection, MultiPolygon, Polygon
from shapely.ops import unary_union

KEY = "water_areas"
# Pieces this small (in map pixels) are noise from re-noding the borders.
MIN_AREA = 1.0
MAX_PATH_LENGTH = 400_000
_NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
_COMMAND = re.compile(r"\s*([MLZmlz])|\s*(" + _NUMBER + r")\s*,?")


def _polygons(shape):
    if shape is None or shape.is_empty:
        return []
    if shape.geom_type == "Polygon":
        return [shape]
    return [part for child in getattr(shape, "geoms", ()) for part in _polygons(child)]


def clean(shape):
    """Only real areas: no lines, points or slivers from re-noding."""
    if shape is None or shape.is_empty:
        return GeometryCollection()
    if not shape.is_valid:
        shape = make_valid(shape)
    parts = [part for part in _polygons(shape) if part.area >= MIN_AREA]
    if not parts:
        return GeometryCollection()
    return parts[0] if len(parts) == 1 else MultiPolygon(parts)


def _number(value):
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return "0" if text in {"-0", ""} else text


def water_path(shape):
    """The saved form: ``M x y L x y … Z`` for every ring, two decimals."""
    commands = []
    for polygon in _polygons(clean(shape)):
        for ring in [polygon.exterior, *polygon.interiors]:
            points = list(ring.coords)[:-1]
            if len(points) < 3:
                continue
            commands.append("M " + _number(points[0][0]) + " " + _number(points[0][1]))
            commands.extend("L " + _number(x) + " " + _number(y) for x, y in points[1:])
            commands.append("Z")
    return " ".join(commands)


@lru_cache(maxsize=512)
def parse_water_path(path):
    """Read a saved outline. Rings are combined even–odd, as the SVG draws them."""
    if not isinstance(path, str) or len(path) > MAX_PATH_LENGTH:
        raise ValueError("water path")
    rings, ring, numbers, position = [], [], [], 0
    command = None

    def flush_numbers():
        if len(numbers) % 2:
            raise ValueError("water path")
        for index in range(0, len(numbers), 2):
            ring.append((numbers[index], numbers[index + 1]))
        numbers.clear()

    text = path.rstrip()
    while position < len(text):
        match = _COMMAND.match(text, position)
        if not match or match.end() == position:
            raise ValueError("water path")
        position = match.end()
        if match.group(1):
            flush_numbers()
            command = match.group(1).upper()
            if command in {"M", "Z"} and ring:
                rings.append(ring)
                ring = []
            continue
        if command not in {"M", "L"}:
            raise ValueError("water path")
        numbers.append(float(match.group(2)))
    flush_numbers()
    if ring:
        rings.append(ring)
    shape = GeometryCollection()
    for points in rings:
        if len(points) < 3:
            continue
        polygon = make_valid(Polygon(points))
        shape = polygon if shape.is_empty else shape.symmetric_difference(polygon)
    return clean(shape)


def water_shape(properties):
    """The water saved on one region, or an empty geometry."""
    items = (properties or {}).get(KEY) or []
    shapes = []
    for item in items if isinstance(items, list) else []:
        try:
            shapes.append(parse_water_path(item.get("path") if isinstance(item, dict) else None))
        except ValueError:
            continue
    return clean(unary_union(shapes)) if shapes else GeometryCollection()


def has_water(properties):
    return bool((properties or {}).get(KEY))


def region_water(shape, properties):
    """The water to draw for a region: never outside the region itself."""
    if shape is None or shape.is_empty or not has_water(properties):
        return GeometryCollection()
    return clean(water_shape(properties).intersection(shape))


def land_part(shape, properties):
    """Where armies, SC markers and names belong in an amphibious region."""
    if shape is None or shape.is_empty or not has_water(properties):
        return shape
    land = clean(shape.difference(water_shape(properties)))
    # A region that is (almost) only water keeps its whole shape.
    return land if not land.is_empty and land.area >= shape.area * .02 else shape


def display_paths(shape, properties):
    """List of SVG paths for every map view (one path, or none)."""
    water = region_water(shape, properties)
    path = water_path(water) if not water.is_empty else ""
    return [path] if path else []


def map_water(topology):
    """The whole map's water layer, from every region's saved water."""
    shapes = []
    for geometry in topology.get("objects", {}).get("regions", {}).get("geometries", []):
        properties = geometry.get("properties", {})
        if has_water(properties):
            shapes.append(water_shape(properties))
    return clean(unary_union(shapes)) if shapes else GeometryCollection()


def settle(topology, regions, shapes, water):
    """Give every land region the part of the water layer inside it.

    ``regions`` is the map's region list (terrain decides), ``shapes`` the
    final region shapes. Sea and blocked regions never keep water: a strait
    merged back into the sea is just sea again.
    """
    from .terrain import region_settings
    land_ids = {region["id"] for region in regions if region_settings(region)[0] == "land"}
    for geometry in topology.get("objects", {}).get("regions", {}).get("geometries", []):
        properties = geometry.setdefault("properties", {})
        region_id = geometry.get("id")
        shape = shapes.get(region_id)
        inside = GeometryCollection()
        if (water is not None and not water.is_empty and region_id in land_ids and shape is not None
                and not shape.is_empty and shape.intersects(water)):
            inside = clean(water.intersection(shape))
        path = water_path(inside) if not inside.is_empty else ""
        if path:
            properties[KEY] = [{"path": path}]
            label = properties.get("label_position")
            if not properties.get("label_position_manual") or not (isinstance(label, (list, tuple)) and len(label) == 2):
                # The automatic name goes on the land, not in the strait.
                from .geometry_repair import interior_position
                properties["label_position"] = interior_position(land_part(shape, properties))
                properties.pop("label_position_manual", None)
        else:
            properties.pop(KEY, None)
    return topology
