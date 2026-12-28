"""Visual geometry and symbol placement, separate from the game rules."""
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy
from dataclasses import dataclass
from functools import cached_property, lru_cache
import json
import math
import re
import xml.etree.ElementTree as ET
from types import MappingProxyType

from shapely.geometry import MultiPolygon, Point, Polygon, box
from shapely import make_valid
from shapely.ops import polylabel, unary_union
from django.template.loader import render_to_string

from .image_import import _decode_ring, build_topology, polygons_to_svg_path
from .water_areas import display_paths, land_part


def json_copy(value):
	"""Fast independent copy of plain JSON data (stored map geometry).

	copy.deepcopy walks every coordinate pair in Python and dominated editor
	requests for detailed maps; the C JSON codec produces the same result.
	"""
	return json.loads(json.dumps(value, separators=(",", ":")))


def render_geometry(map_template):
	if map_template.geometry_data:
		return json_copy(map_template.geometry_data)
	# The old demonstration map predates stored geometry. Read its existing SVG.
	svg_text = render_to_string("home/test_map_svg.html")
	root = ET.fromstring(svg_text.replace(" hidden>", ' hidden="hidden">'))
	labels = {
		item.attrib["data-label-for"]: [float(item.attrib["x"]), float(item.attrib["y"])]
		for item in root.iter() if "data-label-for" in item.attrib
	}
	regions = []
	for item in root.iter():
		region_id = item.attrib.get("data-region-id")
		if not region_id:
			continue
		coordinates = [float(value) for value in re.findall(r"-?\d+(?:\.\d+)?", item.attrib["d"])]
		ring = [coordinates[index:index + 2] for index in range(0, len(coordinates), 2)]
		regions.append({"id": region_id, "polygons": [[ring]], "center": labels[region_id], "area_pixels": Polygon(ring).area})
	return build_topology(760, 460, regions)


def _shape_key(topology):
	"""Ignore labels and SC positions; only vector changes require decoding."""
	return json.dumps({
		"arcs": topology.get("arcs", []),
		"transform": topology.get("transform", {}),
		"geometries": [
			{key: geometry[key] for key in ("id", "type", "arcs")}
			for geometry in topology.get("objects", {}).get("regions", {}).get("geometries", [])
		],
	}, sort_keys=True, separators=(",", ":"))


@lru_cache(maxsize=8)
def _cached_shapes(key):
	# Shapely shapes are immutable; cached dictionaries must not be editable.
	topology = json.loads(key)
	result = {}
	paths = {}
	invalid_ids = set()
	transform = topology.get("transform", {})
	scale = transform.get("scale", [1, 1])
	translate = transform.get("translate", [0, 0])
	for geometry in topology["geometries"]:
		polygons = geometry["arcs"] if geometry["type"] == "MultiPolygon" else [geometry["arcs"]]
		parts = []
		decoded_polygons = []
		for rings in polygons:
			decoded = [
				[[x * scale[0] + translate[0], y * scale[1] + translate[1]] for x, y in _decode_ring(ring, topology["arcs"])]
				for ring in rings
			]
			if decoded and len(decoded[0]) >= 3:
				parts.append(Polygon(decoded[0], decoded[1:]))
			decoded_polygons.append([ring for ring in decoded if len(ring) >= 3])
		shape = parts[0] if len(parts) == 1 else MultiPolygon(parts)
		if not shape.is_valid:
			invalid_ids.add(geometry["id"])
			# Analysis must also work for older imports with crossing contours.
			# This does not rewrite their saved arcs or displayed path data.
			shape = make_valid(shape)
			if shape.geom_type == "GeometryCollection":
				shape = unary_union([part for part in shape.geoms if part.geom_type in {"Polygon", "MultiPolygon"}])
		result[geometry["id"]] = shape
		# Keep original paths even when analysis temporarily repairs an old invalid
		# contour. Merely opening the editor must not change the visible geometry.
		paths[geometry["id"]] = polygons_to_svg_path(decoded_polygons)
	return _CachedGeometry(MappingProxyType(result), MappingProxyType(paths), frozenset(invalid_ids))


@dataclass(frozen=True)
class _CachedGeometry:
	shapes: dict
	paths: dict
	invalid_ids: frozenset = frozenset()

	@cached_property
	def selection_parts(self):
		# Selection needs paths and stable part indices, never neighbor analysis.
		# Keep every polygon here; current land/sea metadata filters the UI later.
		from .geometry_repair import _sorted_parts, shape_to_polygons
		result = []
		for region_id, shape in self.shapes.items():
			parts = _sorted_parts(shape)
			for index, part in enumerate(parts):
				result.append(MappingProxyType({"id": f"islandpart-{region_id}-{index}", "source_id": region_id,
					"part_index": index, "part_count": len(parts), "area_pixels": round(part.area, 5),
					"path": polygons_to_svg_path(shape_to_polygons(part))}))
		return tuple(result)

	@cached_property
	def coverage(self):
		return unary_union([shape for shape in self.shapes.values() if not shape.is_empty])

	@cached_property
	def border_path(self):
		boundaries = unary_union([shape.boundary for shape in self.shapes.values() if not shape.is_empty])
		lines = list(boundaries.geoms) if hasattr(boundaries, "geoms") else [boundaries]
		commands = []
		for line in lines:
			if line.geom_type not in {"LineString", "LinearRing"}:
				continue
			points = list(line.coords)
			commands.append(f"M {points[0][0]} {points[0][1]}")
			commands.extend(f"L {x} {y}" for x, y in points[1:])
		return " ".join(commands)


def topology_shapes(topology):
	"""Return a fresh ID lookup, reusing decoded immutable vector geometry."""
	return dict(_cached_shapes(_shape_key(topology)).shapes)


@dataclass
class GeometryAnalysis:
	"""Request-local analysis shared by symbols, borders and missing areas."""
	shapes: dict
	properties: dict
	_decoded: _CachedGeometry

	@property
	def invalid_ids(self):
		return self._decoded.invalid_ids

	@property
	def coverage(self):
		return self._decoded.coverage

	@property
	def svg_paths(self):
		return self._decoded.paths

	@property
	def border_path(self):
		return self._decoded.border_path


def geometry_analysis(topology):
	decoded = _cached_shapes(_shape_key(topology))
	return GeometryAnalysis(
		shapes=dict(decoded.shapes),
		properties={
			geometry["id"]: geometry.get("properties", {})
			for geometry in topology.get("objects", {}).get("regions", {}).get("geometries", [])
		},
		_decoded=decoded,
	)


def selection_part_context(topology, regions, *, analysis=None):
	analysis = analysis if analysis is not None else geometry_analysis(topology)
	by_id = {region["id"]: region for region in regions}
	return [dict(part, source_name=by_id[part["source_id"]].get("name", ""),
		terrain=by_id[part["source_id"]].get("terrain", "land"),
		can_transfer=part["part_count"] > 1, can_detach=part["part_count"] > 1)
		for part in analysis._decoded.selection_parts if part["source_id"] in by_id
		and by_id[part["source_id"]].get("terrain") != "blocked"]


def svg_region_context(topology, regions, *, analysis=None, open_sea_slots=True, obstacles=None):
	"""Draw original rings with shared decoding and fresh editable region data.

	``obstacles`` (game views only): region id -> circles the name avoids.
	"""
	analysis = analysis if analysis is not None else geometry_analysis(topology)
	by_id = {region["id"]: region for region in regions}
	from .open_sea import cluster_zone, kinds, open_sea_slots as open_area_slots
	areas = kinds({"regions": regions})
	slots = open_area_slots({"regions": regions}, topology, analysis=analysis) if areas else {}
	result = []
	for geometry in topology.get("objects", {}).get("regions", {}).get("geometries", []):
		region_id = geometry["id"]
		region = by_id.get(region_id)
		if region is None:
			continue
		properties = analysis.properties.get(region_id, {})
		shape = analysis.shapes.get(region_id)
		# An amphibious region (21 Dec 2026) names its land, not its water.
		label_shape = land_part(shape, properties)
		if region_id in slots and shape is not None and not shape.is_empty and not properties.get("label_position_manual"):
			# The name stays clear of the numbered circles in the middle.
			free = label_shape.difference(cluster_zone(slots[region_id]))
			if not free.is_empty and free.area > label_shape.area * .05:
				label_shape = free
		layout = region_label_layout(label_shape, region.get("name", gettext('Uten navn')), properties,
			supply_center=region.get("supply_center", False),
			obstacles=None if obstacles is None else obstacles.get(region_id, ())) if shape is not None and not shape.is_empty else {}
		result.append({
			"id": region_id, "name": region.get("name", gettext('Uten navn')),
			"terrain": region.get("terrain", "land"), "supply_center": region.get("supply_center", False),
			"path": analysis.svg_paths.get(region_id, ""), **layout,
			"canals": [item["path"] for item in properties.get("canals", []) if isinstance(item, dict) and isinstance(item.get("path"), str)],
			"water": display_paths(shape, properties) if shape is not None else [],
		})
	return result + open_sea_region_context(topology, regions, result, analysis=analysis, include_slots=open_sea_slots, slots=slots)


def open_sea_region_context(topology, regions, drawn, *, analysis=None, include_slots=True, slots=None):
	"""Mark open areas and append their circles as clickable spaces."""
	from .open_sea import circle_path, kinds, open_sea_slots
	areas = kinds({"regions": regions})
	if not areas:
		return []
	slots = slots if slots is not None else open_sea_slots({"regions": regions}, topology, analysis=analysis)
	extra = []
	terrains = {}
	for row in drawn:
		if row["id"] in slots:
			kind = areas.get(row["id"], "sea")
			if kind == "sea":
				row["terrain"] = "sea"
			row.update(open_sea_parent=True, open_area_kind=kind, open_sea_slot_count=len(slots[row["id"]]))
			terrains[row["id"]] = row["terrain"]
	for parent, items in (slots.items() if include_slots else ()):
		kind = areas.get(parent, "sea")
		terrain = "sea" if kind == "sea" else terrains.get(parent, "land")
		for slot in items:
			size = round(slot["r"] * 1.15, 2)
			extra.append({"id": slot["id"], "name": slot["name"], "terrain": terrain, "supply_center": False,
				"path": circle_path(slot["x"], slot["y"], slot["r"]), "open_sea_slot": True, "open_area_kind": kind,
				"open_sea_parent_id": parent, "slot_index": slot["index"],
				"slot_x": slot["x"], "slot_y": slot["y"], "slot_r": slot["r"],
				"label_x": slot["x"], "label_y": slot["y"], "label_font_size": size, "label_rotation": 0,
				"label_manual": True, "label_size_manual": True, "label_abbreviated": False, "label_areas": "[]",
				"label_lines": [{"text": str(slot["index"]), "dy": 0}]})
	return extra


@lru_cache(maxsize=2048)
def _label_rectangles(shape, preferred, fixed, sc_point, obstacles=()):
	"""Cache rectangles covered by one actual polygon, excluding holes and SC.

	A bounding box or area cannot tell whether a name fits a narrow province.
	These small safe rectangles also let the browser use its actual font metrics
	without decoding geometry or repeating topology/neighbor calculations.
	"""
	space = shape.difference(box(sc_point[0] - sc_point[2], sc_point[1] - sc_point[2],
		sc_point[0] + sc_point[2], sc_point[1] + sc_point[2])) if sc_point and not fixed else shape
	if obstacles and not fixed:
		# Game views: keep the name off the units and the supply centre
		# (map_display_layout). A province too small for that keeps its space.
		rest = space.difference(unary_union([Point(x, y).buffer(r, 16) for x, y, r in obstacles]))
		if not rest.is_empty and rest.area > shape.area * .04:
			space = rest
	parts = [part for part in (list(space.geoms) if hasattr(space, "geoms") else [space])
		if part.geom_type == "Polygon" and not part.is_empty]
	parts.sort(key=lambda item: item.area, reverse=True)
	centers = []
	if preferred and valid_position(space, {"x": preferred[0], "y": preferred[1]}):
		centers.append(preferred)
	if not fixed or not centers:
		for part in parts[:3]:
			center = _interior_coordinates(part)
			if center not in centers:
				centers.append(center)
	if obstacles and not fixed:
		# Around units the free space is often a ring or a crescent: offer a
		# few more roomy places, spread out, so a longer name can still fit.
		for center in _spread_centres(tuple(parts[:3])):
			if center not in centers:
				centers.append(center)
	result = []
	for x, y in centers:
		part = next((part for part in parts if part.contains(Point(x, y))), None)
		if part is None:
			continue
		left, top, right, bottom = part.bounds
		for ratio in (5, 2.5, 1.2, .6):
			low, high = 0., min(right - left, (bottom - top) * ratio)
			for _ in range(10):
				width = (low + high) / 2
				height = width / ratio
				if part.covers(box(x - width / 2, y - height / 2, x + width / 2, y + height / 2)):
					low = width
				else:
					high = width
			if low > .1:
				result.append((x, y, low * .94, low / ratio * .94))
	return tuple(result)


def _spread_centres(parts, count=6):
	"""Roomy points in ``parts``, far apart: the most space around each first."""
	samples = []
	for part in parts:
		left, top, right, bottom = part.bounds
		step = max(.5, math.sqrt(part.area) / 7)
		y = top + step / 2
		while y < bottom:
			x = left + step / 2
			while x < right:
				point = Point(x, y)
				if part.contains(point):
					samples.append((part.boundary.distance(point), x, y))
				x += step
			y += step
	samples.sort(reverse=True)
	chosen = []
	for room, x, y in samples:
		if all(math.hypot(x - other_x, y - other_y) > max(room, other_room) for other_room, other_x, other_y in chosen):
			chosen.append((room, x, y))
			if len(chosen) >= count:
				break
	return [(round(x, 2), round(y, 2)) for _, x, y in chosen]


def _label_lines(name, maximum):
	words = name.split()
	if len(words) < 2 or maximum == 1:
		return [name]
	lines = [""]
	target = max(1, math.ceil(len(name) / maximum))
	for word in words:
		if lines[-1] and len(lines[-1]) + len(word) + 1 > target and len(lines) < maximum:
			lines.append(word)
		else:
			lines[-1] = (lines[-1] + " " + word).strip()
	return lines


def _short_label(name):
	"""Keep at least three real letters, including for two-word names.

	Initials are useful only when they provide enough information. A short
	name stays complete; punctuation and digits do not count as letters.
	"""
	letters = [character for character in name if character.isalpha()]
	if len(letters) <= 3:
		return name
	initials = [next((character for character in word if character.isalpha()), "")
		for word in name.split()]
	initials = "".join(initials)
	return (initials[:4] if len(initials) >= 3 else "".join(letters[:3])) + "…"


def region_label_layout(shape, name, properties=None, *, supply_center=False, obstacles=None):
	"""Display-only layout; never changes saved label/SC coordinates or geometry.

	``obstacles`` (game views): (x, y, r) circles of units and the supply centre
	that the name keeps clear of. Then only a hand-placed name is fixed; an
	imported or automatic position is tried first but may move.
	"""
	properties = properties or {}
	name = " ".join(str(name).split()) or gettext('(Mangler navn)')
	preferred = properties.get("label_position")
	preferred = tuple(preferred) if preferred and len(preferred) == 2 else None
	fixed = bool(properties.get("label_position_manual") or properties.get("label_manual"))
	# Existing valid label anchors stay on their chosen land part. Older imports
	# share their automatic name/SC anchor; only those automatic SC collisions
	# need a nearby alternative. Explicit manual anchors always take precedence.
	fixed = fixed or bool(preferred and not supply_center and valid_position(shape,
		{"x": preferred[0], "y": preferred[1]}))
	center = automatic_position(shape, preferred)
	sc = properties.get("sc_position") or properties.get("sc_position_auto")
	sc = sc if sc and valid_position(shape, sc) else center
	left, top, right, bottom = shape.bounds
	clearance = min(15., max(.0001, min(right - left, bottom - top) / 8))
	if obstacles is not None:
		fixed = bool(properties.get("label_position_manual") or properties.get("label_manual"))
		areas = _label_rectangles(shape, preferred, fixed, None, tuple(obstacles))
	else:
		areas = _label_rectangles(shape, preferred, fixed,
			(sc["x"], sc["y"], clearance) if supply_center else None)
	chosen = None
	for size in (18, 16, 14, 12, 10):
		for count in (1, 2, 3):
			lines = _label_lines(name, count)
			# Conservative fallback; map-labels.js measures the real SVG font.
			width = max(len(line) for line in lines) * size * .68
			height = len(lines) * size * 1.18
			area = next((area for area in areas if width <= area[2] and height <= area[3]), None)
			if area:
				chosen = (area, size, lines, False)
				break
		if chosen:
			break
	if chosen is None:
		area = max(areas, key=lambda area: min(area[2] / 2, area[3]), default=(center["x"], center["y"], 1, 1))
		short = _short_label(name)
		chosen = (area, 10, [short], short != name)
	area, size, lines, abbreviated = chosen
	manual_size = properties.get("label_font_size")
	if type(manual_size) in {int, float} and math.isfinite(manual_size) and 6 <= manual_size <= 60:
		size = manual_size
		lines = _label_lines(name, 2 if len(name) > 22 else 1)
		abbreviated = False
	rotation = properties.get("label_rotation", 0)
	rotation = rotation if type(rotation) in {int, float} and math.isfinite(rotation) and -45 <= rotation <= 45 else 0
	return {"label_x": area[0], "label_y": area[1], "label_font_size": size,
		"label_rotation": rotation, "label_manual": bool(properties.get("label_position_manual")),
		"label_size_manual": manual_size is not None,
		"label_lines": [{"text": line, "dy": (index - (len(lines) - 1) / 2) * size * 1.18}
			for index, line in enumerate(lines)],
		"label_abbreviated": abbreviated,
		# One decimal is far below a screen pixel and halves the label data size.
		"label_areas": json.dumps([[round(value, 1) for value in area] for area in areas], separators=(",", ":"))}


def geometry_properties(topology, region_id):
	return next(
		geometry.setdefault("properties", {})
		for geometry in topology["objects"]["regions"]["geometries"] if geometry["id"] == region_id
	)


def valid_position(shape, position):
	try:
		x, y = float(position["x"]), float(position["y"])
		return math.isfinite(x) and math.isfinite(y) and shape.is_valid and shape.contains(Point(x, y))
	except (KeyError, ValueError, TypeError):
		return False


@lru_cache(maxsize=2048)
def _interior_coordinates(shape):
	"""Cache only immutable coordinates, never a region's editable properties."""
	parts = list(shape.geoms) if shape.geom_type == "MultiPolygon" else [shape]
	polygon = max(parts, key=lambda item: item.area)
	if not polygon.is_valid or polygon.is_empty:
		point = polygon.representative_point()
	else:
		point = polylabel(polygon, tolerance=max(.5, math.sqrt(polygon.area) / 100))
	return point.x, point.y


def automatic_position(shape, preferred=None):
	if preferred and valid_position(shape, {"x": preferred[0], "y": preferred[1]}):
		return {"x": float(preferred[0]), "y": float(preferred[1])}
	x, y = _interior_coordinates(shape)
	return {"x": x, "y": y}


def symbol_context(topology, regions, *, analysis=None):
	analysis = analysis if analysis is not None else geometry_analysis(topology)
	result = {}
	for region in regions:
		shape = analysis.shapes.get(region["id"])
		if shape is None or shape.is_empty:
			continue
		properties = analysis.properties.get(region["id"], {})
		# The SC of an amphibious region stands on its land (21 Dec 2026).
		shape = land_part(shape, properties)
		saved_default = properties.get("sc_position_auto")
		default = saved_default if valid_position(shape, saved_default or {}) else automatic_position(shape, properties.get("label_position"))
		manual = properties.get("sc_position")
		manual_valid = bool(manual and valid_position(shape, manual))
		position = manual if manual_valid else default
		result[region["id"]] = {
			"sc_x": position["x"], "sc_y": position["y"],
			"sc_default_x": default["x"], "sc_default_y": default["y"],
			"sc_manual": manual_valid,
		}
	return result


def shape_path(shape):
	parts = list(shape.geoms) if shape.geom_type == "MultiPolygon" else [shape]
	polygons = [[list(polygon.exterior.coords)] + [list(ring.coords) for ring in polygon.interiors] for polygon in parts if polygon.geom_type == "Polygon"]
	return polygons_to_svg_path(polygons)


def unique_border_path(topology, *, analysis=None):
	if topology.get("shared_border_path") is not None:
		return topology["shared_border_path"]
	analysis = analysis if analysis is not None else geometry_analysis(topology)
	return analysis.border_path


def unassigned_context(topology, *, analysis=None):
	analysis = analysis if analysis is not None else geometry_analysis(topology)
	if not any(not shape.is_empty for shape in analysis.shapes.values()):
		return []
	boundary = topology.get("playable_boundary") or {"x": 0, "y": 0, "width": topology["width"], "height": topology["height"]}
	missing = box(boundary["x"], boundary["y"], boundary["x"] + boundary["width"], boundary["y"] + boundary["height"]).difference(analysis.coverage)
	if missing.is_empty:
		return []
	return [{"id": "unassigned-overlay", "path": shape_path(missing), "area": round(missing.area, 2), "reason": gettext('Ufordelt geometri – undersøk i forhåndsvisningen')}]
