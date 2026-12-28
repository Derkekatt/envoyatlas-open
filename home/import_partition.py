"""Original-resolution image partitioning, followed by one shared vector coverage.

Bright components are evidence for separate interiors, never evidence of land
or sea. Small bright components and isolated dark marks remain explicit review
areas. Only bounded expansion into recognised dark border networks is allowed.
"""
from django.utils.translation import gettext, gettext_lazy

import base64
from hashlib import sha256
import json
from time import perf_counter
import uuid

import cv2
import numpy as np
from shapely import coverage_is_valid, coverage_simplify, union_all
from shapely.affinity import translate
from shapely.geometry import Point, box
from shapely.strtree import STRtree


MAX_COMPONENTS = 1500
MAX_DETAIL_TOLERANCE = 2.0
MAX_BORDER_LIMIT = 128
DEFAULT_DETAIL_TOLERANCE = .75
DEFAULT_BORDER_LIMIT = 32
MAX_ESTIMATED_MEMORY_BYTES = 768 * 1024 * 1024
MAX_IMPORT_RASTER_RUNS = 200_000


class ImportPartitionError(ValueError):
    pass


def validate_boundary(boundary, width, height):
    """An explicit rectangle in original-image coordinates; never silently crop."""
    if boundary is None:
        return {"x": 0, "y": 0, "width": int(width), "height": int(height)}
    if not isinstance(boundary, dict) or set(boundary) != {"x", "y", "width", "height"}:
        raise ImportPartitionError(gettext('Kartavgrensningen må ha x, y, bredde og høyde i bildepiksler.'))
    values = {}
    for key, value in boundary.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not np.isfinite(value) or int(value) != value:
            raise ImportPartitionError(gettext('Kartavgrensningen må bruke hele bildepiksler.'))
        values[key] = int(value)
    if (values["x"] < 0 or values["y"] < 0 or values["width"] < 1 or values["height"] < 1
            or values["x"] + values["width"] > width or values["y"] + values["height"] > height):
        raise ImportPartitionError(gettext('Kartavgrensningen må ligge innenfor originalbildet og ha positiv størrelse.'))
    return values


def _candidate_id(kind, mask):
    digest = sha256(np.flatnonzero(mask).astype(np.int64).tobytes()).hexdigest()[:16]
    return f"recovered-{kind}-{digest}"


def _signature(shapes):
    """Require unchanged parts, holes, and positive-length neighbours."""
    ids = list(shapes)
    array = [shapes[key] for key in ids]
    tree = STRtree(array)
    parts = {}
    neighbors = set()
    for index, shape in enumerate(array):
        components = list(shape.geoms) if shape.geom_type == "MultiPolygon" else [shape]
        parts[ids[index]] = (len(components), sum(len(part.interiors) for part in components))
        for other_index in tree.query(shape):
            other_index = int(other_index)
            if other_index > index and shape.boundary.intersection(array[other_index].boundary).length > 1e-7:
                neighbors.add((ids[index], ids[other_index]))
    return parts, neighbors


def _png_url(array):
    ok, encoded = cv2.imencode(".png", array, [cv2.IMWRITE_PNG_COMPRESSION, 6])
    if not ok:
        raise ImportPartitionError(gettext('Diagnosebildet kunne ikke lages.'))
    return "data:image/png;base64," + base64.b64encode(encoded).decode("ascii")


def _point_count(shapes):
    total = 0
    for shape in shapes.values():
        parts = list(shape.geoms) if shape.geom_type == "MultiPolygon" else [shape]
        total += sum(len(part.exterior.coords) + sum(len(hole.coords) for hole in part.interiors) for part in parts)
    return total


def _restore_protected_shapes(originals, proposed, protected):
    """Freeze small/detail-sensitive faces while keeping one complete coverage.

    Simplification has already run on the entire coverage. Its protected faces
    are replaced with their original geometry. Vacated pieces return to their
    original neighbour, and every other face is clipped by the same protected
    union. This edits each common boundary consistently on both sides.
    """
    if not protected:
        return proposed
    from .geometry_repair import _clean_shape
    old_union = union_all([originals[key] for key in protected])
    new_union = union_all([proposed[key] for key in protected])
    vacated = new_union.difference(old_union)
    return {key: originals[key] if key in protected else
            _clean_shape(union_all([shape.difference(old_union), originals[key].intersection(vacated)]))
            for key, shape in proposed.items()}


def analyze_partition(grayscale, threshold, minimum_area, *, detail_tolerance=DEFAULT_DETAIL_TOLERANCE,
                      border_limit=DEFAULT_BORDER_LIMIT, playable_boundary=None, maximum_regions=500, colors=()):
    # Lazy import avoids the legacy image_import <-> geometry_repair helpers'
    # module cycle. Existing rectangle unions and shared-arc writer are reused.
    from .geometry_repair import (
        GeometryRepairError, _node_coverage, _raster_shapes, _shared_topology,
        interior_position, shape_to_polygons,
    )
    from .image_import import polygons_to_svg_path

    started = perf_counter()
    if not np.isfinite(detail_tolerance) or not 0 <= detail_tolerance <= MAX_DETAIL_TOLERANCE:
        raise ImportPartitionError(gettext('Detaljnivået må være mellom 0 og 2 bildepiksler; lavere verdi bevarer flere detaljer.'))
    if isinstance(border_limit, bool) or int(border_limit) != border_limit or not 1 <= border_limit <= MAX_BORDER_LIMIT:
        raise ImportPartitionError(gettext('Maksimal grenseutvidelse må være mellom 1 og 128 bildepiksler.'))
    detail_tolerance, border_limit = float(detail_tolerance), int(border_limit)
    full_height, full_width = grayscale.shape
    boundary = validate_boundary(playable_boundary, full_width, full_height)
    x, y, width, height = [boundary[key] for key in ("x", "y", "width", "height")]
    image = grayscale[y:y + height, x:x + width]
    light = (image > threshold).astype(np.uint8)
    count, components, stats, _ = cv2.connectedComponentsWithStats(light, connectivity=4, ltype=cv2.CV_32S)
    if count > MAX_COMPONENTS + 1:
        raise ImportPartitionError(gettext('Bildet har over 1 500 lyse områder. Juster terskelen eller avgrens kartområdet; oppløsningen er ikke redusert.'))

    partition = components.copy()
    ids, regions, candidates = {}, [], []
    colors = tuple(colors) or ("#4b9b83", "#d77b54", "#718bc5", "#c39a43")
    omitted_pixels = 0
    for label in range(1, count):
        left, top, cw, ch, area = [int(value) for value in stats[label]]
        if area < minimum_area:
            candidate_id = _candidate_id("omitted_area", components == label)
            ids[label] = candidate_id
            omitted_pixels += area
            candidates.append({"id": candidate_id, "name": (gettext('Utelatt lyst område %(value1)s') % {'value1': len(candidates) + 1}),
                               "kind": "omitted_area", "original_area_pixels": area})
            continue
        if len(regions) >= maximum_regions:
            raise ImportPartitionError(gettext('Bildet fant mer enn 500 regioner. Øk minste regionstørrelse eller juster linjeterskelen.'))
        region_id = f"region-{uuid.uuid4().hex}"
        ids[label] = region_id
        # Preserve the old interior-centre behaviour while doing the distance
        # transform only within this component's bounding rectangle.
        mask = (components[top:top + ch, left:left + cw] == label).astype(np.uint8)
        distance = cv2.distanceTransform(cv2.copyMakeBorder(mask, 1, 1, 1, 1, cv2.BORDER_CONSTANT), cv2.DIST_L2, 5)[1:-1, 1:-1]
        cy, cx = np.unravel_index(int(np.argmax(distance)), distance.shape)
        regions.append({"id": region_id, "name": f"Region {len(regions) + 1:02d}",
                        "original_area_pixels": area, "color": colors[len(regions) % len(colors)],
                        "touches_edge": left == 0 or top == 0 or left + cw == width or top + ch == height,
                        "center": [int(x + left + cx), int(y + top + cy)]})
    if not regions:
        raise ImportPartitionError(gettext('Fant ingen regioner over minste størrelse. Senk minste regionstørrelse eller juster terskelen.'))

    dark = 1 - light
    dark_count, dark_components, dark_stats, _ = cv2.connectedComponentsWithStats(dark, connectivity=8, ltype=cv2.CV_32S)
    if dark_count > MAX_COMPONENTS + 1:
        raise ImportPartitionError(gettext('Bildet har over 1 500 mørke detaljer. Juster terskelen eller avgrens kartområdet; oppløsningen er ikke redusert.'))
    eligible = np.zeros_like(light)
    for label in range(1, dark_count):
        left, top, cw, ch, area = [int(value) for value in dark_stats[label]]
        mask = dark_components == label
        halo = (cv2.dilate(mask.astype(np.uint8), np.ones((3, 3), dtype=np.uint8)) != 0) & ~mask
        surrounding = np.unique(components[halo])
        surrounding = surrounding[surrounding != 0]
        touches_edge = left == 0 or top == 0 or left + cw == width or top + ch == height
        if len(surrounding) >= 2 or (len(surrounding) == 1 and touches_edge):
            eligible[mask] = 1
        else:
            candidate_id = _candidate_id("dark_island", mask)
            new_label = len(ids) + 1
            ids[new_label] = candidate_id
            partition[mask] = new_label
            candidates.append({"id": candidate_id, "name": (gettext('Tvetydig mørkt område %(value1)s') % {'value1': len(candidates) + 1}),
                               "kind": "dark_island", "original_area_pixels": area})

    border_pixels = 0
    if np.any(eligible):
        # Ownership comes exclusively from the original bright interiors,
        # including omitted ones. We never grow over other bright components.
        # PIXEL labels avoid diagonal component fusion in OpenCV's CCOMP mode.
        distance, nearest = cv2.distanceTransformWithLabels(dark, cv2.DIST_L2, 5,
                                                          labelType=cv2.DIST_LABEL_PIXEL)
        lookup = np.zeros(int(nearest.max()) + 1, dtype=np.int32)
        bright = light != 0
        lookup[nearest[bright]] = components[bright]
        allowed = (eligible != 0) & (distance <= border_limit)
        partition[allowed] = lookup[nearest[allowed]]
        border_pixels = int(np.count_nonzero(allowed))
        del distance, nearest, lookup, bright, allowed

    # Excessively broad dark areas are ambiguous, not silently painted as a
    # neighbour. Preserve them as individually selectable review candidates.
    missing = (partition == 0).astype(np.uint8)
    unresolved_count, unresolved, unresolved_stats, _ = cv2.connectedComponentsWithStats(missing, connectivity=4)
    if len(ids) + unresolved_count - 1 > MAX_COMPONENTS:
        raise ImportPartitionError(gettext('Over 1 500 flater må kontrolleres. Juster terskelen eller kartavgrensningen.'))
    for label in range(1, unresolved_count):
        mask = unresolved == label
        candidate_id = _candidate_id("ambiguous_dark", mask)
        new_label = len(ids) + 1
        ids[new_label] = candidate_id
        partition[mask] = new_label
        candidates.append({"id": candidate_id, "name": (gettext('For bredt mørkt område %(value1)s') % {'value1': len(candidates) + 1}),
                           "kind": "ambiguous_dark", "original_area_pixels": int(unresolved_stats[label, cv2.CC_STAT_AREA])})

    # Save the two diagnostic rasters before freeing their source arrays.
    # They use original coordinates; resizing these images in CSS does not
    # change the analysis or emitted geometry.
    mask_image = np.full(grayscale.shape, 210, dtype=np.uint8)
    mask_image[y:y + height, x:x + width] = light * 255
    boundary_mask_url = _png_url(mask_image)
    del mask_image
    color_lookup = np.zeros((len(ids) + 1, 3), dtype=np.uint8)
    candidate_ids = {candidate["id"] for candidate in candidates}
    region_color = {region["id"]: region["color"] for region in regions}
    for label, region_id in ids.items():
        color = "#a45795" if region_id in candidate_ids else region_color[region_id]
        color_lookup[label] = [int(color[index:index + 2], 16) for index in (5, 3, 1)]
    partition_image = np.full((*grayscale.shape, 3), 210, dtype=np.uint8)
    partition_image[y:y + height, x:x + width] = color_lookup[partition]
    partition_url = _png_url(partition_image)
    del partition_image, color_lookup, dark_components, unresolved, missing, eligible

    # A deliberately conservative budget covers image arrays plus the Python
    # and GEOS objects used by horizontal-run unions. Reject complexity before
    # allocating hundreds of thousands of rectangles, rather than downsample.
    raster_runs = int(np.count_nonzero(partition[:, 0]))
    raster_runs += int(np.count_nonzero((partition[:, 1:] != partition[:, :-1]) & (partition[:, 1:] != 0)))
    estimated_memory = grayscale.size * 40 + raster_runs * 1600
    if raster_runs > MAX_IMPORT_RASTER_RUNS or estimated_memory > MAX_ESTIMATED_MEMORY_BYTES:
        raise ImportPartitionError(
            gettext('Bildet har for mange små pikselgrenser for minnegrensen på omtrent 768 MB. Avgrens kartområdet, juster linjeterskelen eller last opp en uttrykkelig forenklet kopi. Bildet er ikke nedskalert automatisk.')
        )
    try:
        shapes = _raster_shapes(partition, ids)
    except GeometryRepairError as error:
        raise ImportPartitionError(str(error) + gettext(' Analysen er ikke nedskalert.')) from error
    if x or y:
        shapes = {region_id: translate(shape, xoff=x, yoff=y) for region_id, shape in shapes.items()}
    shapes = _node_coverage(shapes)
    points_before = _point_count(shapes)
    selected_box = box(x, y, x + width, y + height)
    warnings, applied = [], 0.0
    protected_count, displacement = 0, 0.0
    original_coverage = union_all(list(shapes.values()))
    values = np.asarray(list(shapes.values()), dtype=object)
    if not bool(coverage_is_valid(values)):
        raise ImportPartitionError(gettext('Pikselinndelingen ga ugyldig geometri. Importen er ikke godkjent.'))
    if detail_tolerance:
        proposed_values = coverage_simplify(values, detail_tolerance, simplify_boundary=False)
        proposed = dict(zip(shapes, proposed_values))
        # The installed GEOS algorithm uses the square root of triangle area,
        # not a strict maximum displacement. Bound actual movement separately.
        maximum_movement = max(1.0, detail_tolerance * 1.5)
        protected = {key for key, old in shapes.items()
                     if old.area <= 256
                     or old.symmetric_difference(proposed[key]).area > max(.05, old.area * .02)
                     or old.hausdorff_distance(proposed[key]) > maximum_movement}
        protected_count = len(protected)
        if any(not shapes[key].equals(proposed[key]) for key in protected):
            proposed = _node_coverage(_restore_protected_shapes(shapes, proposed, protected))
        proposed_coverage = union_all(list(proposed.values()))
        displacement = max(old.hausdorff_distance(proposed[key]) for key, old in shapes.items())
        safe = (bool(coverage_is_valid(np.asarray(list(proposed.values()), dtype=object)))
                and _signature(shapes) == _signature(proposed)
                and original_coverage.symmetric_difference(proposed_coverage).area < 1e-7
                and all(shapes[key].equals(proposed[key]) for key in protected)
                and all(old.symmetric_difference(proposed[key]).area <= max(.05, old.area * .02)
                        and old.hausdorff_distance(proposed[key]) <= maximum_movement
                        for key, old in shapes.items()))
        if safe:
            shapes, applied = proposed, detail_tolerance
        else:
            warnings.append(gettext('Utjevningen endret en øy, et hull, et naboforhold eller for mye areal og ble forkastet. Nøyaktige pikselgrenser er beholdt.'))

    assigned = {region["id"]: shapes[region["id"]] for region in regions}
    for region in regions:
        shape = shapes[region["id"]]
        if not shape.contains(Point(*region["center"])):
            region["center"] = interior_position(shape)
        polygons = shape_to_polygons(shape)
        region.update(area_pixels=shape.area, polygons=polygons, path=polygons_to_svg_path(polygons))
    region_shapes = list(assigned.values())
    region_ids = list(assigned)
    tree = STRtree(region_shapes)
    for candidate in candidates:
        shape = shapes[candidate["id"]]
        polygons = shape_to_polygons(shape)
        lengths = [(region_ids[int(index)], shape.boundary.intersection(region_shapes[int(index)].boundary).length)
                   for index in tree.query(shape)]
        lengths = [(region_id, length) for region_id, length in lengths if length > 1e-7]
        lengths.sort(key=lambda item: (-item[1], item[0]))
        candidate.update(area_pixels=shape.area, polygons=polygons, path=polygons_to_svg_path(polygons),
                         center=interior_position(shape), touches_edge=shape.boundary.intersects(selected_box.boundary),
                         neighbor_ids=[region_id for region_id, _ in lengths],
                         suggested_target_id=lengths[0][0] if lengths else "")
    geometry = _shared_topology(full_width, full_height, assigned)
    geometry.update(import_partition_version=1, playable_boundary=boundary,
                    unassigned=candidates, import_settings={"threshold": threshold, "minimum_area": minimum_area,
                    "detail_tolerance": detail_tolerance, "border_limit": border_limit})
    coverage = union_all(list(shapes.values()))
    unassigned_area = sum(shapes[candidate["id"]].area for candidate in candidates)
    diagnostics = {
        "original_width": full_width, "original_height": full_height,
        "analysis_width": width, "analysis_height": height, "downscaled": False,
        "light_pixels": int(np.count_nonzero(light)), "dark_pixels": int(np.count_nonzero(dark)),
        "border_pixels_assigned": border_pixels, "omitted_area_pixels": omitted_pixels,
        "ambiguous_dark_pixels": sum(candidate["original_area_pixels"] for candidate in candidates if candidate["kind"] != "omitted_area"),
        "unassigned_area": unassigned_area, "unassigned_count": len(candidates),
        "pixel_gap_area": int(np.count_nonzero(partition == 0)), "pixel_overlapping_area": 0,
        "vector_gap_area_before_smoothing": selected_box.difference(original_coverage).area,
        "vector_overlapping_area_before_smoothing": max(0, sum(shape.area for shape in values) - original_coverage.area),
        "vector_gap_area": selected_box.difference(coverage).area,
        "vector_overlapping_area": max(0, sum(shape.area for shape in shapes.values()) - coverage.area),
        "assigned_gap_area": selected_box.difference(union_all(region_shapes)).area,
        "points_before": points_before, "points_after": _point_count(shapes),
        "detail_tolerance_requested": detail_tolerance, "detail_tolerance_applied": applied,
        "protected_shape_count": protected_count, "maximum_boundary_displacement": displacement if applied else 0,
        "geometry_bytes": len(json.dumps(geometry, separators=(",", ":"), ensure_ascii=False).encode("utf-8")),
        "analysis_seconds": round(perf_counter() - started, 4),
        "playable_area": width * height,
        "estimated_memory_mb": round(estimated_memory / 1024**2, 1), "raster_runs": raster_runs,
    }
    return {"width": full_width, "height": full_height, "threshold": threshold, "minimum_area": minimum_area,
            "detail_tolerance": detail_tolerance, "border_limit": border_limit, "playable_boundary": boundary,
            "regions": regions, "geometry_data": geometry, "unassigned": candidates,
            "diagnostics": diagnostics, "warnings": warnings,
            "diagnostic_layers": {"boundary_mask_data_url": boundary_mask_url, "partition_data_url": partition_url}}
