from copy import deepcopy
import json
import tempfile
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse

from .testing_helpers import login_local_editor
from .map_symbols import geometry_properties
from .models import GeometryRepairDraft, MapImportDraft, MapTemplate
from .tests import TEST_MAP_ID, make_boundary_image


# This fixture deliberately exercises the DEBUG-only ownerless local workshop.
@override_settings(DEBUG=True)
class WizardTests(TestCase):
	def setUp(self):
		login_local_editor(self)
		self.map = MapTemplate.objects.get(id=TEST_MAP_ID)
		self.save_url = reverse("wizard_save", kwargs={"map_id": self.map.id})
		self.editor_url = reverse("map_editor", kwargs={"map_id": self.map.id})
		self.media_directory = tempfile.TemporaryDirectory()
		self.addCleanup(self.media_directory.cleanup)
		self.media_override = override_settings(MEDIA_ROOT=self.media_directory.name)
		self.media_override.enable()
		self.addCleanup(self.media_override.disable)

	def save(self, step=2, changes=None, **extra):
		self.map.refresh_from_db()
		return self.client.post(self.save_url, json.dumps({
			"step": step, "revision": self.map.map_data["version"],
			"selected_region_id": "northland", "changes": changes or [],
			**extra,
		}), content_type="application/json")

	def test_navigation_survives_reload_without_recalculating_or_changing_map_version(self):
		# Modern drafts already have the persisted terrain settings. Legacy maps
		# initialize these once when step 3 is first opened.
		for region in self.map.map_data["regions"]:
			region.update(region_kind="sea" if region["terrain"] == "sea" else "land", coast_override="coast" if region["terrain"] == "coast" else "auto")
		self.map.save(update_fields=["map_data"])
		# Coast definitions are now prepared before layout, once per relevant
		# geometry/terrain change. Subsequent navigation must reuse that work.
		self.assertEqual(self.save(3).status_code, 200)
		self.map.refresh_from_db()
		original = deepcopy((self.map.map_data, self.map.geometry_data))
		with patch("home.editor_workflow.render_geometry") as render_geometry:
			for step in (1, 2, 3, 4, 5, 6, 5, 3, 2):
				self.assertEqual(self.save(step).status_code, 200)
			render_geometry.assert_not_called()
		page = self.client.get(self.editor_url)
		self.assertEqual(page.context["wizard_step"], 2)
		self.assertEqual(page.context["selected_region_id"], "northland")
		self.map.refresh_from_db()
		self.assertEqual((self.map.map_data, self.map.geometry_data), original)

	def test_multiple_region_edits_and_symbol_position_survive_back_and_reload(self):
		response = self.save(5, [
			{"id": "northland", "name": "Nord etter navneendring", "sc_position": {"x": 204, "y": 160}},
			{"id": "southland", "name": "Sør etter navneendring", "terrain": "land", "supply_center": True},
		])
		self.assertEqual(response.status_code, 200)
		self.map.refresh_from_db()
		self.assertEqual(self.map.map_data["version"], 2)
		self.assertEqual(geometry_properties(self.map.geometry_data, "northland")["sc_position"], {"x": 204, "y": 160})
		self.assertEqual(self.save(4).status_code, 200)
		page = self.client.get(self.editor_url)
		regions = {region["id"]: region for region in page.context["map_data"]["regions"]}
		self.assertEqual(regions["northland"]["name"], "Nord etter navneendring")
		self.assertEqual(regions["southland"]["terrain"], "land")
		self.assertTrue(regions["southland"]["supply_center"])
		self.assertEqual(page.context["wizard_step"], 4)

	def test_layer_controls_and_import_parameters_are_saved_as_ui_not_game_rules(self):
		original = deepcopy(self.map.map_data)
		ui = {"original_visible": True, "original_opacity": 62, "show_labels": False, "show_borders": False, "import_threshold": 120, "import_minimum_area": 750, "geometry_threshold": 90, "geometry_smoothing": .5, "geometry_minimum_area": 200}
		self.assertEqual(self.save(1, ui=ui).status_code, 200)
		page = self.client.get(self.editor_url)
		self.assertEqual(page.context["wizard_state"]["ui"], ui)
		self.map.refresh_from_db()
		self.assertEqual(self.map.map_data, original)

	def test_blank_name_can_be_saved_as_an_unfinished_draft(self):
		self.assertEqual(self.save(4, [{"id": "northland", "name": "  "}]).status_code, 200)
		self.map.refresh_from_db()
		self.assertEqual(self.map.map_data["regions"][0]["name"], "")
		self.assertEqual(self.client.get(self.editor_url).status_code, 200)

	def test_invalid_batch_does_not_partially_save_and_stale_revision_does_not_overwrite(self):
		original = deepcopy((self.map.map_data, self.map.geometry_data, self.map.editor_state))
		self.assertEqual(self.save(4, [{"id": "northland", "name": "Skal ikke lagres"}, {"id": "missing", "terrain": "sea"}]).status_code, 400)
		self.map.refresh_from_db()
		self.assertEqual((self.map.map_data, self.map.geometry_data, self.map.editor_state), original)
		self.assertEqual(self.save(4, [{"id": "northland", "name": "Nyere arbeid"}]).status_code, 200)
		self.assertEqual(self.save(4, [{"id": "northland", "name": "Gammelt arbeid"}], revision=1).status_code, 409)
		self.map.refresh_from_db()
		self.assertEqual(self.map.map_data["regions"][0]["name"], "Nyere arbeid")

	def test_new_map_waits_for_import_and_acceptance_moves_to_step_two(self):
		self.client.post(reverse("map_create"), {"name": "Nytt veiviserkart"})
		created = MapTemplate.objects.get(name="Nytt veiviserkart")
		save_url = reverse("wizard_save", kwargs={"map_id": created.id})
		self.assertEqual(self.client.post(save_url, json.dumps({"step": 2, "revision": 1}), content_type="application/json").status_code, 400)
		page = self.client.get(reverse("map_editor", kwargs={"map_id": created.id}))
		self.assertFalse(page.context["wizard_import_ready"])
		self.client.post(reverse("image_import_preview", kwargs={"map_id": created.id}), {
			"image": SimpleUploadedFile("wizard.png", make_boundary_image(), content_type="image/png"),
			"line_threshold": "100", "minimum_area": "50",
		})
		draft = MapImportDraft.objects.get(map_template=created)
		self.client.post(reverse("accept_image_import", kwargs={"map_id": created.id, "draft_id": draft.id}), {"confirm_replace": "on"})
		created.refresh_from_db()
		self.assertEqual(created.editor_state["step"], 2)
		self.assertTrue(created.editor_state["import_accepted"])
		self.assertFalse(created.editor_state["ui"]["original_visible"])

	def test_identical_import_reanalysis_reuses_saved_result(self):
		self.client.post(reverse("image_import_preview", kwargs={"map_id": self.map.id}), {
			"image": SimpleUploadedFile("wizard.png", make_boundary_image(), content_type="image/png"), "line_threshold": "100", "minimum_area": "50",
		})
		draft = MapImportDraft.objects.get(map_template=self.map)
		with patch("home.views.analyze_image") as analyze:
			response = self.client.post(reverse("image_import_reanalyze", kwargs={"map_id": self.map.id, "draft_id": draft.id}), {"line_threshold": "100", "minimum_area": "50"})
			self.assertEqual(response.status_code, 302)
			analyze.assert_not_called()

	def test_repeated_geometry_preview_resumes_the_draft_without_second_calculation(self):
		preview_url = reverse("geometry_preview", kwargs={"map_id": self.map.id})
		parameters = {"line_threshold": "90", "smoothing": ".75", "minimum_area": "100"}
		first = self.client.post(preview_url, parameters)
		self.assertEqual(GeometryRepairDraft.objects.filter(map_template=self.map).count(), 1)
		with patch("home.geometry_views.diagnose_and_repair") as diagnose:
			second = self.client.post(preview_url, parameters)
			self.assertEqual(first.url, second.url)
			diagnose.assert_not_called()

	def test_older_geometry_work_remains_visible_after_saved_name_edit(self):
		self.client.post(reverse("geometry_preview", kwargs={"map_id": self.map.id}), {"line_threshold": "90", "smoothing": ".75", "minimum_area": "100"})
		draft = GeometryRepairDraft.objects.get(map_template=self.map)
		self.save(4, [{"id": "northland", "name": "Navn etter geometriutkast"}])
		page = self.client.get(self.editor_url)
		self.assertEqual(page.context["active_geometry_draft"].id, draft.id)
		self.assertTrue(page.context["geometry_draft_stale"])
		preview = self.client.get(reverse("geometry_review", kwargs={"map_id": self.map.id, "draft_id": draft.id}))
		self.assertTrue(preview.context["draft_is_stale"])
		self.assertEqual(self.client.post(reverse("geometry_accept", kwargs={"map_id": self.map.id, "draft_id": draft.id}), {"confirm_changes": "on"}).status_code, 409)
