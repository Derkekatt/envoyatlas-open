"""Split one region in two along a line the map author draws.

Only the selected region's own surface is cut. The two pieces cover exactly
the old surface, so neighbours, holes and unassigned faces are untouched.
"""
import json
import math

from django.utils.translation import gettext
from shapely import union_all
from shapely.geometry import LineString, Point
from shapely.ops import split as shapely_split

from .geometry_repair import GeometryRepairError, _polygon_parts

MAX_POINTS = 200
MAX_NAME = 100
# Pieces smaller than this (map pixels²) only come from a line grazing an edge.
MIN_SIDE_AREA = 1.0
MAX_COORDINATE = 1_000_000


def parse_split_line(value):
    """Return the drawn points as floats; reject anything that is not a line."""
    if isinstance(value, str):
        try:
            value = json.loads(value or "[]")
        except ValueError as error:
            raise GeometryRepairError(gettext('Tegn delelinjen på kartet med minst to punkter.')) from error
    if not isinstance(value, list) or len(value) > MAX_POINTS:
        raise GeometryRepairError(gettext('Tegn delelinjen på kartet med minst to punkter.'))
    points = []
    for item in value:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise GeometryRepairError(gettext('Delelinjen har ugyldige punkter. Tøm linjen og tegn den på nytt.'))
        try:
            if any(isinstance(number, bool) for number in item):
                raise ValueError
            x, y = float(item[0]), float(item[1])
        except (TypeError, ValueError) as error:
            raise GeometryRepairError(gettext('Delelinjen har ugyldige punkter. Tøm linjen og tegn den på nytt.')) from error
        if not (math.isfinite(x) and math.isfinite(y)) or abs(x) > MAX_COORDINATE or abs(y) > MAX_COORDINATE:
            raise GeometryRepairError(gettext('Delelinjen har ugyldige punkter. Tøm linjen og tegn den på nytt.'))
        if not points or math.hypot(x - points[-1][0], y - points[-1][1]) > 1e-6:
            points.append((x, y))
    if len(points) < 2:
        raise GeometryRepairError(gettext('Tegn delelinjen på kartet med minst to punkter.'))
    return points


def split_names(operation, base_name):
    """Both names: the author's own, otherwise «<name> del 1» and «<name> del 2»."""
    def automatic(number):
        name = base_name
        while True:
            value = gettext('%(name)s del %(number)s') % {"name": name, "number": number}
            if len(value) <= MAX_NAME or not name:
                return value[:MAX_NAME]
            name = name[:-1].rstrip()
    names = []
    for number in (1, 2):
        name = str(operation.get(f"split_name_{number}", "") or "").strip()
        if len(name) > MAX_NAME:
            raise GeometryRepairError(gettext('Navnene på delene kan ha opptil 100 tegn.'))
        names.append(name or automatic(number))
    if names[0].casefold() == names[1].casefold():
        raise GeometryRepairError(gettext('De to delene må ha forskjellige navn.'))
    return names


def _coordinates(geometry):
    if geometry.is_empty:
        return []
    if hasattr(geometry, "geoms"):
        return [point for part in geometry.geoms for point in _coordinates(part)]
    return list(geometry.coords)


def _extend_end(points, shape, at_start):
    """Carry an end that stops inside the region on to the nearest edge."""
    inner, end = (points[1], points[0]) if at_start else (points[-2], points[-1])
    if not shape.contains(Point(end)):
        return points
    dx, dy = end[0] - inner[0], end[1] - inner[1]
    length = math.hypot(dx, dy)
    if not length:
        return points
    dx, dy = dx / length, dy / length
    minx, miny, maxx, maxy = shape.bounds
    reach = math.hypot(maxx - minx, maxy - miny) + 10
    ray = LineString([end, (end[0] + dx * reach, end[1] + dy * reach)])
    distances = [math.hypot(x - end[0], y - end[1]) for x, y in _coordinates(ray.intersection(shape.boundary))]
    distances = [distance for distance in distances if distance > 1e-9]
    if not distances:
        return points
    # One map pixel beyond the edge, so the cut is certain to go through.
    step = min(distances) + 1.0
    beyond = (end[0] + dx * step, end[1] + dy * step)
    return [beyond, *points] if at_start else [*points, beyond]


def _side(piece, line):
    """+1 or -1 for the side of the drawn line this piece lies on, or None."""
    shared = piece.boundary.intersection(line)
    segments = [part for part in _lines(shared) if part.length > 1e-6]
    if not segments:
        return None
    segment = max(segments, key=lambda part: part.length)
    a = segment.interpolate(.45, normalized=True)
    b = segment.interpolate(.55, normalized=True)
    if line.project(a) > line.project(b):
        a, b = b, a
    tx, ty = b.x - a.x, b.y - a.y
    length = math.hypot(tx, ty)
    if not length:
        return None
    nx, ny = -ty / length, tx / length
    middle = segment.interpolate(.5, normalized=True)
    for distance in (.25, .05, 1.0, 2.5):
        if piece.contains(Point(middle.x + nx * distance, middle.y + ny * distance)):
            return 1
        if piece.contains(Point(middle.x - nx * distance, middle.y - ny * distance)):
            return -1
    return None


def _lines(geometry):
    if geometry.is_empty:
        return []
    if geometry.geom_type == "LineString":
        return [geometry]
    if hasattr(geometry, "geoms"):
        return [line for part in geometry.geoms for line in _lines(part)]
    return []


def split_region_shape(shape, points, keep_point=None):
    """Return (kept piece, new piece) or raise GeometryRepairError.

    The piece with the supply-centre marker keeps the region's ID; without a
    marker, the larger piece does. Separate parts the line does not touch
    follow the nearest piece.
    """
    if shape.is_empty or not shape.is_valid:
        raise GeometryRepairError(gettext('Regionen har ugyldig geometri. Lag en ny forhåndsvisning.'))
    points = _extend_end(_extend_end(list(points), shape, True), shape, False)
    line = LineString(points)
    pieces = [piece for piece in _polygon_parts(shapely_split(shape, line)) if piece.area > 0]
    if len(pieces) < 2:
        raise GeometryRepairError(gettext('Linjen deler ikke regionen. Tegn linjen tvers over regionen, fra kant til kant.'))
    sides = [_side(piece, line) for piece in pieces]
    known = [(piece, side) for piece, side in zip(pieces, sides) if side is not None]
    if not known:
        raise GeometryRepairError(gettext('Linjen deler ikke regionen. Tegn linjen tvers over regionen, fra kant til kant.'))
    groups = {1: [], -1: []}
    for piece, side in zip(pieces, sides):
        if side is None:
            # A separate part the line never touches follows the nearest piece.
            side = min(known, key=lambda item: item[0].distance(piece))[1]
        groups[side].append(piece)
    first, second = union_all(groups[1]) if groups[1] else None, union_all(groups[-1]) if groups[-1] else None
    if first is None or second is None or first.area < MIN_SIDE_AREA or second.area < MIN_SIDE_AREA:
        raise GeometryRepairError(gettext('Linjen deler ikke regionen i to deler. Tegn linjen tvers over regionen, fra kant til kant.'))
    if abs(first.area + second.area - shape.area) > max(.01, shape.area * 1e-6) or not first.is_valid or not second.is_valid:
        raise GeometryRepairError(gettext('Delingen ga ugyldig geometri. Ingen områder er endret. Prøv en litt annen linje.'))
    keep, new = (first, second) if first.area >= second.area else (second, first)
    if keep_point is not None:
        point = Point(keep_point)
        if second.contains(point) and not first.contains(point):
            keep, new = second, first
        elif first.contains(point) and not second.contains(point):
            keep, new = first, second
    return keep, new
