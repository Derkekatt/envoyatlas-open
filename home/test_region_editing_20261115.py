"""Region editing (step 2) after the user's report on 15 November 2026: two
sea regions could not be merged, so no action appeared. Merging now works for
land, sea and blocked areas; the target keeps its ID and terrain."""
from copy import deepcopy
import tempfile

from django.test import override_settings
from django.urls import reverse
from shapely.geometry import box

from .geometry_repair import GeometryRepairError, _merge_suggestions, apply_operations, geometry_shapes
from .geometry_views import fingerprint
from .models import GeometryRepairDraft, MapTemplate
from .selection_actions import merge_selected
from .test_unassigned_batch import preview
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase, NorwegianTestCase as TestCase, login_local_editor


def three_strips():
    """west_sea | east_sea on top, one land region (with an SC) below."""
    shapes = {"west_sea": box(0, 0, 50, 40), "east_sea": box(50, 0, 100, 40), "land": box(0, 40, 100, 80)}
    return preview(shapes, {}, sea_ids=("west_sea", "east_sea"), sc_ids=("land",))


def regions_of(result):
    return {region["id"]: region for region in result["map_data"]["regions"]}


class SeaAndMixedMergeTests(SimpleTestCase):
    def test_two_sea_regions_merge_into_one_sea_region(self):
        draft = three_strips()
        original = deepcopy(draft)
        result = apply_operations(draft, [{"action": "merge", "source_id": "east_sea", "target_id": "west_sea", "name_resolution": "target"}])
        self.assertFalse(result["conflicts"])
        regions = regions_of(result)
        self.assertNotIn("east_sea", regions)
        self.assertEqual(regions["west_sea"]["terrain"], "sea")
        self.assertTrue(geometry_shapes(result["geometry_data"])["west_sea"].equals(box(0, 0, 100, 40)))
        self.assertEqual(draft, original)

    def test_several_sea_regions_merge_from_a_list(self):
        draft = three_strips()
        result = merge_selected(draft, {"action": "merge_many", "target_id": "west_sea", "source_ids": ["east_sea"], "name_resolution": "target"})
        self.assertFalse(result["conflicts"])
        self.assertEqual(set(regions_of(result)), {"west_sea", "land"})
        self.assertEqual(regions_of(result)["west_sea"]["region_kind"], "sea")

    def test_land_into_sea_takes_the_target_terrain_and_drops_the_supply_centre(self):
        draft = three_strips()
        result = apply_operations(draft, [{"action": "merge", "source_id": "land", "target_id": "west_sea", "name_resolution": "target"}])
        self.assertFalse(result["conflicts"])
        regions = regions_of(result)
        self.assertEqual(regions["west_sea"]["terrain"], "sea")
        self.assertFalse(regions["west_sea"]["supply_center"])
        self.assertTrue(any("ikke er land" in warning for warning in result["warnings"]))
        self.assertTrue(any("får terrenget" in warning for warning in result["warnings"]))
        # Sea into land keeps the land terrain and asks which SC to keep.
        result = apply_operations(three_strips(), [{"action": "merge", "source_id": "west_sea", "target_id": "land", "name_resolution": "target",
                                                    "sc_resolution": "target"}])
        self.assertFalse(result["conflicts"])
        self.assertIn(regions_of(result)["land"]["terrain"], {"land", "coast"})
        self.assertTrue(regions_of(result)["land"]["supply_center"])

    def test_blocked_areas_only_join_blocked_areas_and_attach_needs_one_terrain(self):
        draft = three_strips()
        for region in draft["map_data"]["regions"]:
            if region["id"] == "east_sea":
                region.update(terrain="blocked", region_kind="blocked")
        with self.assertRaisesMessage(GeometryRepairError, "Blokkerte områder kan bare"):
            apply_operations(draft, [{"action": "merge", "source_id": "east_sea", "target_id": "west_sea", "name_resolution": "target"}])
        with self.assertRaisesMessage(ValueError, "Blokkerte områder kan bare"):
            merge_selected(draft, {"action": "merge_many", "target_id": "west_sea", "source_ids": ["east_sea"], "name_resolution": "target"})
        with self.assertRaisesMessage(GeometryRepairError, "samme terreng"):
            apply_operations(three_strips(), [{"action": "attach", "source_id": "land", "target_id": "west_sea", "name_resolution": "target"}])

    def test_neighbour_lists_cover_every_terrain_and_prefer_the_same_terrain(self):
        draft = three_strips()
        suggestions = {item["source_id"]: item for item in _merge_suggestions(geometry_shapes(draft["geometry_data"]), regions_of(draft))}
        self.assertEqual(set(suggestions), {"west_sea", "east_sea", "land"})
        self.assertEqual({item["id"] for item in suggestions["west_sea"]["neighbors"]}, {"east_sea", "land"})
        # Land is the longer border of west_sea (50 against 40), but the sea neighbour is proposed.
        self.assertEqual(suggestions["west_sea"]["suggested_target_id"], "east_sea")
        self.assertEqual(suggestions["west_sea"]["kind"], "sea")


@override_settings(DEBUG=True)
class SeaMergeViewTests(TestCase):
    def setUp(self):
        login_local_editor(self)
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)
        state = three_strips()
        # No original image: region editing must open for every map.
        self.board = MapTemplate.objects.create(name="Hav", map_data=deepcopy(state["map_data"]), geometry_data=deepcopy(state["geometry_data"]),
                                                editor_state={"import_accepted": True, "step": 2})

    def test_step_two_selection_of_two_seas_opens_a_copy_where_they_can_be_merged_and_saved(self):
        editor = self.client.get(reverse("map_editor", args=[self.board.pk]))
        self.assertContains(editor, 'id="step2-edit-form"')
        self.assertContains(editor, "Åpne regionredigering")
        self.assertNotContains(editor, "geometry-tools")
        opened = self.client.post(reverse("geometry_preview", args=[self.board.pk]), {
            "selection_mode": "regions", "selected_region_ids": ["west_sea", "east_sea"], "multi_select": "true",
            "line_threshold": "90", "smoothing": "0", "minimum_area": "100"})
        self.assertEqual(opened.status_code, 302)
        draft = GeometryRepairDraft.objects.get(map_template=self.board)
        page = self.client.get(opened["Location"])
        self.assertEqual(page.context["geometry_selection"]["ids"], ["west_sea", "east_sea"])
        self.assertContains(page, '<option value="merge_many">')
        self.assertContains(page, "Velg hva som skal skje")
        neighbours = {item["source_id"]: item for item in page.context["neighbor_suggestions"]}
        self.assertIn("east_sea", {item["id"] for item in neighbours["west_sea"]["neighbors"]})
        kwargs = {"map_id": self.board.pk, "draft_id": draft.pk}
        response = self.client.post(reverse("geometry_update", kwargs=kwargs), {
            "draft_revision": 0, "action": "merge_many", "target_id": "west_sea", "source_ids": ["east_sea"],
            "name_resolution": "target", "confirm_metadata": "on", "selection_mode": "regions",
            "selected_region_ids": ["west_sea", "east_sea"], "multi_select": "true"}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        accept = self.client.post(reverse("geometry_accept", kwargs=kwargs), {"confirm_changes": "on", "draft_revision": 1})
        self.assertEqual(accept.status_code, 302)
        self.board.refresh_from_db()
        self.assertEqual({region["id"] for region in self.board.map_data["regions"]}, {"west_sea", "land"})
        self.assertEqual(self.board.editor_state["ui"]["step2_selected_ids"], [])
