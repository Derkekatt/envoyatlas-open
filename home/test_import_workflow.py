"""Import approval preserves the source and never silently replaces editing."""
from copy import deepcopy
import json
import tempfile
from unittest.mock import patch

import cv2
import numpy as np
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely import union_all
from shapely.geometry import box

from .testing_helpers import login_local_editor
from .geometry_repair import diagnose_and_repair, geometry_shapes, polygons_to_shape
from .image_import import build_topology
from .map_symbols import unassigned_context
from .models import GeometryRepairDraft, MapImportDraft, MapTemplate


# This fixture deliberately exercises the DEBUG-only ownerless local workshop.
@override_settings(DEBUG=True)
class ImportWorkflowTests(TestCase):
	def setUp(self):
		login_local_editor(self)
		directory = tempfile.TemporaryDirectory()
		self.addCleanup(directory.cleanup)
		settings = override_settings(MEDIA_ROOT=directory.name)
		settings.enable()
		self.addCleanup(settings.disable)
		self.map = MapTemplate(name="Ny importtest", editor_state={"step": 1, "import_accepted": False})
		self.map.map_data = {"schema_version": 1, "id": str(self.map.id), "version": 1, "regions": [], "connections": []}
		self.map.save()
		image = np.full((90, 140), 255, np.uint8)
		cv2.line(image, (70, 0), (70, 89), 0, 9)
		cv2.circle(image, (105, 45), 3, 0, -1)
		self.source = cv2.imencode(".png", image)[1].tobytes()
		self.preview_url = reverse("image_import_preview", kwargs={"map_id": self.map.id})
		self.boundary = {"x": 10, "y": 10, "width": 120, "height": 70}

	def preview(self, **fields):
		payload = {"image": SimpleUploadedFile("original.png", self.source, content_type="image/png"), "line_threshold": "90", "minimum_area": "30",
			"detail_tolerance": ".35", "border_limit": "32", **{"boundary_" + key: str(value) for key, value in self.boundary.items()}, **fields}
		response = self.client.post(self.preview_url, payload)
		self.assertEqual(response.status_code, 302)
		return MapImportDraft.objects.get(map_template=self.map)

	def test_accept_reuses_shared_geometry_and_keeps_original_dimensions_bytes_and_settings(self):
		draft = self.preview(detail_tolerance="0")
		before = deepcopy(draft.preview_data["geometry_data"])
		with patch("home.views.build_topology", side_effect=AssertionError("Approved shared topology must be reused")), patch("home.views.analyze_image") as analyze:
			response = self.client.post(reverse("accept_image_import", kwargs={"map_id": self.map.id, "draft_id": draft.id}))
			self.assertEqual(response.status_code, 302)
			analyze.assert_not_called()
		self.map.refresh_from_db()
		self.assertEqual(self.map.geometry_data, before)
		self.assertEqual((before["width"], before["height"]), (140, 90))
		self.assertEqual(before["playable_boundary"], self.boundary)
		self.assertEqual(self.map.map_data["id"], str(self.map.id))
		self.assertEqual(self.map.map_data["version"], 2)
		self.assertEqual(self.map.editor_state["ui"]["import_detail_tolerance"], 0)
		self.assertEqual(self.map.editor_state["ui"]["import_playable_boundary"], self.boundary)
		self.assertEqual(self.map.editor_state["ui"]["geometry_smoothing"], 0)
		with self.map.source_image.open("rb") as source:
			self.assertEqual(source.read(), self.source)
		page = self.client.get(reverse("map_editor", kwargs={"map_id": self.map.id}))
		self.assertEqual(page.status_code, 200)
		self.assertEqual(page.context["repair_smoothing"], 0)
		self.assertAlmostEqual(sum(item["area"] for item in page.context["unassigned_regions"]), draft.preview_data["diagnostics"]["unassigned_area"], places=2)

	def test_excluded_region_is_still_an_explicit_unassigned_face_inside_the_boundary(self):
		draft = self.preview()
		excluded = draft.preview_data["regions"][0]
		self.client.post(reverse("accept_image_import", kwargs={"map_id": self.map.id, "draft_id": draft.id}), {"excluded_region_ids": [excluded["id"]]})
		self.map.refresh_from_db()
		shapes = geometry_shapes(self.map.geometry_data)
		candidates = self.map.geometry_data["unassigned"]
		candidate = next(item for item in candidates if item["id"] == excluded["id"])
		self.assertEqual(candidate["kind"], "excluded_area")
		self.assertNotIn(excluded["id"], shapes)
		all_shapes = [*shapes.values(), *[polygons_to_shape(item["polygons"]) for item in candidates]]
		combined = union_all(all_shapes)
		self.assertEqual(box(10, 10, 130, 80).symmetric_difference(combined).area, 0)
		self.assertEqual(sum(shape.area for shape in all_shapes) - combined.area, 0)
		# Opening a geometry copy must preserve this face and its stable ID.
		with patch("home.geometry_repair._decode_source") as decode:
			preview = diagnose_and_repair(self.map.map_data, self.map.geometry_data, self.source, smoothing=0)
			decode.assert_not_called()
		self.assertIn(excluded["id"], [item["id"] for item in preview["unassigned"]])

	def test_no_hatching_is_created_outside_the_explicit_playable_rectangle(self):
		draft = self.preview()
		topology = deepcopy(draft.preview_data["geometry_data"])
		missing = unassigned_context(topology)
		self.assertEqual(len(missing), 1)
		self.assertAlmostEqual(missing[0]["area"], draft.preview_data["diagnostics"]["unassigned_area"], places=2)
		self.assertLess(missing[0]["area"], 100)

	def test_identical_reanalysis_reuses_result_but_detail_or_boundary_changes_recompute(self):
		draft = self.preview()
		url = reverse("image_import_reanalyze", kwargs={"map_id": self.map.id, "draft_id": draft.id})
		parameters = {"line_threshold": "90", "minimum_area": "30", "detail_tolerance": ".35", "border_limit": "32", **{"boundary_" + key: value for key, value in self.boundary.items()}}
		with patch("home.views.analyze_image") as analyze:
			self.assertEqual(self.client.post(url, parameters).status_code, 302)
			analyze.assert_not_called()
		self.assertEqual(self.client.post(url, {**parameters, "detail_tolerance": "0"}).status_code, 302)
		draft.refresh_from_db()
		self.assertEqual(draft.preview_data["detail_tolerance"], 0)
		self.assertEqual(self.client.post(url, {**parameters, "boundary_width": 110}).status_code, 302)
		draft.refresh_from_db()
		self.assertEqual(draft.preview_data["playable_boundary"]["width"], 110)
		self.map.refresh_from_db()
		self.assertEqual(self.map.map_data["version"], 1)

	def test_stale_import_cannot_overwrite_a_newer_region_name_sc_position_or_original(self):
		self.map.map_data["regions"] = [{"id": "old", "name": "Gamle navnet", "terrain": "coast", "supply_center": True}]
		self.map.geometry_data = build_topology(140, 90, [{"id": "old", "polygons": [[[[0, 0], [140, 0], [140, 90], [0, 90]]]], "center": [50, 40], "area_pixels": 12600}])
		self.map.geometry_data["objects"]["regions"]["geometries"][0]["properties"]["sc_position"] = {"x": 50, "y": 40}
		self.map.source_image.save("old-original.png", ContentFile(self.source))
		draft = self.preview()
		self.map.map_data["regions"][0]["name"] = "Nyere navneendring"
		self.map.map_data["version"] += 1
		self.map.save(update_fields=["map_data"])
		before = deepcopy((self.map.map_data, self.map.geometry_data, self.map.source_image.name))
		self.assertEqual(self.client.post(reverse("accept_image_import", kwargs={"map_id": self.map.id, "draft_id": draft.id}), {"confirm_replace": "on"}).status_code, 409)
		self.map.refresh_from_db()
		self.assertEqual((self.map.map_data, self.map.geometry_data, self.map.source_image.name), before)
		with self.map.source_image.open("rb") as source:
			self.assertEqual(source.read(), self.source)
		self.assertTrue(MapImportDraft.objects.filter(id=draft.id).exists())

	def test_invalid_partial_or_outside_boundary_does_not_create_a_draft(self):
		for fields in ({"boundary_x": "10"}, {"boundary_x": "120", "boundary_y": "0", "boundary_width": "100", "boundary_height": "90"}):
			with self.subTest(fields=fields):
				response = self.client.post(self.preview_url, {"image": SimpleUploadedFile("original.png", self.source), **fields})
				self.assertEqual(response.status_code, 400)
				self.assertFalse(MapImportDraft.objects.filter(map_template=self.map).exists())

	def test_import_quality_ui_settings_reload_without_a_geometry_calculation(self):
		ui = {"import_detail_tolerance": 0, "import_border_limit": 20, "import_playable_boundary": self.boundary}
		with patch("home.editor_workflow.render_geometry") as render:
			response = self.client.post(reverse("wizard_save", kwargs={"map_id": self.map.id}), json.dumps({"step": 1, "revision": 1, "ui": ui}), content_type="application/json")
			self.assertEqual(response.status_code, 200)
			render.assert_not_called()
		page = self.client.get(reverse("map_editor", kwargs={"map_id": self.map.id}))
		self.assertEqual(page.context["wizard_state"]["ui"], ui)

	def test_new_geometry_copy_does_not_apply_a_second_smoothing_by_default(self):
		draft = self.preview()
		self.client.post(reverse("accept_image_import", kwargs={"map_id": self.map.id, "draft_id": draft.id}))
		self.map.refresh_from_db()
		before = geometry_shapes(self.map.geometry_data)
		self.client.post(reverse("geometry_preview", kwargs={"map_id": self.map.id}), {"line_threshold": "90", "minimum_area": "30"})
		copy = GeometryRepairDraft.objects.get(map_template=self.map).preview_data["current"]
		self.assertEqual(copy["diagnostics"]["smoothing"], 0)
		for region_id, shape in geometry_shapes(copy["geometry_data"]).items():
			self.assertTrue(shape.equals(before[region_id]))
