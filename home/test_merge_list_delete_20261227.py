"""Round 27 December 2026.

- A player asked for many merges at once instead of one by one: the list in
  region editing now takes separate merges as well, and calculates them in one
  request. All of them are done, or none.
- «Slett kart» and «Slett startoppsett» have a visible button and a page that
  says what will happen first.
"""
from copy import deepcopy
import json
import tempfile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import QueryDict
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from shapely.geometry import box

from .geometry_repair import geometry_shapes
from .geometry_views import fingerprint
from .map_completion import complete_map
from .map_jobs import job_post
from .models import GeometryRepairDraft, MapTemplate, StartSetup
from .selection_actions import merge_batch, merge_selected, parse_merges
from .test_parties import fixture_draft, fixture_setup
from .test_unassigned_batch import preview
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase, NorwegianTestCase as TestCase, login_local_editor


def strips(faces=None):
    """Eight upright strips: a–f are land (SC in b and e), g and h are sea."""
    shapes = {name: box(index * 12.5, 0, (index + 1) * 12.5, 80) for index, name in enumerate("abcdefgh")}
    if faces:
        for face in faces.values():
            shapes = {name: shape.difference(face) for name, shape in shapes.items()}
    return preview(shapes, faces or {}, sea_ids=("g", "h"), sc_ids=("b", "e"))


def merge(target, *sources, action="merge_many", **changes):
    return {"action": action, "target_id": target, "source_ids": list(sources), "name_resolution": "target",
            "resolved_name": "", "sc_resolution": "", "coast_resolution": "", **changes}


THREE = [merge("a", "b", sc_resolution="region:b"), merge("d", "e", "c", sc_resolution="region:e", name_resolution="custom", resolved_name="Midten"),
         merge("g", "h")]


def regions_of(result):
    return {region["id"]: region for region in result["map_data"]["regions"]}


class MergeListTests(SimpleTestCase):
    def test_the_list_gives_the_same_map_as_one_merge_at_a_time(self):
        draft = strips()
        original = deepcopy(draft)
        together = merge_batch(draft, parse_merges(json.dumps(THREE)))
        one_by_one = draft
        for item in THREE:
            one_by_one = merge_selected(one_by_one, item)
        self.assertEqual(draft, original)
        self.assertFalse(together["conflicts"])
        self.assertEqual(set(regions_of(together)), {"a", "d", "f", "g"})
        self.assertEqual(regions_of(together), regions_of(one_by_one))
        self.assertEqual(together["map_data"].get("connections"), one_by_one["map_data"].get("connections"))
        shapes, expected = geometry_shapes(together["geometry_data"]), geometry_shapes(one_by_one["geometry_data"])
        self.assertEqual(set(shapes), set(expected))
        for region_id, shape in shapes.items():
            self.assertTrue(shape.equals(expected[region_id]), region_id)
        self.assertTrue(shapes["d"].equals(box(25, 0, 62.5, 80)))
        self.assertEqual(regions_of(together)["d"]["name"], "Midten")
        self.assertTrue(regions_of(together)["a"]["supply_center"] and regions_of(together)["d"]["supply_center"])
        self.assertEqual({region["id"] for region in together["removed_region_data"]}, {"b", "c", "e", "h"})
        self.assertEqual(together["id_map"], one_by_one["id_map"])

    def test_one_impossible_merge_stops_the_whole_list_and_is_named(self):
        draft = strips()
        original = deepcopy(draft)
        with self.assertRaisesMessage(ValueError, "Ingenting i listen er endret. Sammenslåingen til «" + regions_of(draft)["d"]["name"] + "» stoppet:"):
            merge_batch(draft, [merge("g", "h"), merge("d", "f")])
        with self.assertRaisesMessage(ValueError, "finnes ikke lenger"):
            merge_batch(draft, [merge("g", "h"), merge("d", "gone")])
        self.assertEqual(draft, original)

    def test_the_list_takes_an_amphibious_merge_next_to_ordinary_ones(self):
        result = merge_batch(strips(), [merge("a", "b", sc_resolution="none"), merge("f", "g", action="merge_amphibious")])
        regions = regions_of(result)
        self.assertEqual(set(regions), {"a", "c", "d", "e", "f", "h"})
        self.assertFalse(regions["a"]["supply_center"])
        self.assertEqual(regions["f"]["region_kind"], "land")
        from .water_areas import map_water
        self.assertAlmostEqual(map_water(result["geometry_data"]).area, 1000, places=3)

    def test_a_region_is_in_one_merge_only_and_bad_lists_are_refused(self):
        with self.assertRaisesMessage(ValueError, "bare stå i én sammenslåing"):
            parse_merges(json.dumps([merge("a", "b"), merge("c", "b")]))
        with self.assertRaisesMessage(ValueError, "bare stå i én sammenslåing"):
            parse_merges(json.dumps([merge("a", "a")]))
        with self.assertRaisesMessage(ValueError, "kunne ikke leses"):
            parse_merges("[")
        for bad in ({}, [1], [{}], [merge("a")], [merge("", "b")], [merge("a", "b", action="split_region")], [merge("a", 4)],
                    [merge("a", "b", resolved_name="x" * 301)], [merge("a", "b", name_resolution=3)], [merge(f"t{i}", f"s{i}") for i in range(251)]):
            with self.assertRaisesMessage(ValueError, "ugyldig", msg=str(bad)[:80]):
                parse_merges(json.dumps(bad))
        self.assertEqual(parse_merges("[]"), [])

    def test_a_calculation_in_the_background_keeps_the_merges(self):
        post = QueryDict(mutable=True)
        post.update({"action": "assign_batch", "merges": json.dumps(THREE), "csrfmiddlewaretoken": "secret"})
        kept = job_post(post)
        self.assertIn("merges", kept)
        self.assertNotIn("csrfmiddlewaretoken", kept)


@override_settings(DEBUG=True)
class MergeListViewTests(TestCase):
    def setUp(self):
        login_local_editor(self)
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)

    def draft(self, state):
        board = MapTemplate.objects.create(name="Striper", map_data=deepcopy(state["map_data"]), geometry_data=deepcopy(state["geometry_data"]),
                                           editor_state={"import_accepted": True, "step": 2})
        draft = GeometryRepairDraft.objects.create(map_template=board, base_fingerprint=fingerprint(board), preview_data={
            "baseline": deepcopy(state), "initial": deepcopy(state), "current": deepcopy(state), "operations": [], "revision": 0, "smoothing": 0})
        return board, draft, {"map_id": board.pk, "draft_id": draft.pk}

    def send(self, kwargs, *, merges=(), assignments=(), revision=0):
        return self.client.post(reverse("geometry_update", kwargs=kwargs), {"action": "assign_batch", "draft_revision": revision,
            "confirm_metadata": "on", "assignments": json.dumps(list(assignments)), "merges": json.dumps(list(merges)),
            "selection_mode": "regions", "multi_select": "true"}, HTTP_ACCEPT="application/json")

    def test_the_list_is_calculated_shown_and_saved(self):
        board, draft, kwargs = self.draft(strips())
        response = self.send(kwargs, merges=THREE)
        self.assertEqual(response.status_code, 200, response.content)
        draft.refresh_from_db()
        self.assertEqual(set(regions_of(draft.preview_data["current"])), {"a", "d", "f", "g"})
        page = self.client.get(reverse("geometry_review", kwargs=kwargs))
        self.assertContains(page, "Liste over endringer")
        self.assertContains(page, "Slått sammen i én beregning:")
        self.assertContains(page, "«Midten»")
        self.assertNotContains(page, "Festet flatene i listen til sine målregioner")
        accept = self.client.post(reverse("geometry_accept", kwargs=kwargs), {"confirm_changes": "on", "draft_revision": 1})
        self.assertEqual(accept.status_code, 302)
        board.refresh_from_db()
        self.assertEqual({region["id"] for region in board.map_data["regions"]}, {"a", "d", "f", "g"})
        english = self.client.get(reverse("geometry_review", kwargs=self.draft(strips())[2]), headers={"accept-language": "en-gb"})
        self.assertEqual(english.status_code, 200)

    def test_faces_and_merges_go_together_and_the_face_follows_its_region(self):
        face = box(14, 20, 20, 40)
        board, draft, kwargs = self.draft(strips({"face": face}))
        response = self.send(kwargs, merges=[merge("a", "b", sc_resolution="region:b")], assignments=[{"candidate_id": "face", "target_id": "b"}])
        self.assertEqual(response.status_code, 200, response.content)
        draft.refresh_from_db()
        current = draft.preview_data["current"]
        self.assertTrue(geometry_shapes(current["geometry_data"])["a"].equals(box(0, 0, 25, 80)))
        self.assertFalse(current["unassigned"])
        page = self.client.get(reverse("geometry_review", kwargs=kwargs))
        self.assertContains(page, "Slått sammen i én beregning:")
        self.assertContains(page, "Festet flatene i listen til sine målregioner")

    def test_nothing_changes_when_a_merge_is_impossible_or_the_list_is_empty(self):
        _board, draft, kwargs = self.draft(strips())
        before = deepcopy(draft.preview_data["current"])
        for merges in ([merge("a", "b", sc_resolution="region:b"), merge("d", "f")], []):
            self.assertEqual(self.send(kwargs, merges=merges).status_code, 400, merges)
            draft.refresh_from_db()
            self.assertEqual(draft.preview_data["current"], before)
            self.assertEqual(draft.preview_data["operations"], [])


class DeletePageTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.owner, self.other = users.create_user("eier", password="x"), users.create_user("annen", password="x")
        self.client.force_login(self.owner)

    def page(self, kind, item):
        return reverse("catalog_remove", kwargs={"kind": kind, "target_id": item.pk})

    def board(self, **fields):
        state = strips()
        return MapTemplate.objects.create(**{"owner": self.owner, "name": "Øyriket", "map_data": state["map_data"],
                                             "geometry_data": state["geometry_data"], **fields})

    def test_an_unused_map_is_deleted_after_the_page_has_said_so(self):
        board = self.board()
        editor = self.client.get(reverse("map_editor", kwargs={"map_id": board.pk}))
        self.assertContains(editor, self.page("map", board))
        mine = self.client.get(reverse("workshop") + "?category=mine")
        self.assertContains(mine, self.page("map", board))
        self.assertContains(mine, "Slett kart")
        self.assertNotContains(mine, "Slett hvis ubrukt")
        page = self.client.get(self.page("map", board))
        self.assertContains(page, "Slett «Øyriket»?")
        self.assertContains(page, "Det kan ikke angres")
        self.assertTrue(MapTemplate.objects.filter(pk=board.pk).exists(), "looking at the page removes nothing")
        response = self.client.post(reverse("map_remove", kwargs={"map_id": board.pk}), {"confirm": "yes", "action": "delete"})
        self.assertRedirects(response, reverse("workshop") + "?category=mine")
        self.assertFalse(MapTemplate.objects.filter(pk=board.pk).exists())

    def test_a_map_with_a_setup_or_a_finished_version_can_only_be_archived(self):
        board, setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        page = self.client.get(self.page("map", board))
        self.assertContains(page, "Fjern «Editorgrunnkart» fra oversikten?")
        self.assertContains(page, "«Oppsett 2»")
        self.assertNotContains(page, 'value="delete"')
        self.assertContains(page, 'value="archive"')
        # Even a hand-made request keeps the map: it is archived.
        self.client.post(reverse("map_remove", kwargs={"map_id": board.pk}), {"confirm": "yes", "action": "delete"})
        board.refresh_from_db()
        self.assertIsNotNone(board.archived_at)
        self.assertTrue(StartSetup.objects.filter(pk=setup.pk).exists())
        archived = self.client.get(self.page("map", board))
        self.assertContains(archived, "kan ikke slettes nå")
        self.assertNotContains(archived, 'name="action"')
        self.assertContains(self.client.get(reverse("workshop") + "?category=mine&status=archived"), "Editorgrunnkart")

        finished, _setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        StartSetup.objects.filter(map_template=finished).delete()
        complete_map(finished.pk, finished.map_data["version"])
        page = self.client.get(self.page("map", finished))
        self.assertContains(page, "Kartet er fullført")
        self.assertNotContains(page, 'value="delete"')

    def test_setups_of_others_are_counted_but_not_named(self):
        board, setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        StartSetup.objects.filter(pk=setup.pk).update(owner=self.other, name="Hemmelig navn")
        page = self.client.get(self.page("map", board))
        self.assertContains(page, "1 startoppsett laget av en annen spiller")
        self.assertNotContains(page, "Hemmelig navn")

    def test_a_setup_is_deleted_unless_a_game_uses_it(self):
        board, setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.assertContains(self.client.get(reverse("setup_list") + "?category=mine"), self.page("setup", setup))
        self.assertContains(self.client.get(self.page("setup", setup)), "Slett startoppsettet for godt")
        fixture_draft(self.owner, board, setup)
        used = self.client.get(self.page("setup", setup))
        self.assertContains(used, "brukt i et parti")
        self.assertNotContains(used, 'value="delete"')
        self.client.post(reverse("setup_remove", kwargs={"setup_id": setup.pk}), {"confirm": "yes", "action": "delete"})
        setup.refresh_from_db()
        self.assertIsNotNone(setup.archived_at)
        free = fixture_setup(self.owner, region_count=4, nation_count=2, source=board)[1]
        self.client.post(reverse("setup_remove", kwargs={"setup_id": free.pk}), {"confirm": "yes", "action": "delete"})
        self.assertFalse(StartSetup.objects.filter(pk=free.pk).exists())

    def test_an_archived_unused_map_can_still_be_deleted(self):
        board = self.board(archived_at=timezone.now())
        page = self.client.get(self.page("map", board))
        self.assertContains(page, 'value="delete"')
        self.assertNotContains(page, 'value="archive"')

    def test_only_the_owner_has_the_page_and_the_button(self):
        board = self.board(is_shared=True)
        builtin = self.board(name="Offisielt", is_builtin=True)
        self.assertEqual(self.client.get(self.page("map", builtin)).status_code, 404)
        self.assertEqual(self.client.get(reverse("catalog_remove", kwargs={"kind": "party", "target_id": board.pk})).status_code, 404)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.page("map", board)).status_code, 404)
        self.client.logout()
        self.assertEqual(self.client.get(self.page("map", board)).status_code, 302)

    def test_the_page_is_in_english_too(self):
        board, setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        page = self.client.get(self.page("map", board))
        self.assertContains(page, "Remove “Editorgrunnkart” from the overview?")
        self.assertContains(page, "Move to the archive")
        self.assertContains(page, "“Oppsett 2”")
        self.assertContains(self.client.get(self.page("setup", setup)), "Delete the starting setup permanently")
