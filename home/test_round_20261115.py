"""Round 15 November 2026: open land, clustered numbered circles, open areas in
the region type menu, batched assignment of unassigned faces and progress."""
import json
import math
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.urls import reverse
from shapely.geometry import Point, box

from .connections import recompute_connections
from .godip_export import export_map
from .map_layout import unit_anchor_context
from .map_symbols import geometry_analysis, svg_region_context
from .models import MapTemplate
from .open_sea import _layout, cluster_zone, engine_board, kinds, open_sea_slots, parents, slot_id, slot_number
from .setup_service import validate_setup
from .test_connections import board
from .test_godip_export import GO, topology_from_shapes
from .test_workshop_20261112 import ocean_board
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase, NorwegianTestCase as TestCase, VerifiedAdminClient


def plain_board(slots=3, *, coastal=False):
    """An open land area 'plain' with land on three sides (sea to the east if coastal)."""
    shapes = {"plain": box(10, 0, 40, 30), "west": box(0, 0, 10, 30), "east": box(40, 0, 50, 30),
              "north": box(10, 30, 40, 40), "nw": box(0, 30, 10, 40), "ne": box(40, 30, 50, 40)}
    geometry = topology_from_shapes(shapes, 50, 40)
    seas = {"east", "ne"} if coastal else set()
    inland = set(shapes) - seas if not coastal else {"west", "nw"}
    data = board(shapes, seas, inland)
    data["id"] = "open-land-map"
    for region in data["regions"]:
        if region["id"] == "plain":
            region["open_land"] = {"slots": slots}
        if region["id"] in {"west", "north"}:
            region["supply_center"] = True
    return recompute_connections(data, geometry), geometry


def edge_set(rules, mode):
    return {frozenset((edge["from"], edge["to"])) for edge in rules["connections"] if mode in edge["modes"]}


class OpenLandRuleTests(SimpleTestCase):
    def test_export_replaces_open_land_with_circles_that_share_all_army_neighbours(self):
        data, geometry = plain_board()
        rules = export_map(data, geometry)
        slots = [slot_id("plain", index, "land") for index in (1, 2, 3)]
        self.assertEqual(slots[0], "plain--ol1")
        self.assertEqual(rules["open_lands"], {"plain": slots})
        self.assertNotIn("open_seas", rules)
        by_id = {region["id"]: region for region in rules["regions"]}
        armies = edge_set(rules, "army")
        for slot in slots:
            self.assertEqual(by_id[slot]["terrain"], "land")
            self.assertFalse(by_id[slot]["supply_center"])
            for neighbour in ("west", "east", "north"):
                self.assertIn(frozenset((slot, neighbour)), armies)
            for other in slots:
                self.assertNotIn(frozenset((slot, other)), armies)
        self.assertFalse([edge for edge in rules["connections"] if "plain" in (edge["from"], edge["to"])])
        self.assertFalse(by_id["plain"]["supply_center"])
        self.assertEqual(kinds(rules), {"plain": "land"})
        self.assertNotIn("open_lands", engine_board(rules))
        self.assertEqual(export_map(rules), rules)
        self.assertEqual(slot_number("plain--ol3"), 3)
        self.assertIsNone(slot_number("plain"))

    def test_coastal_open_land_circles_keep_fleet_moves_and_seas_and_lands_mix(self):
        data, geometry = plain_board(coastal=True)
        rules = export_map(data, geometry)
        by_id = {region["id"]: region for region in rules["regions"]}
        fleets = edge_set(rules, "fleet")
        for index in (1, 2, 3):
            slot = slot_id("plain", index, "land")
            self.assertEqual(by_id[slot]["terrain"], "coast")
            self.assertIn(frozenset((slot, "east")), fleets)
        # An open sea next to an open land area connects every circle pair.
        for region in data["regions"]:
            if region["id"] == "east":
                region["open_sea"] = {"slots": 2}
        rules = export_map(data, geometry)
        self.assertEqual(set(rules["open_seas"]), {"east"})
        self.assertEqual(set(rules["open_lands"]), {"plain"})
        fleets = edge_set(rules, "fleet")
        self.assertIn(frozenset((slot_id("plain", 2, "land"), slot_id("east", 1))), fleets)
        self.assertFalse([edge for edge in rules["connections"] if "army" in edge["modes"] and "east--os1" in (edge["from"], edge["to"])])

    def test_open_land_with_several_named_coasts_is_rejected_on_export(self):
        data, geometry = plain_board(coastal=True)
        for region in data["regions"]:
            if region["id"] == "plain":
                region["coasts"] = ["nc", "sc"]
        with self.assertRaisesMessage(ValueError, "flere separate kyster"):
            export_map(data, None, require_complete=False)

    def test_setup_rejects_units_in_the_open_land_area_itself(self):
        data, geometry = plain_board()
        rules = export_map(data, geometry)
        nations = [{"id": "red", "name": "Red", "color": "#aa0000"}]
        setup = {"schema_version": 1, "nations": nations, "territories": {}, "supply_centers": {}, "homes": {},
                 "units": [{"region": slot_id("plain", 1, "land"), "nation": "red", "type": "Army"}]}
        validate_setup(setup, rules)
        setup["units"] = [{"region": "plain", "nation": "red", "type": "Army"}]
        with self.assertRaisesMessage(ValueError, "åpent landområde"):
            validate_setup(setup, rules)

    def test_drawing_rows_and_anchors_keep_land_terrain(self):
        data, geometry = plain_board()
        rules = export_map(data, geometry)
        rows = svg_region_context(geometry, rules["regions"])
        circles = [row for row in rows if row.get("open_sea_slot")]
        self.assertEqual([row["slot_index"] for row in circles], [1, 2, 3])
        self.assertTrue(all(row["terrain"] == "land" and row["open_area_kind"] == "land" for row in circles))
        plain = next(row for row in rows if row["id"] == "plain")
        self.assertEqual(plain["terrain"], "land")
        self.assertEqual(plain["open_area_kind"], "land")
        anchors = unit_anchor_context(rules, geometry)
        self.assertEqual(anchors[slot_id("plain", 2, "land")]["terrain"], "land")

    @skipUnless(GO, "Go is required for real open-land movement checks.")
    def test_godip_moves_armies_into_any_circle_and_out_to_any_neighbour(self):
        from .engine_runtime import initialize_position, resolve_position
        data, geometry = plain_board()
        rules = export_map(data, geometry)
        setup = {"id": "open-land-setup", "map_id": rules["id"], "map_version": rules["version"],
                 "nations": ["Red", "Blue"], "homes": {"Red": ["west"], "Blue": ["north"]}}
        initialize_position(rules, setup)
        spring = {"year": 1901, "season": "Spring", "type": "Movement"}
        one, two = slot_id("plain", 1, "land"), slot_id("plain", 2, "land")
        cases = (("west", two, True), ("north", one, True), (one, "east", True), (one, "west", True),
                 (one, two, False), ("west", "plain", False))
        for source, target, legal in cases:
            with self.subTest(source=source, target=target):
                position = {"phase": spring, "units": {source: {"type": "Army", "nation": "Red"}}}
                resolved = resolve_position(rules, setup, position, [{"kind": "move", "from": source, "to": target}])
                self.assertEqual(resolved["resolutions"][source] == "OK", legal, resolved)
        position = {"phase": spring, "units": {"west": {"type": "Army", "nation": "Red"}, "north": {"type": "Army", "nation": "Blue"}}}
        resolved = resolve_position(rules, setup, position, [{"kind": "move", "from": "west", "to": one},
                                                               {"kind": "move", "from": "north", "to": two}])
        self.assertIn(one, resolved["units"])
        self.assertIn(two, resolved["units"])


class ClusterLayoutTests(SimpleTestCase):
    def check_cluster(self, shape, count, size):
        layout = _layout(shape, count, size)
        self.assertEqual(len(layout), count)
        for x, y, r in layout:
            self.assertTrue(shape.contains(Point(x, y).buffer(r)), (x, y, r))
        for index, first in enumerate(layout):
            for second in layout[index + 1:]:
                self.assertGreater(math.dist(first[:2], second[:2]), first[2] + second[2])
        # A compact group: every circle lies close to the group's middle.
        middle = (sum(x for x, _, _ in layout) / count, sum(y for _, y, _ in layout) / count)
        radius = layout[0][2]
        reach = max(math.dist(middle, (x, y)) for x, y, _ in layout)
        self.assertLessEqual(reach, radius * 2.35 * (math.ceil(math.sqrt(count)) / 2 + .6))
        return layout, middle

    def test_circles_form_one_numbered_cluster_in_the_middle_of_large_areas(self):
        shape = box(0, 0, 800, 600)
        for count in range(2, 13):
            with self.subTest(count=count):
                layout, middle = self.check_cluster(shape, count, 1000)
                self.assertLess(math.dist(middle, (400, 300)), 60)
                # Reading order: rows from the top, left to right in each row.
                rows = [round(y) for _, y, _ in layout]
                self.assertEqual(rows, sorted(rows))

    def test_cluster_moves_inside_awkward_shapes_and_small_areas_still_fit(self):
        ring = box(0, 0, 300, 300).difference(box(60, 60, 240, 240))
        self.check_cluster(ring, 4, 1000)
        self.check_cluster(box(0, 0, 400, 40), 5, 1000)
        self.check_cluster(box(10, 0, 40, 30), 6, 50)

    def test_parent_name_stays_clear_of_the_circles(self):
        data, geometry = ocean_board(6)
        rows = svg_region_context(geometry, data["regions"], open_sea_slots=False)
        ocean = next(row for row in rows if row["id"] == "ocean")
        slots = open_sea_slots(data, geometry)["ocean"]
        zone = cluster_zone(slots)
        self.assertFalse(zone.contains(Point(ocean["label_x"], ocean["label_y"])))


class OpenAreaEditorTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        self.owner = get_user_model().objects.create_user("kartskaper", password="testpassword")

    def test_region_type_menu_offers_open_areas_and_saves_open_land(self):
        data, geometry = plain_board()
        data.update(id="land-editor", version=2)
        for region in data["regions"]:
            region.pop("open_land", None)
            if region["id"] == "plain":
                region["supply_center"] = True
        board_map = MapTemplate.objects.create(owner=self.owner, name="Slette", map_data=data, geometry_data=geometry,
                                               editor_state={"import_accepted": True, "step": 3})
        self.client.force_login(self.owner)
        page = self.client.get(reverse("map_editor", args=[board_map.pk]))
        for option in ("land", "open_land", "sea", "open_sea", "blocked"):
            self.assertContains(page, f'<option value="{option}">')
        self.assertContains(page, 'id="region-open-slots"')
        self.assertNotContains(page, 'id="region-open-sea"')
        url = reverse("wizard_save", args=[board_map.pk])
        response = self.client.post(url, json.dumps({"step": 3, "revision": 2, "changes": [{"id": "plain", "region_kind": "land", "open_land": 5}]}),
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        result = response.json()
        self.assertEqual(len(result["open_sea_slots"]), 5)
        self.assertTrue(all(slot["kind"] == "land" for slot in result["open_sea_slots"]))
        plain = next(region for region in result["regions"] if region["id"] == "plain")
        self.assertEqual(plain["open_land"], {"slots": 5})
        self.assertFalse(plain["supply_center"])
        board_map.refresh_from_db()
        stored = next(region for region in board_map.map_data["regions"] if region["id"] == "plain")
        self.assertEqual(stored["open_land"], {"slots": 5})
        self.assertFalse(stored["supply_center"])
        revision = board_map.map_data["version"]
        for change, message in (({"id": "plain", "open_land": 13}, "mellom 2 og 12"), ({"id": "plain", "open_sea": 3}, "Bare sjøregioner")):
            response = self.client.post(url, json.dumps({"step": 3, "revision": revision, "changes": [change]}), content_type="application/json")
            self.assertEqual(response.status_code, 400)
            self.assertIn(message, response.json()["error"])
        # The same region as open sea instead: the land circles go away.
        response = self.client.post(url, json.dumps({"step": 3, "revision": revision, "changes": [
            {"id": "plain", "region_kind": "sea", "open_sea": 3, "open_land": 0}]}), content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        board_map.refresh_from_db()
        stored = next(region for region in board_map.map_data["regions"] if region["id"] == "plain")
        self.assertEqual(stored["open_sea"], {"slots": 3})
        self.assertNotIn("open_land", stored)
        self.assertEqual(parents(board_map.map_data), {"plain": [slot_id("plain", index) for index in (1, 2, 3)]})
