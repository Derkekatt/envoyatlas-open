from copy import deepcopy
from pathlib import Path
import tempfile

import cv2
import numpy as np
from django.core.files.base import ContentFile
from django.test import override_settings
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse

from .testing_helpers import login_local_editor
from .image_import import build_topology
from .map_symbols import geometry_properties, topology_shapes, valid_position
from .models import GeometryRepairDraft, MapTemplate


# This fixture deliberately exercises the DEBUG-only ownerless local workshop.
@override_settings(DEBUG=True)
class GeometryEditorTests(TestCase):
	def setUp(self):
		login_local_editor(self)
		self.media_directory = tempfile.TemporaryDirectory()
		self.addCleanup(self.media_directory.cleanup)
		self.media_override = override_settings(MEDIA_ROOT=self.media_directory.name)
		self.media_override.enable()
		self.addCleanup(self.media_override.disable)
		main = [[10, 10], [70, 10], [70, 70], [10, 70]]
		lake = [[25, 25], [45, 25], [45, 45], [25, 45]]
		small = [[95, 10], [115, 10], [115, 30], [95, 30]]
		outline = [[0, 0], [140, 0], [140, 90], [0, 90]]
		geometry = build_topology(140, 90, [
			{"id": "islands", "polygons": [[main, lake], [small]], "center": [35, 35], "area_pixels": 3600},
			{"id": "sea", "polygons": [[outline, main, small], [lake]], "center": [80, 75], "area_pixels": 9000},
		])
		self.map = MapTemplate.objects.create(name="Isolert geometritest", map_data={
			"schema_version": 1, "id": "symbol-test", "version": 1,
			"regions": [
				{"id": "islands", "name": "Øyene", "terrain": "land", "supply_center": True},
				{"id": "sea", "name": "Havet", "terrain": "sea", "supply_center": False},
			], "connections": [],
		}, geometry_data=geometry)
		image = np.full((90, 140), 255, dtype=np.uint8)
		for ring in (main, lake, small):
			cv2.polylines(image, [np.asarray(ring, dtype=np.int32)], True, 0, 3)
		self.image_bytes = cv2.imencode(".png", image)[1].tobytes()
		self.map.source_image.save("islands.png", ContentFile(self.image_bytes))
		self.editor = reverse("map_editor", kwargs={"map_id": self.map.id})

	def save_symbol(self, **extra):
		return self.client.post(self.editor, {"region_id": "islands", "name": "Øyene", "terrain": "land", "supply_center": "on", **extra})

	def make_draft(self):
		response = self.client.post(reverse("geometry_preview", kwargs={"map_id": self.map.id}), {"line_threshold": "90", "smoothing": ".5", "minimum_area": "100"})
		self.assertEqual(response.status_code, 302)
		return GeometryRepairDraft.objects.get(map_template=self.map)

	def test_automatic_symbol_is_inside_land_even_when_label_is_in_a_hole(self):
		page = self.client.get(self.editor)
		region = next(item for item in page.context["svg_regions"] if item["id"] == "islands")
		self.assertTrue(valid_position(topology_shapes(self.map.geometry_data)["islands"], {"x": region["sc_x"], "y": region["sc_y"]}))
		self.assertFalse(region["sc_manual"])

	def test_symbol_move_to_second_polygon_survives_reload_and_reset(self):
		geometry_before = deepcopy(self.map.geometry_data)
		self.assertEqual(self.save_symbol(sc_position_x="105", sc_position_y="20").status_code, 302)
		self.map.refresh_from_db()
		self.assertEqual(geometry_properties(self.map.geometry_data, "islands")["sc_position"], {"x": 105, "y": 20})
		page = self.client.get(self.editor)
		region = next(item for item in page.context["svg_regions"] if item["id"] == "islands")
		self.assertEqual((region["sc_x"], region["sc_y"]), (105, 20))
		self.assertTrue(region["sc_manual"])
		self.assertTrue(self.map.map_data["regions"][0]["supply_center"])
		self.assertNotIn("sc_position", self.map.map_data["regions"][0])
		self.assertEqual(self.save_symbol(reset_sc_position="on").status_code, 302)
		self.map.refresh_from_db()
		self.assertEqual(self.map.geometry_data, geometry_before)
		self.assertTrue(self.map.map_data["regions"][0]["supply_center"])

	def test_symbol_in_sea_hole_or_nonfinite_is_rejected_without_saving(self):
		before = deepcopy((self.map.map_data, self.map.geometry_data))
		for x, y in ((35, 35), (85, 50), ("nan", 20), ("inf", 20)):
			with self.subTest(x=x, y=y):
				self.assertEqual(self.save_symbol(sc_position_x=str(x), sc_position_y=str(y)).status_code, 400)
				self.map.refresh_from_db()
				self.assertEqual((self.map.map_data, self.map.geometry_data), before)

	def test_preview_and_cancel_preserve_map_edits_and_original(self):
		before = deepcopy((self.map.map_data, self.map.geometry_data, self.map.source_image.name))
		draft = self.make_draft()
		page = self.client.get(reverse("geometry_review", kwargs={"map_id": self.map.id, "draft_id": draft.id}))
		self.assertEqual(page.status_code, 200)
		self.map.refresh_from_db()
		self.assertEqual((self.map.map_data, self.map.geometry_data, self.map.source_image.name), before)
		self.client.post(reverse("geometry_cancel", kwargs={"map_id": self.map.id, "draft_id": draft.id}))
		self.assertFalse(GeometryRepairDraft.objects.filter(id=draft.id).exists())
		self.assertEqual(Path(self.map.source_image.path).read_bytes(), self.image_bytes)

	def test_accept_requires_confirmation_and_rejects_a_stale_copy(self):
		draft = self.make_draft()
		accept = reverse("geometry_accept", kwargs={"map_id": self.map.id, "draft_id": draft.id})
		self.assertEqual(self.client.post(accept).status_code, 400)
		self.save_symbol(name="Nyere navn")
		self.assertEqual(self.client.post(accept, {"confirm_changes": "on"}).status_code, 409)
		self.map.refresh_from_db()
		self.assertEqual(self.map.map_data["regions"][0]["name"], "Nyere navn")

	def test_accepted_copy_preserves_ids_metadata_image_and_is_reloadable(self):
		draft = self.make_draft()
		before_rules = deepcopy(self.map.map_data["regions"])
		self.assertEqual(self.client.post(reverse("geometry_accept", kwargs={"map_id": self.map.id, "draft_id": draft.id}), {"confirm_changes": "on"}).status_code, 302)
		self.map.refresh_from_db()
		for region in before_rules:
			region.update(region_kind="sea" if region["terrain"] == "sea" else "land", coast_override="auto")
		before_rules[0]["terrain"] = "coast"  # The repaired island shares its shore with sea.
		self.assertEqual(self.map.map_data["regions"], before_rules)
		self.assertEqual(self.map.map_data["version"], 2)
		self.assertEqual(Path(self.map.source_image.path).read_bytes(), self.image_bytes)
		self.assertEqual(self.client.get(self.editor).status_code, 200)
		self.assertFalse(GeometryRepairDraft.objects.filter(id=draft.id).exists())

	def test_remove_one_island_part_preserves_source_id_sc_and_original(self):
		self.save_symbol(sc_position_x="105", sc_position_y="20")
		draft = self.make_draft()
		parts = draft.preview_data["current"]["island_parts"]
		part = min((item for item in parts if item["source_id"] == "islands"), key=lambda item: item["area_pixels"])
		update = reverse("geometry_update", kwargs={"map_id": self.map.id, "draft_id": draft.id})
		fields = {"action": "remove_part", "source_id": "islands", "part_index": str(part["part_index"]), "target_id": "sea", "confirm_metadata": "on", "confirm_island": "on"}
		self.assertEqual(self.client.post(update, fields).status_code, 302)
		draft.refresh_from_db()
		current = draft.preview_data["current"]
		self.assertFalse(current["conflicts"])
		self.assertIn("islands", [item["id"] for item in current["map_data"]["regions"]])
		self.assertTrue(current["map_data"]["regions"][0]["supply_center"])
		self.assertNotIn("islands", current["removed_ids"])
		self.assertNotIn("sc_position", geometry_properties(current["geometry_data"], "islands"))
		self.assertEqual(self.client.post(reverse("geometry_accept", kwargs={"map_id": self.map.id, "draft_id": draft.id}), {"confirm_changes": "on"}).status_code, 302)
		self.map.refresh_from_db()
		self.assertEqual(topology_shapes(self.map.geometry_data)["islands"].geom_type, "Polygon")
		self.assertTrue(valid_position(topology_shapes(self.map.geometry_data)["sea"], {"x": 105, "y": 20}))
		self.assertEqual(Path(self.map.source_image.path).read_bytes(), self.image_bytes)
