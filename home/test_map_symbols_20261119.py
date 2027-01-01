"""Supply centre mark, symbol sizes and a layout without overlaps (19 November 2026).

Display only: the saved map, locked versions and hand-placed positions stay.
"""
import json
import math
from pathlib import Path

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from shapely.geometry import Point, box

from .map_display_layout import (army_point, display_anchor_context, display_positions, fleet_point,
                                 supply_centre_point, symbol_sizes)
from .map_symbols import geometry_analysis, symbol_context
from .party_service import join_party, open_registration, start_party
from .party_views import map_preview
from .test_godip_export import topology_from_shapes
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianTestCase as TestCase

ROOT = Path(__file__).resolve().parents[1]


def grid_topology(size=4, cell=40):
    shapes = {f"r{i}": box((i % size) * cell, (i // size) * cell, (i % size + 1) * cell, (i // size + 1) * cell)
              for i in range(size * size)}
    return topology_from_shapes(shapes, size * cell, size * cell)


def set_properties(topology, region_id, **values):
    geometry = next(item for item in topology["objects"]["regions"]["geometries"] if item["id"] == region_id)
    geometry.setdefault("properties", {}).update(values)


def rectangle_clear_of_circle(area, circle):
    """True when a label rectangle (centre x, y, width, height) misses the circle."""
    x, y, width, height = area
    cx, cy, r = circle
    dx = max(abs(cx - x) - width / 2, 0)
    dy = max(abs(cy - y) - height / 2, 0)
    return math.hypot(dx, dy) >= r - 1e-6


class SymbolSizeTests(TestCase):
    def test_sizes_follow_a_typical_province_and_leave_room_for_the_overview(self):
        topology = grid_topology()
        regions = [{"id": f"r{i}", "terrain": "land"} for i in range(16)]
        analysis = geometry_analysis(topology)
        sizes = symbol_sizes(analysis, regions, width=160, height=160)
        # A 40 x 40 square has an inner radius of 20.
        self.assertEqual((sizes["unit"], sizes["sc"], sizes["label"], sizes["gap"]), (19.0, 7.98, 11.78, 3.42))
        self.assertEqual((sizes["layout_unit"], sizes["layout_sc"]), (19.0, 7.98))
        # On a huge map seen whole, the smallest screen sizes are larger.
        large = symbol_sizes(analysis, regions, width=4000, height=3000)
        self.assertEqual((large["layout_unit"], large["layout_sc"]), (80.0, 40.0))
        self.assertEqual(symbol_sizes(analysis, [])["unit"], 19.0)  # no provinces: a sensible default


class PlacementTests(TestCase):
    def test_supply_centre_goes_beside_the_army_down_right_first(self):
        square = box(0, 0, 100, 100)
        point = supply_centre_point(square, (50., 50.), ((50., 50., 15.),), 4.)
        self.assertGreater(point[0], 50)
        self.assertGreater(point[1], 50)
        self.assertGreaterEqual(math.hypot(point[0] - 50, point[1] - 50), 19 - 1e-6)
        self.assertTrue(square.contains(Point(point)))

    def test_supply_centre_uses_another_side_near_an_edge_and_avoids_the_fleet(self):
        square = box(0, 0, 100, 100)
        obstacles = ((80., 80., 15.), (80., 50., 15.))
        point = supply_centre_point(square, (80., 80.), obstacles, 4.)
        for x, y, r in obstacles:
            self.assertGreaterEqual(math.hypot(point[0] - x, point[1] - y), r + 4 - 1e-6)
        self.assertGreaterEqual(square.boundary.distance(Point(point)), 4)

    def test_a_tiny_province_keeps_the_centre_inside_with_the_least_overlap(self):
        tiny = box(0, 0, 20, 20)
        point = supply_centre_point(tiny, (10., 10.), ((10., 10., 15.),), 4.)
        self.assertTrue(tiny.contains(Point(point)))
        self.assertNotEqual(point, (10., 10.))

    def test_an_automatic_army_moves_off_a_hand_placed_centre(self):
        square = box(0, 0, 100, 100)
        moved = army_point(square, (50., 50.), (52., 50.), 10., 6.)
        self.assertGreaterEqual(math.hypot(moved[0] - 52, moved[1] - 50), 16 - 1e-6)
        self.assertLess(moved[1], 50)  # up-left first: the mirror of the centre's place
        self.assertEqual(army_point(square, (20., 20.), (80., 80.), 10., 6.), (20., 20.))

    def test_an_automatic_fleet_moves_off_a_centre_but_stays_by_its_coast(self):
        square = box(0, 0, 100, 100)
        # The fleet stands by the top coast, on the hand-placed centre.
        moved = fleet_point(square, (50., 8.), (50., 10.), 6., 5.)
        self.assertGreaterEqual(math.hypot(moved[0] - 50, moved[1] - 10), 11 - 1e-6)
        self.assertLess(math.hypot(moved[0] - 50, moved[1] - 8), 20)  # the nearest free place
        self.assertTrue(square.contains(Point(moved)))
        self.assertEqual(fleet_point(square, (10., 10.), (80., 80.), 6., 5.), (10., 10.))

    def test_display_anchors_respect_hand_placed_armies_and_fleets(self):
        topology = grid_topology(size=2, cell=100)
        rules = {"regions": [{"id": "r0", "name": "Nord", "terrain": "land", "supply_center": True},
                             {"id": "r1", "name": "Øst", "terrain": "land", "supply_center": True},
                             {"id": "r2", "name": "Sør", "terrain": "land"}, {"id": "r3", "name": "Vest", "terrain": "land"}]}
        set_properties(topology, "r0", sc_position={"x": 50, "y": 50})
        set_properties(topology, "r1", sc_position={"x": 150, "y": 50}, unit_position={"x": 151, "y": 50})
        anchors = display_anchor_context(rules, topology)
        self.assertGreaterEqual(math.hypot(anchors["r0"]["x"] - 50, anchors["r0"]["y"] - 50), 10)
        self.assertEqual((anchors["r0"]["fleet_x"], anchors["r0"]["fleet_y"]), (anchors["r0"]["x"], anchors["r0"]["y"]))
        self.assertEqual((anchors["r1"]["x"], anchors["r1"]["y"]), (151, 50))  # placed by hand: never moved


class PreviewLayoutTests(TestCase):
    def test_names_keep_clear_of_units_and_centres_and_sizes_reach_the_page(self):
        topology = grid_topology(size=3, cell=60)
        rules = {"regions": [{"id": f"r{i}", "name": f"Provins {i}", "terrain": "land", "supply_center": i % 2 == 0}
                             for i in range(9)]}
        preview = map_preview(rules, topology)
        self.assertIn("symbol_sizes", preview)
        analysis = geometry_analysis(topology)
        symbols = symbol_context(topology, rules["regions"], analysis=analysis)
        anchors = display_anchor_context(rules, topology, analysis=analysis)
        _, layout = display_positions(rules["regions"], analysis, symbols, anchors, width=180, height=180)
        for region in preview["regions"]:
            obstacles = layout[region["id"]]["obstacles"]
            areas = json.loads(region["label_areas"])
            self.assertTrue(areas, region["id"])
            for area in areas:
                for circle in obstacles:
                    self.assertTrue(rectangle_clear_of_circle(area, circle), (region["id"], area, circle))
            if region["supply_center"]:
                army = anchors[region["id"]]
                self.assertEqual((region["sc_x"], region["sc_y"]), layout[region["id"]]["sc"])
                self.assertGreater(math.hypot(region["sc_x"] - army["x"], region["sc_y"] - army["y"]), preview["symbol_sizes"]["unit"] / 2)
        html = render_to_string("home/party_map_preview.html", {"preview": preview})
        self.assertIn('data-symbol-unit="', html)
        self.assertIn('data-symbol-label="', html)
        # The ring became thinner on 22 November (test_order_ring_20261122).
        self.assertIn('<circle class="sc-star-halo" r="12"/><circle class="sc-star" r="9.2"/>', html)

    def test_a_hand_placed_name_stays_where_it_was_put(self):
        topology = grid_topology(size=2, cell=100)
        set_properties(topology, "r0", label_position=[50, 50], label_position_manual=True)
        rules = {"regions": [{"id": f"r{i}", "name": f"Provins {i}", "terrain": "land", "supply_center": False} for i in range(4)]}
        region = next(item for item in map_preview(rules, topology)["regions"] if item["id"] == "r0")
        self.assertEqual((region["label_x"], region["label_y"]), (50, 50))


class GameViewTests(TestCase):
    def test_game_and_spectator_data_carry_the_sizes(self):
        users = get_user_model()
        owner, alice, bob = (users.objects.create_user(f"symbols-{name}") for name in ("owner", "alice", "bob"))
        board, setup = fixture_setup(owner, region_count=4, nation_count=2)
        party = open_registration(fixture_draft(owner, board, setup).pk, owner)
        join_party(party.pk, alice, nation="country0")
        join_party(party.pk, bob, nation="country1")
        party = start_party(party.pk, owner)
        from .play_screen import static_map_payload
        payload = json.loads(static_map_payload(party)["body"])
        self.assertEqual(set(payload["map"]["symbol_sizes"]) >= {"unit", "sc", "label"}, True)
        from .spectator_service import spectator_data
        self.assertIn("unit", spectator_data(party)["map"]["symbol_sizes"])

    def test_scripts_and_styles_use_the_shared_mark_and_limits(self):
        labels = (ROOT / "home/static/home/map-labels.js").read_text(encoding="utf-8")
        self.assertIn("const LIMITS = {unit: [16, 40], sc: [8, 18], label: [9, 20], coast: [8, 13]};", labels)
        # 22 Nov 2026 added the supply centre tooltip text (test_order_ring_20261122), 1 Jan 2027 the
        # symbols of the units (test_unit_symbols_20270101).
        self.assertIn("window.mapSymbols = {LIMITS, natural, pixels: symbolPixels, supplyTip, unit: unitSymbol, UNIT_SPAN};", labels)
        play = (ROOT / "home/static/home/play-screen.js").read_text(encoding="utf-8")
        self.assertIn("function unitFactor()", play)
        self.assertIn("--sc-fill: ${item.sc_color", play)
        self.assertNotIn('polygon", {points, class: "sc-star"', play)
        spectator = (ROOT / "home/static/home/spectator.js").read_text(encoding="utf-8")
        self.assertIn('class: "sc-star-halo"', spectator)
        style = (ROOT / "home/static/home/style.css").read_text(encoding="utf-8")
        self.assertIn(".sc-star { fill: var(--sc-fill, #efc14f); stroke: none; }", style)
