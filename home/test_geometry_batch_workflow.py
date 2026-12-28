"""Several edits stay on a draft; one explicit acceptance changes the map."""
from copy import deepcopy
import tempfile
from unittest.mock import patch

from django.core.files.base import ContentFile
from django.test import override_settings
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely.geometry import box, Point
from shapely import union_all

from .testing_helpers import login_local_editor
from .geometry_views import fingerprint
from .geometry_repair import geometry_shapes
from .models import GeometryRepairDraft, MapTemplate
from .test_unassigned_batch import preview


# This fixture deliberately exercises the DEBUG-only ownerless local workshop.
@override_settings(DEBUG=True)
class GeometryBatchWorkflowTests(TestCase):
    def setUp(self):
        login_local_editor(self)
        self.media = tempfile.TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        self.override = override_settings(MEDIA_ROOT=self.media.name)
        self.override.enable()
        self.addCleanup(self.override.disable)
        holes = {"a": box(10, 20, 20, 30), "b": box(30, 20, 40, 30), "c": box(70, 20, 80, 30)}
        shapes = {"land": box(0, 0, 50, 80).difference(union_all([holes["a"], holes["b"]])),
                  "sea": box(50, 0, 100, 80).difference(holes["c"])}
        state = preview(shapes, holes, sea_ids=("sea",), sc_ids=("land",))
        self.board = MapTemplate.objects.create(name="Test av kartkopi", map_data=deepcopy(state["map_data"]), geometry_data=deepcopy(state["geometry_data"]))
        self.original = b"original bytes must never change"
        self.board.source_image.save("original.png", ContentFile(self.original))
        self.before = deepcopy((self.board.map_data, self.board.geometry_data, self.board.editor_state))
        self.draft = GeometryRepairDraft.objects.create(map_template=self.board, base_fingerprint=fingerprint(self.board),
            preview_data={"initial": state, "current": deepcopy(state), "operations": []})
        self.kwargs = {"map_id": self.board.id, "draft_id": self.draft.id}
        self.update = reverse("geometry_update", kwargs=self.kwargs)

    def post(self, **fields):
        self.draft.refresh_from_db()
        return self.client.post(self.update, {"draft_revision": self.draft.preview_data.get("revision", 0),
            "confirm_metadata": "on", **fields}, HTTP_ACCEPT="application/json")

    def assert_saved_map_unchanged(self):
        self.board.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data, self.board.editor_state), self.before)
        with self.board.source_image.open("rb") as source:
            self.assertEqual(source.read(), self.original)

    def test_batch_then_surrounding_then_one_acceptance_preserves_map_until_final(self):
        with patch("home.geometry_repair._decode_source", side_effect=AssertionError("No repeated image analysis")):
            first = self.post(action="assign_many", candidate_ids=["a", "b"], target_id="land",
                selection_mode="candidates", selected_candidate_ids=["a", "b", "c"], multi_select="true")
            self.assertEqual(first.status_code, 200, first.content)
            self.assertEqual(first.json()["revision"], 1)
            self.assertIn("html", first.json())
            self.assertNotIn("redirect_url", first.json())
            self.assert_saved_map_unchanged()
            second = self.post(action="assign_surrounded", candidate_ids=["c"], selection_mode="candidates", selected_candidate_ids=["c"])
            self.assertEqual(second.status_code, 200, second.content)
            self.assertEqual(second.json()["revision"], 2)
        self.assert_saved_map_unchanged()
        self.draft.refresh_from_db()
        self.assertEqual(len(self.draft.preview_data["operations"]), 2)
        self.assertEqual(self.draft.preview_data["current"]["unassigned"], [])
        self.assertEqual(self.draft.preview_data["selection"]["candidate_ids"], [])
        self.assertEqual(self.draft.preview_data["selection"]["mode"], "candidates")
        accepted = self.client.post(reverse("geometry_accept", kwargs=self.kwargs),
            {"draft_revision": 2, "confirm_changes": "on"}, HTTP_ACCEPT="application/json")
        self.assertEqual(accepted.status_code, 200, accepted.content)
        self.assertEqual(accepted.json()["redirect_url"], reverse("map_editor", kwargs={"map_id": self.board.id}))
        self.assertFalse(GeometryRepairDraft.objects.filter(id=self.draft.id).exists())
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data["version"], self.before[0]["version"] + 1)
        self.assertEqual({region["id"] for region in self.board.map_data["regions"]}, {"land", "sea"})
        land = next(region for region in self.board.map_data["regions"] if region["id"] == "land")
        self.assertTrue(land["supply_center"])
        self.assertEqual(land["name"], "Region land")
        self.assertTrue(geometry_shapes(self.board.geometry_data)["land"].contains(Point(15, 25)))
        self.assertTrue(geometry_shapes(self.board.geometry_data)["sea"].contains(Point(75, 25)))
        self.assertEqual(self.client.get(accepted.json()["redirect_url"]).status_code, 200)

    def test_bad_batch_or_stale_revision_retains_all_prior_successful_edits(self):
        self.assertEqual(self.post(action="assign_many", candidate_ids=["a"], target_id="land").status_code, 200)
        self.draft.refresh_from_db()
        before = deepcopy(self.draft.preview_data)
        invalid = self.post(action="assign_many", candidate_ids=["b", "missing"], target_id="land")
        self.assertEqual(invalid.status_code, 400)
        self.assertIn("error", invalid.json())
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data, before)
        stale = self.client.post(self.update, {"action": "assign_surrounded", "candidate_ids": ["c"], "draft_revision": 0,
            "confirm_metadata": "on"}, HTTP_ACCEPT="application/json")
        self.assertEqual(stale.status_code, 409)
        self.assertIn("html", stale.json())
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data, before)
        self.assert_saved_map_unchanged()

    def test_reset_updates_copy_in_place_and_cancel_retains_saved_map(self):
        self.post(action="assign_many", candidate_ids=["a", "b"], target_id="land")
        reset = self.post(action="reset")
        self.assertEqual(reset.status_code, 200)
        self.assertEqual(reset.json()["revision"], 2)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data["current"], self.draft.preview_data["initial"])
        self.assertEqual(self.draft.preview_data["operations"], [])
        self.client.post(reverse("geometry_cancel", kwargs=self.kwargs))
        self.assert_saved_map_unchanged()

    def test_final_accept_requires_current_copy_and_confirmation(self):
        self.post(action="assign_surrounded", candidate_ids=["a"])
        url = reverse("geometry_accept", kwargs=self.kwargs)
        stale = self.client.post(url, {"draft_revision": 0, "confirm_changes": "on"}, HTTP_ACCEPT="application/json")
        self.assertEqual(stale.status_code, 409)
        no_confirm = self.client.post(url, {"draft_revision": 1}, HTTP_ACCEPT="application/json")
        self.assertEqual(no_confirm.status_code, 400)
        self.assert_saved_map_unchanged()

    def test_changed_source_blocks_update_without_overwriting_anything(self):
        newer = deepcopy(self.board.map_data)
        newer["regions"][0]["name"] = "Nyere navn"
        self.board.map_data = newer
        self.board.save(update_fields=["map_data"])
        response = self.post(action="assign_surrounded", candidate_ids=["a"])
        self.assertEqual(response.status_code, 409)
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data, newer)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data["current"], self.draft.preview_data["initial"])
