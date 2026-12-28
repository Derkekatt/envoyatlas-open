"""Movement semantics for shared borders, real shorelines and stable edits."""
from copy import deepcopy
import json
from unittest.mock import patch

from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from shapely.geometry import MultiPolygon, Polygon, box

from .connections import (_physical_graph, map_connection_context, recompute_connections,
                          set_connection_override, set_region_coasts)
from .map_symbols import geometry_analysis
from .test_terrain import topology_from_shapes


def board(shapes, sea_ids=(), inland_ids=()):
    return {"schema_version": 1, "id": "stable-editor-map", "version": 7,
            "regions": [{"id": region_id, "name": region_id.title(),
                         "terrain": "sea" if region_id in sea_ids else "land" if region_id in inland_ids else "coast",
                         "supply_center": False} for region_id in shapes], "connections": []}


def edges(data, mode):
    return {frozenset((edge["from"], edge["to"])) for edge in data["connections"] if mode in edge["modes"]}


def report_by_id(data, topology):
    return {region["id"]: region for region in map_connection_context(data, topology)["regions"]}


def split_port():
    shapes = {"port": box(10, 10, 20, 20), "west": box(0, 10, 10, 20),
              "east": box(20, 10, 30, 20), "north_sea": box(0, 20, 30, 30),
              "south_sea": box(0, 0, 30, 10)}
    return shapes, board(shapes, {"north_sea", "south_sea"}, {"west", "east"}), topology_from_shapes(shapes)


def define_port(data, topology):
    components = report_by_id(data, topology)["port"]["coast_components"]
    assignments = {item["id"]: "north" if item["sea_ids"] == ["north_sea"] else "south" for item in components}
    return set_region_coasts(data, topology, "port", ["north", "south"], assignments)


class DirectConnectionTests(SimpleTestCase):
    def setUp(self):
        _physical_graph.cache_clear()

    def test_shared_land_line_generates_army_but_corner_does_not(self):
        shapes = {"a": box(0, 0, 10, 10), "b": box(10, 0, 20, 10), "corner": box(20, 10, 30, 20)}
        topology = topology_from_shapes(shapes)
        result = recompute_connections(board(shapes, inland_ids=shapes), topology)
        self.assertEqual(result["geographic_neighbors"], {"a": ["b"], "b": ["a"], "corner": []})
        self.assertEqual(edges(result, "army"), {frozenset({"a", "b"})})
        self.assertFalse(edges(result, "fleet"))

    def test_regions_with_a_border_that_also_touch_at_a_corner(self):
        # «a» and «b» share a line and, on the other side of «c», one point. Their shores never meet.
        shapes = {"west": box(0, 0, 10, 40), "a": Polygon([(10, 0), (20, 0), (20, 30), (30, 30), (30, 40), (10, 40)]),
                  "b": Polygon([(20, 0), (40, 0), (40, 30), (30, 30), (30, 20), (20, 20)]), "c": box(20, 20, 30, 30),
                  "d": box(30, 30, 40, 40), "east": box(40, 0, 50, 40)}
        self.assertEqual(shapes["a"].boundary.intersection(shapes["b"].boundary).geom_type, "GeometryCollection")
        result = recompute_connections(board(shapes, {"west", "east"}, {"c"}), topology_from_shapes(shapes))
        self.assertIn(frozenset({"a", "b"}), edges(result, "army"))
        self.assertNotIn(frozenset({"a", "b"}), edges(result, "fleet"))

    def test_adjacent_seas_connect_but_land_sea_never_gets_army(self):
        shapes = {"a": box(0, 0, 10, 10), "b": box(10, 0, 20, 10), "land": box(0, -10, 10, 0)}
        result = recompute_connections(board(shapes, {"a", "b"}), topology_from_shapes(shapes))
        self.assertEqual(edges(result, "fleet"), {frozenset({"a", "b"}), frozenset({"a", "land"})})
        self.assertFalse(edges(result, "army"))

    def test_connected_coast_at_land_border_endpoint_allows_fleet(self):
        shapes = {"a": box(0, 0, 10, 10), "b": box(10, 0, 20, 10), "sea": box(0, 10, 20, 20)}
        result = recompute_connections(board(shapes, {"sea"}), topology_from_shapes(shapes))
        self.assertEqual(edges(result, "army"), {frozenset({"a", "b"})})
        self.assertIn(frozenset({"a", "b"}), edges(result, "fleet"))
        self.assertFalse(result["connection_state"]["conflicts"])

    def test_adjacent_coast_regions_with_opposite_shores_do_not_allow_fleet(self):
        shapes = {"a": box(0, 0, 10, 20), "b": box(10, 0, 20, 20),
                  "west_sea": box(-10, 0, 0, 20), "east_sea": box(20, 0, 30, 20)}
        topology = topology_from_shapes(shapes)
        data = board(shapes, {"west_sea", "east_sea"})
        result = recompute_connections(data, topology)
        self.assertIn(frozenset({"a", "b"}), edges(result, "army"))
        self.assertNotIn(frozenset({"a", "b"}), edges(result, "fleet"))
        with self.assertRaisesMessage(ValueError, "sammenhengende"):
            set_connection_override(result, topology, "a", "b", "fleet", "add")

    def test_two_neighboring_seas_at_border_endpoint_still_have_contiguous_coast(self):
        shapes = {"a": box(0, 0, 10, 10), "b": box(10, 0, 20, 10),
                  "west_sea": box(0, 10, 10, 20), "east_sea": box(10, 10, 20, 20)}
        result = recompute_connections(board(shapes, {"west_sea", "east_sea"}), topology_from_shapes(shapes))
        self.assertIn(frozenset({"a", "b"}), edges(result, "fleet"))

    def test_north_south_coasts_require_explicit_definition_and_correct_edges(self):
        _, data, topology = split_port()
        before = deepcopy(data)
        initial = recompute_connections(data, topology)
        self.assertIn("separate_coasts_required", {item["code"] for item in initial["connection_state"]["conflicts"]})
        self.assertNotIn(frozenset({"port", "north_sea"}), edges(initial, "fleet"))
        result = define_port(initial, topology)
        self.assertFalse(result["connection_state"]["conflicts"])
        self.assertIn(frozenset({"port/north", "north_sea"}), edges(result, "fleet"))
        self.assertIn(frozenset({"port/south", "south_sea"}), edges(result, "fleet"))
        self.assertNotIn(frozenset({"port/north", "south_sea"}), edges(result, "fleet"))
        self.assertIn(frozenset({"port", "west"}), edges(result, "army"))
        self.assertEqual(data, before)
        with self.assertRaisesMessage(ValueError, "riktige separate"):
            set_connection_override(result, topology, "port", "north_sea", "fleet", "add")
        with self.assertRaisesMessage(ValueError, "sammenhengende"):
            set_connection_override(result, topology, "port/north", "south_sea", "fleet", "add")

    def test_named_single_coast_uses_its_named_node_not_parent(self):
        shapes = {"port": box(0, 0, 10, 10), "sea": box(0, 10, 10, 20)}
        topology, data = topology_from_shapes(shapes), board(shapes, {"sea"})
        component = report_by_id(data, topology)["port"]["coast_components"][0]
        result = set_region_coasts(data, topology, "port", ["north"], {component["id"]: "north"})
        self.assertEqual(edges(result, "fleet"), {frozenset({"port/north", "sea"})})
        self.assertFalse(result["connection_state"]["conflicts"])

    def test_two_split_coast_neighbors_connect_only_on_the_matching_shores(self):
        shapes = {"west": box(0, 10, 10, 20), "east": box(10, 10, 20, 20),
                  "north_sea": box(0, 20, 20, 30), "south_sea": box(0, 0, 20, 10)}
        topology, data = topology_from_shapes(shapes), board(shapes, {"north_sea", "south_sea"})
        for region_id in ("west", "east"):
            components = report_by_id(data, topology)[region_id]["coast_components"]
            assignments = {item["id"]: "north" if item["sea_ids"] == ["north_sea"] else "south" for item in components}
            data = set_region_coasts(data, topology, region_id, ["north", "south"], assignments)
        self.assertIn(frozenset({"west/north", "east/north"}), edges(data, "fleet"))
        self.assertIn(frozenset({"west/south", "east/south"}), edges(data, "fleet"))
        self.assertNotIn(frozenset({"west/north", "east/south"}), edges(data, "fleet"))
        self.assertNotIn(frozenset({"west/south", "east/north"}), edges(data, "fleet"))
        self.assertFalse(data["connection_state"]["conflicts"])

    def test_identical_island_coasts_can_share_a_game_coast_or_keep_authored_ids(self):
        islands = MultiPolygon([box(10, 10, 20, 20), box(60, 60, 70, 70)])
        shapes = {"islands": islands, "sea": box(0, 0, 100, 100).difference(islands)}
        topology, data = topology_from_shapes(shapes), board(shapes, {"sea"})
        components = report_by_id(data, topology)["islands"]["coast_components"]
        self.assertEqual(len(components), 2)
        result = set_region_coasts(data, topology, "islands", ["west", "east"],
                                   {item["id"]: coast for item, coast in zip(components, ["west", "east"])})
        self.assertEqual(edges(result, "fleet"), {frozenset({"islands/west", "sea"}), frozenset({"islands/east", "sea"})})
        self.assertFalse(result["connection_state"]["conflicts"])
        shared = set_region_coasts(data, topology, "islands", ["joined"], {item["id"]: "joined" for item in components})
        self.assertFalse(shared["connection_state"]["conflicts"])
        self.assertEqual(edges(shared, "fleet"), {frozenset({"islands/joined", "sea"})})

    def test_lake_shore_does_not_join_outer_coast(self):
        lake = box(30, 30, 50, 50)
        mainland = box(10, 10, 90, 90).difference(lake)
        shapes = {"land": mainland, "lake": lake, "ocean": box(0, 0, 100, 100).difference(box(10, 10, 90, 90))}
        topology, data = topology_from_shapes(shapes), board(shapes, {"lake", "ocean"})
        components = report_by_id(data, topology)["land"]["coast_components"]
        self.assertEqual(len(components), 2)
        result = set_region_coasts(data, topology, "land", ["inner", "outer"],
                                  {item["id"]: "inner" if item["sea_ids"] == ["lake"] else "outer" for item in components})
        self.assertNotIn(frozenset({"land/inner", "ocean"}), edges(result, "fleet"))
        self.assertFalse(result["connection_state"]["conflicts"])

    def test_disconnected_sea_is_an_explicit_conflict(self):
        shapes = {"sea": MultiPolygon([box(0, 0, 10, 10), box(30, 30, 40, 40)])}
        result = recompute_connections(board(shapes, {"sea"}), topology_from_shapes(shapes))
        self.assertIn("disconnected_sea_region", {item["code"] for item in result["connection_state"]["conflicts"]})

    def test_remove_and_reset_survive_reload_and_recomputation(self):
        shapes = {"a": box(0, 0, 10, 10), "b": box(10, 0, 20, 10), "sea": box(0, 10, 20, 20)}
        topology, data = topology_from_shapes(shapes), board(shapes, {"sea"})
        data["connections"] = [{"from": "b", "to": "a", "modes": ["army", "fleet"], "note": "old authored data"}]
        removed = set_connection_override(data, topology, "a", "b", "army", "remove")
        self.assertNotIn(frozenset({"a", "b"}), edges(removed, "army"))
        self.assertIn(frozenset({"a", "b"}), edges(removed, "fleet"))
        reloaded = recompute_connections(json.loads(json.dumps(removed)), topology)
        self.assertNotIn(frozenset({"a", "b"}), edges(reloaded, "army"))
        restored = set_connection_override(reloaded, topology, "b", "a", "army", "auto")
        self.assertIn(frozenset({"a", "b"}), edges(restored, "army"))
        self.assertEqual(restored["connections"][0]["note"], "old authored data")

    def test_author_edges_are_preserved_but_invalid_fleet_is_reported(self):
        shapes = {"a": box(0, 0, 10, 20), "b": box(10, 0, 20, 20),
                  "west_sea": box(-10, 0, 0, 20), "east_sea": box(20, 0, 30, 20)}
        topology, data = topology_from_shapes(shapes), board(shapes, {"west_sea", "east_sea"})
        edge = {"from": "a", "to": "b", "modes": ["fleet"], "special": {"retain": True}}
        data["connections"] = [edge]
        result = recompute_connections(data, topology)
        self.assertEqual(result["connections"][0], edge)
        self.assertIn("invalid_authored_connection", {item["code"] for item in result["connection_state"]["conflicts"]})
        corrected = set_connection_override(result, topology, "a", "b", "fleet", "remove")
        self.assertFalse(corrected["connection_state"]["conflicts"])

    def test_remove_can_resolve_an_authored_edge_to_missing_coast(self):
        shapes = {"a": box(0, 0, 10, 10)}
        topology, data = topology_from_shapes(shapes), board(shapes, inland_ids={"a"})
        data["connections"] = [{"from": "a/north", "to": "missing", "modes": ["fleet"]}]
        result = set_connection_override(data, topology, "a/north", "missing", "fleet", "remove")
        self.assertFalse(result["connection_state"]["conflicts"])
        self.assertEqual(result["connections"], [])

    def test_terrain_change_preserves_manual_add_and_reports_conflict(self):
        shapes = {"a": box(0, 0, 10, 10), "b": box(10, 0, 20, 10)}
        topology, data = topology_from_shapes(shapes), board(shapes, inland_ids=shapes)
        result = set_connection_override(data, topology, "a", "b", "army", "add")
        result["regions"][1]["terrain"] = "sea"
        result = recompute_connections(result, topology)
        self.assertEqual(result["connection_state"]["overrides"], [{"from": "a", "to": "b", "mode": "army", "action": "add"}])
        self.assertIn("invalid_manual_connection", {item["code"] for item in result["connection_state"]["conflicts"]})
        self.assertIn(frozenset({"a", "b"}), edges(result, "army"))

    def test_no_manual_army_bridge_across_sea_or_to_named_coast(self):
        shapes = {"a": box(0, 0, 10, 10), "sea": box(10, 0, 20, 10), "b": box(20, 0, 30, 10)}
        topology, data = topology_from_shapes(shapes), board(shapes, {"sea"})
        with self.assertRaisesMessage(ValueError, "Konvoier"):
            set_connection_override(data, topology, "a", "b", "army", "add")
        with self.assertRaisesMessage(ValueError, "land- eller kyst"):
            set_connection_override(data, topology, "a", "sea", "army", "add")

    def test_stale_coast_assignments_are_preserved_and_reported(self):
        shapes, data, topology = split_port()
        first = define_port(data, topology)
        saved_assignments = deepcopy(first["connection_state"]["coast_assignments"])
        shapes["north_sea"] = box(0, 21, 30, 30)
        second = recompute_connections(json.loads(json.dumps(first)), topology_from_shapes(shapes))
        self.assertEqual(second["connection_state"]["coast_assignments"], saved_assignments)
        self.assertIn("stale_coast_components", {item["code"] for item in second["connection_state"]["conflicts"]})

    def test_explicit_clear_of_old_coasts_after_terrain_change_preserves_authored_conflict(self):
        _, data, topology = split_port()
        defined = define_port(data, topology)
        # An authored connection must be corrected explicitly even after its
        # named coast is removed; clearing coast metadata cannot delete it.
        defined["connection_state"]["authored_connections"] = [
            {"from": "port/north", "to": "north_sea", "modes": ["fleet"], "note": "preserve"}]
        defined["regions"][0]["terrain"] = "land"
        cleared = set_region_coasts(defined, topology, "port", [], {})
        self.assertEqual(cleared["regions"][0]["coasts"], [])
        self.assertEqual(cleared["connection_state"]["coast_assignments"]["port"], {})
        self.assertEqual(cleared["connections"][0]["note"], "preserve")
        self.assertIn("invalid_authored_connection", {item["code"] for item in cleared["connection_state"]["conflicts"]})
        resolved = set_connection_override(cleared, topology, "port/north", "north_sea", "fleet", "remove")
        self.assertFalse(resolved["connection_state"]["conflicts"])
        self.assertNotIn(frozenset({"port/north", "north_sea"}), edges(resolved, "fleet"))
        reloaded = recompute_connections(json.loads(json.dumps(resolved)), topology)
        self.assertFalse(reloaded["connection_state"]["conflicts"])
        self.assertEqual(reloaded["connection_state"]["authored_connections"],
                         resolved["connection_state"]["authored_connections"])
        self.assertNotIn(frozenset({"port/north", "north_sea"}), edges(reloaded, "fleet"))
        reset = set_connection_override(reloaded, topology, "port/north", "north_sea", "fleet", "auto")
        self.assertIn("invalid_authored_connection", {item["code"] for item in reset["connection_state"]["conflicts"]})
        with self.assertRaisesMessage(ValueError, "trenger separate"):
            set_region_coasts(define_port(data, topology), topology, "port", [], {})

    def test_geographic_ids_metadata_and_input_stay_unchanged(self):
        shapes, data, topology = split_port()
        data["owner_notes"] = {"mine": ["a"]}
        data["regions"][0].update(nation="red", arbitrary={"preserve": True}, supply_center=True)
        before = deepcopy(data)
        result = define_port(data, topology)
        self.assertEqual(data, before)
        self.assertEqual(result["id"], data["id"])
        self.assertEqual(result["version"], 7)
        self.assertEqual(result["owner_notes"], data["owner_notes"])
        self.assertTrue(result["regions"][0]["supply_center"])
        self.assertEqual(result["regions"][0]["arbitrary"], {"preserve": True})

    def test_shared_analysis_and_cached_graph_avoid_duplicate_geometry_work(self):
        shapes, data, topology = split_port()
        analysis = geometry_analysis(topology)
        with patch("home.connections.geometry_analysis") as decode:
            first = recompute_connections(data, topology, analysis=analysis)
            first["regions"][0]["name"] = "Edited name"
            map_connection_context(first, topology, analysis=analysis)
            decode.assert_not_called()
        info = _physical_graph.cache_info()
        self.assertEqual(info.misses, 1)
        self.assertEqual(info.hits, 1)  # One context now reuses its resolved graph.

    def test_context_marks_exact_coast_and_searchable_target_names(self):
        _, data, topology = split_port()
        result = define_port(data, topology)
        context = map_connection_context(result, topology)
        port = next(region for region in context["regions"] if region["id"] == "port")
        self.assertEqual(port["army_connections"], ["east", "west"])
        self.assertEqual({item["from_location"] for item in port["fleet_connections"]}, {"port/north", "port/south"})
        self.assertTrue(all(item["path"].startswith("M ") for item in port["coast_components"]))
        self.assertTrue(context["export_ready"])

    def test_positive_gap_never_becomes_neighbor_or_direct_move(self):
        shapes = {"a": box(0, 0, 10, 10), "b": box(10.001, 0, 20, 10)}
        result = recompute_connections(board(shapes, inland_ids=shapes), topology_from_shapes(shapes))
        self.assertEqual(result["connections"], [])

    def test_region_names_do_not_identify_connections(self):
        shapes = {"a": box(0, 0, 10, 10), "b": box(10, 0, 20, 10)}
        data, topology = board(shapes, inland_ids=shapes), topology_from_shapes(shapes)
        data["regions"][0]["name"] = "Same name"
        data["regions"][1]["name"] = "Same name"
        result = recompute_connections(data, topology)
        self.assertIn(frozenset({"a", "b"}), edges(result, "army"))

    def test_invalid_coast_names_and_incomplete_definitions_are_rejected(self):
        _, data, topology = split_port()
        with self.assertRaisesMessage(ValueError, "små bokstaver"):
            set_region_coasts(data, topology, "port", ["North Coast"], {})
        with self.assertRaisesMessage(ValueError, "må tilordnes"):
            set_region_coasts(data, topology, "port", ["north", "south"], {})

    def test_forced_coast_without_any_sea_has_no_crash_or_fleet_edges(self):
        shapes = {"forced": box(0, 0, 10, 10)}
        result = recompute_connections(board(shapes), topology_from_shapes(shapes))
        self.assertFalse(result["connections"])
        self.assertIn("no_geographic_coast", {item["code"] for item in result["connection_state"]["warnings"]})

    def test_rewritten_self_edges_and_overrides_do_not_reappear_after_merge(self):
        shapes = {"merged": box(0, 0, 20, 10)}
        data = board(shapes, inland_ids=shapes)
        data["connection_state"] = {"authored_connections": [{"from": "merged", "to": "merged", "modes": ["army"]}],
                                    "overrides": [{"from": "merged", "to": "merged", "mode": "army", "action": "add"}]}
        result = recompute_connections(data, topology_from_shapes(shapes))
        self.assertEqual(result["connections"], [])
        self.assertFalse(result["connection_state"]["conflicts"])
        self.assertEqual(len(result["connection_state"]["authored_connections"]), 1)

    def test_authored_duplicates_merge_modes_and_preserve_distinct_metadata(self):
        shapes = {"a": box(0, 0, 10, 10), "b": box(10, 0, 20, 10), "sea": box(0, 10, 20, 20)}
        data = board(shapes, {"sea"})
        data["connections"] = [{"from": "a", "to": "b", "modes": ["army"], "first": True},
                               {"from": "b", "to": "a", "modes": ["fleet"], "second": True}]
        result = recompute_connections(data, topology_from_shapes(shapes))
        self.assertEqual(result["connections"][0], {"from": "a", "to": "b", "modes": ["army", "fleet"], "first": True, "second": True})
        self.assertFalse(result["connection_state"]["conflicts"])
        self.assertEqual(len(result["connection_state"]["authored_connections"]), 2)

    def test_conflicting_authored_metadata_blocks_export_without_losing_records(self):
        shapes = {"a": box(0, 0, 10, 10), "b": box(10, 0, 20, 10)}
        data = board(shapes, inland_ids=shapes)
        data["connections"] = [{"from": "a", "to": "b", "modes": ["army"], "owner_note": "first"},
                               {"from": "b", "to": "a", "modes": ["army"], "owner_note": "second"}]
        result = recompute_connections(data, topology_from_shapes(shapes))
        self.assertEqual(len(result["connections"]), 2)
        self.assertIn("connection_metadata_conflict", {item["code"] for item in result["connection_state"]["conflicts"]})

