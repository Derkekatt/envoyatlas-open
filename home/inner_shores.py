"""Shores along the water inside amphibious regions (29 December 2026).

An amphibious region is land that also holds water, like Constantinople with
the Bosporus (home/water_areas.py). The rules saw only the land. A neighbour
had no coast where it met that water, and a strait through the region did not
join its two sides: a fleet could stand in the region, but not sail on.

Here the water counts as sea for the coastline of land regions:

* Where the water reaches the border between two of them, a fleet can move
  from one to the other.
* Where their dry border ends at the water, a fleet can follow the shore from
  one to the other, exactly as along an ordinary sea.
* Shores that the water holds together are one coast, as in Constantinople.

In short, a fleet can go where it could if the water were a sea of its own,
and that sea and the region were one place. The tests compare maps with that.
No sea gets a new neighbour. The ordinary shores keep their IDs, so saved
coasts, names and manual connections stay as they are. A map without
amphibious regions never comes here.
"""
from collections import namedtuple
from functools import lru_cache
from hashlib import sha256
from itertools import combinations

import numpy as np
from shapely import distance, get_coordinates, get_parts, get_rings, line_interpolate_point
from shapely.geometry import LineString, Point
from shapely.ops import linemerge, unary_union

from .connections import _lines, _path
from .map_symbols import geometry_analysis
from .terrain import SHARED_BORDER_EPSILON, _shared_neighbors, region_settings
from .water_areas import KEY, _polygons, region_water

EXACT = .02         # Map pixels. A saved outline has two decimals.
CONTACT = .5        # A shorter contact is a corner of the water, not a shore.
REACH = 1.5         # A smoothed border may leave a strip of land this narrow along the water,
ALONG = 4 * REACH   # but then it must follow the water for some distance.

Body = namedtuple("Body", "region_id exact near")    # One sheet of water, and the region that holds it.
# Where it lies along the border between two regions, and the outline of each that it follows there.
Contact = namedtuple("Contact", "pair line body rings")


def region_properties(geometry_data, analysis):
    """Region editing measures new shapes before they are saved, so its analysis has no properties."""
    found = getattr(analysis, "properties", None)
    if found is not None:
        return found
    return {item.get("id"): item.get("properties", {})
            for item in (geometry_data or {}).get("objects", {}).get("regions", {}).get("geometries", [])}


def saved_water(region_ids, properties):
    """The water in these regions, as a key for the cached geometry below."""
    found = []
    for region_id in sorted(region_ids):
        areas = (properties.get(region_id) or {}).get(KEY)
        paths = tuple(item["path"] for item in (areas if isinstance(areas, list) else ())
                      if isinstance(item, dict) and isinstance(item.get("path"), str))
        if paths:
            found.append((region_id, paths))
    return tuple(found)


def _follows(line, *bodies):
    """Whether a line close to this water really lies along it, and does not only pass a corner."""
    exact = line
    for body in bodies:
        exact = exact.intersection(body.exact)
    return exact.length >= CONTACT or line.length >= ALONG


def _along(line, body):
    """The pieces of a border or shore that lie along this water."""
    lines = _lines(line.intersection(body.near)) if line.intersects(body.near) else []
    if len(lines) > 1:
        lines = _lines(linemerge(lines))
    return [piece for piece in lines if _follows(piece, body)]


def _by_ring(border, regions):
    """A border, divided by the outlines it follows: two parts of one region may meet in a point.

    The outlines are numbered by part and ring, as in ``_physical_graph``.
    """
    lines = np.array(_lines(border), dtype=object)
    middles, places, divided = line_interpolate_point(lines, .5, normalized=True), [], {}
    for shape in regions:
        parts = get_parts(shape)
        numbers = [(part, ring) for part, polygon in enumerate(parts) for ring in range(1 + len(polygon.interiors))]
        places.append([numbers[place] for place in distance(get_rings(parts)[:, None], middles).argmin(axis=0)])
    for line, *rings in zip(lines, *places):
        divided.setdefault(tuple(rings), []).append(line)
    return divided.items()


@lru_cache(maxsize=8)
def _wet_borders(shape_items, water_items, open_ids):
    """The water, and where it reaches the border between two land regions in ``open_ids``."""
    shapes, neighbors = dict(shape_items), _shared_neighbors(shape_items)
    bodies, contacts = [], []
    for region_id, paths in water_items:
        shape = shapes.get(region_id)
        if region_id not in open_ids or shape is None:
            continue
        for water in _polygons(region_water(shape, {KEY: [{"path": path} for path in paths]})):
            body = Body(region_id, water.buffer(EXACT), water.buffer(REACH))
            bodies.append(body)
            for other_id in sorted(neighbors[region_id] & open_ids):
                if shapes[other_id].intersects(body.near):
                    pair = tuple(sorted((region_id, other_id)))
                    border = shape.boundary.intersection(shapes[other_id].boundary).intersection(body.near)
                    for rings, lines in _by_ring(border, [shapes[key] for key in pair]):
                        contacts.extend(Contact(pair, piece, len(bodies) - 1, rings) for piece in _along(unary_union(lines), body))
    return tuple(bodies), tuple(contacts)


def _borders_of(map_data, geometry_data, analysis, open_ids):
    water = saved_water(open_ids, region_properties(geometry_data, analysis))
    if not water:
        return (), ()
    return _wet_borders(tuple(sorted(analysis.shapes.items())), water, frozenset(open_ids))


def coastal_by_water(map_data, geometry_data, *, analysis=None):
    """IDs of the land regions that meet such water. A region kept inland by its author does not count."""
    analysis = analysis if analysis is not None else geometry_analysis(geometry_data)
    settings = {region["id"]: region_settings(region) for region in map_data.get("regions", [])}
    open_ids = {region_id for region_id, (kind, override) in settings.items() if kind == "land" and override != "inland"}
    return {region_id for contact in _borders_of(map_data, geometry_data, analysis, open_ids)[1] for region_id in contact.pair}


def inner_shore_lines(map_data, geometry_data, analysis):
    """Each coastal region's shore along such water, for placing its fleet."""
    open_ids = {region["id"] for region in map_data.get("regions", []) if region.get("terrain") == "coast"}
    lines = {}
    for contact in _borders_of(map_data, geometry_data, analysis, open_ids)[1]:
        for region_id in contact.pair:
            lines.setdefault(region_id, []).append(contact.line)
    return {region_id: unary_union(found) for region_id, found in lines.items()}


class _Together(dict):
    """What hangs together with what."""
    def find(self, item):
        while self.setdefault(item, item) != item:
            item = self[item]
        return item

    def join(self, first, second):
        self[self.find(second)] = self.find(first)

    def groups(self):
        found = {}
        for item in list(self):
            found.setdefault(self.find(item), []).append(item)
        return list(found.values())


def _meet(first, second):
    return first.distance(second) <= SHARED_BORDER_EPSILON


def _place(shape, line):
    """The part and ring of the region that a shore lies on, numbered as in ``_physical_graph``."""
    found = []
    for part_index, part in enumerate(shape.geoms if shape.geom_type == "MultiPolygon" else [shape]):
        for ring_index, ring in enumerate([part.exterior, *part.interiors]):
            found.append((LineString(ring.coords).intersection(line).length, -part_index, -ring_index, part.area))
    _, part_index, ring_index, area = max(found)
    return {"part_index": -part_index, "ring_index": -ring_index, "part_area": area}


def with_inner_shores(graph, shape_items, water_items, coast_ids):
    """The physical graph with the shores along this water, and what a fleet can do there."""
    bodies, contacts = _wet_borders(shape_items, water_items, coast_ids)
    if not bodies:
        return graph
    shapes, components = dict(shape_items), dict(graph["components"])
    # The water is one basin with every sea it opens to, and with a neighbour's water that it meets.
    basins = _Together()
    for index, body in enumerate(bodies):
        for shore in components.get(body.region_id, ()):
            for sea, line in shore["basin_contacts"].items():
                if _along(line, body):
                    basins.join(("water", index), ("sea", sea))
    for first, second in combinations(contacts, 2):
        if first.pair == second.pair and bodies[first.body].region_id != bodies[second.body].region_id:
            if _follows(first.line.intersection(second.line), bodies[first.body], bodies[second.body]):
                basins.join(("water", first.body), ("water", second.body))

    reached, joined = {}, {}
    for region_id in sorted({body.region_id for body in bodies} | {key for contact in contacts for key in contact.pair}):
        shores = components.get(region_id, ())
        coastline = _Together()
        own = [index for index, body in enumerate(bodies) if body.region_id == region_id]
        # All shores that the region's own water touches are one coast.
        for index in own:
            for shore in shores:
                if shore["line"].intersects(bodies[index].exact):
                    coastline.join(("water", index), ("shore", shore["id"]))
        for first, second in combinations(own, 2):
            if bodies[first].exact.intersects(bodies[second].exact):
                coastline.join(("water", first), ("water", second))
        mine = {index: contact.rings[contact.pair.index(region_id)] for index, contact in enumerate(contacts) if region_id in contact.pair}
        for index, ring in mine.items():
            line, body = contacts[index].line, contacts[index].body
            coastline.find(("wet", index))
            if bodies[body].region_id == region_id:
                coastline.join(("water", body), ("wet", index))
            # An unbroken shoreline is one shore, whatever water it follows, as in ``_physical_graph``.
            for other, other_ring in mine.items():
                if other < index and other_ring == ring and _meet(line, contacts[other].line):
                    coastline.join(("wet", index), ("wet", other))
            for shore in shores:
                if (shore["part_index"], shore["ring_index"]) == ring and _meet(line, shore["line"]):
                    coastline.join(("wet", index), ("shore", shore["id"]))
        extra, added = {}, []
        for group in coastline.groups():
            ids = sorted(key for kind, key in group if kind == "shore")
            wet = sorted(key for kind, key in group if kind == "wet")
            if not wet and len(ids) < 2:
                continue
            water_ids = tuple(sorted({bodies[contacts[index].body].region_id for index in wet} or {region_id}))
            lines = unary_union([contacts[index].line for index in wet])
            path = " ".join(_path(line) for line in _lines(linemerge(lines) if lines.geom_type == "MultiLineString" else lines))
            if ids:
                extra.update({key: {"water_ids": water_ids, "water_path": path} for key in ids})
                if len(ids) > 1:
                    joined.setdefault(region_id, []).append(frozenset(ids))
            else:
                added.append({"line": lines, "path": path, "sea_contacts": {}, "sea_ids": (), "basin_contacts": {},
                              "water_ids": water_ids, "wet": wet, **_place(shapes[region_id], lines)})
            reached.update({(region_id, index): ids for index in wet})
        added.sort(key=lambda shore: (shore["part_index"], shore["ring_index"], *shore["line"].centroid.coords[0]))
        for number, shore in enumerate(added):
            # Named by whose water it faces, not by its outline: the saved outline is rounded again
            # each time the map is edited, and that must not take the coast from its shore.
            name = "|".join((region_id, "+".join(shore["water_ids"]), str(number)))
            shore["id"] = "shore-" + sha256(name.encode()).hexdigest()[:16]
            reached.update({(region_id, index): [shore["id"]] for index in shore.pop("wet")})
        components[region_id] = (*(dict(shore, **extra.get(shore["id"], {})) for shore in shores), *added)

    edges = set(graph["coastal_edges"])

    def connect(first, first_ids, second, second_ids):
        edges.update((first, one, second, other) if first < second else (second, other, first, one)
                     for one in first_ids for other in second_ids)

    # Along the water that reaches their common border.
    for index, contact in enumerate(contacts):
        first, second = contact.pair
        connect(first, reached[first, index], second, reached[second, index])

    # Along the shore, past the end of a dry border: both meet the same water at the same point.
    def shore_pieces(region_id):
        for index, contact in enumerate(contacts):
            if region_id in contact.pair:
                yield reached[region_id, index], contact.line, basins.find(("water", contact.body)), True
        for shore in graph["components"].get(region_id, ()):
            for sea, line in shore["basin_contacts"].items():
                yield [shore["id"]], line, basins.find(("sea", sea)), False

    wet_ids, neighbors = {key for contact in contacts for key in contact.pair}, _shared_neighbors(shape_items)
    for first in sorted(wet_ids):
        for second in sorted(neighbors[first] & coast_ids):
            if second in wet_ids and second < first:
                continue
            border, others = None, list(shore_pieces(second))
            for ids, line, basin, wet in shore_pieces(first):
                for other_ids, other_line, other_basin, other_wet in others:
                    if basin != other_basin or not (wet or other_wet) or not _meet(line, other_line):
                        continue
                    border = border if border is not None else shapes[first].boundary.intersection(shapes[second].boundary)
                    if any(_meet(border, Point(point)) for point in get_coordinates(line.intersection(other_line))):
                        connect(first, ids, second, other_ids)
    return {**graph, "components": components, "coastal_edges": frozenset(edges),
            "joined": {region_id: tuple(sets) for region_id, sets in joined.items()}}
