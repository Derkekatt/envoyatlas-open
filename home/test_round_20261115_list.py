"""Round 15 November 2026: certain targets for unassigned faces and the
assignment list that is calculated in one request."""
from copy import deepcopy
import json
import tempfile

from django.core.files.base import ContentFile
from django.http import QueryDict
from django.test import override_settings
from django.urls import reverse
from shapely import union_all
from shapely.geometry import box

from .geometry_repair import GeometryRepairError, geometry_shapes
from .geometry_views import fingerprint
from .map_jobs import job_post
from .models import GeometryRepairDraft, MapTemplate
from .test_unassigned_batch import preview
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase, NorwegianTestCase as TestCase, login_local_editor
from .unassigned_batch import assign_batch, automatic_assignments, candidate_targets, parse_assignments


class AutomaticTargetTests(SimpleTestCase):
    def test_certain_rules_cover_enclosed_faces_clusters_and_the_map_edge(self):
        alone, pair_a, pair_b = box(20, 20, 30, 30), box(60, 20, 70, 30), box(70, 20, 80, 30)
        target = box(0, 0, 100, 80).difference(union_all([alone, pair_a, pair_b]))
        draft = preview({"target": target}, {"alone": alone, "a": pair_a, "b": pair_b})
        original = deepcopy(draft)
        targets = candidate_targets(draft)
        self.assertEqual(targets["alone"]["rule"], "enclosed")
        self.assertEqual({targets[key]["rule"] for key in ("a", "b")}, {"group"})
        self.assertTrue(all(item["target_id"] == "target" for item in targets.values()))
        self.assertEqual(len(automatic_assignments(targets)), 3)
        self.assertEqual(draft, original)
        face = box(10, 20, 20, 30)
        edge = preview({"target": box(10, 10, 90, 70).difference(face)}, {"edge": face},
                       boundary={"x": 10, "y": 10, "width": 80, "height": 60})
        self.assertEqual(candidate_targets(edge)["edge"]["rule"], "edge")
        self.assertEqual(candidate_targets(edge)["edge"]["target_id"], "target")

    def test_faces_between_regions_only_get_a_suggestion_and_dark_islands_stay_manual(self):
        middle = box(40, 20, 60, 60)
        left = box(0, 0, 45, 80).difference(middle)
        right = box(45, 0, 100, 80).difference(middle)
        draft = preview({"left": left, "right": right}, {"middle": middle})
        item = candidate_targets(draft)["middle"]
        self.assertEqual((item["target_id"], item["rule"]), ("", ""))
        # The right region shares 15 + 40 + 15 units of border, the left one 5 + 40 + 5.
        self.assertEqual(item["suggested_id"], "right")
        self.assertEqual(automatic_assignments(candidate_targets(draft)), [])
        island = box(20, 20, 30, 30)
        dark = preview({"sea": box(0, 0, 100, 80).difference(island)}, {"island": island}, sea_ids=("sea",))
        dark["unassigned"][0]["kind"] = "dark_island"
        targets = candidate_targets(dark)
        self.assertEqual(targets["island"]["target_id"], "sea")
        self.assertEqual(automatic_assignments(targets), [])


class AssignmentListTests(SimpleTestCase):
    def test_list_assigns_faces_to_different_regions_in_one_calculation(self):
        first, second, third = box(10, 20, 20, 30), box(30, 20, 40, 30), box(70, 20, 80, 30)
        shapes = {"land": box(0, 0, 50, 80).difference(union_all([first, second])), "sea": box(50, 0, 100, 80).difference(third)}
        draft = preview(shapes, {"a": first, "b": second, "c": third}, sea_ids=("sea",), sc_ids=("land",))
        original = deepcopy(draft)
        result = assign_batch(draft, parse_assignments(json.dumps([
            {"candidate_id": "a", "target_id": "land"}, {"candidate_id": "c", "target_id": "sea"}])))
        after = geometry_shapes(result["geometry_data"])
        self.assertTrue(after["sea"].equals(box(50, 0, 100, 80)))
        self.assertTrue(after["land"].contains(first))
        self.assertEqual([item["id"] for item in result["unassigned"]], ["b"])
        self.assertEqual([item["terrain"] for item in result["assigned_areas"]], ["land", "sea"])
        self.assertEqual(draft, original)

    def test_list_is_validated_and_applied_completely_or_not_at_all(self):
        first, second = box(10, 20, 20, 30), box(30, 20, 40, 30)
        draft = preview({"land": box(0, 0, 100, 80).difference(union_all([first, second]))}, {"a": first, "b": second})
        for value, message in (("not json", "kunne ikke leses"), ("[]", "minst én"),
                               (json.dumps([{"candidate_id": "a"}]), "minst én"),
                               (json.dumps([{"candidate_id": "a", "target_id": "land"}] * 2), "bare stå én gang")):
            with self.subTest(value=value), self.assertRaisesMessage(GeometryRepairError, message):
                parse_assignments(value)
        original = deepcopy(draft)
        with self.assertRaisesMessage(GeometryRepairError, "finnes ikke lenger"):
            assign_batch(draft, [{"candidate_id": "a", "target_id": "land"}, {"candidate_id": "gone", "target_id": "land"}])
        with self.assertRaisesMessage(GeometryRepairError, "målregion i listen"):
            assign_batch(draft, [{"candidate_id": "a", "target_id": "land"}, {"candidate_id": "b", "target_id": "missing"}])
        self.assertEqual(draft, original)

    def test_queued_jobs_keep_the_list_field(self):
        post = QueryDict(mutable=True)
        post.update({"action": "assign_batch", "assignments": "[]", "csrfmiddlewaretoken": "secret"})
        self.assertEqual(job_post(post), {"action": ["assign_batch"], "assignments": ["[]"]})


# Like the older batch workflow tests, this uses the DEBUG-only local workshop.
@override_settings(DEBUG=True)
class AssignmentListViewTests(TestCase):
    def setUp(self):
        login_local_editor(self)
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)
        holes = {"a": box(10, 20, 20, 30), "b": box(30, 20, 40, 30), "c": box(70, 20, 80, 30)}
        shapes = {"land": box(0, 0, 50, 80).difference(union_all([holes["a"], holes["b"]])),
                  "sea": box(50, 0, 100, 80).difference(holes["c"])}
        state = preview(shapes, holes, sea_ids=("sea",), sc_ids=("land",))
        self.board = MapTemplate.objects.create(name="Liste", map_data=deepcopy(state["map_data"]), geometry_data=deepcopy(state["geometry_data"]))
        self.board.source_image.save("original.png", ContentFile(b"original"))
        self.draft = GeometryRepairDraft.objects.create(map_template=self.board, base_fingerprint=fingerprint(self.board),
            preview_data={"initial": state, "current": deepcopy(state), "operations": []})
        self.kwargs = {"map_id": self.board.id, "draft_id": self.draft.id}

    def test_review_page_offers_the_list_and_one_post_calculates_it(self):
        page = self.client.get(reverse("geometry_review", kwargs=self.kwargs))
        self.assertContains(page, 'id="geometry-queue-form"')
        self.assertContains(page, 'id="geometry-queue-auto"')
        self.assertContains(page, "server-progress.js")
        self.assertContains(page, "Sikker:")
        before = deepcopy(self.board.map_data)
        response = self.client.post(reverse("geometry_update", kwargs=self.kwargs), {
            "draft_revision": 0, "action": "assign_batch", "confirm_metadata": "on", "selection_mode": "candidates",
            "assignments": json.dumps([{"candidate_id": "a", "target_id": "land"}, {"candidate_id": "b", "target_id": "land"},
                                       {"candidate_id": "c", "target_id": "sea"}])}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.draft.refresh_from_db()
        current = self.draft.preview_data["current"]
        self.assertEqual(current["unassigned"], [])
        operation = self.draft.preview_data["operations"][-1]
        self.assertEqual(operation["action"], "assign_batch")
        self.assertEqual(len(operation["assignments"]), 3)
        self.assertIn("Festet flatene i listen", response.json()["html"])
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data, before)
        # A list that no longer matches the copy leaves it exactly as it was.
        response = self.client.post(reverse("geometry_update", kwargs=self.kwargs), {
            "draft_revision": 1, "action": "assign_batch", "confirm_metadata": "on",
            "assignments": json.dumps([{"candidate_id": "a", "target_id": "land"}])}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 400)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data["current"], current)
