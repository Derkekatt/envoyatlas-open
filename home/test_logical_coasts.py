"""Physical island shores are not automatically independent game coasts."""
from copy import deepcopy
import json
from unittest import skipUnless

from django.test import override_settings
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely.geometry import MultiPolygon, box
from shapely.ops import unary_union

from .testing_helpers import login_local_editor
from .coast_names import snapshot_coast_metadata
from .connections import coast_audit, recompute_connections, set_connection_override, set_region_coasts
from .engine_runtime import resolve_position
from .godip_export import export_map
from .map_validation import prepare_completion
from .map_symbols import topology_shapes
from .models import MapTemplate
from .test_connections import board, edges, report_by_id, split_port
from .test_godip_export import GO, topology_from_shapes


def mainland_and_island():
    land = MultiPolygon([box(10, 10, 50, 70), box(70, 30, 75, 35)])
    shapes = {"land": land, "sea": box(0, 0, 100, 100).difference(land)}
    return board(shapes, {"sea"}), topology_from_shapes(shapes)


def split_with_island(ambiguous=False):
    shapes, _, _ = split_port()
    island = box(12, 24, 14, 26)
    shapes["port"] = MultiPolygon([shapes["port"], island])
    if ambiguous:
        # Both distinct mainland shores touch the same ocean. Its common ID
        # cannot erase the coast split (as with Spain and Mid-Atlantic).
        mainland = unary_union([shapes[key] for key in ("port", "west", "east")])
        shapes.pop("north_sea")
        shapes.pop("south_sea")
        shapes["ocean"] = box(-10, -10, 40, 40).difference(mainland)
        seas = {"ocean"}
    else:
        shapes["north_sea"] = shapes["north_sea"].difference(island)
        seas = {"north_sea", "south_sea"}
    return board(shapes, seas, {"west", "east"}), topology_from_shapes(shapes, width=30, height=30)


class LogicalCoastTests(SimpleTestCase):
    def test_island_shore_shares_root_location_and_does_not_mutate_map(self):
        data, geometry = mainland_and_island()
        before = deepcopy((data, geometry))
        result = recompute_connections(data, geometry)
        self.assertFalse(result["connection_state"]["conflicts"])
        self.assertEqual(edges(result, "fleet"), {frozenset({"land", "sea"})})
        record = report_by_id(result, geometry)["land"]
        self.assertEqual(len(record["coast_components"]), 2)
        self.assertEqual(len(record["logical_coast_groups"]), 1)
        self.assertEqual([item["id"] for item in record["fleet_locations"]], ["land"])
        self.assertEqual((data, geometry), before)

    def test_completion_does_not_create_extra_selectable_coasts(self):
        data, geometry = mainland_and_island()
        prepared = prepare_completion(data, geometry)
        self.assertTrue(prepared["report"]["valid"], prepared["report"])
        self.assertEqual(prepared["map_data"]["regions"][0].get("coasts", []), [])
        self.assertEqual(prepared["coast_proposals"][0]["coasts"], [])
        reloaded = recompute_connections(json.loads(json.dumps(prepared["map_data"])), geometry)
        self.assertEqual(reloaded["connections"], prepared["map_data"]["connections"])
        self.assertFalse(coast_audit(reloaded, geometry))

    def test_true_split_mainland_keeps_two_coasts_while_island_uses_only_north(self):
        data, geometry = split_with_island()
        result = prepare_completion(data, geometry)["map_data"]
        record = report_by_id(result, geometry)["port"]
        self.assertEqual(len(record["coast_components"]), 3)
        self.assertEqual(len(record["coasts"]), 2)
        self.assertFalse(record["ambiguous_island_coasts"])
        north = next(item for item in record["coast_components"] if item["sea_ids"] == ["north_sea"])["coast"]
        self.assertIn(frozenset({"port/" + north, "north_sea"}), edges(result, "fleet"))
        self.assertNotIn(frozenset({"port/" + north, "south_sea"}), edges(result, "fleet"))
        self.assertEqual(sum(item["coast"] == north for item in record["coast_components"]), 2)

    def test_same_ocean_on_both_mainland_sides_never_merges_true_coasts(self):
        data, geometry = split_with_island(ambiguous=True)
        result = prepare_completion(data, geometry)
        record = report_by_id(data, geometry)["port"]
        self.assertEqual(len(record["logical_coast_groups"]), 3)
        self.assertEqual(len(record["ambiguous_island_coasts"]), 1)
        self.assertFalse(result["report"]["valid"])
        self.assertIn("island_coast_assignment_required", {item["code"] for item in result["report"]["errors"]})
        self.assertEqual(result["coast_proposals"], [])
        self.assertNotIn("coasts", result["map_data"]["regions"][0])

    def test_island_with_new_direct_sea_destination_needs_author_decision(self):
        mainland, island = box(0, 0, 40, 100), box(70, 20, 80, 30)
        shapes = {"land": MultiPolygon([mainland, island]), "near": box(40, 0, 60, 100),
                  "far": box(60, 0, 100, 100).difference(island)}
        data, geometry = board(shapes, {"near", "far"}), topology_from_shapes(shapes)
        record = report_by_id(data, geometry)["land"]
        self.assertEqual(len(record["ambiguous_island_coasts"]), 1)
        self.assertFalse(prepare_completion(data, geometry)["report"]["valid"])
        assignments = {item["id"]: "islandchain" for item in record["coast_components"]}
        with self.assertRaises(ValueError):
            set_region_coasts(data, geometry, "land", ["islandchain"], assignments)
        result = set_region_coasts(data, geometry, "land", ["islandchain"], assignments, allow_disconnected=True)
        self.assertFalse(result["connection_state"]["conflicts"])

    def test_same_sea_behind_lake_and_outer_shore_is_never_silently_joined(self):
        lake = box(20, 20, 30, 30)
        main = box(10, 10, 80, 80).difference(lake)
        island = box(85, 50, 90, 55)
        land = MultiPolygon([main, island])
        shapes = {"land": land, "lake": lake, "ocean": box(0, 0, 100, 100).difference(unary_union([land, lake]))}
        data, geometry = board(shapes, {"lake", "ocean"}), topology_from_shapes(shapes)
        record = report_by_id(prepare_completion(data, geometry)["map_data"], geometry)["land"]
        self.assertEqual(len(record["coasts"]), 2)
        lake_component = next(item for item in record["coast_components"] if item["sea_ids"] == ["lake"])
        island_component = next(item for item in record["coast_components"] if item["part_index"] != lake_component["part_index"])
        self.assertNotEqual(lake_component["coast"], island_component["coast"])

    def test_legacy_island_coasts_are_warned_about_and_main_id_is_preserved(self):
        data, geometry = mainland_and_island()
        record = report_by_id(data, geometry)["land"]
        mapping = {item["id"]: "main" if item["part_index"] == 0 else "old-island" for item in record["coast_components"]}
        old = set_region_coasts(data, geometry, "land", ["main", "old-island"], mapping)
        before = deepcopy(old)
        warnings = coast_audit(old, snapshot_coast_metadata(old, geometry))
        self.assertIn("island_coasts_can_share", {item["code"] for item in warnings})
        self.assertEqual(old, before)
        proposal = report_by_id(old, geometry)["land"]["logical_coast_proposal"]
        self.assertEqual(proposal["coasts"], ["main"])
        updated = set_region_coasts(old, geometry, "land", proposal["coasts"], proposal["assignments"], names=proposal["names"])
        self.assertFalse(updated["connection_state"]["conflicts"])
        self.assertEqual(updated["regions"][0]["coasts"], ["main"])
        self.assertEqual(old, before)

    def test_manual_edges_are_not_silently_rewritten_when_old_coast_is_removed(self):
        data, geometry = mainland_and_island()
        parts = report_by_id(data, geometry)["land"]["coast_components"]
        mapping = {item["id"]: "main" if item["part_index"] == 0 else "island" for item in parts}
        data = set_region_coasts(data, geometry, "land", ["main", "island"], mapping)
        data = set_connection_override(data, geometry, "land/island", "sea", "fleet", "remove")
        proposal = report_by_id(data, geometry)["land"]["logical_coast_proposal"]
        result = set_region_coasts(data, geometry, "land", proposal["coasts"], proposal["assignments"])
        self.assertEqual(result["connection_state"]["overrides"], data["connection_state"]["overrides"])
        self.assertIn("stale_override", {item["code"] for item in result["connection_state"]["conflicts"]})


# This fixture deliberately exercises the DEBUG-only ownerless local workshop.
@override_settings(DEBUG=True)
class LogicalCoastEndpointTests(TestCase):
    def setUp(self):
        login_local_editor(self)

    def test_safe_island_group_saves_and_reloads_without_canal_confirmation(self):
        data, geometry = mainland_and_island()
        template = MapTemplate.objects.create(name="Logical coast endpoint", map_data=data, geometry_data=geometry)
        url = reverse("map_connections", kwargs={"map_id": template.id})
        proposal = report_by_id(data, geometry)["land"]["logical_coast_proposal"]
        response = self.client.post(url, {"revision": data["version"], "action": "define_coasts", "region_id": "land",
            "coasts": proposal["coasts"], "assignments": proposal["assignments"], "coast_names": proposal["names"]}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        template.refresh_from_db()
        self.assertEqual(template.geometry_data, geometry)
        reloaded = self.client.get(url).json()["graph"]
        self.assertFalse(reloaded["conflicts"])
        land = next(item for item in reloaded["regions"] if item["id"] == "land")
        self.assertEqual(len(land["fleet_locations"]), 1)
        self.assertEqual(len(land["coast_components"]), 2)


@skipUnless(GO, "Local Go executable is required")
class LogicalCoastGoDipTests(SimpleTestCase):
    def test_editor_coast_group_has_same_legal_and_illegal_fleet_and_army_moves(self):
        data, geometry = mainland_and_island()
        shapes = dict(topology_shapes(geometry))
        shapes["other"] = box(80, 80, 90, 90)
        shapes["sea"] = shapes["sea"].difference(shapes["other"])
        data, geometry = board(shapes, {"sea"}), topology_from_shapes(shapes)
        data["regions"][0]["supply_center"] = True
        next(region for region in data["regions"] if region["id"] == "other")["supply_center"] = True
        data = prepare_completion(data, geometry)["map_data"]
        rules = export_map(data, geometry)
        setup = {"id": "logical-coast-test", "map_id": rules["id"], "map_version": rules["version"],
                 "nations": ["Red", "Blue"], "homes": {"Red": ["land"], "Blue": ["other"]}}
        for unit_type, source, target, legal in (("Fleet", "land", "sea", True), ("Fleet", "sea", "land", True),
                                                 ("Army", "land", "sea", False)):
            with self.subTest(unit_type=unit_type, source=source):
                position = {"phase": {"year": 1901, "season": "Spring", "type": "Movement"},
                            "units": {source: {"nation": "Red", "type": unit_type}}}
                result = resolve_position(rules, setup, position, [{"kind": "move", "from": source, "to": target}])
                self.assertEqual(result["resolutions"][source] == "OK", legal)
                self.assertIn(target if legal else source, result["units"])
