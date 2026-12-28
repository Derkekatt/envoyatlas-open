"""Coast identity, explicit canal rules and frozen-map review diagnostics."""
from copy import deepcopy
import json
from unittest import skipUnless

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely.geometry import box

from .coast_names import coast_display_context, snapshot_coast_metadata
from .connections import (coast_audit, map_connection_context, recompute_connections,
                          set_connection_override, set_region_coasts)
from .engine_runtime import resolve_position
from .godip_export import export_map
from .models import MapTemplate
from .test_connections import board, define_port, edges, report_by_id, split_port
from .test_godip_export import GO, topology_from_shapes


class CoastRuleAuditTests(SimpleTestCase):
    def test_canal_requires_explicit_confirmation_and_preserves_manual_corrections(self):
        _, data, geometry = split_port()
        parts = report_by_id(data, geometry)["port"]["coast_components"]
        assignments = {part["id"]: "canal" for part in parts}
        with self.assertRaises(ValueError):
            set_region_coasts(data, geometry, "port", ["canal"], assignments)
        with self.assertRaises(ValueError):
            set_region_coasts(data, geometry, "port", ["canal"], assignments, allow_disconnected="true")
        result = set_region_coasts(data, geometry, "port", ["canal"], assignments, allow_disconnected=True)
        self.assertFalse(result["connection_state"]["conflicts"])
        self.assertEqual(result["connection_state"]["coast_groups"]["port"], {"canal": sorted(assignments)})
        self.assertIn(frozenset({"port/canal", "north_sea"}), edges(result, "fleet"))
        self.assertIn(frozenset({"port/canal", "south_sea"}), edges(result, "fleet"))
        result = set_connection_override(result, geometry, "port/canal", "north_sea", "fleet", "remove")
        reloaded = recompute_connections(json.loads(json.dumps(result)), geometry)
        self.assertNotIn(frozenset({"port/canal", "north_sea"}), edges(reloaded, "fleet"))
        renamed = set_region_coasts(reloaded, geometry, "port", ["canal"], assignments, names={"canal": "Kanalkysten"})
        self.assertFalse(renamed["connection_state"]["conflicts"])
        self.assertEqual(renamed["connection_state"]["overrides"], reloaded["connection_state"]["overrides"])
        self.assertNotIn("connection_state", data)

    def test_geometry_change_cannot_extend_previously_confirmed_coast_group(self):
        shapes, data, geometry = split_port()
        assignments = {part["id"]: "canal" for part in report_by_id(data, geometry)["port"]["coast_components"]}
        result = set_region_coasts(data, geometry, "port", ["canal"], assignments, allow_disconnected=True)
        before = deepcopy(result["connection_state"])
        shapes["north_sea"] = box(0, 20, 15, 30)
        changed = topology_from_shapes(shapes)
        invalid = recompute_connections(result, changed)
        self.assertIn("stale_coast_components", {item["code"] for item in invalid["connection_state"]["conflicts"]})
        self.assertEqual(invalid["connection_state"]["coast_groups"], before["coast_groups"])
        self.assertEqual(invalid["connection_state"]["coast_assignments"], before["coast_assignments"])
        replacement = {part["id"]: "canal" for part in report_by_id(result, changed)["port"]["coast_components"]}
        with self.assertRaises(ValueError):
            set_region_coasts(result, changed, "port", ["canal"], replacement)

    def test_grouped_snapshot_preserves_every_shore_path_and_manual_removal_for_audit(self):
        _, data, geometry = split_port()
        parts = report_by_id(data, geometry)["port"]["coast_components"]
        assignments = {part["id"]: "canal" for part in parts}
        data = set_region_coasts(data, geometry, "port", ["canal"], assignments, names={"canal": "Kanalen"}, allow_disconnected=True)
        data = set_connection_override(data, geometry, "port/canal", "north_sea", "fleet", "remove")
        original = deepcopy((data, geometry))
        visual = snapshot_coast_metadata(data, geometry)
        rules = export_map(data, geometry, require_complete=False)
        path = coast_display_context(rules, visual)["port"]["canal"]["path"]
        self.assertTrue(all(part["path"] in path for part in parts))
        diagnostics = coast_audit(rules, visual)
        self.assertFalse(diagnostics, diagnostics)
        self.assertEqual((data, geometry), original)

    def test_tiny_contact_is_reported_without_deleting_any_coast_or_connection(self):
        shapes, data, _ = split_port()
        shapes["south_sea"] = box(10, 0, 11, 10)
        geometry = topology_from_shapes(shapes)
        data = define_port(data, geometry)
        before = deepcopy((data, geometry))
        warnings = coast_audit(data, geometry)
        tiny = [item for item in warnings if item["code"] == "very_short_coast_contact"]
        self.assertEqual(len(tiny), 1)
        self.assertTrue(tiny[0]["requires_manual"])
        self.assertEqual(tiny[0]["region_ids"], ["port"])
        self.assertIn(frozenset({"port/south", "south_sea"}), edges(data, "fleet"))
        self.assertEqual((data, geometry), before)

    def test_many_sea_neighbors_along_one_shore_do_not_need_multiple_coasts(self):
        shapes = {"port": box(0, 0, 20, 10), "sea1": box(0, 10, 10, 20), "sea2": box(10, 10, 20, 20)}
        geometry, data = topology_from_shapes(shapes), board(shapes, {"sea1", "sea2"})
        result = recompute_connections(data, geometry)
        self.assertFalse(coast_audit(result, geometry))
        self.assertEqual(len(report_by_id(result, geometry)["port"]["coast_components"]), 1)
        self.assertEqual(result["regions"][0].get("coasts", []), [])

    def test_tiny_land_interruption_is_reviewed_without_joining_coasts(self):
        # A thin neighboring land finger reaches the sea halfway along a
        # coastal border, reproducing the imported Rusland diagnosis.
        shapes = {"port": box(0, 0, 20, 10), "sea": box(0, 10, 20, 20).difference(box(9, 10, 10, 11)),
                  "finger": box(9, 10, 10, 11)}
        geometry = topology_from_shapes(shapes)
        data = board(shapes, {"sea"}, {"finger"})
        parts = report_by_id(data, geometry)["port"]["coast_components"]
        self.assertEqual(len(parts), 2)
        result = set_region_coasts(data, geometry, "port", ["west", "east"],
                                   {part["id"]: code for part, code in zip(parts, ["west", "east"])})
        before = deepcopy(result)
        warning = next(item for item in coast_audit(result, geometry) if item["code"] == "short_coast_separation")
        self.assertEqual(warning["region_ids"], ["port"])
        self.assertTrue(warning["requires_manual"])
        self.assertEqual(result, before)
        self.assertEqual(len(result["regions"][0]["coasts"]), 2)

    def test_legacy_frozen_snapshot_uses_exact_saved_shore_paths_and_does_not_mutate(self):
        _, data, geometry = split_port()
        data = define_port(data, geometry)
        visual = snapshot_coast_metadata(data, geometry)
        visual.pop("connection_metadata")
        for part in visual["objects"]["regions"]["geometries"]:
            part.get("properties", {}).pop("coast_component_ids", None)
        rules = export_map(data, geometry, require_complete=False)
        before = deepcopy((rules, visual))
        self.assertFalse(coast_audit(rules, visual))
        self.assertEqual((rules, visual), before)

    def test_frozen_snapshot_without_mapping_is_reported_and_keeps_graph(self):
        _, data, geometry = split_port()
        rules = export_map(define_port(data, geometry), geometry, require_complete=False)
        before = deepcopy(rules)
        warning = next(item for item in coast_audit(rules, geometry) if item["code"] == "snapshot_coast_mapping_unavailable")
        self.assertEqual(warning["region_ids"], ["port"])
        self.assertTrue(warning["requires_manual"])
        self.assertEqual(rules, before)
        self.assertFalse(any(item["code"] == "invalid_authored_connection" for item in coast_audit(rules, geometry)))

    def test_missing_generated_edge_is_a_recompute_hint_without_changing_locked_graph(self):
        shapes = {"a": box(0, 0, 10, 10), "b": box(10, 0, 20, 10)}
        geometry = topology_from_shapes(shapes)
        data = board(shapes, inland_ids=shapes)
        before = deepcopy(data)
        warnings = coast_audit(data, geometry)
        self.assertEqual(warnings[0]["code"], "movement_graph_needs_recompute")
        self.assertTrue(warnings[0]["requires_rebuild"])
        self.assertEqual(data, before)


class CoastGroupingEndpointTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("coast-group-author")
        self.client.force_login(self.owner)
        _, data, geometry = split_port()
        self.board = MapTemplate.objects.create(owner=self.owner, name="Kanalutkast", map_data=data, geometry_data=geometry)
        self.url = reverse("map_connections", kwargs={"map_id": self.board.id})
        self.assignments = {part["id"]: "canal" for part in report_by_id(data, geometry)["port"]["coast_components"]}

    def save_group(self, **extra):
        return self.client.post(self.url, {"revision": self.board.map_data["version"], "action": "define_coasts",
            "region_id": "port", "coasts": ["canal"], "assignments": self.assignments,
            "coast_names": {"canal": "Kanalkysten"}, **extra}, content_type="application/json")

    def test_unconfirmed_group_is_rejected_atomically_then_confirmed_group_survives_reload(self):
        original = deepcopy((self.board.map_data, self.board.geometry_data))
        self.assertEqual(self.save_group().status_code, 400)
        self.board.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data), original)
        response = self.save_group(allow_disconnected=True)
        self.assertEqual(response.status_code, 200, response.content)
        self.board.refresh_from_db()
        self.assertEqual(self.board.geometry_data, original[1])
        record = next(region for region in self.client.get(self.url).json()["graph"]["regions"] if region["id"] == "port")
        self.assertFalse(record["conflicts"])
        self.assertEqual(record["coast_groups"], {"canal": sorted(self.assignments)})
        self.assertEqual({item["from_location"] for item in record["fleet_connections"]}, {"port/canal"})

    def test_other_user_and_stale_page_cannot_confirm_group(self):
        before = deepcopy(self.board.map_data)
        self.client.force_login(get_user_model().objects.create_user("other-coast-group-author"))
        self.assertEqual(self.save_group(allow_disconnected=True).status_code, 403)
        self.client.force_login(self.owner)
        self.assertEqual(self.save_group(allow_disconnected=True, revision=0).status_code, 409)
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data, before)


@skipUnless(GO, "Go is required to check the coast rules in the actual engine.")
class CustomCoastEngineTests(SimpleTestCase):
    def fixture(self):
        _, data, geometry = split_port()
        data = define_port(data, geometry)
        for region in data["regions"]:
            if region["id"] in {"port", "east"}:
                region["supply_center"] = True
        rules = export_map(data, geometry, require_complete=False)
        setup = {"id": "temporary-coast-check", "map_id": rules["id"], "map_version": rules["version"],
                 "nations": ["Red", "Blue"], "homes": {"Red": ["port"], "Blue": ["east"]}}
        return rules, setup

    def test_support_reaches_province_even_when_named_destination_coast_is_unreachable(self):
        rules, setup = self.fixture()
        position = {"phase": {"year": 1901, "season": "Spring", "type": "Movement"}, "units": {
            "north_sea": {"type": "Fleet", "nation": "Red"},
            "south_sea": {"type": "Fleet", "nation": "Red"},
            "port/north": {"type": "Fleet", "nation": "Blue"}}}
        orders = [{"kind": "move", "from": "south_sea", "to": "port/south"},
                  {"kind": "support_move", "from": "north_sea", "supported_from": "south_sea", "to": "port/south"}]
        checked = resolve_position(rules, setup, position, orders, validate=True)
        self.assertEqual(checked["validations"]["north_sea"], "OK")
        result = resolve_position(rules, setup, position, orders)
        self.assertEqual(result["units"]["port/south"]["nation"], "Red")
        # The north-only fleet has no free legal retreat and GoDip removes it.
        self.assertNotIn("port/north", result["units"])
        self.assertNotIn("port/north", result.get("dislodged", {}))

    def test_movement_build_and_retreat_require_correct_named_coast(self):
        rules, setup = self.fixture()
        for source, target, legal in (("north_sea", "port/north", True), ("north_sea", "port/south", False),
                                       ("port/north", "south_sea", False), ("port/north", "port/south", False)):
            with self.subTest(source=source, target=target):
                position = {"phase": {"year": 1901, "season": "Spring", "type": "Movement"},
                            "units": {source: {"nation": "Red", "type": "Fleet"}}}
                result = resolve_position(rules, setup, position, [{"kind": "move", "from": source, "to": target}])
                self.assertIn(target if legal else source, result["units"])
                self.assertEqual(result["resolutions"][source] == "OK", legal)
        for location, legal in (("port", False), ("port/north", True), ("port/south", True)):
            with self.subTest(build=location):
                position = {"phase": {"year": 1901, "season": "Fall", "type": "Adjustment"},
                            "units": {}, "supply_centers": {"port": "Red"}}
                result = resolve_position(rules, setup, position, [{"kind": "build", "from": location, "unit_type": "Fleet"}])
                self.assertEqual(result["resolutions"][location] == "OK", legal)
                self.assertEqual(location in result["units"], legal)
        for destination, legal in (("north_sea", True), ("south_sea", False), ("port/south", False)):
            with self.subTest(retreat=destination):
                position = {"phase": {"year": 1901, "season": "Spring", "type": "Retreat"}, "units": {},
                            "dislodged": {"port/north": {"nation": "Red", "type": "Fleet"}}}
                result = resolve_position(rules, setup, position, [{"kind": "retreat", "from": "port/north", "to": destination}])
                self.assertEqual(destination in result["units"], legal)

    def test_support_hold_also_uses_province_reach_without_relocating_fleet(self):
        rules, setup = self.fixture()
        position = {"phase": {"year": 1901, "season": "Spring", "type": "Movement"}, "units": {
            "north_sea": {"type": "Fleet", "nation": "Red"}, "port/south": {"type": "Fleet", "nation": "Red"},
            "south_sea": {"type": "Fleet", "nation": "Blue"}}}
        orders = [{"kind": "support_hold", "from": "north_sea", "target": "port/south"},
                  {"kind": "move", "from": "south_sea", "to": "port/south"}]
        checked = resolve_position(rules, setup, position, orders, validate=True)
        self.assertEqual(checked["validations"]["north_sea"], "OK")
        result = resolve_position(rules, setup, position, orders)
        self.assertEqual(result["units"]["port/south"]["nation"], "Red")
        self.assertNotIn("port/north", result["units"])

    def test_confirmed_canal_changes_reach_without_adding_direct_sea_or_army_bridges(self):
        _, data, geometry = split_port()
        assignments = {part["id"]: "canal" for part in report_by_id(data, geometry)["port"]["coast_components"]}
        data = set_region_coasts(data, geometry, "port", ["canal"], assignments, allow_disconnected=True)
        for region in data["regions"]:
            if region["id"] in {"port", "east"}:
                region["supply_center"] = True
        rules = export_map(data, geometry, require_complete=False)
        setup = {"id": "temporary-canal-check", "map_id": rules["id"], "map_version": rules["version"],
                 "nations": ["Red", "Blue"], "homes": {"Red": ["port"], "Blue": ["east"]}}
        position = {"phase": {"year": 1901, "season": "Spring", "type": "Movement"},
                    "units": {"port/canal": {"nation": "Red", "type": "Fleet"}}}
        moved = resolve_position(rules, setup, position, [{"kind": "move", "from": "port/canal", "to": "south_sea"}])
        self.assertIn("south_sea", moved["units"])
        self.assertNotIn(frozenset({"north_sea", "south_sea"}), edges(data, "fleet"))
        self.assertFalse(any("sea" in location for edge in edges(data, "army") for location in edge))
