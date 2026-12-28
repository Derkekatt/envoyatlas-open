"""Automatic symbols favour real interior/shore geometry, not bounding boxes."""
from copy import deepcopy

from django.test import SimpleTestCase
from shapely.geometry import LineString, MultiPolygon, Point, Polygon, box
from shapely.ops import unary_union

from .coast_names import snapshot_coast_metadata
from .map_layout import near_shore, unit_anchor_context
from .map_symbols import automatic_position, geometry_properties
from .test_godip_export import topology_from_shapes


def as_point(anchor):
    return Point(anchor["x"], anchor["y"])


def board(shapes, *, coastal=(), supply_centres=()):
    geometry = topology_from_shapes(shapes, 300, 200)
    rules = {"schema_version": 1, "id": "anchor-test", "version": 1,
             "regions": [{"id": key, "name": key,
                          "terrain": "coast" if key in coastal else "sea" if key == "sea" else "land",
                          "supply_center": key in supply_centres} for key in shapes],
             "connections": []}
    return rules, geometry


class AutomaticArmyAnchorTests(SimpleTestCase):
    def assert_thick_interior(self, shape, geometry, rules):
        saved = deepcopy(geometry)
        point = unit_anchor_context(rules, geometry)["land"]
        position = Point(point["x"], point["y"])
        pole = automatic_position(shape)
        clearance = shape.boundary.distance(Point(pole["x"], pole["y"]))
        self.assertTrue(shape.contains(position))
        self.assertGreaterEqual(shape.boundary.distance(position), clearance * .85 - 1e-8)
        self.assertLessEqual(position.distance(Point(pole["x"], pole["y"])), clearance * .15)
        self.assertEqual(geometry, saved)
        return position

    def test_central_army_is_not_pushed_to_edge_by_sc_and_name(self):
        shape = box(0, 0, 100, 100)
        rules, geometry = board({"land": shape}, supply_centres=("land",))
        geometry_properties(geometry, "land").update(sc_position={"x": 50, "y": 50}, label_position=[50, 50])
        point = self.assert_thick_interior(shape, geometry, rules)
        self.assertNotEqual((point.x, point.y), (50, 50))
        self.assertGreaterEqual(shape.boundary.distance(point), 42.5)

    def test_concave_land_with_long_thin_projection_uses_thick_body(self):
        shape = unary_union([box(0, 0, 40, 40), box(40, 17, 200, 23)])
        rules, geometry = board({"land": shape}, supply_centres=("land",))
        self.assertLess(self.assert_thick_interior(shape, geometry, rules).x, 40)

    def test_holes_and_small_separate_island_never_attract_army(self):
        mainland = Polygon(box(0, 0, 100, 100).exterior.coords,
                           [box(35, 35, 65, 65).exterior.coords])
        shape = MultiPolygon([mainland, box(120, 0, 130, 10)])
        rules, geometry = board({"land": shape}, supply_centres=("land",))
        self.assertTrue(mainland.contains(self.assert_thick_interior(shape, geometry, rules)))

    def test_manual_and_frozen_automatic_positions_are_preserved(self):
        shape = box(0, 0, 100, 100)
        rules, geometry = board({"land": shape})
        props = geometry_properties(geometry, "land")
        props["unit_position_auto"] = {"x": 3, "y": 4}
        self.assertEqual(unit_anchor_context(rules, geometry)["land"]["x"], 3)
        props["unit_position"] = {"x": 15, "y": 16}
        self.assertEqual(unit_anchor_context(rules, geometry)["land"]["x"], 15)
        regenerated = unit_anchor_context(rules, geometry, manual=False)["land"]
        self.assertGreater(regenerated["x"], 40)
        self.assertEqual(props["unit_position"], {"x": 15, "y": 16})
        self.assertEqual(props["unit_position_auto"], {"x": 3, "y": 4})

    def test_fresh_visual_snapshot_refreshes_only_automatic_caches(self):
        rules, geometry = board({"land": box(0, 0, 100, 100)})
        props = geometry_properties(geometry, "land")
        props.update(unit_position_auto={"x": 3, "y": 4}, unit_position={"x": 12, "y": 13},
                     sc_position={"x": 30, "y": 30}, label_position=[31, 32])
        before = deepcopy((rules, geometry))
        fresh = snapshot_coast_metadata(rules, geometry)
        updated = geometry_properties(fresh, "land")
        self.assertGreater(updated["unit_position_auto"]["x"], 40)
        for key in ("unit_position", "sc_position", "label_position"):
            self.assertEqual(updated[key], props[key])
        self.assertEqual((rules, geometry), before)


class AutomaticFleetAnchorTests(SimpleTestCase):
    def test_normal_coast_has_clear_gap_while_remaining_near_coast(self):
        shape = box(0, 0, 100, 100)
        shore = LineString([(0, 0), (100, 0)])
        point = as_point(near_shore(shape, shore))
        self.assertTrue(shape.contains(point))
        self.assertGreaterEqual(shape.boundary.distance(point), 5)
        self.assertLessEqual(shore.distance(point), 10)
        self.assertAlmostEqual(point.x, 50)

    def test_intersection_vertices_do_not_fragment_the_chosen_coast(self):
        shape = box(0, 0, 100, 100)
        shore = LineString([(0, 0), (20, 0), (40, 0), (60, 0), (80, 0), (100, 0)])
        point = as_point(near_shore(shape, shore))
        self.assertAlmostEqual(point.x, 50)
        self.assertGreaterEqual(point.y, 5)

    def test_named_coasts_on_same_polygon_keep_distinct_safe_insets(self):
        rules, geometry = board({"land": box(0, 0, 100, 100)}, coastal=("land",))
        rules["regions"][0]["coasts"] = ["north", "south"]
        display = {"land": {"north": {"name": "North", "path": "M 0,0 L 100,0"},
                            "south": {"name": "South", "path": "M 0,100 L 100,100"}}}
        points = unit_anchor_context(rules, geometry, coast_display=display)
        self.assertGreater(points["land/north"]["y"], 5)
        self.assertLess(points["land/north"]["y"], 10)
        self.assertGreater(points["land/south"]["y"], 90)
        self.assertLess(points["land/south"]["y"], 95)

    def test_named_coast_on_small_island_stays_on_that_island(self):
        mainland, island = box(0, 0, 100, 100), box(150, 0, 160, 10)
        shape = MultiPolygon([mainland, island])
        point = as_point(near_shore(shape, LineString([(150, 0), (160, 0)])))
        self.assertTrue(island.contains(point))
        self.assertGreaterEqual(shape.boundary.distance(point), 1)

    def test_corner_touching_mainland_does_not_steal_small_islands_coast(self):
        from .map_layout import coast_land
        mainland, island = box(0, 0, 100, 100), box(100, 100, 110, 110)
        shape = MultiPolygon([mainland, island])
        shore = LineString([(100, 100), (110, 100)])
        self.assertTrue(island.contains(as_point(near_shore(shape, shore))))
        self.assertTrue(coast_land(shape, shore).equals(island))

    def test_tiny_narrow_island_uses_scaled_gap_and_never_boundary(self):
        for width, height in ((.001, .002), (100, .2), (.2, 100)):
            with self.subTest(width=width, height=height):
                shape = box(0, 0, width, height)
                shore = LineString([(0, 0), (width, 0)])
                point = as_point(near_shore(shape, shore))
                self.assertTrue(shape.contains(point))
                self.assertGreater(shape.boundary.distance(point), 0)
                self.assertLess(shore.distance(point), min(width, height) * .5)

    def test_coast_at_tip_of_thin_peninsula_does_not_jump_into_mainland(self):
        shape = unary_union([box(0, 0, 100, 100), box(100, 49, 180, 51)])
        shore = LineString([(180, 49), (180, 51)])
        point = as_point(near_shore(shape, shore))
        self.assertTrue(shape.contains(point))
        self.assertGreater(point.x, 177)
        self.assertGreater(shape.boundary.distance(point), .2)
        self.assertLess(shore.distance(point), 2)

    def test_inner_lake_shore_respects_hole_and_preserves_source(self):
        shape = Polygon(box(0, 0, 100, 100).exterior.coords,
                        [box(30, 30, 70, 70).exterior.coords])
        shore = LineString([(30, 30), (70, 30)])
        point = as_point(near_shore(shape, shore))
        self.assertTrue(shape.contains(point))
        self.assertLess(point.y, 30)
        self.assertGreater(shape.boundary.distance(point), 4)
        self.assertLess(shore.distance(point), 10)

    def test_same_coast_with_separate_path_sections_does_not_bridge_water(self):
        from .map_layout import shore_lines
        shape = MultiPolygon([box(0, 0, 40, 40), box(80, 0, 90, 10)])
        shore = shore_lines("M 0,0 L 40,0 M 80,0 L 90,0")
        point = as_point(near_shore(shape, shore))
        self.assertTrue(box(0, 0, 40, 40).contains(point))

