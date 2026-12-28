"""Batch assignment preserves a draft partition and rejects partial results."""
from copy import deepcopy
from unittest.mock import patch

from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from shapely import union_all
from shapely.geometry import Point, box

from . import geometry_repair
from .geometry_repair import (
    GeometryRepairError, diagnose_and_repair, geometry_shapes,
    interior_position, shape_to_polygons,
)
from .image_import import build_topology
from .map_symbols import geometry_analysis
from .unassigned_actions import assign_candidates, enclosing_candidate_targets


def preview(shapes, candidates, *, sea_ids=(), sc_ids=(), boundary=None):
    topology = build_topology(100, 80, [
        {"id": key, "polygons": shape_to_polygons(shape),
         "center": interior_position(shape), "area_pixels": shape.area}
        for key, shape in shapes.items()
    ])
    topology["unassigned"] = [
        {"id": key, "name": f"Flate {key}", "kind": "unassigned_hole",
         "polygons": shape_to_polygons(shape)}
        for key, shape in candidates.items()
    ]
    if boundary:
        topology["playable_boundary"] = boundary
    rules = {"id": "batch-map", "version": 7, "regions": [
        {"id": key, "name": f"Region {key}", "terrain": "sea" if key in sea_ids else "land",
         "region_kind": "sea" if key in sea_ids else "land", "coast_override": "auto",
         "supply_center": key in sc_ids}
        for key in shapes
    ], "connections": []}
    return diagnose_and_repair(rules, topology, smoothing=0)


def two_holes(*, sea=False):
    holes = {"one": box(20, 20, 30, 30), "two": box(60, 20, 70, 30)}
    target = box(0, 0, 100, 80).difference(union_all(list(holes.values())))
    return preview({"target": target}, holes, sea_ids=("target",) if sea else (), sc_ids=() if sea else ("target",))


class UnassignedBatchTests(SimpleTestCase):
    def test_complete_surrounding_is_geometry_based_and_read_only(self):
        draft = two_holes(sea=True)
        draft["unassigned"][0]["suggested_target_id"] = "incorrect-longest-neighbor"
        original = deepcopy(draft)
        self.assertEqual(enclosing_candidate_targets(draft), {"one": "target", "two": "target"})
        self.assertEqual(draft, original)

    def test_surrounding_reuses_supplied_analysis_without_a_second_decode(self):
        draft = two_holes(sea=True)
        original = deepcopy(draft)
        analysis = geometry_analysis(draft["geometry_data"])
        with patch("home.unassigned_actions.geometry_analysis", side_effect=AssertionError("Decoded twice")):
            self.assertEqual(enclosing_candidate_targets(draft, analysis=analysis),
                             {"one": "target", "two": "target"})
            result = assign_candidates(draft, ["one", "two"], surrounding=True, analysis=analysis)
        self.assertEqual(result["unassigned"], [])
        self.assertEqual(draft, original)

    def test_batch_fills_two_sea_holes_without_new_regions_or_internal_lines(self):
        draft = two_holes(sea=True)
        original = deepcopy(draft)
        with patch("home.geometry_repair._update_geographic_connections",
                   wraps=geometry_repair._update_geographic_connections) as rebuild:
            result = assign_candidates(draft, ["one", "two"], "target")
        self.assertEqual(rebuild.call_count, 1)
        target = geometry_shapes(result["geometry_data"])["target"]
        self.assertTrue(target.equals(box(0, 0, 100, 80)))
        self.assertFalse(target.boundary.covers(Point(20, 25)))
        self.assertEqual(result["unassigned"], [])
        self.assertEqual(result["id_map"], {"one": "target", "two": "target"})
        self.assertEqual(len(result["map_data"]["regions"]), 1)
        self.assertEqual(result["diagnostics"]["gap_area_after"], 0)
        self.assertEqual(result["diagnostics"]["overlapping_area_after"], 0)
        self.assertEqual(draft, original)

    def test_land_target_preserves_name_sc_position_metadata_and_setup(self):
        draft = two_holes()
        target = draft["map_data"]["regions"][0]
        target.update(name="Mitt eksisterende navn", color="#123456", coast_override="inland")
        draft["map_data"]["setup"] = {"home_centers": {"red": ["target"]},
            "units": [{"region": "target", "unit_type": "army", "owner": "red"}]}
        sc = {"x": 10, "y": 10}
        draft["geometry_data"]["objects"]["regions"]["geometries"][0]["properties"]["sc_position"] = sc
        result = assign_candidates(draft, ["one", "two"], surrounding=True)
        self.assertEqual(result["map_data"]["regions"][0], target)
        self.assertEqual(result["map_data"]["setup"], draft["map_data"]["setup"])
        self.assertEqual(result["geometry_data"]["objects"]["regions"]["geometries"][0]["properties"]["sc_position"], sc)
        self.assertEqual(result["removed_ids"], [])
        self.assertEqual(result["map_data"]["version"], 7)

    def test_surrounding_batch_can_have_a_different_region_for_each_face(self):
        first, second = box(20, 20, 30, 30), box(70, 20, 80, 30)
        draft = preview({"land": box(0, 0, 50, 80).difference(first),
                         "sea": box(50, 0, 100, 80).difference(second)},
                        {"one": first, "two": second}, sea_ids=("sea",), sc_ids=("land",))
        self.assertEqual(enclosing_candidate_targets(draft), {"one": "land", "two": "sea"})
        result = assign_candidates(draft, ["one", "two"], surrounding=True)
        shapes = geometry_shapes(result["geometry_data"])
        self.assertTrue(shapes["land"].equals(box(0, 0, 50, 80)))
        self.assertTrue(shapes["sea"].equals(box(50, 0, 100, 80)))
        self.assertEqual([item["terrain"] for item in result["assigned_areas"]], ["land", "sea"])
        self.assertEqual(result["map_data"]["geographic_neighbors"], {"land": ["sea"], "sea": ["land"]})

    def test_hole_inside_candidate_is_not_automatically_filled_into_outer_sea(self):
        island = box(40, 30, 60, 50)
        annulus = box(30, 20, 70, 60).difference(island)
        sea = box(0, 0, 100, 80).difference(box(30, 20, 70, 60))
        draft = preview({"sea": sea, "island": island}, {"ring": annulus}, sea_ids=("sea",))
        self.assertEqual(enclosing_candidate_targets(draft)["ring"], "")
        with self.assertRaisesMessage(GeometryRepairError, "ikke fullstendig omgitt"):
            assign_candidates(draft, ["ring"], surrounding=True)
        result = assign_candidates(draft, ["ring"], "sea")
        after = geometry_shapes(result["geometry_data"])
        self.assertTrue(after["island"].equals(island))
        self.assertFalse(after["sea"].covers(Point(50, 40)))
        self.assertTrue(after["sea"].contains(Point(35, 25)))
        self.assertEqual(len(after["sea"].interiors), 1)

    def test_island_attachment_preserves_unselected_hole_and_surrounding_sea(self):
        lake = box(10, 20, 20, 30)
        main = box(0, 0, 30, 80).difference(lake)
        one, two = box(60, 20, 70, 30), box(80, 50, 90, 60)
        sea = box(0, 0, 100, 80).difference(union_all([main, one, two]))
        draft = preview({"main": main, "sea": sea}, {"one": one, "two": two}, sea_ids=("sea",), sc_ids=("main",))
        result = assign_candidates(draft, ["one", "two"], "main")
        after = geometry_shapes(result["geometry_data"])
        self.assertEqual(after["main"].geom_type, "MultiPolygon")
        self.assertEqual(len(after["main"].geoms), 3)
        self.assertFalse(after["main"].covers(Point(15, 25)))
        self.assertFalse(after["main"].covers(Point(50, 25)))
        self.assertTrue(after["sea"].equals(sea))

    def test_partial_neighbors_or_only_corner_contact_do_not_count_as_surrounding(self):
        middle = box(40, 20, 60, 60)
        left = box(0, 0, 50, 80).difference(middle)
        right = box(50, 0, 100, 80).difference(middle)
        draft = preview({"left": left, "right": right}, {"middle": middle})
        self.assertEqual(enclosing_candidate_targets(draft)["middle"], "")
        draft = preview({"corner": box(0, 0, 20, 20), "rest": box(40, 0, 100, 80)},
                        {"middle": box(20, 20, 30, 30)})
        self.assertEqual(enclosing_candidate_targets(draft)["middle"], "")

    def test_playable_edge_blocks_automatic_target_even_with_one_neighbor(self):
        face = box(10, 20, 20, 30)
        draft = preview({"target": box(10, 10, 90, 70).difference(face)}, {"edge": face},
                        boundary={"x": 10, "y": 10, "width": 80, "height": 60})
        self.assertEqual(enclosing_candidate_targets(draft)["edge"], "")
        original = deepcopy(draft)
        with self.assertRaises(GeometryRepairError):
            assign_candidates(draft, ["edge"], surrounding=True)
        self.assertEqual(draft, original)

    def test_touching_unassigned_faces_require_explicit_target(self):
        one, two = box(20, 20, 30, 30), box(30, 20, 40, 30)
        target = box(0, 0, 100, 80).difference(one.union(two))
        draft = preview({"target": target}, {"one": one, "two": two})
        self.assertEqual(enclosing_candidate_targets(draft), {"one": "", "two": ""})
        original = deepcopy(draft)
        with self.assertRaises(GeometryRepairError):
            assign_candidates(draft, ["one", "two"], surrounding=True)
        self.assertEqual(draft, original)
        result = assign_candidates(draft, ["one", "two"], "target")
        self.assertTrue(geometry_shapes(result["geometry_data"])["target"].equals(box(0, 0, 100, 80)))

    def test_invalid_second_face_rejects_whole_batch(self):
        draft = two_holes()
        draft["unassigned"][1]["polygons"] = shape_to_polygons(box(0, 0, 10, 10))
        original = deepcopy(draft)
        with self.assertRaisesMessage(GeometryRepairError, "overlapper"):
            assign_candidates(draft, ["one", "two"], "target")
        self.assertEqual(draft, original)

    def test_reference_collision_on_second_face_rejects_first_too(self):
        draft = two_holes()
        draft["map_data"]["setup"] = {"home_centers": {"red": ["target", "two"]}}
        original = deepcopy(draft)
        with self.assertRaisesMessage(GeometryRepairError, "Ingen av de valgte flatene er endret"):
            assign_candidates(draft, ["one", "two"], "target")
        self.assertEqual(draft, original)

    def test_unique_candidate_reference_rewrites_to_retained_region(self):
        draft = two_holes()
        draft["map_data"]["setup"] = {"home_centers": {"red": ["one"]}}
        result = assign_candidates(draft, ["one", "two"], "target")
        self.assertEqual(result["map_data"]["setup"], {"home_centers": {"red": ["target"]}})

    def test_invalid_ids_target_and_self_intersecting_raw_polygon_are_rejected(self):
        draft = two_holes()
        original = deepcopy(draft)
        for ids, target in (([], "target"), ("one", "target"), ([{}], "target"),
                            (["one", "one"], "target"), (["one", "missing"], "target"),
                            (["one"], "missing"), (["one"], None)):
            with self.subTest(ids=ids, target=target), self.assertRaises(GeometryRepairError):
                assign_candidates(draft, ids, target)
        self.assertEqual(draft, original)
        draft["unassigned"][1]["polygons"] = [[[[60, 20], [70, 30], [60, 30], [70, 20], [60, 20]]]]
        original = deepcopy(draft)
        self.assertEqual(enclosing_candidate_targets(draft)["two"], "")
        with self.assertRaisesMessage(GeometryRepairError, "ugyldig geometri"):
            assign_candidates(draft, ["one", "two"], "target")
        self.assertEqual(draft, original)

    def test_multiple_batches_accumulate_without_replacing_initial_preview(self):
        draft = two_holes()
        original = deepcopy(draft)
        first = assign_candidates(draft, ["one"], "target")
        second = assign_candidates(first, ["two"], "target")
        self.assertEqual([item["candidate_id"] for item in second["assigned_areas"]], ["one", "two"])
        self.assertEqual([item["id"] for item in first["unassigned"]], ["two"])
        self.assertEqual(second["unassigned"], [])
        self.assertEqual(draft, original)
