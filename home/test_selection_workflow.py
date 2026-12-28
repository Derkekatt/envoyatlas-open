"""Saved selection and explicit multi-merge previews, in an isolated database."""
from copy import deepcopy
import json
from unittest.mock import patch

from django.test import override_settings
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse

from .testing_helpers import login_local_editor
from .image_import import build_topology
from .models import GeometryRepairDraft, MapTemplate


# This fixture deliberately exercises the DEBUG-only ownerless local workshop.
@override_settings(DEBUG=True)
class SelectionWorkflowTests(TestCase):
	def setUp(self):
		login_local_editor(self)
		polygons = [
			("a", [[0, 0], [30, 0], [30, 30], [0, 30]]),
			("b", [[30, 0], [60, 0], [60, 30], [30, 30]]),
			("c", [[60, 0], [90, 0], [90, 30], [60, 30]]),
			("sea", [[0, 30], [90, 30], [90, 40], [0, 40]]),
		]
		geometry = build_topology(90, 40, [{"id": rid, "polygons": [[ring]], "center": ring[0], "area_pixels": 900} for rid, ring in polygons])
		self.map = MapTemplate.objects.create(name="Utvalgtest", map_data={"version": 1, "id": "stable-map-id", "regions": [
			{"id": rid, "name": "Region " + rid, "terrain": "sea" if rid == "sea" else "coast", "region_kind": "sea" if rid == "sea" else "land", "coast_override": "auto", "supply_center": False}
			for rid, _ in polygons
		], "connections": []}, geometry_data=geometry)
		self.preview_url = reverse("geometry_preview", kwargs={"map_id": self.map.id})
		self.save_url = reverse("wizard_save", kwargs={"map_id": self.map.id})
		self.parameters = {"line_threshold": "90", "smoothing": "0", "minimum_area": "100"}

	def draft(self, **selection):
		self.assertEqual(self.client.post(self.preview_url, {**self.parameters, **selection}).status_code, 302)
		return GeometryRepairDraft.objects.get(map_template=self.map)

	def test_ui_selection_reload_never_changes_geometry_rules_or_revision(self):
		before = deepcopy((self.map.map_data, self.map.geometry_data))
		ui = {"step2_selection_mode": "parts", "step2_multi_select": True, "step2_selected_ids": ["a", "b", "a"], "step2_selected_part_id": "islandpart-a-0"}
		with patch("home.editor_workflow.render_geometry") as render, patch("home.editor_workflow.recompute_terrain") as coast:
			response = self.client.post(self.save_url, json.dumps({"step": 2, "revision": 1, "selected_region_id": "a", "ui": ui}), content_type="application/json")
			self.assertEqual(response.status_code, 200)
			render.assert_not_called()
			coast.assert_not_called()
		self.map.refresh_from_db()
		self.assertEqual((self.map.map_data, self.map.geometry_data), before)
		page = self.client.get(reverse("map_editor", kwargs={"map_id": self.map.id}))
		ui["step2_selected_ids"] = ["a", "b"]
		self.assertEqual(page.context["wizard_state"]["ui"], ui)
		self.assertIn("islandpart-a-0", [part["id"] for part in page.context["step2_parts"]])

	def test_selection_is_forwarded_to_existing_preview_without_recalculation(self):
		before = deepcopy((self.map.map_data, self.map.geometry_data))
		draft = self.draft(selection_mode="regions", selected_region_ids=["a", "b"], multi_select="true")
		preview_before = deepcopy(draft.preview_data["current"])
		with patch("home.geometry_views.diagnose_and_repair") as diagnose:
			second = self.draft(selection_mode="parts", selected_part_id="islandpart-c-0", selected_region_ids=["a", "c"], multi_select="false")
			diagnose.assert_not_called()
		self.assertEqual(second.id, draft.id)
		self.assertEqual(second.preview_data["current"], preview_before)
		page = self.client.get(reverse("geometry_review", kwargs={"map_id": self.map.id, "draft_id": draft.id}))
		self.assertEqual(page.context["geometry_selection"], {"mode": "parts", "multi": False, "ids": ["a", "c"], "part_id": "islandpart-c-0"})
		self.map.refresh_from_db()
		self.assertEqual((self.map.map_data, self.map.geometry_data), before)

	def test_batch_merge_needs_confirmation_and_accept_updates_saved_selection_references(self):
		self.map.editor_state = {"step": 2, "selected_region_id": "c", "ui": {"step2_selected_ids": ["b", "c"], "step2_selected_part_id": "islandpart-c-0"}}
		self.map.save(update_fields=["editor_state"])
		before = deepcopy((self.map.map_data, self.map.geometry_data))
		draft = self.draft(selection_mode="regions", selected_region_ids=["a", "c", "b"], multi_select="true")
		update = reverse("geometry_update", kwargs={"map_id": self.map.id, "draft_id": draft.id})
		fields = {"action": "merge_many", "target_id": "a", "source_ids": ["c", "b"], "name_resolution": "target", "coast_resolution": "target",
			"selection_mode": "regions", "selected_region_ids": ["a", "c", "b"], "multi_select": "true"}
		self.assertEqual(self.client.post(update, fields).status_code, 302)
		draft.refresh_from_db()
		self.assertFalse(draft.preview_data["operations"])
		self.assertEqual(self.client.post(update, {**fields, "confirm_metadata": "on"}).status_code, 302)
		draft.refresh_from_db()
		self.assertFalse(draft.preview_data["current"]["conflicts"])
		self.assertEqual(draft.preview_data["selection"]["ids"], ["a"])
		self.assertEqual(set(draft.preview_data["current"]["removed_ids"]), {"b", "c"})
		self.map.refresh_from_db()
		self.assertEqual((self.map.map_data, self.map.geometry_data), before)
		accept = reverse("geometry_accept", kwargs={"map_id": self.map.id, "draft_id": draft.id})
		self.assertEqual(self.client.post(accept, {"confirm_changes": "on"}).status_code, 302)
		self.map.refresh_from_db()
		self.assertEqual(self.map.map_data["id"], "stable-map-id")
		self.assertEqual([r["id"] for r in self.map.map_data["regions"]], ["a", "sea"])
		self.assertEqual(self.map.map_data["regions"][0]["terrain"], "coast")
		self.assertEqual(self.map.editor_state["selected_region_id"], "a")
		# Since 15 November 2026 step 2 starts empty after an accepted edit.
		self.assertEqual(self.map.editor_state["ui"]["step2_selected_ids"], [])
		self.assertEqual(self.map.editor_state["ui"]["step2_selected_part_id"], "")
		self.assertTrue(self.map.editor_state["ui"]["step2_multi_select"])

	def test_unknown_region_in_selection_is_rejected_without_partial_save(self):
		response = self.client.post(self.save_url, json.dumps({"step": 2, "revision": 1, "changes": [{"id": "a", "name": "Must not save"}], "ui": {"step2_selected_ids": ["missing"]}}), content_type="application/json")
		self.assertEqual(response.status_code, 400)
		self.map.refresh_from_db()
		self.assertEqual(self.map.map_data["regions"][0]["name"], "Region a")
		self.assertEqual(self.map.map_data["version"], 1)
