"""Human-readable coasts keep stable node IDs and frozen visual snapshots."""
from copy import deepcopy
from unittest import skipUnless

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely.geometry import MultiPolygon, box

from .coast_names import coast_display_context, location_label, snapshot_coast_metadata
from .connections import map_connection_context, recompute_connections, set_connection_override, set_region_coasts
from .godip_export import export_map
from .map_snapshots import snapshot_map
from .map_validation import prepare_completion
from .models import MapTemplate, MapVersion, StartSetup
from .setup_service import empty_setup
from .test_godip_export import topology_from_shapes
from . import test_godip_export as engine_fixture


def coast_board():
    shapes = {"port": box(10, 10, 20, 20), "west": box(0, 10, 10, 20),
              "east": box(20, 10, 30, 20), "north_sea": box(0, 20, 30, 30),
              "south_sea": box(0, 0, 30, 10)}
    geometry = topology_from_shapes(shapes, 30, 30)
    data = {"schema_version": 1, "id": "3named-coast-map", "version": 1,
            "regions": [{"id": rid, "name": rid, "terrain": "sea" if rid.endswith("sea") else "coast" if rid == "port" else "land",
                         "supply_center": False} for rid in shapes], "connections": []}
    components = next(region for region in map_connection_context(data, geometry)["regions"] if region["id"] == "port")["coast_components"]
    assignments = {component["id"]: "north" if component["sea_ids"] == ["north_sea"] else "south" for component in components}
    data = set_region_coasts(data, geometry, "port", ["north", "south"], assignments,
                             names={"north": "Nordkysten", "south": "Sørkysten"})
    return data, geometry, assignments


class CoastDisplayTests(SimpleTestCase):
    @skipUnless(engine_fixture.GO, "Go is required for named-coast engine checks.")
    def test_display_names_leave_correct_and_wrong_coast_moves_unchanged_in_godip(self):
        from .engine_runtime import resolve_position
        data, geometry, assignments = coast_board()
        data = set_region_coasts(data, geometry, "port", ["north", "south"], assignments,
                                 names={"north": "Nordre strand", "south": "Søndre strand"})
        for region in data["regions"]:
            if region["id"] in {"west", "east"}:
                region["supply_center"] = True
        rules = export_map(data, geometry)
        setup = {"id": "coast-display-test", "map_id": rules["id"], "map_version": rules["version"],
                 "nations": ["Red", "Blue"], "homes": {"Red": ["west"], "Blue": ["east"]}}
        for source, target, legal in (("north_sea", "port/north", True), ("north_sea", "port/south", False),
                                      ("port/north", "north_sea", True), ("port/north", "south_sea", False)):
            with self.subTest(source=source, target=target):
                position = {"phase": {"year": 1901, "season": "Spring", "type": "Movement"},
                            "units": {source: {"nation": "Red", "type": "Fleet"}}}
                result = resolve_position(rules, setup, position, [{"kind": "move", "from": source, "to": target}])
                self.assertIn(target if legal else source, result["units"])
                self.assertEqual(result["resolutions"][source] == "OK", legal)

    def test_rename_changes_only_labels_not_node_ids_edges_or_manual_corrections(self):
        data, geometry, assignments = coast_board()
        data = set_connection_override(data, geometry, "port/north", "north_sea", "fleet", "remove")
        canonical = export_map(data, geometry)
        before = deepcopy(data)
        renamed = set_region_coasts(data, geometry, "port", ["north", "south"], assignments,
                                   names={"north": "  Nordre strand  ", "south": "Sørkysten"})
        self.assertEqual(data, before)
        self.assertEqual(export_map(renamed, geometry), canonical)
        self.assertEqual(renamed["connection_state"]["overrides"], data["connection_state"]["overrides"])
        self.assertEqual(renamed["regions"][0]["coast_names"]["north"], "Nordre strand")
        context = map_connection_context(renamed, geometry)
        location = next(node for node in context["locations"] if node["id"] == "port/north")
        self.assertEqual(location["coast_name"], "Nordre strand")
        self.assertEqual(location["name"], "port / Nordre strand")
        self.assertNotIn("coast_names", canonical["regions"][0])

    def test_invalid_or_duplicate_display_names_are_rejected_without_changes(self):
        data, geometry, assignments = coast_board()
        before = deepcopy(data)
        for names in ({"north": "", "south": "Sør"}, {"north": " Nord ", "south": "nord"},
                      {"north": "n"}, {"north": "n" * 101, "south": "Sør"}, ["Nord", "Sør"]):
            with self.subTest(names=names), self.assertRaises(ValueError):
                set_region_coasts(data, geometry, "port", ["north", "south"], assignments, names=names)
        self.assertEqual(data, before)

    def test_one_continuous_shore_beside_multiple_seas_stays_one_fleet_coast(self):
        shapes = {"port": box(0, 0, 20, 10), "sea_a": box(0, 10, 10, 20), "sea_b": box(10, 10, 20, 20)}
        geometry = topology_from_shapes(shapes, 20, 20)
        data = {"schema_version": 1, "id": "connected-shore", "version": 1, "connections": [],
                "regions": [{"id": rid, "name": rid, "terrain": "coast" if rid == "port" else "sea", "supply_center": False} for rid in shapes]}
        prepared = prepare_completion(data, geometry)
        self.assertTrue(prepared["report"]["valid"])
        self.assertEqual(prepared["coast_proposals"], [])
        port = next(region for region in map_connection_context(data, geometry)["regions"] if region["id"] == "port")
        self.assertEqual(len(port["coast_components"]), 1)
        self.assertEqual(port["coasts"], [])
        self.assertEqual(port["coast_components"][0]["sea_ids"], ["sea_a", "sea_b"])
        self.assertEqual({edge["to"] for edge in port["fleet_connections"]}, {"sea_a", "sea_b"})

    def test_island_shore_paths_and_display_names_are_separate_and_source_is_unchanged(self):
        islands = MultiPolygon([box(10, 10, 20, 20), box(60, 60, 70, 70)])
        shapes = {"islands": islands, "sea": box(0, 0, 100, 100).difference(islands)}
        geometry = topology_from_shapes(shapes)
        data = {"schema_version": 1, "id": "island-map", "version": 1, "connections": [],
                "regions": [{"id": rid, "name": rid, "terrain": "coast" if rid == "islands" else "sea", "supply_center": False} for rid in shapes]}
        components = next(region for region in map_connection_context(data, geometry)["regions"] if region["id"] == "islands")["coast_components"]
        data = set_region_coasts(data, geometry, "islands", ["part1", "part2"],
            {item["id"]: code for item, code in zip(components, ["part1", "part2"])}, names={"part1": "Vestøya", "part2": "Østøya"})
        before = deepcopy(geometry)
        visual = snapshot_coast_metadata(data, geometry)
        self.assertEqual(geometry, before)
        display = coast_display_context(export_map(data, geometry), visual)
        self.assertNotEqual(display["islands"]["part1"]["path"], display["islands"]["part2"]["path"])
        self.assertTrue(display["islands"]["part1"]["path"].startswith("M "))
        self.assertEqual(location_label(export_map(data, geometry), visual, "islands/part2"), "islands / Østøya")
        self.assertEqual(location_label(export_map(data, geometry), visual, "missing/part2"), "missing/part2")


class CoastSnapshotWorkflowTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("coast-owner")
        self.other = get_user_model().objects.create_user("coast-other")
        self.client.force_login(self.owner)
        data, geometry, self.assignments = coast_board()
        self.board = MapTemplate.objects.create(owner=self.owner, name="Navngitte kyster", map_data=data, geometry_data=geometry)
        self.url = reverse("map_connections", kwargs={"map_id": self.board.id})

    def update_names(self, **overrides):
        self.board.refresh_from_db()
        payload = {"revision": self.board.map_data["version"], "action": "define_coasts", "region_id": "port",
                   "coasts": ["north", "south"], "assignments": self.assignments,
                   "coast_names": {"north": "Nordkysten", "south": "Sørkysten"}, **overrides}
        return self.client.post(self.url, payload, content_type="application/json")

    def test_endpoint_reload_frozen_approved_version_and_setup_show_named_coasts(self):
        self.assertEqual(self.update_names(coast_names={"north": "Nordre kyst", "south": "Søndre kyst"}).status_code, 200)
        self.board.refresh_from_db()
        geometry_before = deepcopy(self.board.geometry_data)
        response = self.client.post(reverse("map_complete", kwargs={"map_id": self.board.id}),
            {"revision": self.board.map_data["version"]}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        approved = MapVersion.objects.get()
        self.board.refresh_from_db()
        snapshot = snapshot_map(self.board, version=approved.version)
        setup = StartSetup.objects.create(owner=self.owner, map_template=self.board, name="Frosset kystoppsett", setup_data=empty_setup(), **snapshot)
        self.assertEqual(self.board.geometry_data, geometry_before)
        self.assertNotIn("coast_names", setup.map_rules["regions"][0])
        page = self.client.get(reverse("setup_editor", kwargs={"setup_id": setup.id}))
        self.assertContains(page, "setup-selected-coast")
        self.assertEqual(page.context["coast_display"]["port"]["north"]["name"], "Nordre kyst")
        self.assertTrue(page.context["coast_display"]["port"]["north"]["path"])
        frozen = deepcopy((setup.map_rules, setup.map_geometry))
        self.assertEqual(self.update_names().status_code, 200)
        latest = snapshot_map(self.board, version=approved.version)
        self.assertEqual(latest, snapshot)
        setup.refresh_from_db()
        self.assertEqual((setup.map_rules, setup.map_geometry), frozen)

    def test_names_access_stale_version_and_server_validation_preserve_saved_data(self):
        before = deepcopy(self.board.map_data)
        self.assertEqual(self.update_names(coast_names={"north": "Nord", "south": " nord "}).status_code, 400)
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data, before)
        self.assertEqual(self.update_names(revision=0).status_code, 409)
        self.client.force_login(self.other)
        self.assertEqual(self.update_names().status_code, 403)
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data, before)
