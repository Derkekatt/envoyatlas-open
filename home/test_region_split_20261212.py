"""«Del i to»: split one region along a drawn line (12 December 2026)."""
import json
from copy import deepcopy

from django.http import QueryDict
from django.test import override_settings
from django.urls import reverse
from django.utils.translation import override
from shapely import union_all
from shapely.geometry import Point, Polygon, box

from .cached_notices import localise_geometry_preview
from .geometry_repair import GeometryRepairError, apply_operations, diagnose_and_repair, geometry_shapes
from .map_jobs import job_post
from .map_symbols import geometry_properties
from .models import GeometryRepairDraft, MapTemplate
from .region_split import parse_split_line, split_names, split_region_shape
from .test_geometry_repair import topology_from_shapes
from .testing_helpers import NorwegianSimpleTestCase, NorwegianTestCase, login_local_editor

VERTICAL = json.dumps([[50, 20], [50, 60]])


def split_fixture(*, island=False, sc_x=70):
    land = box(20, 10, 80, 70)
    if island:
        land = land.union(box(85, 30, 95, 40))
    shapes = {"sea": box(0, 0, 100, 80).difference(land), "land": land}
    topology = topology_from_shapes(shapes)
    for geometry in topology["objects"]["regions"]["geometries"]:
        if geometry["id"] == "land":
            geometry["properties"].update(sc_position={"x": sc_x, "y": 20}, unit_position={"x": 30, "y": 40})
    rules = {"schema_version": 1, "id": "5d1f3a52-7a0b-4a43-9b7e-2f7bb8a10c11", "version": 4,
             "regions": [{"id": "sea", "name": "Havet", "terrain": "sea", "region_kind": "sea", "coast_override": "auto", "supply_center": False},
                         {"id": "land", "name": "Landet", "terrain": "coast", "region_kind": "land", "coast_override": "auto", "supply_center": True}],
             "connections": []}
    return rules, topology


def split_preview(**options):
    rules, topology = split_fixture(**options)
    with override("nb"):
        return diagnose_and_repair(rules, topology, smoothing=0, compute_terrain=True)


def split(preview, **changes):
    with override("nb"):
        return apply_operations(preview, [{"action": "split_region", "source_id": "land", "split_line": VERTICAL, **changes}])


class RegionSplitGeometryTests(NorwegianSimpleTestCase):
    def test_split_keeps_id_name_sc_and_assignments_on_the_marker_side(self):
        preview = split_preview()
        preview["map_data"]["start_setup"] = {"homes": {"red": ["land"]}, "units": [{"region": "land", "type": "Army"}]}
        before = deepcopy(preview)
        result = split(preview)
        self.assertEqual(preview, before)
        record = result["split_regions"][-1]
        new_id = record["target_id"]
        self.assertTrue(new_id.startswith("region-"))
        regions = {region["id"]: region for region in result["map_data"]["regions"]}
        self.assertEqual(regions["land"]["name"], "Landet del 1")
        self.assertTrue(regions["land"]["supply_center"])
        self.assertEqual(regions[new_id]["name"], "Landet del 2")
        self.assertFalse(regions[new_id]["supply_center"])
        self.assertEqual((regions[new_id]["region_kind"], regions[new_id]["coast_override"]), ("land", "auto"))
        shapes = geometry_shapes(result["geometry_data"])
        # The supply-centre marker (x = 70) is in the eastern half.
        self.assertTrue(shapes["land"].equals(box(50, 10, 80, 70)))
        self.assertTrue(shapes[new_id].equals(box(20, 10, 50, 70)))
        self.assertEqual(union_all(list(shapes.values())).area, 8000)
        self.assertEqual(result["diagnostics"]["gap_area_after"], 0)
        self.assertEqual(result["diagnostics"]["overlapping_area_after"], 0)
        self.assertEqual(geometry_properties(result["geometry_data"], "land")["sc_position"], {"x": 70, "y": 20})
        self.assertEqual(result["map_data"]["start_setup"], before["map_data"]["start_setup"])
        self.assertEqual(result["map_data"]["geographic_neighbors"]["land"], sorted(["sea", new_id]))
        self.assertEqual(result["removed_ids"], [])
        self.assertTrue(any("er delt i to" in message for message in result["warnings"]))
        # The unit position (x = 30) left with the new part and is reset.
        self.assertNotIn("unit_position", geometry_properties(result["geometry_data"], "land"))

    def test_without_marker_in_either_half_the_larger_part_keeps_the_id(self):
        preview = split_preview()
        result = split(preview, split_line=json.dumps([[30, 5], [30, 75]]))
        shapes = geometry_shapes(result["geometry_data"])
        new_id = result["split_regions"][-1]["target_id"]
        self.assertTrue(shapes["land"].equals(box(30, 10, 80, 70)))
        self.assertTrue(shapes[new_id].equals(box(20, 10, 30, 70)))

    def test_ends_inside_the_region_are_extended_and_separate_parts_follow_the_nearest_side(self):
        preview = split_preview(island=True, sc_x=30)
        result = split(preview)
        shapes = geometry_shapes(result["geometry_data"])
        new_id = result["split_regions"][-1]["target_id"]
        self.assertTrue(shapes["land"].equals(box(20, 10, 50, 70)))
        self.assertTrue(shapes[new_id].equals(box(50, 10, 80, 70).union(box(85, 30, 95, 40))))

    def test_sea_regions_can_be_split_and_blocked_regions_cannot(self):
        preview = split_preview()
        with override("nb"):
            result = apply_operations(preview, [{"action": "split_region", "source_id": "sea", "split_line": json.dumps([[0, 40], [100, 40]])}])
        new_id = result["split_regions"][-1]["target_id"]
        regions = {region["id"]: region for region in result["map_data"]["regions"]}
        self.assertEqual(regions[new_id]["terrain"], "sea")
        self.assertEqual(geometry_shapes(result["geometry_data"])[new_id].area + geometry_shapes(result["geometry_data"])["sea"].area, 4400)
        preview["map_data"]["regions"][1].update(terrain="blocked", region_kind="blocked")
        with self.assertRaisesMessage(GeometryRepairError, "Blokkerte områder kan ikke deles"):
            split(preview)

    def test_lines_that_do_not_divide_the_region_change_nothing(self):
        preview = split_preview()
        for line in ([[5, 5], [15, 5]], [[85, 5], [95, 75]]):
            with self.subTest(line=line), self.assertRaisesMessage(GeometryRepairError, "Linjen deler ikke regionen"):
                split(preview, split_line=json.dumps(line))
        # A line that starts in the middle is carried on to the nearest edge.
        halves = geometry_shapes(split(preview, split_line=json.dumps([[50, 40], [50, 80]]))["geometry_data"])
        self.assertTrue(halves["land"].equals(box(50, 10, 80, 70)))
        # A ring of sea needs two cuts; one cut through one side is not enough.
        with override("nb"), self.assertRaisesMessage(GeometryRepairError, "Linjen deler ikke regionen"):
            apply_operations(preview, [{"action": "split_region", "source_id": "sea", "split_line": json.dumps([[0, 40], [20, 40]])}])
        with self.assertRaisesMessage(GeometryRepairError, "Linjen deler ikke regionen"):
            split_region_shape(box(0, 0, 10, 10), [(-1, 1), (1, -1)])

    def test_invalid_lines_are_rejected(self):
        for value in ("", "nonsense", "{}", "[[1, 2]]", "[[1, 2], [1, 2]]", "[[1, 2], [3]]", "[[true, 2], [3, 4]]",
                      "[[1, 2], [\"x\", 4]]", "[[1, 2], [1e400, 4]]", json.dumps([[index, index] for index in range(201)])):
            with self.subTest(value=value), self.assertRaises(GeometryRepairError):
                parse_split_line(value)
        self.assertEqual(parse_split_line("[[1, 2], [1, 2], [3.5, 4]]"), [(1.0, 2.0), (3.5, 4.0)])

    def test_names_are_automatic_fit_in_100_characters_and_differ(self):
        with override("nb"):
            self.assertEqual(split_names({}, "Spania"), ["Spania del 1", "Spania del 2"])
            long = split_names({}, "x" * 100)
            self.assertEqual([len(name) for name in long], [100, 100])
            self.assertTrue(long[0].endswith(" del 1"))
            self.assertEqual(split_names({"split_name_1": " Vest ", "split_name_2": "Øst"}, "Landet"), ["Vest", "Øst"])
            with self.assertRaisesMessage(GeometryRepairError, "forskjellige navn"):
                split_names({"split_name_1": "Vest", "split_name_2": "vest"}, "Landet")
            with self.assertRaises(GeometryRepairError):
                split_names({"split_name_1": "x" * 101}, "Landet")
        with override("en-gb"):
            self.assertEqual(split_names({}, "Spain"), ["Spain part 1", "Spain part 2"])

    def test_a_c_shape_keeps_both_arms_on_the_same_side(self):
        shape = Polygon([(0, 0), (30, 0), (30, 10), (10, 10), (10, 20), (30, 20), (30, 30), (0, 30)])
        keep, new = split_region_shape(shape, [(20, -5), (20, 35)])
        self.assertEqual((keep.area, new.area), (500, 200))
        self.assertEqual(new.geom_type, "MultiPolygon")
        self.assertTrue(keep.union(new).equals(shape))

    def test_split_notice_is_localised_and_keeps_region_names(self):
        result = split(split_preview())
        with override("en-gb"):
            notice = next(message for message in localise_geometry_preview(result)["warnings"] if "has been split in two" in message)
        self.assertIn("‘Landet’", notice)
        self.assertIn("‘Landet del 1’", notice)

    def test_job_queue_keeps_the_line_and_names(self):
        post = QueryDict(mutable=True)
        post.update({"action": "split_region", "split_line": VERTICAL, "split_name_1": "A", "split_name_2": "B", "csrfmiddlewaretoken": "x"})
        stored = job_post(post)
        self.assertEqual(stored["split_line"], [VERTICAL])
        self.assertEqual((stored["split_name_1"], stored["split_name_2"]), (["A"], ["B"]))
        self.assertNotIn("csrfmiddlewaretoken", stored)


@override_settings(DEBUG=True, MAP_JOBS_ENABLED=False)
class RegionSplitDraftTests(NorwegianTestCase):
    def setUp(self):
        login_local_editor(self)
        rules, topology = split_fixture()
        self.map = MapTemplate.objects.create(name="Delingstest", map_data=rules, geometry_data=topology)
        self.before = deepcopy((rules, topology))
        self.assertEqual(self.client.post(reverse("geometry_preview", kwargs={"map_id": self.map.id}),
                         {"smoothing": "0", "minimum_area": "1", "selection_mode": "regions", "selected_region_ids": "land"}).status_code, 302)
        self.draft = GeometryRepairDraft.objects.get(map_template=self.map)
        self.update = reverse("geometry_update", kwargs={"map_id": self.map.id, "draft_id": self.draft.id})
        self.review = reverse("geometry_review", kwargs={"map_id": self.map.id, "draft_id": self.draft.id})
        self.fields = {"action": "split_region", "source_id": "land", "split_line": VERTICAL,
                       "split_name_1": "Landet del 1", "split_name_2": "Landet del 2",
                       "selection_mode": "regions", "selected_region_ids": "land", "draft_revision": "0"}

    def test_review_page_offers_the_split_tool(self):
        page = self.client.get(self.review)
        self.assertContains(page, 'value="split_region"')
        self.assertContains(page, 'id="geometry-split-line"')
        self.assertContains(page, "Tegn delelinjen")

    def test_confirmation_is_required_and_nothing_changes_without_it(self):
        response = self.client.post(self.update, self.fields, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 400)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data.get("revision", 0), 0)

    def test_rejected_line_keeps_draft_and_map(self):
        response = self.client.post(self.update, {**self.fields, "split_line": "[[5, 5], [15, 5]]", "confirm_metadata": "on"}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 400)
        self.assertIn("Linjen deler ikke regionen", response.json()["error"])
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data["operations"], [])
        self.map.refresh_from_db()
        self.assertEqual((self.map.map_data, self.map.geometry_data), self.before)

    def test_preview_history_and_accept_save_both_parts(self):
        response = self.client.post(self.update, {**self.fields, "confirm_metadata": "on"}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.map.refresh_from_db()
        self.assertEqual((self.map.map_data, self.map.geometry_data), self.before)
        self.draft.refresh_from_db()
        operation = self.draft.preview_data["operations"][-1]
        new_id = operation["new_region_id"]
        self.assertEqual(operation["split_names"], ["Landet del 1", "Landet del 2"])
        self.assertEqual(operation["source_name"], "Landet")
        page = self.client.get(self.review)
        self.assertContains(page, "«Landet» er delt i to: «Landet del 1» og «Landet del 2».")
        accept = reverse("geometry_accept", kwargs={"map_id": self.map.id, "draft_id": self.draft.id})
        self.assertEqual(self.client.post(accept, {"confirm_changes": "on", "draft_revision": "1"}, HTTP_ACCEPT="application/json").status_code, 200)
        self.map.refresh_from_db()
        self.assertEqual(self.map.map_data["version"], 5)
        names = {region["id"]: region["name"] for region in self.map.map_data["regions"]}
        self.assertEqual(names, {"sea": "Havet", "land": "Landet del 1", new_id: "Landet del 2"})
        shapes = geometry_shapes(self.map.geometry_data)
        self.assertTrue(shapes["land"].covers(Point(70, 40)))
        self.assertTrue(shapes[new_id].covers(Point(30, 40)))
        self.assertFalse(GeometryRepairDraft.objects.filter(id=self.draft.id).exists())
        self.assertEqual(self.client.get(reverse("map_editor", kwargs={"map_id": self.map.id})).status_code, 200)


class DesktopStaticRevalidationTests(NorwegianSimpleTestCase):
    def test_pc_program_window_checks_scripts_again_after_an_update(self):
        import importlib.util
        import socket
        import urllib.request
        from pathlib import Path
        from django.conf import settings
        path = Path(settings.BASE_DIR) / "scripts" / "desktop_workshop.py"
        spec = importlib.util.spec_from_file_location("desktop_workshop_for_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        server = module.serve(port)
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/static/home/geometry-editor.js", timeout=10) as response:
                self.assertEqual(response.headers["Cache-Control"], "no-cache")
                self.assertIn("split_region", response.read().decode("utf-8"))
        finally:
            server.shutdown()
            server.server_close()
