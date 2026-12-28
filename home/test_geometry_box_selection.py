"""The mouse selection control uses the existing, non-destructive batch workflow."""
from copy import deepcopy

from django.conf import settings
from django.test import TestCase, override_settings
from django.urls import reverse

from .geometry_views import fingerprint
from .models import GeometryRepairDraft, MapTemplate
from .test_unassigned_batch import two_holes
from .testing_helpers import login_local_editor


@override_settings(DEBUG=True)
class GeometryBoxSelectionTests(TestCase):
    def setUp(self):
        login_local_editor(self)
        self.preview = two_holes(sea=True)
        self.board = MapTemplate.objects.create(
            name="User map name stays unchanged",
            map_data=deepcopy(self.preview["map_data"]),
            geometry_data=deepcopy(self.preview["geometry_data"]),
        )
        self.draft = GeometryRepairDraft.objects.create(
            map_template=self.board,
            base_fingerprint=fingerprint(self.board),
            preview_data={"initial": self.preview, "current": deepcopy(self.preview), "operations": []},
        )
        self.kwargs = {"map_id": self.board.id, "draft_id": self.draft.id}

    def test_control_in_both_languages_and_viewing_never_changes_the_draft(self):
        before = deepcopy(self.draft.preview_data)
        for language, label in (("nb", "Dra for å velge flere"),
                                ("en-gb", "Drag to select multiple areas")):
            with self.subTest(language=language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.client.get(reverse("geometry_review", kwargs=self.kwargs))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, 'id="geometry-drag-selection"')
                self.assertContains(response, 'data-selection="drag-row" hidden')
                self.assertContains(response, 'home/geometry-selection.css')
                self.assertContains(response, label)
                self.assertContains(response, self.board.name)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data, before)
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data, self.preview["map_data"])
        self.assertEqual(self.board.geometry_data, self.preview["geometry_data"])

    def test_batch_keeps_remaining_selection_and_reloading_keeps_copy_only(self):
        response = self.client.post(reverse("geometry_update", kwargs=self.kwargs), {
            "draft_revision": 0, "action": "assign_surrounded", "candidate_ids": ["one"],
            "selection_mode": "candidates", "multi_select": "true",
            "selected_candidate_ids": ["one", "two"], "confirm_metadata": "on",
        }, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("redirect_url", response.json())
        self.assertIn('id="geometry-drag-selection"', response.json()["html"])
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data["selection"]["candidate_ids"], ["two"])
        self.assertTrue(self.draft.preview_data["selection"]["multi"])
        reloaded = self.client.get(reverse("geometry_review", kwargs=self.kwargs))
        self.assertEqual(reloaded.context["geometry_selection"]["candidate_ids"], ["two"])
        self.assertTrue(reloaded.context["geometry_selection"]["multi"])
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data, self.preview["map_data"])
        self.assertEqual(self.board.geometry_data, self.preview["geometry_data"])
