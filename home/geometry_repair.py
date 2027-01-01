"""Non-destructive geometry previews for imported maps.

The source image is evidence, not a terrain classifier. Pale image components
without a reliable match and isolated dark marks stay unassigned until a person
chooses what they represent. Pixel cells form one partition; simplification is
performed on the entire coverage, never on neighboring polygons separately.
"""
from django.utils.translation import gettext, gettext_lazy

from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
from types import SimpleNamespace
from uuid import uuid4

import cv2
import numpy as np
from shapely import coverage_is_valid, coverage_simplify, make_valid, union_all
from shapely.geometry import GeometryCollection, MultiPolygon, Point, Polygon, box
from shapely.ops import polygonize
from shapely.strtree import STRtree

from .image_import import MAX_IMAGE_BYTES, MAX_IMAGE_PIXELS, MAX_IMAGE_SIDE, _decode_ring, polygons_to_svg_path
# Whole previews are plain JSON. deepcopy walked every coordinate in Python
# and took seconds per copy on big maps; the JSON codec gives the same copy.
from .map_symbols import json_copy


MAX_REPAIR_COMPONENTS = 1500
MAX_RASTER_RUNS = 300_000
TERRAIN = {"land", "coast", "sea"}


class GeometryRepairError(ValueError):
    pass


def _polygon_parts(shape):
    if isinstance(shape, Polygon):
        return [shape] if not shape.is_empty else []
    if isinstance(shape, (MultiPolygon, GeometryCollection)):
        return [part for child in shape.geoms for part in _polygon_parts(child)]
    return []


def _clean_shape(shape):
    parts = _polygon_parts(make_valid(shape))
    return union_all(parts) if parts else GeometryCollection()


def polygons_to_shape(polygons):
    # Some legacy independent contour simplifications cross their own rings.
    # Repair each polygon before attempting a union; unioning invalid inputs
    # can throw a GEOSException before the final make_valid is reached.
    parts = [part for rings in polygons if rings and len(rings[0]) >= 3
             for part in _polygon_parts(make_valid(Polygon(rings[0], rings[1:])))]
    return _clean_shape(union_all(parts))


def geometry_shapes(topology):
    """Decode both legacy and shared-arc TopoJSON; honor its transform."""
    transform = topology.get("transform", {})
    scale = transform.get("scale", [1, 1])
    translate = transform.get("translate", [0, 0])
    shapes = {}
    for geometry in topology.get("objects", {}).get("regions", {}).get("geometries", []):
        polygons = geometry.get("arcs", [])
        if geometry.get("type") == "Polygon":
            polygons = [polygons]
        decoded = []
        for polygon in polygons:
            rings = []
            for references in polygon:
                ring = _decode_ring(references, topology.get("arcs", []))
                rings.append([[x * scale[0] + translate[0], y * scale[1] + translate[1]] for x, y in ring])
            if rings:
                decoded.append(rings)
        shapes[geometry.get("id")] = polygons_to_shape(decoded)
    return shapes


# Public alias used by the editor's symbol validation helpers.
topology_shapes = geometry_shapes


def shape_to_polygons(shape):
    return [
        [_ring_numbers(ring) for ring in [part.exterior, *part.interiors]]
        for part in _polygon_parts(shape)
    ]


def _whole_numbers(coordinates):
    """Coordinates as Python ints when every value is a whole number, else None.

    Maps from the image import lie on pixel corners. Converting them all at
    once gives exactly what _number gives each value, without a Python call
    per coordinate (seconds per region edit on big maps).
    """
    if not len(coordinates) or not np.all(np.isfinite(coordinates)) or np.abs(coordinates).max() >= 2 ** 52:
        return None
    if not np.array_equal(coordinates, np.floor(coordinates)):
        return None
    return coordinates.astype(np.int64).tolist()


def _ring_numbers(ring):
    whole = _whole_numbers(np.asarray(ring.coords, dtype=float).reshape(-1, 2))
    return whole if whole is not None else [[_number(x), _number(y)] for x, y in ring.coords]


def _number(value):
    rounded = round(float(value), 5)
    return int(rounded) if rounded.is_integer() else rounded


def playable_shape(topology):
    """Explicit playable rectangle, with full-image compatibility for old maps."""
    width, height = float(topology["width"]), float(topology["height"])
    bounds = topology.get("playable_boundary")
    if not bounds:
        return box(0, 0, width, height)
    try:
        left, top = float(bounds["x"]), float(bounds["y"])
        right, bottom = left + float(bounds["width"]), top + float(bounds["height"])
    except (KeyError, TypeError, ValueError) as error:
        raise GeometryRepairError(gettext('Kartets spillbare avgrensning er ugyldig.')) from error
    if not all(np.isfinite(value) for value in (left, top, right, bottom)) or not (0 <= left < right <= width and 0 <= top < bottom <= height):
        raise GeometryRepairError(gettext('Kartets spillbare avgrensning må ligge innenfor originalbildet.'))
    return box(left, top, right, bottom)


def interior_position(shape):
    """A safe default in the largest land part, including concave polygons."""
    parts = _polygon_parts(shape)
    if not parts:
        return [0, 0]
    point = max(parts, key=lambda part: part.area).representative_point()
    return [_number(point.x), _number(point.y)]


def point_in_region(topology, region_id, x, y):
    try:
        x, y = float(x), float(y)
    except (TypeError, ValueError):
        return False
    if not np.isfinite(x) or not np.isfinite(y):
        return False
    shape = geometry_shapes(topology).get(region_id)
    return shape is not None and shape.contains(Point(x, y))


def _shared_topology(width, height, shapes, previous=None):
    arcs, arc_numbers, geometries = [], {}, []
    old_geometries = {
        geometry.get("id"): geometry
        for geometry in (previous or {}).get("objects", {}).get("regions", {}).get("geometries", [])
    }
    for region_id, shape in shapes.items():
        polygons = shape_to_polygons(shape)
        polygon_arcs = []
        for polygon in polygons:
            ring_arcs = []
            for ring in polygon:
                references = []
                for start, end in zip(ring, ring[1:]):
                    start, end = tuple(start), tuple(end)
                    if start == end:
                        continue
                    key = tuple(sorted((start, end)))
                    if key not in arc_numbers:
                        arc_numbers[key] = len(arcs)
                        arcs.append([[key[0][0], key[0][1]], [key[1][0] - key[0][0], key[1][1] - key[0][1]]])
                    reference = arc_numbers[key]
                    references.append(reference if start == key[0] else ~reference)
                ring_arcs.append(references)
            polygon_arcs.append(ring_arcs)
        properties = deepcopy(old_geometries.get(region_id, {}).get("properties", {}))
        label = properties.get("label_position")
        keep_manual_label = bool(properties.get("label_position_manual") and isinstance(label, (list, tuple)) and len(label) == 2
                                 and shape.contains(Point(label[0], label[1])))
        if not keep_manual_label:
            properties["label_position"] = interior_position(shape)
            properties.pop("label_position_manual", None)
        properties["pixel_area"] = _number(shape.area)
        geometries.append({
            "type": "Polygon" if len(polygon_arcs) == 1 else "MultiPolygon",
            "id": region_id,
            "properties": properties,
            "arcs": polygon_arcs[0] if len(polygon_arcs) == 1 else polygon_arcs,
        })
    # The old arcs, regions and border lines are replaced below; copying them
    # first took seconds on big maps.
    result = json_copy({key: value for key, value in (previous or {}).items() if key not in {"arcs", "objects", "shared_border_path"}})
    result.update(type="Topology", schema_version=1, coordinate_system="image-pixel", width=width, height=height,
                  transform={"scale": [1, 1], "translate": [0, 0]}, arcs=arcs,
                  objects={"regions": {"type": "GeometryCollection", "geometries": geometries}})
    boundaries = union_all([shape.boundary for shape in shapes.values() if not shape.is_empty])
    result["shared_border_path"] = _linework_to_path(boundaries)
    result["repair_version"] = 1
    return result


def _linework_to_path(shape):
    # Lines in drawing order; an empty part still adds its empty entry.
    leaves = []
    def collect(item):
        if item.is_empty:
            leaves.append(None)
        elif item.geom_type in {"LineString", "LinearRing"}:
            leaves.append(item)
        else:
            for part in item.geoms:
                collect(part)
    collect(shape)
    if leaves == [None]:
        return ""
    lines = [leaf for leaf in leaves if leaf is not None]
    # All coordinates at once: a big map's borders are tens of thousands of
    # short lines, and a conversion per line or per value took seconds.
    import shapely
    coordinates, owners = shapely.get_coordinates(lines, return_index=True) if lines else (np.empty((0, 2)), np.empty(0, dtype=int))
    whole = _whole_numbers(coordinates)
    values = whole if whole is not None else [[_number(x), _number(y)] for x, y in coordinates]
    bounds = np.searchsorted(owners, np.arange(len(lines) + 1)).tolist()
    texts, line_index = [], 0
    for leaf in leaves:
        if leaf is None:
            texts.append("")
            continue
        points = values[bounds[line_index]:bounds[line_index + 1]]
        line_index += 1
        texts.append(" ".join([f"M {points[0][0]} {points[0][1]}", *[f"L {x} {y}" for x, y in points[1:]]]) if points else "")
    return " ".join(texts)


def _rasterize(shape, width, height):
    # Sample pixel centers. Rasterization is only used to identify image
    # components; the emitted boundaries are exact pixel-cell boundaries.
    mask = np.zeros((height, width), dtype=np.uint8)
    for part in _polygon_parts(shape):
        polygon_mask = np.zeros_like(mask)
        outer = np.rint(np.asarray(part.exterior.coords) - .5).astype(np.int32)
        cv2.fillPoly(polygon_mask, [outer], 1)
        for hole in part.interiors:
            inner = np.rint(np.asarray(hole.coords) - .5).astype(np.int32)
            cv2.fillPoly(polygon_mask, [inner], 0)
        mask |= polygon_mask
    return mask


def _raster_shapes(partition, ids):
    """Union horizontal pixel runs rather than allocating a box per pixel."""
    runs = defaultdict(list)
    total = 0
    for y, row in enumerate(partition):
        changes = np.flatnonzero(row[1:] != row[:-1]) + 1
        bounds = np.concatenate(([0], changes, [len(row)]))
        for left, right in zip(bounds[:-1], bounds[1:]):
            label = int(row[left])
            if not label:
                continue
            runs[label].append(box(int(left), y, int(right), y + 1))
            total += 1
            if total > MAX_RASTER_RUNS:
                raise GeometryRepairError(gettext('Bildet har for mange små detaljer. Velg et enklere bilde eller juster linjeterskelen.'))
    return {ids[label]: _clean_shape(union_all(rectangles)) for label, rectangles in runs.items()}


def _candidate_id(kind, mask):
    pixels = np.flatnonzero(mask)
    digest = sha256(pixels.astype(np.int64).tobytes()).hexdigest()[:16]
    return f"recovered-{kind}-{digest}"


def _coverage_signature(shapes):
    """Topology invariants which a cosmetic simplification must not change."""
    parts = {region_id: (len(_polygon_parts(shape)), sum(len(part.interiors) for part in _polygon_parts(shape)))
             for region_id, shape in shapes.items()}
    adjacency = set()
    ids = list(shapes)
    for index, region_id in enumerate(ids):
        for other_id in ids[index + 1:]:
            if shapes[region_id].boundary.intersection(shapes[other_id].boundary).length > 0:
                adjacency.add(frozenset((region_id, other_id)))
    return parts, adjacency


def _node_faces(shapes, *, allow_unowned=False):
    """Noded copies of the shapes, or None when they are not one clean coverage.

    ``allow_unowned`` is for a group cut out of a larger coverage: faces
    enclosed by the group's borders may belong to regions outside it.
    """
    ids = list(shapes)
    originals = [shapes[region_id] for region_id in ids]
    combined = union_all(originals)
    if abs(sum(shape.area for shape in originals) - combined.area) > .00001:
        return None
    tree = STRtree(originals)
    groups = defaultdict(list)
    for face in polygonize(union_all([shape.boundary for shape in originals])):
        owners = tree.query(face.representative_point(), predicate="within")
        if allow_unowned and not len(owners):
            continue
        if len(owners) != 1:
            return None
        groups[ids[int(owners[0])]].append(face)
    if set(groups) != set(shapes):
        return None
    return {region_id: union_all(groups[region_id]) for region_id in ids}


def _node_coverage(shapes):
    """Give both sides of each shared border exactly the same vertices.

    A union of pixel runs can leave a long straight segment opposite several
    short segments. Their areas agree, but GEOS cannot simplify them as one
    coverage until the shared linework is noded and polygonized.
    """
    noded = _node_faces(shapes)
    return shapes if noded is None else noded


def _near_ids(shapes, probes):
    """IDs whose bounding box meets the bounding box of one of the probes."""
    ids = list(shapes)
    tree = STRtree([shapes[region_id] for region_id in ids])
    found = set()
    for probe in probes:
        if probe is not None and not probe.is_empty:
            found.update(ids[int(index)] for index in tree.query(probe))
    return found


def _node_around(shapes, changed_ids):
    """Node only the borders around changed shapes of an already noded coverage.

    Every other border kept its shared vertices, so noding the whole map again
    gives the same shapes there; on big maps that took over a second per edit.
    Returns None when the group is not one clean coverage.
    """
    group = _near_ids(shapes, [shapes[region_id] for region_id in changed_ids if region_id in shapes])
    noded = _node_faces({region_id: shape for region_id, shape in shapes.items() if region_id in group}, allow_unowned=True)
    if noded is None:
        return None
    return {region_id: noded[region_id] if region_id in changed_ids else shape for region_id, shape in shapes.items()}


def _neighbors(partition, mask):
    edge = (cv2.dilate(mask.astype(np.uint8), np.ones((3, 3), dtype=np.uint8)) != 0) & ~mask
    return [int(label) for label in np.unique(partition[edge]) if label]


def _decode_source(source_image_bytes):
    if len(source_image_bytes) > MAX_IMAGE_BYTES:
        raise GeometryRepairError(gettext('Originalbildet er større enn 8 MB.'))
    grayscale = cv2.imdecode(np.frombuffer(source_image_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
    if grayscale is None:
        raise GeometryRepairError(gettext('Originalbildet kunne ikke leses.'))
    height, width = grayscale.shape
    if width > MAX_IMAGE_SIDE or height > MAX_IMAGE_SIDE or grayscale.size > MAX_IMAGE_PIXELS:
        raise GeometryRepairError(gettext('Originalbildet er for stort for geometrireparasjon.'))
    return grayscale


def diagnose_and_repair(map_data, geometry_data, source_image_bytes=None, threshold=90, smoothing=.75, minimum_area=100, *, compute_terrain=False):
    """Return a JSON-serializable preview. Never write a model or source file."""
    if not 1 <= int(threshold) <= 254 or not 0 <= float(smoothing) <= 2 or int(minimum_area) < 1:
        raise GeometryRepairError(gettext('Velg linjeterskel 1–254, utjevning 0–2 og minste areal over null.'))
    if not geometry_data:
        raise GeometryRepairError(gettext('Dette kartet har ikke importert geometri som kan repareres.'))
    result = {"map_data": json_copy(map_data), "geometry_data": json_copy(geometry_data), "diagnostics": {},
              "unassigned": [], "conflicts": [], "warnings": [], "removed_ids": [], "id_map": {},
              "removed_region_data": []}
    old_shapes = geometry_shapes(geometry_data)
    region_by_id = {region["id"]: region for region in result["map_data"].get("regions", [])}
    old_shapes = {region_id: shape for region_id, shape in old_shapes.items() if region_id in region_by_id}
    if not old_shapes:
        raise GeometryRepairError(gettext('Kartet mangler regionflater.'))
    # New imports already contain one exact pixel partition with stable IDs.
    # Reading their source again would repeat work and regenerate candidates
    # from contours that the user may already have explicitly assigned.
    if source_image_bytes and not geometry_data.get("import_partition_version"):
        grayscale = _decode_source(source_image_bytes)
        height, width = grayscale.shape
        if width != int(geometry_data["width"]) or height != int(geometry_data["height"]):
            raise GeometryRepairError(gettext('Originalbildet og kartet har forskjellige dimensjoner. Geometrien er ikke endret.'))
        shapes, candidates, diagnostics = _repair_partition(old_shapes, grayscale, int(threshold), int(minimum_area),
                                                           geometry_data.get("resolved_candidates", {}),
                                                           unassigned=geometry_data.get("unassigned", []),
                                                           playable_boundary=geometry_data.get("playable_boundary"))
    else:
        width, height = int(geometry_data["width"]), int(geometry_data["height"])
        shapes = dict(old_shapes)
        candidates = deepcopy(geometry_data.get("unassigned", []))
        for candidate in candidates:
            if candidate.get("id") in shapes or not candidate.get("polygons"):
                raise GeometryRepairError(gettext('En ufordelt kandidat har ugyldig ID eller mangler geometri.'))
            shapes[candidate["id"]] = polygons_to_shape(candidate["polygons"])
        uncovered = _clean_shape(playable_shape(geometry_data).difference(union_all(list(shapes.values()))))
        for index, part in enumerate(_polygon_parts(uncovered)):
            candidate_id = f"recovered-hole-{sha256(part.wkb).hexdigest()[:16]}"
            shapes[candidate_id] = part
            candidates.append({"id": candidate_id, "name": (gettext('Ufordelt område %(value1)s') % {'value1': index + 1}), "kind": "unassigned_hole"})
        diagnostics = {"source_available": bool(source_image_bytes), "black_line_pixels": 0, "recovered_components": 0,
                       "gap_area_before": _number(uncovered.area), "dark_island_count": 0}
        if not source_image_bytes:
            result["warnings"].append(gettext('Originalbildet mangler. Lyse utelatelser og gamle grenselinjer kan ikke skilles sikkert.'))
    if len(shapes) > MAX_REPAIR_COMPONENTS:
        raise GeometryRepairError(gettext('Mer enn 1 500 områder ble funnet. Juster linjeterskelen før ny forhåndsvisning.'))
    noded = _node_faces(shapes)
    # Merges in this copy may then node only the borders they change.
    result["coverage_noded"] = noded is not None
    shapes = noded if noded is not None else shapes
    ids = list(shapes)
    shape_array = np.asarray([shapes[region_id] for region_id in ids], dtype=object)
    if float(smoothing) and bool(coverage_is_valid(shape_array)):
        simplified = coverage_simplify(shape_array, float(smoothing), simplify_boundary=False)
        proposed = dict(zip(ids, simplified))
        if bool(coverage_is_valid(simplified)) and _coverage_signature(shapes) == _coverage_signature(proposed):
            shapes = proposed
            result["coverage_noded"] = False
        else:
            result["warnings"].append(gettext('Utjevningen endret en øy, et hull eller et naboforhold og ble forkastet. Felles pixelgrenser er beholdt.'))
    elif not bool(coverage_is_valid(shape_array)):
        result["warnings"].append(gettext('Flater overlapper eller har ugyldige grenser. Utjevning ble hoppet over.'))
        result["conflicts"].append({"kind": "overlapping_geometry", "message": gettext('Flater overlapper. Denne forhåndsvisningen kan ikke godtas før overlappen er løst.')})
    for candidate in candidates:
        shape = shapes[candidate["id"]]
        candidate.update(area_pixels=_number(shape.area), polygons=shape_to_polygons(shape),
                         path=polygons_to_svg_path(shape_to_polygons(shape)), center=interior_position(shape),
                         touches_edge=shape.boundary.intersects(playable_shape(geometry_data).boundary))
        lengths = [(region_id, shape.boundary.intersection(other.boundary).length)
                   for region_id, other in shapes.items() if region_id in region_by_id]
        candidate["neighbor_ids"] = [region_id for region_id, length in lengths if length > 0]
        candidate["suggested_target_id"] = max(lengths, key=lambda item: item[1])[0] if lengths and max(length for _, length in lengths) > 0 else ""
    result["unassigned"] = candidates
    if any(candidate["kind"] == "omitted_area" for candidate in candidates):
        result["warnings"].append(gettext('Små lyse områder kan være utelatt av minstearealfilteret eller valgt bort tidligere. Årsaken kan ikke fastslås sikkert for eldre importer; bekreft hva de er.'))
    assigned_shapes = {region_id: shapes[region_id] for region_id in region_by_id if region_id in shapes}
    missing = set(region_by_id) - set(assigned_shapes)
    if missing:
        raise GeometryRepairError(gettext('En eksisterende region kunne ikke gjenfinnes. Ingen kartdata er endret.'))
    result["geometry_data"] = _shared_topology(width, height, assigned_shapes, geometry_data)
    result["geometry_data"]["unassigned"] = deepcopy(candidates)
    diagnostics.update(unassigned_count=len(candidates),
                       unassigned_area=_number(sum(shapes[candidate["id"]].area for candidate in candidates)),
                       gap_area_after=_number(playable_shape(geometry_data).difference(union_all(list(shapes.values()))).area),
                       overlapping_area_after=_number(sum(shape.area for shape in shapes.values()) - union_all(list(shapes.values())).area),
                       smoothing=float(smoothing), region_count_before=len(old_shapes), region_count_after=len(assigned_shapes))
    result["diagnostics"] = diagnostics
    if compute_terrain or any("region_kind" in region for region in result["map_data"]["regions"]):
        from .terrain import recompute_terrain
        result["map_data"] = recompute_terrain(result["map_data"], result["geometry_data"], analysis=SimpleNamespace(shapes=assigned_shapes))
        region_by_id = {region["id"]: region for region in result["map_data"]["regions"]}
    _validate_sc_positions(result, assigned_shapes)
    _update_geographic_connections(result, assigned_shapes)
    result["suggestions"] = _merge_suggestions(assigned_shapes, region_by_id)
    result["island_parts"] = _island_parts(assigned_shapes, region_by_id, playable_shape(result["geometry_data"]))
    result["region_parts_version"] = 1
    return result


def _repair_partition(old_shapes, grayscale, threshold, minimum_area, resolved_candidates=None, *, unassigned=None, playable_boundary=None):
    height, width = grayscale.shape
    ids = {index: region_id for index, region_id in enumerate(old_shapes, 1)}
    labels_by_id = {region_id: label for label, region_id in ids.items()}
    resolved_candidates = resolved_candidates or {}
    partition = np.zeros((height, width), dtype=np.int32)
    bounds = playable_shape({"width": width, "height": height, "playable_boundary": playable_boundary}).bounds
    left, top, right, bottom = bounds
    active = (((np.arange(height) + .5 >= top) & (np.arange(height) + .5 < bottom))[:, None]
              & ((np.arange(width) + .5 >= left) & (np.arange(width) + .5 < right))[None, :])
    for label, region_id in ids.items():
        mask = _rasterize(old_shapes[region_id], width, height)
        partition[(mask != 0) & (partition == 0) & active] = label
    known_candidates = deepcopy(unassigned or [])
    candidates = deepcopy(known_candidates)
    for candidate in candidates:
        if candidate.get("id") in labels_by_id or not candidate.get("polygons"):
            raise GeometryRepairError(gettext('En ufordelt kandidat har ugyldig ID eller mangler geometri.'))
        label = len(ids) + 1
        ids[label] = candidate["id"]
        labels_by_id[candidate["id"]] = label
        mask = _rasterize(polygons_to_shape(candidate["polygons"]), width, height)
        partition[(mask != 0) & (partition == 0) & active] = label
    resolved_masks = []
    for decision in resolved_candidates.values():
        if decision.get("target_id") in labels_by_id and decision.get("polygons"):
            mask = (_rasterize(polygons_to_shape(decision["polygons"]), width, height) != 0) & active
            resolved_masks.append(mask)
            partition[mask] = labels_by_id[decision["target_id"]]
    gap_before = int(np.count_nonzero((partition == 0) & active))
    light = ((grayscale > threshold) & active).astype(np.uint8)
    count, components, stats, _ = cv2.connectedComponentsWithStats(light, connectivity=4)
    if count > MAX_REPAIR_COMPONENTS + 1:
        raise GeometryRepairError(gettext('Bildet har over 1 500 lyse områder. Juster linjeterskelen.'))
    matched = 0
    for label in range(1, count):
        mask = components == label
        overlaps = np.bincount(partition[mask], minlength=len(ids) + 1)
        overlaps[0] = 0
        owner = int(np.argmax(overlaps))
        total_owned = int(overlaps.sum())
        # A unique old region inside a bright component is reliable even if
        # the original contour approximation excluded some edge pixels.
        reliable = owner and total_owned and overlaps[owner] / total_owned >= .90 and total_owned >= int(stats[label, cv2.CC_STAT_AREA]) * .50
        if reliable:
            partition[mask & ((partition == 0) | (partition == owner))] = owner
            matched += 1
        unassigned = mask & (partition == 0)
        if not np.any(unassigned):
            continue
        area = int(stats[label, cv2.CC_STAT_AREA])
        kind = "omitted_area" if not total_owned and area < minimum_area else "unassigned_hole"
        candidate_id = _candidate_id(kind, unassigned)
        new_label = len(ids) + 1
        ids[new_label] = candidate_id
        partition[unassigned] = new_label
        candidates.append({"id": candidate_id, "name": (gettext('Ufordelt lyst område %(value1)s') % {'value1': len(candidates) + 1}),
                           "kind": kind, "original_area_pixels": area})
    # An isolated all-dark mark with only one surrounding light component may
    # be a tiny island, text, or dust. Keep it visible and ask, never infer sea.
    dark = ((light == 0) & active).astype(np.uint8)
    dark_count, dark_components, dark_stats, _ = cv2.connectedComponentsWithStats(dark, connectivity=8)
    if dark_count > MAX_REPAIR_COMPONENTS + 1:
        raise GeometryRepairError(gettext('Bildet har over 1 500 mørke detaljer. Juster linjeterskelen eller velg et enklere originalbilde.'))
    dark_candidate_pixels = 0
    for label in range(1, dark_count):
        left, top, cw, ch, area = [int(value) for value in dark_stats[label]]
        if left <= bounds[0] or top <= bounds[1] or left + cw >= bounds[2] or top + ch >= bounds[3]:
            continue
        mask = dark_components == label
        if any(np.count_nonzero(mask & resolved_mask) >= area * .99 for resolved_mask in resolved_masks):
            continue
        if any(np.count_nonzero(mask & (partition == labels_by_id[candidate["id"]])) >= area * .99 for candidate in known_candidates):
            continue
        halo = cv2.dilate(mask.astype(np.uint8), np.ones((3, 3), dtype=np.uint8)) != 0
        surrounding_components = np.unique(components[halo & ~mask])
        surrounding_components = surrounding_components[surrounding_components != 0]
        if len(surrounding_components) != 1:
            continue
        # A dark mark overlapping a confirmed existing land part is already
        # represented; preserve it rather than creating a competing candidate.
        owned = partition[mask]
        surrounding_owners = _neighbors(partition, mask)
        distinct_old_owners = [owner for owner in np.unique(owned) if owner and owner not in surrounding_owners and owner <= len(old_shapes)]
        if distinct_old_owners:
            continue
        candidate_id = _candidate_id("dark_island", mask)
        # The unmodified source still contains an explicitly deleted contour.
        # Preserve that decision on later previews; never infer suppression
        # just because a dark mark happens to lie in a sea polygon.
        resolved_target = resolved_candidates.get(candidate_id, {}).get("target_id")
        if resolved_target in labels_by_id:
            partition[mask] = labels_by_id[resolved_target]
            continue
        new_label = len(ids) + 1
        ids[new_label] = candidate_id
        partition[mask] = new_label
        dark_candidate_pixels += area
        candidates.append({"id": candidate_id, "name": (gettext('Mørkt isolert område %(value1)s') % {'value1': len(candidates) + 1}),
                           "kind": "dark_island", "original_area_pixels": area})
    remaining_dark = (dark != 0) & (partition == 0)
    line_pixels = int(np.count_nonzero(remaining_dark))
    if line_pixels and np.any(partition):
        # DIST_LABEL_PIXEL lets neighboring *region* labels stay distinct;
        # CCOMP would wrongly fuse any touching seeds.
        _, nearest = cv2.distanceTransformWithLabels((partition == 0).astype(np.uint8), cv2.DIST_L2, 5,
                                                     labelType=cv2.DIST_LABEL_PIXEL)
        lookup = np.zeros(int(nearest.max()) + 1, dtype=np.int32)
        occupied = partition != 0
        lookup[nearest[occupied]] = partition[occupied]
        partition[remaining_dark] = lookup[nearest[remaining_dark]]
    shapes = _raster_shapes(partition, ids)
    return shapes, candidates, {"source_available": True, "threshold": threshold, "minimum_area": minimum_area,
                                "black_line_pixels": int(np.count_nonzero(dark)) - dark_candidate_pixels,
                                "border_pixels_assigned": line_pixels, "recovered_components": matched,
                                "gap_area_before": gap_before, "dark_island_count": sum(candidate["kind"] == "dark_island" for candidate in candidates),
                                "dark_candidate_pixels": dark_candidate_pixels}


def _merge_suggestions(shapes, regions, *, keep=None):
    """Real neighbours a region can be merged with, longest shared border first.

    Land and sea may be merged with each other (the target's terrain applies);
    blocked areas only with blocked areas, so a blocked area without a blocked
    neighbour gets no entry. The suggested target has the same terrain kind
    when there is one, so the first proposal never changes land into sea.

    ``keep`` maps region IDs to their earlier, still valid entries; those
    regions are not measured again.
    """
    from .terrain import region_settings
    ids = [region_id for region_id in shapes if region_id in regions]
    tree = STRtree([shapes[region_id] for region_id in ids]) if ids else None
    kinds = {}
    for region_id in ids:
        try:
            kinds[region_id] = region_settings(regions[region_id])[0]
        except ValueError:
            kinds[region_id] = ""
    result = []
    for region_id in ids:
        if keep and region_id in keep:
            result.append(keep[region_id])
            continue
        shape = shapes[region_id]
        neighbors = []
        # In map order, so equally long borders keep their order when a
        # region elsewhere is removed and the index is built again.
        for index in sorted(tree.query(shape)):
            other_id = ids[int(index)]
            if other_id == region_id:
                continue
            if (kinds[other_id] == "blocked") != (kinds[region_id] == "blocked"):
                continue
            shared = shape.boundary.intersection(shapes[other_id].boundary).length
            if shared > 0:
                neighbors.append({"id": other_id, "shared_border": _number(shared), "kind": kinds[other_id]})
        if kinds[region_id] == "blocked" and not neighbors:
            continue
        neighbors.sort(key=lambda item: item["shared_border"], reverse=True)
        same = [item for item in neighbors if item["kind"] == kinds[region_id]]
        result.append({"source_id": region_id, "area_pixels": _number(shape.area), "kind": kinds[region_id], "neighbors": neighbors,
                       "suggested_target_id": (same or neighbors)[0]["id"] if neighbors else ""})
    return result


def _sorted_parts(shape):
    return sorted(_polygon_parts(shape), key=lambda part: (*part.bounds, part.area))


def _island_parts(shapes, regions, area=None, *, keep=None):
    """All selectable polygon parts; retain legacy IDs and their stable ordering.

    The historical name is kept for saved drafts and selections. Terrain is
    current rule metadata, never inferred from a dark or pale image component.
    ``keep`` maps region IDs to their earlier, still valid parts; only their
    names are written again, in the current language.
    """
    from .unassigned_actions import _enclosing_target
    area = area if area is not None else union_all(list(shapes.values())).envelope
    region_ids = list(shapes)
    shape_values = [shapes[key] for key in region_ids]
    tree = STRtree(shape_values)
    result = []
    for region_id, shape in shapes.items():
        if regions[region_id].get("terrain") not in TERRAIN:
            continue
        if keep and region_id in keep:
            for item in keep[region_id]:
                result.append(dict(item, name=gettext('%(value1)s – del %(value2)s') % {
                    'value1': regions[region_id].get('name', region_id), 'value2': item["part_index"] + 1}))
            continue
        parts = _sorted_parts(shape)
        for index, part in enumerate(parts):
            # Exact border tests need only bounding-box candidates. This same
            # request-local set also proves complete surrounding ownership.
            available = {region_ids[other]: shape_values[other] for other in sorted(tree.query(part))
                         if region_ids[other] != region_id}
            neighbors = [(other_id, part.boundary.intersection(other.boundary).length)
                         for other_id, other in available.items()]
            touching = [(other_id, length) for other_id, length in neighbors if length > 0]
            seas = [(other_id, length) for other_id, length in touching if regions[other_id].get("terrain") == "sea"]
            enclosing = _enclosing_target(part, available, area)
            if enclosing and regions[enclosing].get("terrain") not in TERRAIN:
                enclosing = ""
            polygons = shape_to_polygons(part)
            result.append({"id": f"islandpart-{region_id}-{index}", "source_id": region_id,
                "part_index": index, "part_count": len(parts), "name": (gettext('%(value1)s – del %(value2)s') % {'value1': regions[region_id].get('name', region_id), 'value2': index + 1}),
                "path": polygons_to_svg_path(polygons), "polygons": polygons, "area_pixels": _number(part.area),
                "neighbor_ids": [other_id for other_id, _ in touching],
                "terrain": regions[region_id]["terrain"],
                "enclosing_target_id": enclosing,
                "enclosing_target_name": regions[enclosing].get("name", enclosing) if enclosing else "",
                "can_transfer": len(parts) > 1 and any(regions[key].get("terrain") in TERRAIN for key, _ in touching),
                "can_detach": len(parts) > 1,
                "suggested_target_id": max(seas, key=lambda item: item[1])[0] if seas else ""})
    return result


def _part_operation_shapes(operation, source_id, regions, shapes):
    from .terrain import region_settings
    if source_id not in regions or regions[source_id].get("terrain") not in TERRAIN or region_settings(regions[source_id])[0] == "blocked":
        raise GeometryRepairError(gettext('Velg en eksisterende land-, kyst- eller sjøregion. Blokkerte områder kan ikke flyttes med dette verktøyet.'))
    parts = _sorted_parts(shapes[source_id])
    try:
        value = operation.get("part_index", -1)
        if isinstance(value, bool) or isinstance(value, float) and not value.is_integer():
            raise ValueError
        part_index = int(value)
    except (TypeError, ValueError, OverflowError) as error:
        raise GeometryRepairError(gettext('Velg en gyldig områdedel fra forhåndsvisningen.')) from error
    if len(parts) < 2 or not 0 <= part_index < len(parts):
        raise GeometryRepairError(gettext('Regionen må beholde minst én områdedel. Dette verktøyet flytter bare en separat del av en region med flere deler.'))
    part = parts[part_index]
    remaining = union_all([other for index, other in enumerate(parts) if index != part_index])
    if part.is_empty or not part.is_valid or remaining.is_empty or not remaining.is_valid:
        raise GeometryRepairError(gettext('Områdedelen har ugyldig geometri. Lag en ny forhåndsvisning.'))
    return part_index, part, remaining


def _move_part_records(result, source_id, target_id, part, terrain):
    for decision in result["geometry_data"].get("resolved_candidates", {}).values():
        if decision.get("target_id") != source_id or not decision.get("polygons"):
            continue
        original = polygons_to_shape(decision["polygons"])
        if original.area and original.intersection(part).area >= original.area * .99:
            decision.update(action="assign", target_id=target_id, terrain=terrain)
    for addition in result.get("assigned_areas", []):
        if addition.get("target_id") != source_id:
            continue
        original = polygons_to_shape(addition["polygons"])
        if original.area and original.intersection(part).area >= original.area * .99:
            addition.update(target_id=target_id, terrain=terrain)


def _reset_displaced_visuals(result, source_id, remaining, regions):
    """Reset only anchors removed with the part, with an explicit preview notice."""
    from .map_symbols import valid_position
    geometry = next(item for item in result["geometry_data"]["objects"]["regions"]["geometries"] if item["id"] == source_id)
    props = geometry.setdefault("properties", {})
    reset = False
    for field in ("unit_position", "fleet_position", "unit_position_auto", "fleet_position_auto", "sc_position_auto"):
        if field in props and not valid_position(remaining, props[field]):
            props.pop(field)
            reset = reset or not field.endswith("_auto")
    for field in ("coast_positions", "coast_positions_auto"):
        if not isinstance(props.get(field), dict):
            continue
        for code, point in list(props[field].items()):
            if not valid_position(remaining, point):
                props[field].pop(code)
                reset = reset or not field.endswith("_auto")
    for style in props.get("coast_label_styles", {}).values():
        if isinstance(style, dict) and "position" in style and not valid_position(remaining, style["position"]):
            style.pop("position")
            reset = True
    label = props.get("label_position")
    if props.get("label_position_manual") and isinstance(label, (list, tuple)) and len(label) == 2:
        if not valid_position(remaining, {"x": label[0], "y": label[1]}):
            props.pop("label_position", None)
            props.pop("label_position_manual", None)
            reset = True
    if reset:
        result["warnings"].append(gettext('Manuelle navn- eller enhetsplasseringer i den flyttede delen av «%(name)s» tilbakestilles til automatisk plassering. Plasseringer på delene som beholdes, endres ikke.') % {"name": regions[source_id].get("name", source_id)})


def _refresh_removed_shore_assignments(result, original_physical, moved_boundaries, shapes):
    """Drop only exact old shore contacts removed by the selected transfers.

    Names and game locations survive. Unknown/stale references, changed shore
    shapes and unused coast definitions are still reported by the usual graph
    checks; they cannot be assigned to a different coast by proximity.
    """
    from .connections import _analysis
    from .terrain import SHARED_BORDER_EPSILON
    physical = _analysis(result["map_data"], result["geometry_data"], SimpleNamespace(shapes=shapes))
    state = result["map_data"].get("connection_state", {})
    for region in result["map_data"].get("regions", []):
        region_id = region["id"]
        current = {item["id"] for item in physical["components"].get(region_id, ())}
        removed = {item["id"] for item in original_physical["components"].get(region_id, ())
                   if item["id"] not in current and item["line"].difference(moved_boundaries).length <= SHARED_BORDER_EPSILON}
        if not removed:
            continue
        assignments = state.get("coast_assignments", {}).get(region_id)
        updated = False
        if isinstance(assignments, dict):
            for component_id in removed & assignments.keys():
                assignments.pop(component_id)
                updated = True
        groups = state.get("coast_groups", {}).get(region_id)
        if isinstance(groups, dict):
            for code, components in list(groups.items()):
                if not isinstance(components, list) or not removed.intersection(components):
                    continue
                # Empty definitions remain explicit conflicts; no new shore
                # is included in an author's earlier grouping confirmation.
                groups[code] = [component for component in components if component not in removed]
                updated = True
        if updated:
            result["warnings"].append(gettext('Kysttilordningene i «%(name)s» er oppdatert fordi den flyttede delen fjernet en kystgrense. Kyst-ID-er, navn, manuelle forbindelser og øvrige kystdeler beholdes.') % {"name": region.get("name", region_id)})


def _validate_sc_positions(result, shapes):
    geometries = {geometry["id"]: geometry for geometry in result["geometry_data"]["objects"]["regions"]["geometries"]}
    for region in result["map_data"].get("regions", []):
        properties = geometries[region["id"]].setdefault("properties", {})
        position = properties.get("sc_position") or region.pop("sc_position", None)
        if not position:
            continue
        try:
            x, y = float(position["x"]), float(position["y"])
            allowed = region.get("terrain") in {"land", "coast"} or (region.get("terrain") == "blocked" and not region.get("supply_center"))
            valid = np.isfinite(x) and np.isfinite(y) and allowed and shapes[region["id"]].contains(Point(x, y))
        except (KeyError, TypeError, ValueError):
            valid = False
        if not valid:
            properties.pop("sc_position", None)
            result["warnings"].append((gettext('SC-plasseringen i «%(value1)s» lå utenfor landflaten og er tilbakestilt i forhåndsvisningen.') % {'value1': region.get('name', region['id'])}))
        else:
            properties["sc_position"] = deepcopy(position)


def _rewrite_references(value, source_id, target_id, conflicts, location="kartdata"):
    if isinstance(value, str):
        if value == source_id:
            return target_id
        return target_id + value[len(source_id):] if value.startswith(source_id + "/") else value
    if isinstance(value, list):
        return [_rewrite_references(item, source_id, target_id, conflicts, location) for item in value]
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            rewritten_key = _rewrite_references(key, source_id, target_id, conflicts, location)
            rewritten = _rewrite_references(item, source_id, target_id, conflicts, f"{location}.{key}")
            if rewritten_key in result and result[rewritten_key] != rewritten:
                conflicts.append({"kind": "reference_collision", "message": (gettext('To tilordninger kolliderer i %(location)s. Løs startoppsettet før sammenslåing.') % {'location': location}), "location": location})
            else:
                result[rewritten_key] = rewritten
        return result
    return deepcopy(value)


def _check_list_reference_collisions(original, rewritten, source_id, target_id, conflicts, location="kartdata"):
    if isinstance(original, dict) and isinstance(rewritten, dict):
        for key, item in original.items():
            if key in rewritten:
                _check_list_reference_collisions(item, rewritten[key], source_id, target_id, conflicts, f"{location}.{key}")
    elif isinstance(original, list) and isinstance(rewritten, list):
        scalar_refs = [item.split("/", 1)[0] for item in original if isinstance(item, str)]
        if source_id in scalar_refs and target_id in scalar_refs:
            conflicts.append({"kind": "reference_collision", "message": (gettext('Sammenslåingen gir dobbelt regionvalg i %(location)s. Avklar tilordningen først.') % {'location': location})})
        for reference_key in ("region", "region_id", "province", "location"):
            values = [item[reference_key].split("/", 1)[0] for item in original if isinstance(item, dict) and isinstance(item.get(reference_key), str)]
            if source_id in values and target_id in values:
                conflicts.append({"kind": "reference_collision", "message": (gettext('Flere enheter eller tilordninger havner i samme region i %(location)s. Flytt dem før sammenslåing.') % {'location': location})})
        for old, new in zip(original, rewritten):
            _check_list_reference_collisions(old, new, source_id, target_id, conflicts, location)


def _deduplicate_connections(map_data):
    connections = map_data.get("connections", [])
    result, keys = [], {}
    for connection in connections:
        if connection.get("from") == connection.get("to"):
            continue
        key = (connection.get("from"), connection.get("to"))
        if key in keys:
            old = result[keys[key]]
            old["modes"] = sorted(set(old.get("modes", [])) | set(connection.get("modes", [])))
        else:
            keys[key] = len(result)
            result.append(connection)
    map_data["connections"] = result


def _update_geographic_connections(result, shapes):
    # Fleet movement needs connected coastline components, not just two
    # coastal terrains. Reuse the same geometry as the editor's graph controls.
    from .connections import recompute_connections
    map_data = result["map_data"]
    map_data.update(recompute_connections(map_data, result["geometry_data"], analysis=SimpleNamespace(shapes=shapes)))


def apply_operations(preview, operations, *, stop_on_conflict=False, water=()):
    """Return another preview; unresolved data conflicts block its acceptance.

    ``water`` is the shapes of seas that become water inside a land region.
    """
    result = json_copy(preview)
    result.setdefault("warnings", [])
    result.setdefault("conflicts", [])
    result.setdefault("removed_ids", [])
    result.setdefault("id_map", {})
    result.setdefault("removed_region_data", [])
    result.setdefault("removed_parts", [])
    result.setdefault("assigned_areas", [])
    result["map_data"].pop("geographic_neighbors", None)
    state = result["map_data"].get("connection_state", {})
    state.pop("conflicts", None)
    state.pop("warnings", None)
    shapes = geometry_shapes(result["geometry_data"])
    # Water inside amphibious regions (21 Dec 2026) is one layer for the whole
    # map; each land region gets its share again after the change.
    from .water_areas import clean, map_water, settle as settle_water
    water_layer = map_water(result["geometry_data"])
    if water:
        water_layer = clean(union_all([water_layer, *water]))
    symbol_positions = {geometry["id"]: deepcopy(geometry.get("properties", {}).get("sc_position"))
                        for geometry in result["geometry_data"]["objects"]["regions"]["geometries"]}
    candidates = {candidate["id"]: candidate for candidate in result.get("unassigned", [])}
    candidate_shapes = {candidate_id: polygons_to_shape(candidate["polygons"]) for candidate_id, candidate in candidates.items()}
    original_physical, moved_boundaries = None, []
    # Merging regions only changes the target and the borders around it. When
    # the copy is already one noded coverage, the rest of the map is kept as
    # it is instead of measured again (seconds per merge on big maps). Every
    # other tool still recomputes the whole map.
    local = (result.get("coverage_noded") is True and result.get("region_parts_version") == 1
             and isinstance(result.get("island_parts"), list) and isinstance(result.get("suggestions"), list)
             and all(isinstance(item, dict) and "kind" in item for item in result["suggestions"]))
    earlier_regions = json_copy(result["map_data"].get("regions", [])) if local else []
    changed_ids, removed_shapes = set(), []
    for operation in operations:
        if stop_on_conflict and result.get("conflicts"):
            break
        action = operation.get("action")
        if action not in {"merge", "attach", "remove"}:
            local = False
        regions = {region["id"]: region for region in result["map_data"].get("regions", [])}
        candidate_id = operation.get("candidate_id", "")
        source_id = operation.get("source_id") or candidate_id
        target_id = operation.get("target_id", "")
        if action == "split_region":
            from .region_split import parse_split_line, split_names, split_region_shape
            from .terrain import region_settings
            if source_id not in regions or regions[source_id].get("terrain") not in TERRAIN or region_settings(regions[source_id])[0] == "blocked":
                raise GeometryRepairError(gettext('Velg én land-, kyst- eller sjøregion. Blokkerte områder kan ikke deles med dette verktøyet.'))
            points = parse_split_line(operation.get("split_line", ""))
            marker = symbol_positions.get(source_id)
            try:
                keep_point = (float(marker["x"]), float(marker["y"])) if marker else None
            except (KeyError, TypeError, ValueError):
                keep_point = None
            keep, new = split_region_shape(shapes[source_id], points, keep_point)
            old_name = regions[source_id].get("name") or source_id
            keep_name, new_name = split_names(operation, old_name)
            if original_physical is None:
                from .connections import _analysis
                original_physical = _analysis(result["map_data"], result["geometry_data"], SimpleNamespace(shapes=shapes))
            moved_boundaries.append(new.boundary)
            target_id = "region-" + uuid4().hex
            kind, override = region_settings(regions[source_id])
            created = {"id": target_id, "name": new_name, "terrain": regions[source_id]["terrain"],
                       "region_kind": kind, "coast_override": override, "supply_center": False}
            regions[source_id]["name"] = keep_name
            result["map_data"]["regions"].append(created)
            regions[target_id] = created
            _reset_displaced_visuals(result, source_id, keep, regions)
            shapes[source_id] = keep
            shapes[target_id] = new
            _move_part_records(result, source_id, target_id, new, kind)
            result.setdefault("split_regions", []).append({"source_id": source_id, "target_id": target_id,
                "source_name": old_name, "names": [keep_name, new_name],
                "area_pixels": [_number(keep.area), _number(new.area)]})
            result["warnings"].append(gettext('«%(old)s» er delt i to. «%(keep)s» beholder region-ID %(source_id)s, SC og tilordninger. «%(new)s» får ny region-ID %(id)s og samme terrengvalg, uten SC eller starttilordninger. Forbindelsene beregnes på nytt.') % {
                "old": old_name, "keep": keep_name, "source_id": source_id, "new": new_name, "id": target_id})
            continue
        if action in {"transfer_part", "detach_part"}:
            from .terrain import SHARED_BORDER_EPSILON, region_settings
            part_index, part, remaining = _part_operation_shapes(operation, source_id, regions, shapes)
            area = playable_shape(result["geometry_data"])
            others = [shape for key, shape in shapes.items() if key != source_id]
            if (part.difference(area).area > .00001
                    or part.intersection(union_all([*others, *candidate_shapes.values()])).area > .00001):
                raise GeometryRepairError(gettext('Områdedelen ligger utenfor kartet eller overlapper en annen flate. Geometrien må kontrolleres før delen flyttes.'))
            if original_physical is None:
                from .connections import _analysis
                original_physical = _analysis(result["map_data"], result["geometry_data"], SimpleNamespace(shapes=shapes))
            moved_boundaries.append(part.boundary)
            if action == "transfer_part":
                if target_id not in regions or source_id == target_id or regions[target_id].get("terrain") not in TERRAIN or region_settings(regions[target_id])[0] == "blocked":
                    raise GeometryRepairError(gettext('Velg en annen land-, kyst- eller sjøregion som mål. Blokkerte områder kan ikke brukes.'))
                target = shapes[target_id]
                if part.boundary.intersection(target.boundary).length <= SHARED_BORDER_EPSILON:
                    raise GeometryRepairError(gettext('Målregionen må dele en reell grense med områdedelen. Hjørneberøring eller nærhet er ikke nok.'))
                combined = target.union(part)
                if not combined.is_valid or abs(combined.area - target.area - part.area) > .00001:
                    raise GeometryRepairError(gettext('Flyttingen gir ugyldig geometri eller overlapp. Ingen områder er endret.'))
                shapes[target_id] = combined
                if region_settings(regions[source_id])[0] != region_settings(regions[target_id])[0]:
                    result["warnings"].append(gettext('Delen av «%(source)s» får terrenget til «%(target)s». Dette er en uttrykkelig omklassifisering av den valgte delen; resten av begge regionene beholder sine innstillinger.') % {"source": regions[source_id].get("name", source_id), "target": regions[target_id].get("name", target_id)})
                result.setdefault("transferred_parts", []).append({"source_id": source_id, "part_index": part_index,
                    "target_id": target_id, "area_pixels": _number(part.area)})
                result["warnings"].append(gettext('Områdedel %(part)s fra «%(source)s» inngår i «%(target)s». Begge region-ID-er, navn, SC og tilordninger beholdes. Bare den valgte flaten flyttes; forbindelsene beregnes på nytt.') % {"part": part_index + 1, "source": regions[source_id].get("name", source_id), "target": regions[target_id].get("name", target_id)})
            else:
                name = operation.get("name", "").strip()
                if not name or len(name) > 100:
                    raise GeometryRepairError(gettext('Gi den nye regionen et navn på opptil 100 tegn.'))
                target_id = "region-" + uuid4().hex
                kind, override = region_settings(regions[source_id])
                created = {"id": target_id, "name": name, "terrain": regions[source_id]["terrain"],
                           "region_kind": kind, "coast_override": override, "supply_center": False}
                result["map_data"]["regions"].append(created)
                regions[target_id] = created
                shapes[target_id] = part
                result.setdefault("detached_parts", []).append({"source_id": source_id, "part_index": part_index,
                    "target_id": target_id, "area_pixels": _number(part.area)})
                result["warnings"].append(gettext('Områdedel %(part)s fra «%(source)s» blir «%(target)s» med ny region-ID %(id)s og samme terrengvalg, uten SC eller starttilordninger. Kilderegionens ID og øvrige data beholdes.') % {"part": part_index + 1, "source": regions[source_id].get("name", source_id), "target": name, "id": target_id})
            _reset_displaced_visuals(result, source_id, remaining, regions)
            shapes[source_id] = remaining
            _move_part_records(result, source_id, target_id, part, region_settings(regions[target_id])[0])
            continue
        if action == "recover":
            if candidate_id not in candidates or operation.get("terrain") not in TERRAIN:
                raise GeometryRepairError(gettext('Velg et ufordelt område og bekreft land, kyst eller sjø.'))
            name = operation.get("name", "").strip()
            if not name or len(name) > 100:
                raise GeometryRepairError(gettext('Gi den nye regionen et navn på opptil 100 tegn.'))
            result["map_data"].setdefault("regions", []).append({"id": candidate_id, "name": name,
                "terrain": operation["terrain"], "supply_center": False})
            shapes[candidate_id] = candidate_shapes.pop(candidate_id)
            candidates.pop(candidate_id)
            continue
        if action == "assign":
            if candidate_id not in candidates or target_id not in regions:
                raise GeometryRepairError(gettext('Velg en ufordelt flate og en eksisterende målregion.'))
            classification = operation.get("terrain")
            if classification not in {"land", "sea"}:
                raise GeometryRepairError(gettext('Bekreft om den ufordelte flaten er land eller sjø. Originalbildet avgjør ikke dette.'))
            from .terrain import region_settings
            if region_settings(regions[target_id])[0] != classification:
                raise GeometryRepairError(gettext('Bekreftet terreng og målregion må begge være land eller begge være sjø. Land og sjø blandes ikke.'))
            addition = candidate_shapes[candidate_id]
            if addition.is_empty or not addition.is_valid:
                raise GeometryRepairError(gettext('Den ufordelte flaten har ugyldig geometri. Lag en ny forhåndsvisning.'))
            if addition.difference(playable_shape(result["geometry_data"])).area > .00001:
                raise GeometryRepairError(gettext('Den ufordelte flaten ligger utenfor det spillbare kartområdet.'))
            occupied = union_all([*shapes.values(), *[shape for key, shape in candidate_shapes.items() if key != candidate_id]])
            if addition.intersection(occupied).area > .00001:
                raise GeometryRepairError(gettext('Den ufordelte flaten overlapper en region eller en annen kandidat. Geometrien må kontrolleres først.'))
            trial_map = deepcopy(result["map_data"])
            # Candidates normally have no game assignments, but never leave
            # dangling references in older or hand-authored map data.
            references = trial_map
            conflicts = []
            rewritten = _rewrite_references(references, candidate_id, target_id, conflicts)
            _check_list_reference_collisions(references, rewritten, candidate_id, target_id, conflicts)
            if conflicts:
                result["conflicts"].extend(conflicts)
                continue
            trial_map = rewritten
            _deduplicate_connections(trial_map)
            shapes[target_id] = _clean_shape(shapes[target_id].union(addition))
            result["map_data"] = trial_map
            record = {"candidate_id": candidate_id, "target_id": target_id, "terrain": classification,
                      "area_pixels": _number(addition.area), "polygons": shape_to_polygons(addition),
                      "path": polygons_to_svg_path(shape_to_polygons(addition))}
            result["assigned_areas"].append(record)
            result["geometry_data"].setdefault("resolved_candidates", {})[candidate_id] = {
                "action": "assign", "target_id": target_id, "terrain": classification,
                "polygons": shape_to_polygons(addition),
            }
            result["id_map"][candidate_id] = target_id
            candidate_shapes.pop(candidate_id)
            candidates.pop(candidate_id)
            result["warnings"].append((gettext('Ufordelt flate %(candidate_id)s (%(value2)s kartpiksler) tilføyes «%(name)s» (%(target_id)s) som %(classification)s. Navn, region-ID, SC og eksisterende tilordninger beholdes; naboforbindelser beregnes på nytt.') % {'candidate_id': candidate_id, 'value2': _number(addition.area), 'name': regions[target_id]['name'], 'target_id': target_id, 'classification': classification}))
            continue
        if action == "remove_part":
            if source_id not in regions or target_id not in regions or source_id == target_id:
                raise GeometryRepairError(gettext('Velg en eksisterende landregion og sjøen rundt øydelen.'))
            if regions[source_id].get("terrain") not in {"land", "coast"} or regions[target_id].get("terrain") != "sea":
                raise GeometryRepairError(gettext('Bare en bekreftet land- eller kystdel kan fjernes til bekreftet sjø.'))
            parts = _sorted_parts(shapes[source_id])
            try:
                part_index = int(operation.get("part_index", -1))
            except (TypeError, ValueError) as error:
                raise GeometryRepairError(gettext('Velg en gyldig øydel fra forhåndsvisningen.')) from error
            if len(parts) < 2 or not 0 <= part_index < len(parts):
                raise GeometryRepairError(gettext('Denne regionen må beholde minst én landdel. Bruk vanlig øysletting for en hel region.'))
            part = parts[part_index]
            if part.boundary.intersection(shapes[target_id].boundary).length <= 0:
                raise GeometryRepairError(gettext('Valgt sjøregion grenser ikke til øydelen.'))
            remaining = _clean_shape(union_all([other for index, other in enumerate(parts) if index != part_index]))
            if remaining.is_empty:
                raise GeometryRepairError(gettext('Regionen kan ikke stå igjen uten landgeometri.'))
            shapes[source_id] = remaining
            shapes[target_id] = _clean_shape(shapes[target_id].union(part))
            for decision in result["geometry_data"].get("resolved_candidates", {}).values():
                if decision.get("target_id") != source_id or not decision.get("polygons"):
                    continue
                original_part = polygons_to_shape(decision["polygons"])
                if original_part.area and original_part.intersection(part).area >= original_part.area * .99:
                    decision.update(action="remove", target_id=target_id)
            for addition in result.get("assigned_areas", []):
                if addition.get("target_id") == source_id:
                    original_part = polygons_to_shape(addition["polygons"])
                    if original_part.area and original_part.intersection(part).area >= original_part.area * .99:
                        addition.update(target_id=target_id, terrain="sea")
            result["removed_parts"].append({"source_id": source_id, "part_index": part_index, "target_id": target_id,
                                             "area_pixels": _number(part.area)})
            result["warnings"].append((gettext('Øydel %(value1)s i «%(value2)s» fjernes til «%(value3)s». Region-ID %(source_id)s, navn, forsyningssenter og tilordninger beholdes på landdelene som er igjen.') % {'value1': part_index + 1, 'value2': regions[source_id].get('name'), 'value3': regions[target_id].get('name'), 'source_id': source_id}))
            continue
        if action not in {"merge", "attach", "remove"}:
            raise GeometryRepairError(gettext('Ukjent geometriverktøy.'))
        if target_id not in regions or source_id == target_id:
            raise GeometryRepairError(gettext('Velg en annen, eksisterende målregion.'))
        candidate_source = source_id in candidates
        if source_id not in shapes and not candidate_source:
            raise GeometryRepairError(gettext('Ukjent område. Lag en ny forhåndsvisning.'))
        source_shape = candidate_shapes.get(source_id) if candidate_source else shapes[source_id]
        target_shape = shapes[target_id]
        source = candidates[source_id] if candidate_source else regions[source_id]
        target = regions[target_id]
        selected_sc_position = symbol_positions.get(target_id)
        if action in {"merge", "attach"}:
            if candidate_source:
                raise GeometryRepairError(gettext('Bekreft terrenget og behold det ufordelte området som region først.'))
            from .terrain import region_settings
            source_kind, target_kind = region_settings(source)[0], region_settings(target)[0]
            if "blocked" in {source_kind, target_kind} and source_kind != target_kind:
                raise GeometryRepairError(gettext('Blokkerte områder kan bare slås sammen med andre blokkerte områder. Endre terrenget i steg 3 først hvis området skal åpnes.'))
            if action == "attach" and source_kind != target_kind:
                raise GeometryRepairError(gettext('Separate deler kan bare knyttes til en region med samme terreng. Bruk sammenslåing hvis regionene grenser til hverandre.'))
            shared = source_shape.boundary.intersection(target_shape.boundary).length
            if action == "merge" and shared <= 0:
                raise GeometryRepairError(gettext('Regionene har ingen felles grense. Bruk «Knytt sammen separate deler» for regioner som ikke grenser til hverandre.'))
            if action == "attach" and shared > 0:
                raise GeometryRepairError(gettext('Regionene har felles grense. Bruk sammenslåing.'))
            needed = []
            if operation.get("name_resolution") not in {"target", "source", "custom"}:
                needed.append({"kind": "name", "source_id": source_id, "target_id": target_id,
                               "message": (gettext('Velg hvilket navn som beholdes: «%(value1)s» eller «%(value2)s».') % {'value1': source.get('name'), 'value2': target.get('name')})})
            if target_kind == "land" and (source.get("supply_center") or target.get("supply_center")) and operation.get("sc_resolution") not in {"target", "source", "none"}:
                needed.append({"kind": "supply_center", "source_id": source_id, "target_id": target_id,
                               "message": gettext('Velg hvilket forsyningssenter og hvilken markørplassering som beholdes.')})
            if target_kind == source_kind == "land" and any("coast_override" in region for region in (source, target)):
                different_overrides = region_settings(source)[1] != region_settings(target)[1]
                if different_overrides and operation.get("coast_resolution") not in {"target", "source", "auto"}:
                    needed.append({"kind": "coast_override", "source_id": source_id, "target_id": target_id,
                                   "message": gettext('Regionene har ulike kystoverstyringer. Velg hvilken som beholdes.')})
            if needed:
                result["conflicts"].extend(needed)
                continue
        elif target.get("terrain") != "sea":
            raise GeometryRepairError(gettext('Øya må fjernes til en region som er bekreftet som sjø.'))
        elif not candidate_source and source.get("terrain") not in {"land", "coast"}:
            raise GeometryRepairError(gettext('Dette verktøyet fjerner landøyer, ikke sjøregioner eller blokkerte områder.'))
        elif source_shape.boundary.intersection(target_shape.boundary).length <= 0:
            raise GeometryRepairError(gettext('Valgt sjøregion grenser ikke til øya. Velg sjøen rundt øya.'))
        trial_map = deepcopy(result["map_data"])
        trial_regions = {region["id"]: region for region in trial_map["regions"]}
        trial_target = trial_regions[target_id]
        if action in {"merge", "attach"}:
            if target_kind == "land" and source_kind == "land" and any("coast_override" in region for region in (source, target)):
                coast_owner = source if operation.get("coast_resolution") == "source" else target
                trial_target["region_kind"] = "land"
                trial_target["coast_override"] = "auto" if operation.get("coast_resolution") == "auto" else region_settings(coast_owner)[1]
            elif "region_kind" in trial_target or "region_kind" in source:
                # The merged region keeps the target's terrain choice.
                trial_target["region_kind"] = target_kind
                trial_target.setdefault("coast_override", "auto")
            resolution = operation["name_resolution"]
            if resolution == "source":
                trial_target["name"] = source["name"]
            elif resolution == "custom":
                name = operation.get("resolved_name", "").strip()
                if not name or len(name) > 100:
                    raise GeometryRepairError(gettext('Skriv det nye regionnavnet på opptil 100 tegn.'))
                trial_target["name"] = name
            sc_resolution = operation.get("sc_resolution", "target")
            sc_owner = source if sc_resolution == "source" else target
            # Only land can hold a supply centre.
            trial_target["supply_center"] = target_kind == "land" and sc_resolution != "none" and bool(sc_owner.get("supply_center"))
            trial_target.pop("sc_position", None)
            selected_sc_position = symbol_positions.get(source_id if sc_resolution == "source" else target_id)
            if not trial_target["supply_center"]:
                selected_sc_position = None
            if target_kind != "land" and (source.get("supply_center") or target.get("supply_center")):
                result["warnings"].append(gettext('Forsyningssenteret fjernes, fordi «%(target)s» ikke er land.') % {"target": target.get("name", target_id)})
            if source_kind != target_kind:
                result["warnings"].append(gettext('«%(source)s» får terrenget til «%(target)s». Du kan endre terrenget i steg 3.') % {"source": source.get("name", source_id), "target": target.get("name", target_id)})
        trial_map["regions"] = [region for region in trial_map["regions"] if region["id"] != source_id]
        reference_conflicts = []
        if not candidate_source:
            protected = {"id", "name", "terrain", "supply_center", "sc_position", "region_kind", "coast_override", "open_sea", "open_land"}
            if action in {"merge", "attach"} and not source_kind == target_kind == "land":
                # Named coasts belong to land; they are recalculated afterwards.
                protected |= {"coasts", "coast_names"}
            for key, value in source.items():
                if key in protected:
                    continue
                if key in trial_target and trial_target[key] != value:
                    reference_conflicts.append({"kind": "metadata_collision", "message": (gettext('Regionene har forskjellige data i «%(key)s». Avklar disse før sammenslåing.') % {'key': key})})
                elif action == "remove":
                    reference_conflicts.append({"kind": "assigned_data", "message": (gettext('Øya har tilordnede data i «%(key)s». Flytt disse før sletting.') % {'key': key})})
                else:
                    trial_target[key] = _rewrite_references(value, source_id, target_id, reference_conflicts)
        # Removing an island does not silently turn assigned units or home
        # centers into sea: require resolution in their own setup editor.
        reference_fields = {key: value for key, value in trial_map.items() if key not in {"regions", "connections", "connection_state"}}
        rewritten_fields = _rewrite_references(reference_fields, source_id, target_id, reference_conflicts)
        _check_list_reference_collisions(reference_fields, rewritten_fields, source_id, target_id, reference_conflicts)
        # Movement corrections belong to the map, not to a starting position.
        # Rewrite their endpoints, then let the graph report stale coast/edge
        # conflicts. They must not prevent island removal as "assigned units".
        if "connection_state" in trial_map:
            rewritten_graph = _rewrite_references(trial_map["connection_state"], source_id, target_id, reference_conflicts, "kartforbindelser")
        else:
            rewritten_graph = None
        old_retained_regions = deepcopy(trial_map["regions"])
        rewritten_regions = _rewrite_references(old_retained_regions, source_id, target_id, reference_conflicts)
        _check_list_reference_collisions(old_retained_regions, rewritten_regions, source_id, target_id, reference_conflicts, "regiondata")
        if action == "remove" and rewritten_fields != reference_fields:
            reference_conflicts.append({"kind": "assigned_data", "message": gettext('Øya er brukt i startoppsett eller andre tilordninger. Flytt disse før sletting.')})
        if action == "remove" and rewritten_regions != old_retained_regions:
            reference_conflicts.append({"kind": "assigned_data", "message": gettext('Andre regioner har tilordninger til øya. Flytt disse før sletting.')})
        if reference_conflicts:
            result["conflicts"].extend(reference_conflicts)
            continue
        trial_map.update(rewritten_fields)
        if rewritten_graph is not None:
            trial_map["connection_state"] = rewritten_graph
        trial_map["regions"] = rewritten_regions
        trial_map["connections"] = _rewrite_references(trial_map.get("connections", []), source_id, target_id, [])
        _deduplicate_connections(trial_map)
        shapes[target_id] = _clean_shape(target_shape.union(source_shape))
        resolved = result["geometry_data"].setdefault("resolved_candidates", {})
        for decision in resolved.values():
            if decision.get("target_id") == source_id:
                decision["target_id"] = target_id
        for addition in result.get("assigned_areas", []):
            if addition.get("target_id") == source_id:
                addition["target_id"] = target_id
                if action == "remove":
                    addition["terrain"] = "sea"
        if source_id.startswith("recovered-"):
            resolved[source_id] = {"action": action, "target_id": target_id,
                                   "polygons": shape_to_polygons(source_shape)}
        symbol_positions[target_id] = deepcopy(selected_sc_position)
        symbol_positions.pop(source_id, None)
        changed_ids.add(target_id)
        changed_ids.discard(source_id)
        removed_shapes.append(source_shape)
        if candidate_source:
            local = False
            candidate_shapes.pop(source_id)
            candidates.pop(source_id)
        else:
            shapes.pop(source_id)
            result["removed_region_data"].append(deepcopy(source))
            result["warnings"].append((gettext('Region-ID %(source_id)s forsvinner. «%(value2)s» inngår i «%(value3)s» (%(target_id)s); referanser er oppdatert.') % {'source_id': source_id, 'value2': source.get('name'), 'value3': trial_target.get('name'), 'target_id': target_id}))
            if action == "remove" and source.get("supply_center"):
                result["warnings"].append((gettext('Forsyningssenteret i «%(value1)s» slettes sammen med øya.') % {'value1': source.get('name')}))
        result["removed_ids"].append(source_id)
        result["id_map"][source_id] = target_id
        result["map_data"] = trial_map
    result["unassigned"] = list(candidates.values())
    # Keep the vertices on borders against still-unassigned neighbors shared,
    # too. Noding only the assigned half leaves mismatching border segments.
    noded = _node_around({**shapes, **candidate_shapes}, changed_ids) if local and changed_ids else None
    if noded is None:
        local = False
        noded = _node_faces({**shapes, **candidate_shapes})
        result["coverage_noded"] = noded is not None
        noded = noded if noded is not None else {**shapes, **candidate_shapes}
    shapes = {region_id: noded[region_id] for region_id in shapes}
    candidate_shapes = {candidate_id: noded[candidate_id] for candidate_id in candidate_shapes}
    for candidate_id, candidate in candidates.items():
        candidate.update(polygons=shape_to_polygons(candidate_shapes[candidate_id]),
                         path=polygons_to_svg_path(shape_to_polygons(candidate_shapes[candidate_id])))
    result["unassigned"] = list(candidates.values())
    result["geometry_data"] = _shared_topology(result["geometry_data"]["width"], result["geometry_data"]["height"], shapes, result["geometry_data"])
    for geometry in result["geometry_data"]["objects"]["regions"]["geometries"]:
        properties = geometry.setdefault("properties", {})
        properties.pop("sc_position", None)
        if symbol_positions.get(geometry["id"]):
            properties["sc_position"] = deepcopy(symbol_positions[geometry["id"]])
    result["geometry_data"]["unassigned"] = deepcopy(result["unassigned"])
    # Before terrain and connections: fleets can use the water inside a region.
    if not water_layer.is_empty:
        settle_water(result["geometry_data"], result["map_data"]["regions"], shapes, water_layer)
    if any("region_kind" in region for region in result["map_data"]["regions"]):
        from .terrain import recompute_terrain
        result["map_data"] = recompute_terrain(result["map_data"], result["geometry_data"], analysis=SimpleNamespace(shapes=shapes))
    if original_physical is not None:
        _refresh_removed_shore_assignments(result, original_physical, union_all(moved_boundaries), shapes)
    _update_geographic_connections(result, shapes)
    _validate_sc_positions(result, shapes)
    regions = {region["id"]: region for region in result["map_data"]["regions"]}
    keep_suggestions = keep_parts = None
    if local:
        # A region far from every change keeps its entries: nothing it was
        # measured against has moved, been renamed or changed terrain.
        earlier = {region["id"]: region for region in earlier_regions}
        probes = [shapes[region_id] for region_id in changed_ids if region_id in shapes] + removed_shapes
        probes += [shapes[region_id] for region_id, region in regions.items() if region_id in shapes and earlier.get(region_id) != region]
        near = _near_ids(shapes, probes)
        keep_suggestions = {item["source_id"]: item for item in result["suggestions"] if item.get("source_id") in shapes and item["source_id"] not in near}
        keep_parts = defaultdict(list)
        for item in result["island_parts"]:
            if item.get("source_id") in shapes and item["source_id"] not in near:
                keep_parts[item["source_id"]].append(item)
    result["suggestions"] = _merge_suggestions(shapes, regions, keep=keep_suggestions)
    result["island_parts"] = _island_parts(shapes, regions, playable_shape(result["geometry_data"]), keep=keep_parts)
    result["region_parts_version"] = 1
    result["diagnostics"]["region_count_after"] = len(shapes)
    result["diagnostics"]["unassigned_count"] = len(candidates)
    result["diagnostics"]["unassigned_area"] = _number(sum(shape.area for shape in candidate_shapes.values()))
    if local and {"gap_area_after", "overlapping_area_after"} <= result["diagnostics"].keys():
        # A merge covers exactly the same area as before.
        return result
    all_shapes = [*shapes.values(), *candidate_shapes.values()]
    covered = union_all(all_shapes)
    result["diagnostics"]["gap_area_after"] = _number(playable_shape(result["geometry_data"]).difference(covered).area)
    result["diagnostics"]["overlapping_area_after"] = _number(sum(shape.area for shape in all_shapes) - covered.area)
    return result
