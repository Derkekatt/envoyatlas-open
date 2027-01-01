"""Land/sea classification and coast status from shared visual boundaries.

The rule graph may contain special fleet or army connections, so it is not
evidence of a geographic coastline. Only shared line segments in the current
vector geometry are used here; point contacts and nearby shores are ignored.
Water inside an amphibious region counts as sea for the land that meets it
(home/inner_shores.py).
"""
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy
from functools import lru_cache
from types import MappingProxyType

from shapely import STRtree

from .map_symbols import geometry_analysis


REGION_KINDS = frozenset({"land", "sea", "blocked"})
COAST_OVERRIDES = frozenset({"auto", "coast", "inland"})
SHARED_BORDER_EPSILON = 1e-7  # Map coordinates, not display pixels.


@lru_cache(maxsize=8)
def _shared_neighbors(shape_items):
    """Cache immutable adjacency, independently of terrain and symbol edits."""
    neighbors = {region_id: set() for region_id, _ in shape_items}
    boundaries = {region_id: shape.boundary for region_id, shape in shape_items}
    # An index only narrows bounding-box candidates. The exact shared-line
    # test below still decides adjacency, including holes and multipart land.
    # Keep this inside the existing bounded immutable geometry cache.
    tree = STRtree([shape for _, shape in shape_items])
    for index, (region_id, shape) in enumerate(shape_items):
        if shape.is_empty:
            continue
        for other_index in tree.query(shape):
            if other_index <= index:
                continue
            other_id, _ = shape_items[other_index]
            shared_length = boundaries[region_id].intersection(boundaries[other_id]).length
            if shared_length > SHARED_BORDER_EPSILON:
                neighbors[region_id].add(other_id)
                neighbors[other_id].add(region_id)
    return MappingProxyType({region_id: frozenset(adjacent) for region_id, adjacent in neighbors.items()})


def analyze_geographic_neighbors(geometry_data, *, analysis=None):
    """Return independent sets of region IDs sharing a positive-length border.

    A supplied request-local analysis avoids a second geometry decoding pass.
    Multipart regions and holes are included by the existing Shapely shapes.
    Unrepaired gaps from a source image are deliberately not guessed across.
    """
    analysis = analysis if analysis is not None else geometry_analysis(geometry_data)
    shape_items = tuple(sorted(analysis.shapes.items(), key=lambda item: item[0]))
    return {region_id: set(adjacent) for region_id, adjacent in _shared_neighbors(shape_items).items()}


def region_settings(region, *, initialize_legacy=True):
    """Read saved choices, preserving manually selected coast on older maps."""
    kind = region.get("region_kind", region.get("terrain") if region.get("terrain") in {"sea", "blocked"} else "land")
    override = region.get("coast_override")
    if override is None:
        override = "coast" if initialize_legacy and region.get("terrain") == "coast" else "auto"
    if kind not in REGION_KINDS:
        raise ValueError(gettext('Velg land eller sjø, eller merk regionen som blokkert område.'))
    if override not in COAST_OVERRIDES:
        raise ValueError(gettext('Velg Automatisk, Tving kyst eller Tving innland.'))
    return kind, override


def stale_sea_coasts(map_data):
    """IDs of sea regions that still carry fleet coasts from an earlier terrain."""
    assignments = map_data.get("connection_state", {}).get("coast_assignments", {})
    assignments = assignments if isinstance(assignments, dict) else {}
    return [region["id"] for region in map_data.get("regions", [])
            if region.get("terrain") == "sea" and (region.get("coasts") or assignments.get(region["id"]))]


def _drop_sea_coasts(map_data, region_id, region):
    # A sea has no coastline of its own. Fleet coasts made automatically while
    # the region was coastal would otherwise be drawn on the sea and block the
    # map. Nothing can refer to them: a fleet in a sea uses the plain region.
    for field in ("coasts", "coast_names"):
        region.pop(field, None)
    state = map_data.get("connection_state")
    if isinstance(state, dict):
        for field in ("coast_assignments", "coast_groups"):
            if isinstance(state.get(field), dict):
                state[field].pop(region_id, None)


def refresh_water_coasts(map_data, geometry_data, *, analysis=None):
    """Mark, in place, land that meets the water inside an amphibious region as coast.

    Maps saved before 29 December 2026 call it inland. Nothing else about the
    terrain is computed again, and a region the author keeps inland stays so.
    Returns the regions that became coast.
    """
    inland = [region for region in map_data.get("regions", [])
              if region.get("terrain") == "land" and region_settings(region) == ("land", "auto")]
    if not inland:
        return []
    from .inner_shores import coastal_by_water
    coastal = coastal_by_water(map_data, geometry_data, analysis=analysis)
    found = [region for region in inland if region["id"] in coastal]
    for region in found:
        region["terrain"] = "coast"
    return found


def recompute_terrain(map_data, geometry_data, *, analysis=None, initialize_legacy=True):
    """Return a copied map with saved choices and computed land/coast/sea.

    Overrides remain saved while a region is sea and become effective again
    if it is changed back to land. Other map data and stable IDs are
    preserved, and so are separate fleet coasts on land. A region that is sea
    loses its fleet coasts; step 4 proposes them again if it becomes coastal.
    This function does not save a map or change its revision; the existing
    editing transaction handles that.
    """
    result = deepcopy(map_data)
    regions = result.get("regions", [])
    kinds = {}
    for region in regions:
        kind, override = region_settings(region, initialize_legacy=initialize_legacy)
        region["region_kind"] = kind
        region["coast_override"] = override
        kinds[region["id"]] = kind
    neighbors = analyze_geographic_neighbors(geometry_data, analysis=analysis)
    from .inner_shores import coastal_by_water
    by_water = coastal_by_water(result, geometry_data, analysis=analysis)
    for region in regions:
        kind = region["region_kind"]
        override = region["coast_override"]
        if kind == "blocked":
            # Conflicting SC/coast assignments are deliberately preserved for
            # the editor's explicit conflict confirmation and validator.
            region["terrain"] = "blocked"
        elif kind == "sea":
            region["terrain"] = "sea"
            region["supply_center"] = False
            _drop_sea_coasts(result, region["id"], region)
        elif override == "coast":
            region["terrain"] = "coast"
        elif override == "inland":
            region["terrain"] = "land"
        else:
            has_sea_border = any(kinds.get(other_id) == "sea" for other_id in neighbors.get(region["id"], ()))
            region["terrain"] = "coast" if has_sea_border or region["id"] in by_water else "land"
    return result
