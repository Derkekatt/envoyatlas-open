"""Canal routes, 23 November 2026: the author decides where a canal is drawn.

The automatic route now stays over the region's land instead of bending
through its middle, and the map workshop lets the author move the route's
points. The drawing is scenery; the merged coast remains the movement rule.
"""
from copy import deepcopy
import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from shapely.affinity import scale
from shapely.geometry import LineString, MultiPolygon, Point, box

from .canal_routes import (MAX_CANAL_POINTS, apply_canal_change, automatic_canal, automatic_route_between,
                           canal_tolerance, parse_canal_path, route_inside)
from .coast_merge import plan_coast_merge
from .map_symbols import geometry_analysis, geometry_properties, svg_region_context
from .models import MapTemplate
from .test_connections import board, report_by_id
from .connections import set_region_coasts
from .test_godip_export import topology_from_shapes
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase, NorwegianTestCase as TestCase

MIDDLE = box(0, 30, 45, 50)
BAY = box(0, 10, 60, 70).difference(MIDDLE)


def bay_board(factor=1):
    """A C-shaped coast region, «bay», wraps round the land region «middle».

    Its north shore (on north_sea) and south shore (on south_sea) face each
    other across «middle», so a straight canal would cross another region.
    ``factor`` enlarges the map, for the browser check.
    """
    shapes = {"bay": BAY, "middle": MIDDLE, "north_sea": box(0, 70, 20, 80), "nland": box(20, 70, 60, 80),
              "south_sea": box(0, 0, 20, 10), "sland": box(20, 0, 60, 10)}
    shapes = {name: scale(shape, factor, factor, origin=(0, 0)) for name, shape in shapes.items()}
    geometry = topology_from_shapes(shapes, 60 * factor, 80 * factor)
    data = board(shapes, {"north_sea", "south_sea"}, {"middle", "nland", "sland"})
    parts = report_by_id(data, geometry)["bay"]["coast_components"]
    assignments = {part["id"]: "north" if part["sea_ids"] == ["north_sea"] else "south" for part in parts}
    data = set_region_coasts(data, geometry, "bay", ["north", "south"], assignments, names={"north": "Nordvika", "south": "Sørvika"})
    return data, geometry


def canal_board():
    """The bay with an accepted canal, as the workshop saves it."""
    data, geometry = bay_board()
    plan = plan_coast_merge(data, geometry, "bay", ["north", "south"], "north", canal=True)
    assert plan["summary"]["can_apply"], plan["summary"]
    return plan["map_data"], plan["geometry_data"], plan["summary"]["canal_path"]


def line(path):
    return LineString(parse_canal_path(path))


class AutomaticCanalRouteTests(SimpleTestCase):
    def test_a_straight_canal_stays_straight(self):
        self.assertEqual(route_inside(box(0, 0, 100, 50), Point(0, 25), Point(100, 25)), [(0, 25), (100, 25)])

    def test_the_canal_goes_round_another_region_instead_of_through_the_middle(self):
        _, _, path = canal_board()
        route = line(path)
        # Over the bay's own land the whole way, never across «middle».
        self.assertTrue(BAY.buffer(.5).covers(route), path)
        self.assertFalse(route.intersects(MIDDLE.buffer(-.5)), path)
        # Both ends meet their own shore (y=70 and y=10, west of x=20).
        start, end = route.coords[0], route.coords[-1]
        self.assertEqual({round(start[1]), round(end[1])}, {10, 70})
        self.assertLessEqual(max(start[0], end[0]), 20.01)
        # It bends round the end of «middle» and keeps a little distance.
        self.assertGreater(max(x for x, _ in route.coords), 45)
        self.assertLess(route.length, 60 + 2 * 60)

    def test_separate_land_parts_get_the_old_straight_line(self):
        islands = MultiPolygon([box(0, 0, 10, 10), box(30, 0, 40, 10)])
        self.assertIsNone(route_inside(islands, Point(0, 5), Point(40, 5)))
        shore = [LineString([(0, 0), (0, 10)])], [LineString([(40, 0), (40, 10)])]
        self.assertEqual(len(parse_canal_path(automatic_canal(islands, *shore))), 2)

    def test_a_suggestion_between_the_current_ends_joins_ends_in_the_water(self):
        ends = (5, 71), (5, 9)  # one map unit out in each sea
        route = automatic_route_between(BAY, *ends, map_size=(60, 80))
        self.assertEqual((route[0], route[-1]), ends)
        self.assertLessEqual(len(route), MAX_CANAL_POINTS)
        properties = {"canals": [{"path": "M 5 70 L 5 10"}]}
        apply_canal_change(properties, [{"points": [list(point) for point in route]}], BAY, map_size=(60, 80))
        self.assertTrue(BAY.buffer(canal_tolerance(60, 80)).covers(line(properties["canals"][0]["path"])))
        with self.assertRaisesMessage(ValueError, "Endene av kanalen må ligge ved regionen"):
            automatic_route_between(BAY, (5, 71), (300, 300), map_size=(60, 80))
        with self.assertRaisesMessage(ValueError, "Fant ingen rute"):
            automatic_route_between(BAY, (5, 71), (5, 71), map_size=(60, 80))


class ManualCanalRouteTests(SimpleTestCase):
    def setUp(self):
        _, geometry, self.path = canal_board()
        self.properties = deepcopy(geometry_properties(geometry, "bay"))

    def test_moved_points_are_saved_in_the_shared_path_form(self):
        points = [[10, 70], [52, 66], [52, 14], [10, 10]]
        apply_canal_change(self.properties, [{"points": points}], BAY, map_size=(60, 80))
        self.assertEqual(self.properties["canals"], [{"path": "M 10.00 70.00 L 52.00 66.00 L 52.00 14.00 L 10.00 10.00"}])

    def test_unchanged_drawings_are_kept_even_if_older_ones_would_fail_today(self):
        # An older canal that cut through «middle» must not block other edits.
        old = {"path": "M 10.00 70.00 L 10.00 10.00", "note": "kept"}
        self.properties["canals"] = [old, {"path": self.path}]
        moved = [[10, 70], [55, 40], [10, 10]]
        apply_canal_change(self.properties, [{"path": old["path"]}, {"points": moved}], BAY, map_size=(60, 80))
        self.assertIs(self.properties["canals"][0], old)
        self.assertEqual(parse_canal_path(self.properties["canals"][1]["path"]), [tuple(point) for point in moved])

    def test_a_canal_outside_its_region_is_refused(self):
        before = deepcopy(self.properties)
        with self.assertRaisesMessage(ValueError, "Kanal 1 går utenfor regionen"):
            apply_canal_change(self.properties, [{"points": [[10, 70], [10, 10]]}], BAY, map_size=(60, 80))
        self.assertEqual(self.properties, before)

    def test_canals_are_moved_never_created_or_removed_here(self):
        for value in (None, [], [{"path": self.path}, {"path": self.path}], {"path": self.path}):
            with self.subTest(value=value), self.assertRaisesMessage(ValueError, "Kanaler kan bare flyttes her"):
                apply_canal_change(self.properties, value, BAY, map_size=(60, 80))

    def test_malformed_routes_are_refused(self):
        too_many = [[10, 70]] + [[55, 15 + index] for index in range(MAX_CANAL_POINTS)] + [[10, 10]]
        for item in ({"points": [[10, 70]]}, {"points": too_many}, {"points": [[10, True], [10, 10]]},
                     {"points": [[10, "70"], [10, 10]]}, {"points": [[10, float("nan")], [10, 10]]},
                     {"points": [[10, 70, 1], [10, 10]]}, {"path": "M 1 2 C 3 4 5 6 7 8"}, {"path": "M 1 2"},
                     {"path": "L 1 2 L 3 4"}, {"path": 7}, "M 1 2 L 3 4", {"points": [[55, 40], [55, 40]]}):
            with self.subTest(item=item), self.assertRaises(ValueError):
                apply_canal_change(self.properties, [item], BAY, map_size=(60, 80))

    def test_the_margin_lets_the_ends_reach_into_the_water(self):
        self.assertEqual(canal_tolerance(60, 80), 4)
        self.assertEqual(canal_tolerance(2000, 1000), 24)
        apply_canal_change(self.properties, [{"points": [[10, 73], [55, 40], [10, 7]]}], BAY, map_size=(60, 80))
        with self.assertRaises(ValueError):
            apply_canal_change(self.properties, [{"points": [[10, 76], [55, 40], [10, 7]]}], BAY, map_size=(60, 80))


class CanalEditorTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("canal-route-author")
        self.client.force_login(self.owner)
        data, geometry, self.path = canal_board()
        self.board = MapTemplate.objects.create(owner=self.owner, name="Canal route fixture", map_data=data, geometry_data=geometry,
                                                editor_state={"step": 4, "selected_region_id": "bay", "import_accepted": True, "ui": {}})

    def state(self):
        self.board.refresh_from_db()
        return deepcopy((self.board.map_data, self.board.geometry_data))

    def save(self, canals):
        return self.client.post(reverse("wizard_save", kwargs={"map_id": self.board.pk}), {
            "revision": self.state()[0]["version"], "step": 4, "selected_region_id": "bay", "ui": {},
            "changes": [{"id": "bay", "canals": canals}]}, content_type="application/json")

    def test_the_editor_offers_the_canal_tools_and_tags_the_drawn_canal(self):
        page = self.client.get(reverse("map_editor", kwargs={"map_id": self.board.pk}))
        self.assertEqual(page.status_code, 200)
        content = page.content.decode()
        self.assertIn('id="layout-canal-tools"', content)
        self.assertIn('data-canal-for="bay" data-canal-index="0"', content)
        self.assertIn("Finn rute automatisk", content)
        regions = json.loads(content.split('id="map-data" type="application/json">')[1].split("</script>")[0])["regions"]
        self.assertEqual(next(region for region in regions if region["id"] == "bay")["visual"]["canals"], [{"path": self.path}])

    def test_english_canal_tools(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        content = self.client.get(reverse("map_editor", kwargs={"map_id": self.board.pk})).content.decode()
        for text in ("Find route automatically", "Add bend point", "Undo last canal change",
                     "The red part of the canal goes outside the region."):
            self.assertIn(text, content)
        self.assertNotIn("Finn rute automatisk", content)

    def test_a_moved_canal_is_saved_with_the_draft_and_drawn_from_it(self):
        before = self.state()
        response = self.save([{"points": [[10, 70], [52, 66], [52, 14], [10, 10]]}])
        self.assertEqual(response.status_code, 200, response.content)
        data, geometry = self.state()
        self.assertEqual(data["version"], before[0]["version"] + 1)
        path = "M 10.00 70.00 L 52.00 66.00 L 52.00 14.00 L 10.00 10.00"
        self.assertEqual(geometry_properties(geometry, "bay")["canals"], [{"path": path}])
        # Movement rules are untouched; only the drawing moved.
        self.assertEqual(data["connections"], before[0]["connections"])
        self.assertEqual(next(row for row in response.json()["visual_layout"] if row["id"] == "bay")["canals"], [path])
        self.assertEqual(next(row for row in svg_region_context(geometry, data["regions"]) if row["id"] == "bay")["canals"], [path])

    def test_a_canal_outside_the_region_is_refused_and_nothing_is_saved(self):
        before = self.state()
        response = self.save([{"points": [[10, 70], [10, 10]]}])
        self.assertEqual(response.status_code, 400)
        self.assertIn("går utenfor regionen", response.json()["error"])
        self.assertEqual(self.state(), before)
        self.assertEqual(self.save(None).status_code, 400)
        self.assertEqual(self.state(), before)

    def test_a_route_suggestion_is_read_only(self):
        url = reverse("map_connections", kwargs={"map_id": self.board.pk})
        before = self.state()
        response = self.client.post(url, {"action": "canal_route", "revision": before[0]["version"], "region_id": "bay",
                                          "points": [[10, 70], [10, 10]]}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        points = response.json()["canal_route"]["points"]
        self.assertEqual((points[0], points[-1]), ([10, 70], [10, 10]))
        self.assertTrue(BAY.buffer(.5).covers(LineString(points)))
        self.assertEqual(self.state(), before)
        for payload, status in (({"region_id": "missing"}, 400), ({"points": [[10, 70]]}, 400),
                                ({"revision": before[0]["version"] - 1}, 409)):
            request = {"action": "canal_route", "revision": before[0]["version"], "region_id": "bay", "points": [[10, 70], [10, 10]], **payload}
            with self.subTest(payload=payload):
                self.assertEqual(self.client.post(url, request, content_type="application/json").status_code, status)
        self.client.force_login(get_user_model().objects.create_user("canal-route-other"))
        request = {"action": "canal_route", "revision": before[0]["version"], "region_id": "bay", "points": [[10, 70], [10, 10]]}
        self.assertEqual(self.client.post(url, request, content_type="application/json").status_code, 403)
        self.assertEqual(self.state(), before)

    def test_new_canals_explain_that_the_route_can_be_moved(self):
        data, geometry = bay_board()
        warnings = plan_coast_merge(data, geometry, "bay", ["north", "south"], "north", canal=True)["summary"]["warnings"]
        self.assertTrue(any("Du kan styre hvor kanalen går etterpå" in warning for warning in warnings))
        self.assertEqual(geometry_analysis(geometry).shapes["bay"].area, BAY.area)
