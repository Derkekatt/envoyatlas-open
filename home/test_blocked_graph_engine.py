"""Blocked geometry remains mapped, while no movement role may use it."""
from copy import deepcopy
from unittest import skipUnless

from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from shapely.geometry import box

from .connections import archive_blocked_connections, recompute_connections, set_connection_override
from .engine_runtime import resolve_position
from .godip_export import export_map
from .map_validation import prepare_completion, validation_report
from .terrain import recompute_terrain
from .test_connections import board, edges
from .test_godip_export import GO
from .test_terrain import topology_from_shapes


def blocked_board():
    shapes = {"west": box(0, 0, 40, 100), "barrier": box(40, 0, 60, 100), "east": box(60, 0, 100, 100)}
    data = board(shapes, inland_ids=shapes)
    data["regions"][1].update(terrain="blocked", region_kind="blocked", coast_override="coast")
    return data, topology_from_shapes(shapes)


class BlockedGraphTests(SimpleTestCase):
    def test_blocked_keeps_coverage_and_geographic_neighbors_without_bridging(self):
        data, geometry = blocked_board()
        before = deepcopy((data, geometry))
        result = prepare_completion(data, geometry)
        self.assertTrue(result["report"]["valid"], result["report"])
        graph = result["map_data"]
        self.assertEqual(graph["geographic_neighbors"]["barrier"], ["east", "west"])
        self.assertEqual(graph["geographic_neighbors"]["west"], ["barrier"])
        self.assertEqual(graph["connections"], [])
        self.assertFalse(any(item["code"] == "isolated_movement" and "barrier" in item["region_ids"] for item in result["report"]["warnings"]))
        self.assertEqual((data, geometry), before)
        self.assertEqual(export_map(graph)["regions"][1]["terrain"], "blocked")

    def test_coast_recalculation_cannot_unblock_even_with_forced_coast(self):
        data, geometry = blocked_board()
        data["regions"][2].update(terrain="sea", region_kind="sea")
        result = recompute_terrain(data, geometry)
        self.assertEqual(result["regions"][1]["terrain"], "blocked")
        self.assertEqual(result["regions"][1]["coast_override"], "coast")
        self.assertEqual(result["regions"][0]["terrain"], "land")
        self.assertFalse(recompute_connections(result, geometry)["connections"])

    def test_conflicting_sc_is_not_erased_before_explicit_confirmation(self):
        data, geometry = blocked_board()
        data["regions"][1].update(supply_center=True)
        result = recompute_terrain(data, geometry)
        self.assertTrue(result["regions"][1]["supply_center"])
        report = validation_report(result, geometry)
        self.assertIn("invalid_supply_center", {item["code"] for item in report["errors"]})
        with self.assertRaisesMessage(ValueError, "forsyningssenter"):
            export_map(result)

    def test_blocked_owner_and_legacy_units_are_reported(self):
        data, geometry = blocked_board()
        data["regions"][1]["owner"] = "Red"
        data["units"] = [{"region": "barrier", "nation": "Red", "type": "Army"}]
        report = validation_report(data, geometry)
        self.assertIn("blocked_owner", {item["code"] for item in report["errors"]})
        self.assertIn("blocked_reference", {item["code"] for item in report["errors"]})

    def test_manually_authored_and_override_edges_cannot_reactivate_blocked(self):
        data, geometry = blocked_board()
        edge = {"from": "west", "to": "barrier", "modes": ["army"], "note": "keep"}
        override = {"from": "barrier", "to": "east", "mode": "army", "action": "add"}
        data["connections"] = [edge]
        data["connection_state"] = {"overrides": [override]}
        result = recompute_connections(data, geometry)
        self.assertEqual(result["connections"], [])
        self.assertEqual(result["connection_state"]["authored_connections"], [edge])
        self.assertEqual(result["connection_state"]["overrides"], [override])
        self.assertEqual({item["code"] for item in result["connection_state"]["conflicts"]}, {"blocked_authored_connection", "blocked_manual_connection"})
        with self.assertRaisesMessage(ValueError, "avklares"):
            export_map(result)
        with self.assertRaisesMessage(ValueError, "Blokkerte"):
            set_connection_override(data, geometry, "west", "barrier", "army", "add")

    def test_explicit_archive_keeps_data_but_never_restores_on_unblock(self):
        data, geometry = blocked_board()
        original = {"from": "west", "to": "barrier/north", "modes": ["fleet"], "note": "manual"}
        data["regions"][1].update(coasts=["north"], coast_names={"north": "Nord"})
        data["connections"] = [original]
        data["connection_state"] = {"coast_assignments": {"barrier": {"part": "north"}}, "coast_groups": {"barrier": {"north": {"confirmed": True}}}, "overrides": [{"from": "barrier", "to": "east", "mode": "army", "action": "remove"}]}
        before = deepcopy(data)
        result = archive_blocked_connections(data, "barrier")
        archive = result["connection_state"]["blocked_archive"]["barrier"]
        self.assertEqual(archive["coasts"], ["north"])
        self.assertEqual(archive["coast_names"], {"north": "Nord"})
        self.assertEqual(archive["authored_connections"], [original])
        self.assertEqual(archive["coast_assignments"], {"part": "north"})
        self.assertFalse(result["connections"])
        self.assertFalse(result["connection_state"]["overrides"])
        self.assertNotIn("coasts", result["regions"][1])
        self.assertEqual(data, before)
        self.assertTrue(prepare_completion(result, geometry)["report"]["valid"])
        result["regions"][1].update(terrain="land", region_kind="land", coast_override="inland")
        result = recompute_connections(result, geometry)
        self.assertEqual(result["connection_state"]["blocked_archive"]["barrier"], archive)
        self.assertNotIn("coasts", result["regions"][1])
        self.assertFalse(any(not edge.get("geometry_generated") for edge in result["connections"]))

    def test_raw_export_rejects_blocked_edges_coasts_and_owner(self):
        for field in ("connections", "coasts", "owner"):
            with self.subTest(field=field):
                data, _ = blocked_board()
                if field == "connections":
                    data["connections"] = [{"from": "barrier", "to": "west", "modes": ["army"]}]
                else:
                    data["regions"][1][field] = ["north"] if field == "coasts" else "Red"
                with self.assertRaises(ValueError):
                    export_map(data)


@skipUnless(GO, "Local Go required to verify editor-generated blocked maps.")
class BlockedEditorEngineTests(SimpleTestCase):
    def fixture(self):
        # Full playable coverage; both land and sea have a legal neighbor and a
        # physical boundary to the barrier, without a path across that barrier.
        shapes = {"a": box(0, 0, 40, 50), "b": box(0, 50, 40, 100),
                  "barrier": box(40, 0, 60, 100), "sea": box(60, 0, 100, 50), "port": box(60, 50, 100, 100)}
        data, geometry = board(shapes, {"sea"}, {"a", "b"}), topology_from_shapes(shapes)
        for region in data["regions"]:
            if region["id"] == "barrier":
                region.update(terrain="blocked", region_kind="blocked")
            region["supply_center"] = region["id"] in {"a", "port"}
        data = prepare_completion(data, geometry)["map_data"]
        rules = export_map(data, geometry)
        setup = {"id": "temporary-blocked-check", "map_id": rules["id"], "map_version": rules["version"], "nations": ["Red", "Blue"], "homes": {"Red": ["a"], "Blue": ["port"]}}
        return rules, setup

    def test_real_editor_export_allows_ordinary_moves_and_blocks_barrier(self):
        rules, setup = self.fixture()
        for source, destination, unit_type, legal in (("a", "b", "Army", True), ("sea", "port", "Fleet", True), ("a", "barrier", "Army", False), ("sea", "barrier", "Fleet", False), ("a", "port", "Army", False)):
            with self.subTest(source=source, destination=destination):
                position = {"phase": {"year": 1901, "season": "Spring", "type": "Movement"}, "units": {source: {"nation": "Red", "type": unit_type}}}
                result = resolve_position(rules, setup, position, [{"kind": "move", "from": source, "to": destination}])
                self.assertIn(destination if legal else source, result["units"])
                self.assertEqual(result["resolutions"][source] == "OK", legal)

    def test_real_editor_export_rejects_blocked_build_and_retreat(self):
        rules, setup = self.fixture()
        position = {"phase": {"year": 1901, "season": "Fall", "type": "Adjustment"}, "units": {}, "supply_centers": {"a": "Red"}}
        result = resolve_position(rules, setup, position, [{"kind": "build", "from": "barrier", "unit_type": "Army"}])
        self.assertNotIn("barrier", result["units"])
        position = {"phase": {"year": 1901, "season": "Spring", "type": "Retreat"}, "units": {}, "dislodged": {"a": {"nation": "Red", "type": "Army"}}}
        result = resolve_position(rules, setup, position, [{"kind": "retreat", "from": "a", "to": "barrier"}])
        self.assertNotIn("barrier", result["units"])
