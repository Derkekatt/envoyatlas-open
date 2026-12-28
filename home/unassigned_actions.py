"""Atomic additions of unassigned faces to a geometry draft.

Selecting an existing region is the terrain decision. An automatic surrounding
target is offered only when that one region owns the complete boundary, rather
than being the nearest neighbor or the neighbor with the longest border.
"""
from django.utils.translation import gettext, gettext_lazy
from math import isfinite

from shapely import union_all
from shapely.geometry import Polygon

from .geometry_repair import (
    MAX_REPAIR_COMPONENTS, GeometryRepairError, apply_operations,
    playable_shape,
)
from .map_symbols import geometry_analysis
from .terrain import SHARED_BORDER_EPSILON, region_settings


def _candidate_shape(candidate):
    """Validate the original rings before legacy decoding can repair them."""
    try:
        polygons = candidate["polygons"]
        if not isinstance(polygons, list) or not polygons:
            raise ValueError
        parts = []
        for polygon in polygons:
            if not isinstance(polygon, list) or not polygon:
                raise ValueError
            rings = []
            for ring in polygon:
                if not isinstance(ring, list) or len(ring) < 3:
                    raise ValueError
                points = []
                for point in ring:
                    if not isinstance(point, (list, tuple)) or len(point) != 2:
                        raise ValueError
                    x, y = float(point[0]), float(point[1])
                    if not isfinite(x) or not isfinite(y):
                        raise ValueError
                    points.append((x, y))
                rings.append(points)
            part = Polygon(rings[0], rings[1:])
            if part.is_empty or not part.is_valid or part.area <= 0:
                raise ValueError
            parts.append(part)
        shape = union_all(parts)
        if not shape.is_valid or sum(part.area for part in parts) - shape.area > .00001:
            raise ValueError
        return shape
    except (KeyError, TypeError, ValueError, OverflowError) as error:
        raise GeometryRepairError(gettext('En valgt ufordelt flate har ugyldig geometri. Lag en ny forhåndsvisning.')) from error


def _enclosing_target(candidate, shapes, area):
    if (candidate.is_empty or candidate.difference(area).area > .00001
            or candidate.boundary.intersects(area.boundary)):
        return ""
    boundary = candidate.boundary
    owners = []
    for region_id, shape in shapes.items():
        if shape.is_empty:
            continue
        if candidate.intersection(shape).area > .00001:
            return ""
        shared = boundary.intersection(shape.boundary)
        if shared.length > SHARED_BORDER_EPSILON:
            owners.append(region_id)
            if boundary.difference(shape.boundary).length > SHARED_BORDER_EPSILON:
                return ""
    return owners[0] if len(owners) == 1 else ""


def enclosing_candidate_targets(preview, *, analysis=None):
    """Return IDs of unambiguous complete surrounding regions, or an empty ID.

    Inner rings count too: a face between surrounding sea and a land island is
    not wholly surrounded by the sea. Adjacent unassigned faces are deliberately
    not combined implicitly; the user can select and assign them explicitly.
    """
    regions = {region["id"] for region in preview["map_data"].get("regions", [])}
    analysis = analysis if analysis is not None else geometry_analysis(preview["geometry_data"])
    shapes = {key: shape for key, shape in analysis.shapes.items()
              if key in regions}
    area = playable_shape(preview["geometry_data"])
    result = {}
    for candidate in preview.get("unassigned", []):
        candidate_id = candidate.get("id")
        if not isinstance(candidate_id, str) or not candidate_id:
            continue
        try:
            result[candidate_id] = _enclosing_target(_candidate_shape(candidate), shapes, area)
        except GeometryRepairError:
            result[candidate_id] = ""
    return result


def assign_candidates(preview, candidate_ids, target_id=None, surrounding=False, *, analysis=None):
    """Assign all selected faces on one copied preview, or reject all of them.

    The existing assign operation protects metadata, references, SC positions,
    holes, exact shared borders and the playable boundary. One operations call
    rebuilds the topology and movement graph once for the whole selection.
    """
    if (not isinstance(candidate_ids, (list, tuple))
            or not 1 <= len(candidate_ids) <= MAX_REPAIR_COMPONENTS
            or any(not isinstance(key, str) or not key for key in candidate_ids)
            or len(set(candidate_ids)) != len(candidate_ids)):
        raise GeometryRepairError(gettext('Velg én eller flere forskjellige ufordelte flater.'))
    if not isinstance(surrounding, bool):
        raise GeometryRepairError(gettext('Velg en gyldig metode for tildeling av ufordelte flater.'))
    if preview.get("conflicts"):
        raise GeometryRepairError(gettext('Avklar konfliktene i utkastet før du tilføyer flere flater.'))
    candidates = {candidate["id"]: candidate for candidate in preview.get("unassigned", [])}
    if any(key not in candidates for key in candidate_ids):
        raise GeometryRepairError(gettext('En valgt ufordelt flate finnes ikke lenger. Oppdater forhåndsvisningen.'))
    regions = {region["id"]: region for region in preview["map_data"].get("regions", [])}
    if not surrounding and (not isinstance(target_id, str) or target_id not in regions):
        raise GeometryRepairError(gettext('Velg en eksisterende målregion for de ufordelte flatene.'))
    enclosing = enclosing_candidate_targets(preview, analysis=analysis) if surrounding else {}
    operations = []
    for candidate_id in candidate_ids:
        _candidate_shape(candidates[candidate_id])
        destination = enclosing.get(candidate_id) if surrounding else target_id
        if not destination or destination not in regions:
            name = candidates[candidate_id].get("name", candidate_id)
            raise GeometryRepairError(
                (gettext('«%(name)s» er ikke fullstendig omgitt av én region. Velg målregion selv; ingen av de valgte flatene er endret.') % {'name': name})
            )
        classification, _ = region_settings(regions[destination])
        operations.append({"action": "assign", "candidate_id": candidate_id,
                           "target_id": destination, "terrain": classification})
    result = apply_operations(preview, operations, stop_on_conflict=True)
    if result.get("conflicts"):
        message = next((item.get("message") for item in result["conflicts"] if item.get("message")),
                       gettext('Tilordnede data må avklares først.'))
        raise GeometryRepairError((gettext('Ingen av de valgte flatene er endret. %(message)s') % {'message': message}))
    return result
