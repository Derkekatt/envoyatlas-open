"""Map-owned movement corrections persist through the existing editor."""
from copy import deepcopy

from django.test import override_settings
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely.geometry import box

from .testing_helpers import login_local_editor
from .geometry_repair import apply_operations, diagnose_and_repair, shape_to_polygons
from .image_import import build_topology
from .map_symbols import geometry_analysis
from .models import MapTemplate


# This fixture deliberately exercises the DEBUG-only ownerless local workshop.
@override_settings(DEBUG=True)
class ConnectionWorkflowTests(TestCase):
	def setUp(self):
		login_local_editor(self)
		shapes = {"west_top": box(0, 0, 80, 100), "west_bottom": box(0, 100, 80, 200),
			"east": box(120, 0, 200, 200), "north": box(80, 0, 120, 40),
			"port": box(80, 40, 120, 160), "shore": box(80, 160, 120, 200)}
		geometry = build_topology(200, 200, [{"id": rid, "polygons": shape_to_polygons(shape), "center": [shape.centroid.x, shape.centroid.y], "area_pixels": shape.area} for rid, shape in shapes.items()])
		self.map = MapTemplate(name="Forbindelsestest", geometry_data=geometry)
		self.map.map_data = {"schema_version": 1, "id": str(self.map.id), "version": 1, "regions": [
			{"id": rid, "name": rid, "terrain": "sea" if rid in {"west_top", "west_bottom", "east"} else "land" if rid == "north" else "coast",
				"region_kind": "sea" if rid in {"west_top", "west_bottom", "east"} else "land", "coast_override": "inland" if rid == "north" else "auto", "supply_center": rid == "north"}
			for rid in shapes], "connections": []}
		self.map.save()
		self.url = reverse("map_connections", kwargs={"map_id": self.map.id})
		self.export_url = reverse("godip_export", kwargs={"map_id": self.map.id})

	def post(self, **payload):
		self.map.refresh_from_db()
		return self.client.post(self.url, {"revision": self.map.map_data["version"], **payload}, content_type="application/json")

	def configure_coasts(self):
		self.assertEqual(self.post(action="recompute").status_code, 200)
		for rid in ("port", "shore"):
			graph = self.client.get(self.url).json()["graph"]
			region = next(region for region in graph["regions"] if region["id"] == rid)
			assignments = {component["id"]: "east" if component["sea_ids"] == ["east"] else "west" for component in region["coast_components"]}
			self.assertEqual(self.post(action="define_coasts", region_id=rid, coasts=["west", "east"], assignments=assignments).status_code, 200)

	def test_readonly_graph_and_page_do_not_mutate_existing_data_or_version(self):
		before = deepcopy((self.map.map_data, self.map.geometry_data, self.map.editor_state))
		response = self.client.get(self.url)
		self.assertEqual(response.status_code, 200)
		self.assertFalse(response.json()["graph"]["saved"])
		self.assertFalse(response.json()["graph"]["export_ready"])
		self.assertEqual(self.client.get(reverse("map_editor", kwargs={"map_id": self.map.id})).status_code, 200)
		self.map.refresh_from_db()
		self.assertEqual((self.map.map_data, self.map.geometry_data, self.map.editor_state), before)
		self.assertEqual(self.client.get(self.export_url).status_code, 409)

	def test_named_coasts_saved_map_exports_exactly_its_persisted_movement_version(self):
		self.configure_coasts()
		self.map.refresh_from_db()
		before = deepcopy((self.map.map_data, self.map.geometry_data))
		response = self.client.get(self.export_url)
		self.assertEqual(response.status_code, 200)
		data = response.json()
		self.assertEqual(data["version"], self.map.map_data["version"])
		self.assertEqual(data["id"], str(self.map.id))
		self.assertIn("attachment", response["Content-Disposition"])
		self.assertNotIn("connection_state", data)
		self.assertNotIn("geometry_generated", str(data["connections"]))
		self.map.refresh_from_db()
		self.assertEqual((self.map.map_data, self.map.geometry_data), before)

	def test_manual_removal_recompute_reload_and_auto_restore(self):
		self.configure_coasts()
		removed = self.post(action="override", operation="remove", **{"from": "north", "to": "port", "mode": "army"})
		self.assertEqual(removed.status_code, 200)
		self.assertEqual(self.post(action="recompute").status_code, 200)
		region = next(item for item in self.client.get(self.url).json()["graph"]["regions"] if item["id"] == "north")
		self.assertIn("port", region["geographic_neighbors"])
		self.assertNotIn("port", region["army_connections"])
		self.assertEqual(self.post(action="override", operation="auto", **{"from": "north", "to": "port", "mode": "army"}).status_code, 200)
		region = next(item for item in self.client.get(self.url).json()["graph"]["regions"] if item["id"] == "north")
		self.assertIn("port", region["army_connections"])

	def test_invalid_direct_edges_are_rejected_atomically_and_stale_revision_is_blocked(self):
		self.configure_coasts()
		self.map.refresh_from_db()
		before = deepcopy(self.map.map_data)
		for first, second, mode in (("north", "east", "army"), ("port/west", "east", "fleet"), ("port/west", "port/east", "fleet")):
			response = self.post(action="override", operation="add", **{"from": first, "to": second, "mode": mode})
			self.assertEqual(response.status_code, 400)
			self.map.refresh_from_db()
			self.assertEqual(self.map.map_data, before)
		response = self.post(action="recompute", revision=1)
		self.assertEqual(response.status_code, 409)
		self.map.refresh_from_db()
		self.assertEqual(self.map.map_data, before)

	def test_terrain_change_keeps_manual_corrections_and_reports_stale_coasts(self):
		self.configure_coasts()
		self.post(action="override", operation="remove", **{"from": "north", "to": "port", "mode": "army"})
		self.map.refresh_from_db()
		response = self.client.post(reverse("wizard_save", kwargs={"map_id": self.map.id}), {
			"step": 3, "revision": self.map.map_data["version"], "selected_region_id": "port",
			"changes": [{"id": "port", "coast_override": "inland"}],
		}, content_type="application/json")
		self.assertEqual(response.status_code, 200)
		self.assertIn("graph", response.json())
		self.map.refresh_from_db()
		self.assertEqual(self.map.map_data["connection_state"]["overrides"][0]["action"], "remove")
		port = next(item for item in self.map.map_data["regions"] if item["id"] == "port")
		self.assertEqual(port["coasts"], ["west", "east"])
		self.assertEqual(port["terrain"], "land")
		self.assertTrue(self.map.map_data["connection_state"]["conflicts"])
		self.assertEqual(self.client.get(self.export_url).status_code, 409)
		self.assertEqual(self.post(action="define_coasts", region_id="port", coasts=[], assignments={}).status_code, 200)

	def test_geometry_island_removal_rewrites_graph_metadata_without_treating_edges_as_units(self):
		from .connections import recompute_connections, set_connection_override
		island = box(20, 20, 30, 30)
		sea = box(0, 0, 100, 100).difference(island)
		geometry = build_topology(100, 100, [{"id": rid, "polygons": shape_to_polygons(shape), "center": [shape.centroid.x, shape.centroid.y], "area_pixels": shape.area} for rid, shape in {"island": island, "sea": sea}.items()])
		data = {"version": 1, "regions": [{"id": "island", "name": "Øya", "terrain": "coast", "supply_center": False}, {"id": "sea", "name": "Havet", "terrain": "sea", "supply_center": False}], "connections": [{"from": "island", "to": "sea", "modes": ["fleet"]}]}
		data = recompute_connections(data, geometry)
		data = set_connection_override(data, geometry, "island", "sea", "fleet", "remove")
		preview = diagnose_and_repair(data, geometry, smoothing=0)
		result = apply_operations(preview, [{"action": "remove", "source_id": "island", "target_id": "sea"}])
		self.assertFalse(result["conflicts"])
		self.assertEqual(result["removed_ids"], ["island"])
		self.assertEqual(result["map_data"]["connections"], [])
		self.assertEqual(geometry_analysis(result["geometry_data"]).shapes["sea"].area, 10000)
		self.assertTrue(result["map_data"]["connection_state"]["warnings"])

	def test_two_units_on_different_named_coasts_cannot_silently_collapse_during_merge(self):
		data = {"version": 1, "regions": [
			{"id": "source", "name": "Kilde", "terrain": "coast", "coasts": ["west"], "supply_center": False},
			{"id": "target", "name": "Mål", "terrain": "coast", "coasts": ["west"], "supply_center": False}],
			"connections": [], "units": [{"region": "source/west", "owner": "Red"}, {"region": "target/west", "owner": "Blue"}]}
		geometry = build_topology(100, 100, [{"id": rid, "polygons": shape_to_polygons(shape), "center": [shape.centroid.x, shape.centroid.y], "area_pixels": shape.area} for rid, shape in {"source": box(0, 0, 50, 100), "target": box(50, 0, 100, 100)}.items()])
		preview = diagnose_and_repair(data, geometry, smoothing=0)
		result = apply_operations(preview, [{"action": "merge", "source_id": "source", "target_id": "target", "name_resolution": "target"}])
		self.assertTrue(any(item["kind"] == "reference_collision" for item in result["conflicts"]))
		self.assertEqual(result["map_data"]["units"], data["units"])
