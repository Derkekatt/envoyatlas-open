"""Where a canal is drawn: automatic routes inside a region and checked manual routes.

A canal is scenery. The merged fleet coast is the movement rule, exactly like
Kiel on the classic board; these functions only decide where the blue line
runs over the region's land. Saved canals keep the simple ``M x y L x y``
form that every map view already draws.
"""
import heapq
import math
import re

from django.utils.translation import gettext

MAX_CANAL_POINTS = 40
_TOKEN = re.compile(r"\s*(?:([ML])|([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?))\s*,?")
_SQUARE_ROOT_TWO = math.sqrt(2)


def format_canal_path(points):
    return "M " + " L ".join(f"{x:.2f} {y:.2f}" for x, y in points)


def parse_canal_path(path):
    """Read the saved ``M x y L x y …`` form; any other path is refused."""
    if not isinstance(path, str) or len(path) > 8000:
        raise ValueError(gettext('Kanalen har en ugyldig rute.'))
    tokens, position = [], 0
    while position < len(path.rstrip()):
        match = _TOKEN.match(path, position)
        if not match or match.end() == position:
            raise ValueError(gettext('Kanalen har en ugyldig rute.'))
        tokens.append(match.group(1) or float(match.group(2)))
        position = match.end()
    points = []
    for index in range(0, len(tokens), 3):
        command, *pair = tokens[index:index + 3]
        if command != ("M" if index == 0 else "L") or len(pair) != 2 or any(isinstance(value, str) for value in pair):
            raise ValueError(gettext('Kanalen har en ugyldig rute.'))
        points.append(tuple(pair))
    return points


def canal_tolerance(width, height):
    """How far a canal may reach past its region, so both ends can meet the water."""
    return max(4.0, .012 * max(float(width or 0), float(height or 0)))


def canal_points(item):
    """Points of one canal from the editor: a list of [x, y] or a saved path."""
    if not isinstance(item, dict):
        raise ValueError(gettext('Kanalen har en ugyldig rute.'))
    if "points" in item:
        raw = item["points"]
        if not isinstance(raw, list) or any(not isinstance(point, (list, tuple)) or len(point) != 2 for point in raw):
            raise ValueError(gettext('Kanalen har en ugyldig rute.'))
        points = [tuple(point) for point in raw]
    else:
        points = parse_canal_path(item.get("path"))
    if not 2 <= len(points) <= MAX_CANAL_POINTS:
        raise ValueError(gettext('En kanal må ha fra 2 til %(count)s punkter.') % {"count": MAX_CANAL_POINTS})
    result = []
    for x, y in points:
        if type(x) not in {int, float} or type(y) not in {int, float} or not math.isfinite(x) or not math.isfinite(y):
            raise ValueError(gettext('Kanalen har en ugyldig rute.'))
        result.append((round(float(x), 2), round(float(y), 2)))
    return result


def _saved_points(item):
    try:
        return canal_points(item)
    except ValueError:
        return None


def apply_canal_change(properties, value, shape, *, map_size):
    """Move existing canal drawings; creating or deleting canals happens elsewhere.

    An unchanged canal is kept exactly, even an older drawing that would not
    pass today's check. A moved canal must stay over its region, apart from a
    small margin that lets the ends meet the water.
    """
    from shapely.geometry import LineString
    stored = [item for item in properties.get("canals", []) if isinstance(item, dict)]
    if not isinstance(value, list) or len(value) != len(stored):
        raise ValueError(gettext('Kanaler kan bare flyttes her. En ny kanal lages med «Lag kanal mellom to kyster».'))
    if not stored:
        return
    allowed = None
    result = []
    for number, (old, item) in enumerate(zip(stored, value), start=1):
        points = canal_points(item)
        if points == _saved_points(old):
            result.append(old)
            continue
        if allowed is None:
            allowed = shape.buffer(canal_tolerance(*map_size))
        if len(set(points)) < 2 or not allowed.covers(LineString(points)):
            raise ValueError(gettext('Kanal %(number)s går utenfor regionen. Flytt punktene slik at hele kanalen ligger over regionen, med endene ved kysten.') % {"number": number})
        result.append(dict(old, path=format_canal_path(points)))
    properties["canals"] = result


def _polygons(shape):
    if shape.geom_type == "Polygon":
        return [shape]
    return [part for child in getattr(shape, "geoms", ()) for part in _polygons(child)]


def route_inside(shape, start, end):
    """The shortest route over the region's land between two shore points.

    Straight when that stays inside. Otherwise a grid search finds a route
    through the region and the route is pulled taut, keeping a little room
    from the borders where the region is wide enough. Returns a list of
    ``(x, y)``, or None when the points are on separate land parts.
    """
    from shapely.geometry import LineString
    room = shape.buffer(max(.5, shape.length / 2000))
    points = [(start.x, start.y), (end.x, end.y)]
    if room.covers(LineString(points)):
        return points
    minx, miny, maxx, maxy = room.bounds
    step = max(max(maxx - minx, maxy - miny) / 96, .5)
    for margin in (step * 1.5, 0):
        area = room.buffer(-margin) if margin else room
        if area.is_empty:
            continue
        route = _grid_route(area, room, start, end, step, margin)
        if route:
            return route
    return None


def _grid_route(area, room, start, end, step, margin):
    import numpy as np
    import shapely
    from shapely.geometry import LineString
    from shapely.ops import unary_union
    minx, miny, maxx, maxy = room.bounds
    xs = np.arange(minx + step / 2, maxx, step)
    ys = np.arange(miny + step / 2, maxy, step)
    if not len(xs) or not len(ys):
        return None
    grid_x, grid_y = np.meshgrid(xs, ys)
    shapely.prepare(area)
    shapely.prepare(room)
    free = shapely.contains_xy(area, grid_x, grid_y)
    if not free.any():
        return None
    cells = np.argwhere(free)
    centres_x, centres_y = grid_x[free], grid_y[free]

    def entry(point):
        # The nearest free cell that the shore point reaches over land, never
        # a cell across an inlet that merely lies closer.
        distance = (centres_x - point.x) ** 2 + (centres_y - point.y) ** 2
        for index in np.argsort(distance)[:48]:
            row, column = (int(value) for value in cells[index])
            if room.covers(LineString([(point.x, point.y), (float(grid_x[row, column]), float(grid_y[row, column]))])):
                return row, column
        return None

    first, goal = entry(start), entry(end)
    if first is None or goal is None:
        return None
    rows, columns = free.shape
    moves = [(-1, 0, 1.), (1, 0, 1.), (0, -1, 1.), (0, 1, 1.),
             (-1, -1, _SQUARE_ROOT_TWO), (-1, 1, _SQUARE_ROOT_TWO), (1, -1, _SQUARE_ROOT_TWO), (1, 1, _SQUARE_ROOT_TWO)]
    best, came = {first: 0.}, {}
    queue = [(math.hypot(first[0] - goal[0], first[1] - goal[1]), 0., first)]
    while queue:
        _, cost, cell = heapq.heappop(queue)
        if cell == goal:
            break
        if cost > best.get(cell, math.inf):
            continue
        row, column = cell
        for delta_row, delta_column, weight in moves:
            next_row, next_column = row + delta_row, column + delta_column
            if not (0 <= next_row < rows and 0 <= next_column < columns) or not free[next_row, next_column]:
                continue
            # Diagonal steps never squeeze between two blocked corners.
            if delta_row and delta_column and not (free[row, next_column] and free[next_row, column]):
                continue
            candidate = cost + weight
            if candidate < best.get((next_row, next_column), math.inf):
                best[(next_row, next_column)] = candidate
                came[(next_row, next_column)] = cell
                heapq.heappush(queue, (candidate + math.hypot(next_row - goal[0], next_column - goal[1]), candidate, (next_row, next_column)))
    else:
        return None
    path, cell = [goal], goal
    while cell != first:
        cell = came[cell]
        path.append(cell)
    path.reverse()
    route = [(start.x, start.y)] + [(float(grid_x[row, column]), float(grid_y[row, column])) for row, column in path] + [(end.x, end.y)]
    # Pull the route taut. Near the shore points the canal may use the whole
    # region; elsewhere it keeps the margin from the borders.
    zone = room if not margin else unary_union([area, room.intersection(start.buffer(margin * 3)), room.intersection(end.buffer(margin * 3))])
    shapely.prepare(zone)
    taut, index = [route[0]], 0
    while index < len(route) - 1:
        reach = index + 1
        while reach + 1 < len(route) and zone.covers(LineString([route[index], route[reach + 1]])):
            reach += 1
        taut.append(route[reach])
        index = reach
    return taut


def automatic_canal(shape, first_lines, second_lines):
    """The automatic canal between two shore sections, as saved path text."""
    from shapely.ops import nearest_points, unary_union
    start, end = nearest_points(unary_union(first_lines), unary_union(second_lines))
    route = route_inside(shape, start, end) or [(start.x, start.y), (end.x, end.y)]
    return format_canal_path(_limited(route))


def automatic_route_between(shape, first, second, *, map_size):
    """A fresh automatic route between a canal's current two ends.

    Ends a little out in the water are first joined to the nearest shore, so
    the route itself runs over the region. Raises ValueError if the two ends
    are not on connected land of the region.
    """
    from shapely.geometry import Point
    from shapely.ops import nearest_points
    tolerance = canal_tolerance(*map_size)
    ends = []
    for x, y in (first, second):
        point = Point(x, y)
        if shape.distance(point) > tolerance:
            raise ValueError(gettext('Endene av kanalen må ligge ved regionen. Flytt dem til hver sin kyst først.'))
        ends.append((point, point if shape.covers(point) else nearest_points(shape, point)[0]))
    route = route_inside(shape, ends[0][1], ends[1][1])
    if not route:
        raise ValueError(gettext('Fant ingen rute over regionens land mellom endene. Flytt endene eller tegn ruten selv.'))
    route = [(round(x, 2), round(y, 2)) for x, y in route]
    (start, start_shore), (end, end_shore) = ends
    if end.distance(end_shore) > .01:
        route.append((round(end.x, 2), round(end.y, 2)))
    if start.distance(start_shore) > .01:
        route.insert(0, (round(start.x, 2), round(start.y, 2)))
    route = _limited([point for index, point in enumerate(route) if index == 0 or point != route[index - 1]])
    if len(route) < 2 or route[0] == route[-1]:
        # Both ends on the same spot: there is nothing to draw between them.
        raise ValueError(gettext('Fant ingen rute over regionens land mellom endene. Flytt endene eller tegn ruten selv.'))
    return route


def _limited(route):
    """Never more points than an author may save; a taut route rarely needs many."""
    if len(route) <= MAX_CANAL_POINTS:
        return route
    from shapely.geometry import LineString
    line, tolerance = LineString(route), .5
    while len(line.coords) > MAX_CANAL_POINTS:
        line = LineString(route).simplify(tolerance, preserve_topology=False)
        tolerance *= 1.5
    return [(round(x, 2), round(y, 2)) for x, y in line.coords]
