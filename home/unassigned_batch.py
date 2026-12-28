"""Automatic targets and an assignment list for unassigned faces.

A face gets a *certain* target only when exactly one region can own it:

* ``enclosed``: one region surrounds the face completely (as before);
* ``group``: a cluster of touching unassigned faces is surrounded by one region;
* ``edge``: the face (or its cluster) lies between one region and the edge of
  the playable map, where no other region can claim it.

Every other face only gets a *suggestion*: the neighbour with the longest shared
border. Suggestions are never applied without the user's choice. The user can
collect many face → region choices in a list in the browser and calculate them
all at once; the whole list is applied in one operation, or not at all.
"""
import json

from django.utils.translation import gettext
from shapely import STRtree, union_all

from .geometry_repair import MAX_REPAIR_COMPONENTS, GeometryRepairError, apply_operations, playable_shape
from .map_symbols import geometry_analysis
from .terrain import SHARED_BORDER_EPSILON, region_settings
from .unassigned_actions import _candidate_shape, _enclosing_target

AUTOMATIC_RULES = ("enclosed", "group", "edge")
# Dark isolated shapes may be real islands; they are never queued automatically.
MANUAL_KINDS = frozenset({"dark_island"})


def _single_owner(shape, regions, tree, ids, area):
    """The one region sharing every border that is not on the map edge, else ''."""
    if shape.is_empty or shape.difference(area).area > .00001:
        return ""
    boundary = shape.boundary
    inner = boundary.difference(area.boundary.buffer(1e-7)) if boundary.intersects(area.boundary) else boundary
    if inner.length <= SHARED_BORDER_EPSILON:
        return ""
    owners = []
    for index in tree.query(shape.buffer(1e-6)):
        region_id = ids[int(index)]
        region = regions[region_id]
        if shape.intersection(region).area > .00001:
            return ""
        if inner.intersection(region.boundary).length > SHARED_BORDER_EPSILON:
            owners.append(region_id)
            if inner.difference(region.boundary.buffer(1e-7)).length > SHARED_BORDER_EPSILON:
                return ""
    return owners[0] if len(owners) == 1 else ""


def candidate_targets(preview, *, analysis=None):
    """{candidate_id: {target_id, rule, suggested_id, kind}} for every face.

    ``target_id`` is set only for the certain cases in AUTOMATIC_RULES;
    ``suggested_id`` names the neighbour with the longest shared border.
    """
    region_kinds = {region["id"]: region_settings(region)[0] for region in preview["map_data"].get("regions", [])}
    analysis = analysis if analysis is not None else geometry_analysis(preview["geometry_data"])
    regions = {key: shape for key, shape in analysis.shapes.items() if key in region_kinds and not shape.is_empty}
    ids = list(regions)
    area = playable_shape(preview["geometry_data"])
    faces, kinds = {}, {}
    for candidate in preview.get("unassigned", []):
        candidate_id = candidate.get("id")
        if not isinstance(candidate_id, str) or not candidate_id:
            continue
        try:
            faces[candidate_id] = _candidate_shape(candidate)
        except GeometryRepairError:
            continue
        kinds[candidate_id] = candidate.get("kind", "")
    result = {key: {"target_id": "", "rule": "", "suggested_id": "", "kind": kinds[key]} for key in faces}
    if not ids or not faces:
        return result
    tree = STRtree([regions[key] for key in ids])
    for key, shape in faces.items():
        target = _enclosing_target(shape, regions, area)
        if target:
            result[key].update(target_id=target, rule="enclosed")
        best, length = "", SHARED_BORDER_EPSILON
        for index in tree.query(shape.buffer(1e-6)):
            region_id = ids[int(index)]
            if region_kinds.get(region_id) == "blocked":
                continue
            shared = shape.boundary.intersection(regions[region_id].boundary).length
            if shared > length:
                best, length = region_id, shared
        result[key]["suggested_id"] = target or best
    # Touching unassigned faces form clusters; a cluster surrounded by one
    # region (and perhaps the map edge) belongs wholly to that region.
    keys = list(faces)
    face_tree = STRtree([faces[key] for key in keys])
    parent = {key: key for key in keys}

    def root(key):
        while parent[key] != key:
            parent[key] = parent[parent[key]]
            key = parent[key]
        return key

    for key in keys:
        shape = faces[key]
        for index in face_tree.query(shape.buffer(1e-6)):
            other = keys[int(index)]
            if other != key and shape.boundary.intersection(faces[other].boundary).length > SHARED_BORDER_EPSILON:
                parent[root(other)] = root(key)
    clusters = {}
    for key in keys:
        clusters.setdefault(root(key), []).append(key)
    for members in clusters.values():
        if all(result[key]["rule"] for key in members):
            continue
        shape = union_all([faces[key] for key in members]) if len(members) > 1 else faces[members[0]]
        owner = _single_owner(shape, regions, tree, ids, area)
        if not owner or region_kinds.get(owner) == "blocked":
            continue
        rule = "edge" if shape.boundary.intersects(area.boundary) else "group"
        for key in members:
            if not result[key]["rule"]:
                result[key].update(target_id=owner, rule=rule, suggested_id=owner)
    return result


def automatic_assignments(targets):
    """The certain list entries that may be queued with one click."""
    return [{"candidate_id": key, "target_id": item["target_id"]} for key, item in targets.items()
            if item["rule"] in AUTOMATIC_RULES and item["target_id"] and item["kind"] not in MANUAL_KINDS]


def parse_assignments(value):
    """Validate the JSON list sent by the assignment list form."""
    try:
        items = json.loads(value) if isinstance(value, str) else value
    except ValueError as error:
        raise GeometryRepairError(gettext('Listen over tildelinger kunne ikke leses. Last siden på nytt.')) from error
    if (not isinstance(items, list) or not 1 <= len(items) <= MAX_REPAIR_COMPONENTS
            or any(not isinstance(item, dict) or set(item) != {"candidate_id", "target_id"}
                   or not all(isinstance(item[key], str) and 0 < len(item[key]) <= 200 for key in item)
                   for item in items)):
        raise GeometryRepairError(gettext('Legg minst én ufordelt flate og en målregion i listen før du beregner.'))
    if len({item["candidate_id"] for item in items}) != len(items):
        raise GeometryRepairError(gettext('Hver ufordelt flate kan bare stå én gang i listen.'))
    return [{"candidate_id": item["candidate_id"], "target_id": item["target_id"]} for item in items]


def assign_batch(preview, assignments):
    """Apply a whole list of face → region choices in one calculation, or none."""
    if preview.get("conflicts"):
        raise GeometryRepairError(gettext('Avklar konfliktene i utkastet før du tilføyer flere flater.'))
    candidates = {candidate["id"]: candidate for candidate in preview.get("unassigned", [])}
    regions = {region["id"]: region for region in preview["map_data"].get("regions", [])}
    operations = []
    for item in assignments:
        candidate_id, target_id = item["candidate_id"], item["target_id"]
        if candidate_id not in candidates:
            raise GeometryRepairError(gettext('En flate i listen finnes ikke lenger. Fjern den fra listen og prøv igjen.'))
        if target_id not in regions:
            raise GeometryRepairError(gettext('En målregion i listen finnes ikke lenger. Velg et nytt mål for flaten.'))
        classification, _ = region_settings(regions[target_id])
        if classification not in {"land", "sea"}:
            raise GeometryRepairError(gettext('Blokkerte områder kan ikke få ufordelte flater. Velg en land- eller sjøregion.'))
        _candidate_shape(candidates[candidate_id])
        operations.append({"action": "assign", "candidate_id": candidate_id,
                           "target_id": target_id, "terrain": classification})
    result = apply_operations(preview, operations, stop_on_conflict=True)
    if result.get("conflicts"):
        message = next((item.get("message") for item in result["conflicts"] if item.get("message")),
                       gettext('Tilordnede data må avklares først.'))
        raise GeometryRepairError((gettext('Ingen av flatene i listen er endret. %(message)s') % {'message': message}))
    return result
