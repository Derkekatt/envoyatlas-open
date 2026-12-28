"""The PC map workshop, round 2 part 2: speed (16 December 2026).

Step 2 keeps the accepted copy ready as the next region edit, region edits
no longer copy whole previews with deepcopy, and the faster coordinate
conversion gives exactly the same text as before. The editor has «Mal på
kartet» for terrain and SC (checked in Edge by scripts/check_desktop_speed_20261216.py).
"""
import random
from copy import deepcopy
from unittest import mock

from django.http import QueryDict
from django.test import override_settings
from django.urls import reverse
from shapely.geometry import LineString, MultiLineString, box
from shapely.geometry.base import BaseMultipartGeometry
from shapely.geometry import GeometryCollection, Polygon

from . import geometry_views
from .geometry_repair import GeometryRepairError, _linework_to_path, _number, _polygon_parts, shape_to_polygons
from .map_symbols import json_copy
from .models import GeometryRepairDraft, MapTemplate
from .test_geometry_repair import topology_from_shapes
from .testing_helpers import NorwegianSimpleTestCase, NorwegianTestCase, login_local_editor


def old_shape_to_polygons(shape):
    return [[[[_number(x), _number(y)] for x, y in ring.coords] for ring in [part.exterior, *part.interiors]]
            for part in _polygon_parts(shape)]


def old_linework_to_path(shape):
    if shape.is_empty:
        return ""
    if shape.geom_type in {"LineString", "LinearRing"}:
        points = list(shape.coords)
        if not points:
            return ""
        return " ".join([f"M {_number(points[0][0])} {_number(points[0][1])}",
                         *[f"L {_number(x)} {_number(y)}" for x, y in points[1:]]])
    return " ".join(old_linework_to_path(part) for part in shape.geoms)


class FastCoordinateTests(NorwegianSimpleTestCase):
    def test_polygons_are_the_same_as_before(self):
        generator = random.Random(1216)
        shapes = [box(0, 0, 10, 10), box(0, 0, 10, 10).difference(box(3, 3, 6, 6)), box(0, 0, 3, 3).union(box(5, 5, 9, 9)),
                  box(.5, .25, 10.125, 7.333333333), box(-4, -2, 1e7, 3e6), Polygon([(0, 0), (1e-7, 5), (3, 2.000004)])]
        for _ in range(300):
            x, y = generator.choice([generator.randint(-50, 500), generator.uniform(-50, 500)]), generator.uniform(0, 400)
            width, height = generator.choice([generator.randint(1, 80), generator.uniform(.01, 80)]), generator.randint(1, 60)
            shape = box(x, y, x + width, y + height)
            if generator.random() < .4:
                shape = shape.difference(box(x + width / 4, y + height / 4, x + width / 2, y + height / 2))
            shapes.append(shape)
        for shape in shapes:
            self.assertEqual(shape_to_polygons(shape), old_shape_to_polygons(shape), shape.wkt[:80])

    def test_border_lines_are_the_same_as_before(self):
        generator = random.Random(1612)
        cases = [LineString(), MultiLineString(), GeometryCollection(), LineString([(0, 0), (4, 0)]),
                 MultiLineString([[(0, 0), (1, 1)], [(2.5, 2), (3, 3.1234567)]]),
                 GeometryCollection([LineString([(0, 0), (1, 0)]), LineString(), MultiLineString([[(5, 5), (6, 6), (7, 5)]])]),
                 MultiLineString([[(-1e-6, 2), (1e8, 3)]])]
        for _ in range(300):
            lines = []
            for _line in range(generator.randint(1, 12)):
                whole = generator.random() < .7
                lines.append([(generator.randint(0, 900) if whole else generator.uniform(0, 900),
                               generator.randint(0, 900) if whole else generator.uniform(0, 900)) for _point in range(generator.randint(2, 9))])
            cases.append(MultiLineString(lines) if len(lines) > 1 or generator.random() < .5 else LineString(lines[0]))
        for shape in cases:
            self.assertEqual(_linework_to_path(shape), old_linework_to_path(shape), shape.wkt[:80])
            if isinstance(shape, BaseMultipartGeometry):
                self.assertEqual(_linework_to_path(GeometryCollection([shape, LineString()])), old_linework_to_path(GeometryCollection([shape, LineString()])))

    def test_json_copy_is_a_separate_equal_copy(self):
        value = {"map_data": {"regions": [{"id": "a", "name": "Ålesund", "supply_center": True, "sc_position": {"x": 1.5, "y": None}}]}, "list": [1, [2, 3]]}
        copy = json_copy(value)
        self.assertEqual(copy, value)
        copy["map_data"]["regions"][0]["name"] = "Bergen"
        copy["list"][1].append(4)
        self.assertEqual(value["map_data"]["regions"][0]["name"], "Ålesund")
        self.assertEqual(value["list"], [1, [2, 3]])


def three_regions():
    shapes = {"sea": box(0, 0, 100, 30), "west": box(0, 30, 50, 80), "east": box(50, 30, 100, 80)}
    rules = {"schema_version": 1, "id": "2c3f0a2e-61a7-4c55-9a3b-8b8b3c1d1216", "version": 3,
             "regions": [{"id": "sea", "name": "Havet", "terrain": "sea", "region_kind": "sea", "coast_override": "auto", "supply_center": False},
                         {"id": "west", "name": "Vest", "terrain": "coast", "region_kind": "land", "coast_override": "auto", "supply_center": True},
                         {"id": "east", "name": "Øst", "terrain": "coast", "region_kind": "land", "coast_override": "auto", "supply_center": False}],
             "connections": []}
    return rules, topology_from_shapes(shapes)


@override_settings(DEBUG=True, MAP_JOBS_ENABLED=False)
class ReadyRegionEditTests(NorwegianTestCase):
    OPEN = {"smoothing": "0", "minimum_area": "1", "selection_mode": "regions", "selected_region_ids": "west"}

    def setUp(self):
        login_local_editor(self)
        rules, topology = three_regions()
        self.map = MapTemplate.objects.create(name="Fart", map_data=rules, geometry_data=topology)
        self.editor = reverse("map_editor", kwargs={"map_id": self.map.id})

    def open(self, **changes):
        response = self.client.post(reverse("geometry_preview", kwargs={"map_id": self.map.id}), {**self.OPEN, **changes})
        self.assertEqual(response.status_code, 302)
        return GeometryRepairDraft.objects.get(id=response["Location"].rstrip("/").split("/")[-1])

    def update(self, draft, **fields):
        url = reverse("geometry_update", kwargs={"map_id": self.map.id, "draft_id": draft.id})
        values = {"action": "merge_many", "source_ids": ["east"], "target_id": "west", "confirm_metadata": "on",
                  "name_resolution": "target", "sc_resolution": "target", "coast_resolution": "",
                  "selection_mode": "regions", "selected_region_ids": "west", "draft_revision": str(draft.preview_data.get("revision", 0)), **fields}
        return self.client.post(url, values, HTTP_ACCEPT="application/json")

    def accept(self, draft):
        draft.refresh_from_db()
        url = reverse("geometry_accept", kwargs={"map_id": self.map.id, "draft_id": draft.id})
        response = self.client.post(url, {"confirm_changes": "on", "draft_revision": str(draft.preview_data.get("revision", 0))}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200, response.content)

    def edit_and_accept(self, **changes):
        draft = self.open(**changes)
        response = self.update(draft)
        self.assertEqual(response.status_code, 200, response.json().get("error"))
        self.accept(draft)

    def test_accept_keeps_a_ready_copy_and_the_next_opening_uses_it(self):
        self.edit_and_accept()
        self.map.refresh_from_db()
        self.assertEqual([region["id"] for region in self.map.map_data["regions"]], ["sea", "west"])
        ready = GeometryRepairDraft.objects.get(map_template=self.map)
        self.assertIs(ready.preview_data["prepared"], True)
        self.assertEqual(ready.base_fingerprint, geometry_views.fingerprint(self.map))
        self.assertEqual(ready.preview_data["operations"], [])
        self.assertEqual(ready.preview_data["request_parameters"], {"threshold": 90, "smoothing": 0.0, "minimum_area": 1})
        for key in ("initial", "current"):
            copy = ready.preview_data[key]
            self.assertEqual((copy["map_data"], copy["geometry_data"]), (self.map.map_data, self.map.geometry_data))
            self.assertEqual((copy["conflicts"], copy["removed_ids"], copy["id_map"]), ([], [], {}))
            self.assertFalse(geometry_views.SESSION_KEYS & set(copy))
            self.assertEqual(copy["diagnostics"]["region_count_before"], 2)
        # The next opening analyses nothing and says nothing about saved work.
        with mock.patch.object(geometry_views, "diagnose_and_repair", side_effect=AssertionError("analysed again")):
            response = self.client.post(reverse("geometry_preview", kwargs={"map_id": self.map.id}), self.OPEN, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.redirect_chain[-1][0], reverse("geometry_review", kwargs={"map_id": self.map.id, "draft_id": ready.id}))
        self.assertNotContains(response, "Det lagrede geometriutkastet brukes")
        # It is not shown as an unfinished edit in the editor.
        self.assertNotContains(self.client.get(self.editor), "Fortsett der du slapp")

    def split(self, draft, line="[[25, 20], [25, 90]]"):
        return self.update(draft, action="split_region", source_id="west", split_line=line,
                           split_name_1="Vest del 1", split_name_2="Vest del 2")

    def test_a_change_makes_the_ready_copy_an_unfinished_edit(self):
        self.edit_and_accept()
        ready = GeometryRepairDraft.objects.get(map_template=self.map)
        self.assertEqual(self.split(ready).status_code, 200)
        ready.refresh_from_db()
        self.assertNotIn("prepared", ready.preview_data)
        self.assertEqual(len(ready.preview_data["operations"]), 1)
        self.assertContains(self.client.get(self.editor), "Fortsett der du slapp")

    def test_discarding_keeps_a_ready_copy_but_deletes_real_work(self):
        self.edit_and_accept()
        ready = GeometryRepairDraft.objects.get(map_template=self.map)
        cancel = reverse("geometry_cancel", kwargs={"map_id": self.map.id, "draft_id": ready.id})
        self.assertEqual(self.client.post(cancel).status_code, 302)
        self.assertTrue(GeometryRepairDraft.objects.filter(id=ready.id).exists())
        ready.preview_data.pop("prepared")
        ready.save(update_fields=["preview_data"])
        self.client.post(cancel)
        self.assertFalse(GeometryRepairDraft.objects.filter(id=ready.id).exists())

    def test_a_changed_map_is_analysed_again(self):
        self.edit_and_accept()
        self.map.refresh_from_db()
        self.map.map_data["regions"][1]["name"] = "Vestlandet"
        self.map.save(update_fields=["map_data"])
        with mock.patch.object(geometry_views, "diagnose_and_repair", wraps=geometry_views.diagnose_and_repair) as analysed:
            draft = self.open()
        analysed.assert_called_once()
        self.assertNotIn("prepared", draft.preview_data)

    def test_one_ready_copy_per_map(self):
        self.edit_and_accept()
        draft = self.open()
        self.assertEqual(self.split(draft).status_code, 200)
        self.accept(draft)
        self.assertEqual(GeometryRepairDraft.objects.filter(map_template=self.map).count(), 1)
        self.assertIs(GeometryRepairDraft.objects.get(map_template=self.map).preview_data["prepared"], True)

    def test_no_ready_copy_with_smoothing(self):
        self.edit_and_accept(smoothing=".5")
        self.assertFalse(GeometryRepairDraft.objects.filter(map_template=self.map).exists())

    def test_no_ready_copy_when_the_analysis_could_find_more(self):
        preview = {"diagnostics": {"gap_area_after": 0}, "conflicts": [], "map_data": {}, "geometry_data": {}}
        parameters = {"threshold": 90, "smoothing": 0.0, "minimum_area": 1}
        self.assertIsNotNone(geometry_views.prepare_next_draft(self.map, parameters, preview))
        for changed in ({"diagnostics": {"gap_area_after": 4.5}}, {"diagnostics": {}}, {"conflicts": [{"code": "x"}]}):
            self.assertIsNone(geometry_views.prepare_next_draft(self.map, parameters, {**preview, **changed}), changed)
        self.assertIsNone(geometry_views.prepare_next_draft(self.map, None, preview))
        # A map read from an image without a partition is read again from the image.
        self.map.source_image.name = "map_sources/fart.png"
        self.assertIsNone(geometry_views.prepare_next_draft(self.map, parameters, preview))
        self.map.geometry_data["import_partition_version"] = 2
        self.assertIsNotNone(geometry_views.prepare_next_draft(self.map, parameters, preview))
        self.assertEqual(GeometryRepairDraft.objects.filter(map_template=self.map).count(), 1)

    def test_a_failed_change_leaves_the_stored_draft_as_it_was(self):
        draft = self.open()
        before = deepcopy(draft.preview_data)
        post = QueryDict(mutable=True)
        post.update({"action": "split_region", "source_id": "west", "split_line": "[[5, 5], [15, 5]]", "confirm_metadata": "on",
                     "selection_mode": "regions", "selected_region_ids": "west"})
        with self.assertRaises(GeometryRepairError):
            geometry_views.prepare_geometry_update(self.map, draft, post)
        self.assertEqual(draft.preview_data, before)
        data = geometry_views.prepare_geometry_update(self.map, draft, QueryDict("action=reset&selection_mode=regions&selected_region_ids=west"))
        self.assertEqual(draft.preview_data, before)
        self.assertIsNot(data["current"], draft.preview_data["current"])
        self.assertEqual(data["current"], before["initial"])


@override_settings(DEBUG=True, MAP_JOBS_ENABLED=False)
class PaintToolsPageTests(NorwegianTestCase):
    def test_editor_has_the_paint_tools_for_steps_3_and_5(self):
        login_local_editor(self)
        rules, topology = three_regions()
        board = MapTemplate.objects.create(name="Mal", map_data=rules, geometry_data=topology)
        page = self.client.get(reverse("map_editor", kwargs={"map_id": board.id}))
        self.assertContains(page, 'id="paint-tools" class="paint-tools" data-wizard-steps="3,5"')
        self.assertContains(page, "Mal på kartet")
        for value, step in (("land", 3), ("sea", 3), ("blocked", 3), ("sc_on", 5), ("sc_off", 5)):
            self.assertContains(page, f'data-wizard-step="{step}" hidden><input type="radio" name="paint-tool" value="{value}">')
        self.assertContains(page, 'id="paint-undo"')
