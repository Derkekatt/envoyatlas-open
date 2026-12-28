"""Topology-preserving simplified map previews for maps of any size.

Imported maps store every border segment as its own TopoJSON arc. Simplifying
arcs one by one therefore does nothing, while simplifying each region alone
opens hairline gaps between neighbours. Here shared borders are first joined
into chains between junctions; each chain is simplified once and reused by both
neighbouring regions, so the thumbnail stays gap-free.
"""
from collections import defaultdict

from shapely.geometry import LineString


# Detail relative to the larger map side. 600 keeps coastlines recognisable in
# a zoomable preview while large maps shrink to a small, bounded payload.
DETAIL = 600
THUMBNAIL_VERSION = 2


def _decode_arc(arc):
    x = y = 0
    points = []
    for delta_x, delta_y in arc:
        x += delta_x
        y += delta_y
        points.append((x, y))
    return points


def _number(value):
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


def _ring_references(geometry):
    polygons = geometry.get("arcs", []) if geometry.get("type") == "MultiPolygon" else [geometry.get("arcs", [])]
    for polygon in polygons:
        for ring in polygon:
            yield ring


def _simplify(points, tolerance, closed):
    if len(points) <= 2:
        return list(points)
    simplified = list(LineString(points).simplify(tolerance, preserve_topology=False).coords)
    if closed and len(simplified) < 4:
        # A small island would vanish; keep a few evenly spaced original points.
        step = max(1, (len(points) - 1) // 6)
        simplified = list(points[:-1:step]) + [points[0]]
    return [(float(x), float(y)) for x, y in simplified]


def simplified_topology_paths(topology, *, detail=DETAIL):
    """Return ({region_id: svg path}, unique border path) for a TopoJSON map."""
    width, height = float(topology.get("width", 1) or 1), float(topology.get("height", 1) or 1)
    tolerance = max(width, height) / detail
    transform = topology.get("transform", {})
    scale_x, scale_y = transform.get("scale", [1, 1])
    shift_x, shift_y = transform.get("translate", [0, 0])
    arcs = [[(x * scale_x + shift_x, y * scale_y + shift_y) for x, y in _decode_arc(arc)]
            for arc in topology.get("arcs", [])]
    geometries = topology.get("objects", {}).get("regions", {}).get("geometries", [])
    users = [set() for _ in arcs]
    for geometry in geometries:
        for ring in _ring_references(geometry):
            for reference in ring:
                index = reference if reference >= 0 else ~reference
                if 0 <= index < len(arcs):
                    users[index].add(geometry.get("id"))
    incident = defaultdict(list)
    for index, points in enumerate(arcs):
        if points:
            incident[points[0]].append(index)
            incident[points[-1]].append(index)

    def junction(point):
        found = incident.get(point, ())
        return len(found) != 2 or users[found[0]] != users[found[1]]

    chains = {}
    borders = []

    def chain_points(indices, points, closed):
        key = tuple(sorted(indices))
        stored = chains.get(key)
        if stored is None:
            stored = _simplify(points, tolerance, closed)
            chains[key] = stored
            borders.append(stored)
        if stored and points and stored[0] != points[0]:
            return list(reversed(stored))
        return stored

    paths = {}
    for geometry in geometries:
        commands = []
        for ring in _ring_references(geometry):
            oriented = []
            for reference in ring:
                index = reference if reference >= 0 else ~reference
                if not 0 <= index < len(arcs) or not arcs[index]:
                    continue
                points = arcs[index] if reference >= 0 else list(reversed(arcs[index]))
                oriented.append((index, points))
            if not oriented:
                continue
            start = next((position for position, (_, points) in enumerate(oriented) if junction(points[0])), None)
            ring_points = []
            if start is None:
                points = []
                for _, part in oriented:
                    points.extend(part[1:] if points and part and points[-1] == part[0] else part)
                ring_points = chain_points([index for index, _ in oriented], points, True)
            else:
                ordered = oriented[start:] + oriented[:start]
                indices, points = [], []
                for position, (index, part) in enumerate(ordered):
                    indices.append(index)
                    points.extend(part[1:] if points and points[-1] == part[0] else part)
                    last = position == len(ordered) - 1
                    if last or junction(part[-1]):
                        piece = chain_points(indices, points, points[0] == points[-1] and len(indices) == len(ordered))
                        ring_points.extend(piece[1:] if ring_points and piece and ring_points[-1] == piece[0] else piece)
                        indices, points = [], []
            if len(ring_points) >= 3:
                commands.append("M" + " ".join(_number(x) + " " + _number(y) for x, y in ring_points) + "Z")
        paths[geometry.get("id")] = "".join(commands)
    border = "".join("M" + " ".join(_number(x) + " " + _number(y) for x, y in points)
                     for points in borders if len(points) >= 2)
    return paths, border


TERRAIN_FILLS = {"land": "#ece0bd", "coast": "#e0c98c", "sea": "#a7d5ea", "blocked": "#b8c3ca"}


def thumbnail(rules, geometry, setup_data=None, *, detail=DETAIL):
    """Preview data for cards and the zoomable preview dialog."""
    from .map_symbols import symbol_context, geometry_analysis
    from .open_sea import open_sea_slots
    paths, border = simplified_topology_paths(geometry, detail=detail)
    regions = rules.get("regions", [])
    analysis = geometry_analysis(geometry)
    symbols = symbol_context(geometry, regions, analysis=analysis)
    setup_data = setup_data or {}
    nation_colors = {nation["id"]: nation.get("color", "#ccc") for nation in setup_data.get("nations", [])}
    territories = setup_data.get("territories", {})
    owners = setup_data.get("supply_centers", {})
    open_seas = open_sea_slots(rules, geometry, analysis=analysis)
    rows = []
    for region in regions:
        path = paths.get(region["id"])
        if not path:
            continue
        terrain = "sea" if any(slot["kind"] == "sea" for slot in open_seas.get(region["id"], [])) else region.get("terrain", "land")
        row = {"id": region["id"], "path": path, "terrain": terrain,
               "fill": nation_colors.get(territories.get(region["id"]), TERRAIN_FILLS.get(terrain, "#ccc"))}
        from .water_areas import display_paths
        water = display_paths(analysis.shapes.get(region["id"]), analysis.properties.get(region["id"], {}))
        if water:
            row["water"] = water
        canals = analysis.properties.get(region["id"], {}).get("canals", [])
        if canals:
            row["canals"] = [item["path"] for item in canals if isinstance(item, dict) and isinstance(item.get("path"), str)]
        symbol = symbols.get(region["id"])
        if region.get("supply_center") and symbol:
            row.update(supply_center=True, sc_x=round(symbol["sc_x"], 1), sc_y=round(symbol["sc_y"], 1),
                       sc_fill=nation_colors.get(owners.get(region["id"]), "#fff"))
        rows.append(row)
    size = max(geometry["width"], geometry["height"])
    slots = [{"x": round(slot["x"], 1), "y": round(slot["y"], 1), "r": round(slot["r"], 1), "kind": slot["kind"], "index": slot["index"]}
             for items in open_seas.values() for slot in items]
    return {"width": geometry["width"], "height": geometry["height"], "regions": rows,
            "border_path": border, "sc_radius": size / 100, "open_sea_slots": slots}


# Inline previews stay small even for very large maps: try finer detail first.
PREVIEW_CHARACTER_LIMIT = 400_000


def _size(preview):
    return len(preview["border_path"]) + sum(len(row["path"]) + 40 for row in preview["regions"])


def bounded_thumbnail(rules, geometry, setup_data=None):
    from .heavy_maps import heavy_map
    with heavy_map(geometry):
        return _bounded_thumbnail(rules, geometry, setup_data)


def _bounded_thumbnail(rules, geometry, setup_data):
    for detail in (450, 250, 120):
        preview = thumbnail(rules, geometry, setup_data, detail=detail)
        if _size(preview) <= PREVIEW_CHARACTER_LIMIT:
            return preview
    return None
