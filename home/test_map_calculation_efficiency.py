"""Indexed candidates and one request-local resolution keep exact map rules."""
from copy import deepcopy
from unittest.mock import patch

from django.utils import translation
from shapely.geometry import MultiPolygon, Polygon, box

from . import connections, terrain
from .map_symbols import geometry_analysis
from .test_connections import board, define_port, split_port
from .test_terrain import topology_from_shapes
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase


def exhaustive_neighbors(shapes):
    """Independent all-pairs reference; no spatial index or distance guesses."""
    result = {key: set() for key in shapes}
    items = list(shapes.items())
    for index, (first, shape) in enumerate(items):
        for second, other in items[index + 1:]:
            if shape.boundary.intersection(other.boundary).length > terrain.SHARED_BORDER_EPSILON:
                result[first].add(second)
                result[second].add(first)
    return result


class IndexedGeographyTests(SimpleTestCase):
    def setUp(self):
        terrain._shared_neighbors.cache_clear()

    def test_grid_holes_islands_empty_corner_and_gaps_match_all_pairs(self):
        shapes = {f"grid{x}_{y}": box(x * 10, y * 10, (x + 1) * 10, (y + 1) * 10)
                  for x in range(8) for y in range(5)}
        lake = box(102, 2, 105, 5)
        shapes.update(mainland=box(100, 0, 110, 10).difference(lake), lake=lake,
                      islands=MultiPolygon([box(120, 0, 125, 5), box(140, 0, 145, 5)]),
                      east=box(145, 0, 150, 5), corner=box(150, 5, 155, 10),
                      gap=box(155.001, 5, 160, 10), empty=Polygon())
        analysis = type("Analysis", (), {"shapes": shapes})()
        actual = terrain.analyze_geographic_neighbors({}, analysis=analysis)
        self.assertEqual(actual, exhaustive_neighbors(shapes))
        self.assertEqual(actual["lake"], {"mainland"})
        self.assertEqual(actual["islands"], {"east"})
        self.assertFalse(actual["corner"])
        self.assertFalse(actual["gap"])

    def test_index_culls_distant_boxes_and_cached_sets_stay_independent(self):
        # 150 separated regions have no candidates; do not do 11,175 exact
        # geometry intersections merely to discover that they are distant.
        shapes = {f"r{index}": box(index * 20, 0, index * 20 + 10, 10) for index in range(150)}
        analysis = type("Analysis", (), {"shapes": shapes})()
        with patch("shapely.geometry.base.BaseGeometry.intersection", side_effect=AssertionError("Distant boxes cannot share a border")):
            first = terrain.analyze_geographic_neighbors({}, analysis=analysis)
        first["r0"].add("fake")
        self.assertFalse(terrain.analyze_geographic_neighbors({}, analysis=analysis)["r0"])
        self.assertEqual(terrain._shared_neighbors.cache_info().misses, 1)
        self.assertEqual(terrain._shared_neighbors.cache_info().maxsize, 8)

    def test_actual_vector_edit_invalidates_neighbors_but_metadata_does_not(self):
        shapes = {"a": box(0, 0, 10, 10), "b": box(10, 0, 20, 10)}
        topology = topology_from_shapes(shapes)
        expected = terrain.analyze_geographic_neighbors(topology)
        renamed = deepcopy(topology)
        renamed["objects"]["regions"]["geometries"][0]["properties"]["label_position"] = [1, 2]
        self.assertEqual(terrain.analyze_geographic_neighbors(renamed), expected)
        self.assertEqual(terrain._shared_neighbors.cache_info().misses, 1)
        changed = topology_from_shapes({"a": shapes["a"], "b": box(10.01, 0, 20, 10)})
        self.assertFalse(terrain.analyze_geographic_neighbors(changed)["a"])
        self.assertEqual(terrain._shared_neighbors.cache_info().misses, 2)


class ConnectionResolutionReuseTests(SimpleTestCase):
    def test_context_resolves_coasts_and_physical_graph_only_once(self):
        _, data, topology = split_port()
        data = define_port(data, topology)
        analysis = geometry_analysis(topology)
        with patch.object(connections, "_analysis", wraps=connections._analysis) as physical, \
                patch.object(connections, "_coast_locations", wraps=connections._coast_locations) as coasts:
            context = connections.map_connection_context(data, topology, analysis=analysis)
        physical.assert_called_once()
        coasts.assert_called_once()
        self.assertTrue(context["export_ready"])

    def test_indexed_control_lists_equal_exhaustive_edge_and_conflict_scans(self):
        _, data, topology = split_port()
        data = define_port(data, topology)
        # Keep two conflicts on the same pair, a bad named node, and repeated
        # army/fleet endpoints. Existing ordering and visibility must survive.
        data["connection_state"]["authored_connections"] = [
            {"from": "port/north", "to": "south_sea", "modes": ["fleet"]},
            {"from": "port/removed", "to": "north_sea", "modes": ["fleet"]},
            {"from": "west", "to": "east", "modes": ["army"]},
        ]
        result = connections.recompute_connections(data, topology)
        context = connections.map_connection_context(data, topology)
        locations = {item["id"]: item for item in context["locations"]}
        regions = {item["id"]: item for item in result["regions"]}
        for record in context["regions"]:
            region_id = record["id"]
            army, fleet = set(), []
            for edge in result["connections"]:
                first, second = edge.get("from"), edge.get("to")
                if first not in locations or second not in locations:
                    continue
                for own, other in ((first, second), (second, first)):
                    if locations[own]["region_id"] == region_id:
                        if "army" in edge["modes"]:
                            army.add(locations[other]["region_id"])
                        if "fleet" in edge["modes"]:
                            fleet.append(dict(from_location=own, to=other, **locations[other]))
            expected_locations = [item for item in context["locations"] if item["region_id"] == region_id and
                                  (item["terrain"] in {"sea", "coast-part"} or item["terrain"] == "coast" and not regions[region_id].get("coasts"))]
            expected_conflicts = [item for item in result["connection_state"]["conflicts"] if item.get("region_id") == region_id or
                                  item.get("from", "").split("/", 1)[0] == region_id or item.get("to", "").split("/", 1)[0] == region_id]
            self.assertEqual(record["army_connections"], sorted(army))
            self.assertEqual(record["fleet_connections"], fleet)
            self.assertEqual(record["fleet_locations"], expected_locations)
            self.assertEqual(record["conflicts"], expected_conflicts)

    def test_control_edits_cannot_leak_into_next_request_or_original_data(self):
        _, data, topology = split_port()
        data = define_port(data, topology)
        before = deepcopy((data, topology))
        first = connections.map_connection_context(data, topology)
        expected = deepcopy(first)
        first["regions"][0]["coasts"].append("fake")
        first["regions"][0]["fleet_connections"].clear()
        first["regions"][0]["coast_names"]["north"] = "Fake name"
        first["locations"][0]["name"] = "Fake province"
        first["geographic_neighbors"].clear()
        self.assertEqual(connections.map_connection_context(data, topology), expected)
        self.assertEqual((data, topology), before)

    def test_translated_conflicts_and_user_names_remain_fresh_with_warm_vectors(self):
        _, data, topology = split_port()
        data["regions"][0]["name"] = "Behold mitt navn"
        connections._physical_graph.cache_clear()
        with translation.override("nb"):
            norwegian = connections.map_connection_context(data, topology)
        with translation.override("en-gb"):
            english = connections.map_connection_context(data, topology)
        self.assertEqual(norwegian["regions"][0]["name"], english["regions"][0]["name"])
        self.assertEqual(norwegian["connections"], english["connections"])
        self.assertEqual(norwegian["geographic_neighbors"], english["geographic_neighbors"])
        self.assertNotEqual(norwegian["conflicts"][0]["message"], english["conflicts"][0]["message"])
        self.assertEqual(connections._physical_graph.cache_info().misses, 1)
