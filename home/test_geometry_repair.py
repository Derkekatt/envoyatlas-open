from copy import deepcopy

import cv2
import numpy as np
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from shapely import coverage_is_valid
from shapely.geometry import Point, box

from .geometry_repair import (
    GeometryRepairError, apply_operations, diagnose_and_repair, geometry_shapes,
    interior_position, point_in_region, shape_to_polygons,
)
from .image_import import analyze_image, build_topology


def topology_from_shapes(shapes, width=100, height=80):
    return build_topology(width, height, [{"id": region_id, "polygons": shape_to_polygons(shape),
        "center": interior_position(shape), "area_pixels": shape.area} for region_id, shape in shapes.items()])


def map_from_regions(regions):
    return {"id": "geometry-test", "version": 7, "regions": regions, "connections": []}


def region(region_id, terrain="land", sc=False):
    return {"id": region_id, "name": region_id.title(), "terrain": terrain, "supply_center": sc}


class GeometryRepairTests(SimpleTestCase):
    def _import(self, image, minimum_area=1):
        image_bytes = cv2.imencode(".png", image)[1].tobytes()
        analyzed = analyze_image(image_bytes, "test.png", 90, minimum_area)
        topology = build_topology(analyzed["width"], analyzed["height"], analyzed["regions"])
        map_data = map_from_regions([region(item["id"]) for item in analyzed["regions"]])
        return map_data, topology, image_bytes, analyzed

    def test_thick_boundaries_form_exact_nonoverlapping_shared_coverage(self):
        image = np.full((80, 100), 255, dtype=np.uint8)
        cv2.line(image, (50, 0), (50, 79), 0, 9)
        map_data, topology, source, _ = self._import(image)
        map_data["regions"][0].update(name="Mitt navn", terrain="coast", supply_center=True)
        before = deepcopy((map_data, topology))
        preview = diagnose_and_repair(map_data, topology, source)
        shapes = list(geometry_shapes(preview["geometry_data"]).values())
        self.assertEqual(shapes[0].union(shapes[1]).area, 8000)
        self.assertEqual(shapes[0].intersection(shapes[1]).area, 0)
        self.assertGreater(shapes[0].boundary.intersection(shapes[1].boundary).length, 75)
        self.assertGreater(preview["diagnostics"]["black_line_pixels"], 0)
        self.assertEqual(preview["diagnostics"]["gap_area_after"], 0)
        self.assertEqual(preview["map_data"]["regions"][0]["name"], "Mitt navn")
        self.assertEqual((map_data, topology), before)
        self.assertIn("shared_border_path", preview["geometry_data"])
        geometries = preview["geometry_data"]["objects"]["regions"]["geometries"]
        first = {reference if reference >= 0 else ~reference for ring in geometries[0]["arcs"] for reference in ring}
        second = {reference if reference >= 0 else ~reference for ring in geometries[1]["arcs"] for reference in ring}
        self.assertTrue(first & second)

    def test_minimum_area_omission_is_recoverable_without_terrain_guess(self):
        image = np.full((80, 100), 255, dtype=np.uint8)
        cv2.rectangle(image, (43, 33), (57, 47), 0, 4)
        map_data, topology, source, _ = self._import(image, minimum_area=200)
        preview = diagnose_and_repair(map_data, topology, source, minimum_area=200)
        self.assertEqual(len(preview["unassigned"]), 1)
        candidate = preview["unassigned"][0]
        self.assertEqual(candidate["kind"], "omitted_area")
        self.assertNotIn("terrain", candidate)
        recovered = apply_operations(preview, [{"action": "recover", "candidate_id": candidate["id"],
            "terrain": "coast", "name": "Lita øy"}])
        self.assertEqual(len(recovered["unassigned"]), 0)
        self.assertEqual(recovered["map_data"]["regions"][-1]["name"], "Lita øy")
        self.assertEqual(recovered["map_data"]["regions"][-1]["id"], candidate["id"])
        self.assertEqual(map_data["version"], 7)

    def test_merge_requires_resolution_removes_inner_border_and_rewrites_connections(self):
        shapes = {"small": box(0, 0, 20, 80), "large": box(20, 0, 100, 80)}
        map_data = map_from_regions([region("small", sc=True), region("large")])
        map_data["connections"] = [{"from": "small", "to": "large", "modes": ["army"]}]
        preview = diagnose_and_repair(map_data, topology_from_shapes(shapes), smoothing=0)
        unresolved = apply_operations(preview, [{"action": "merge", "source_id": "small", "target_id": "large"}])
        self.assertTrue(unresolved["conflicts"])
        self.assertEqual(len(unresolved["map_data"]["regions"]), 2)
        merged = apply_operations(preview, [{"action": "merge", "source_id": "small", "target_id": "large",
            "name_resolution": "source", "sc_resolution": "source"}])
        self.assertEqual(merged["conflicts"], [])
        self.assertEqual(merged["removed_ids"], ["small"])
        self.assertEqual(merged["id_map"], {"small": "large"})
        self.assertEqual(merged["map_data"]["regions"], [{"id": "large", "name": "Small", "terrain": "land", "supply_center": True}])
        self.assertEqual(merged["map_data"]["connections"], [])
        merged_shape = geometry_shapes(merged["geometry_data"])["large"]
        self.assertEqual(merged_shape.area, 8000)
        self.assertFalse(merged_shape.boundary.contains(Point(20, 40)))
        self.assertEqual(merged["removed_region_data"][0]["id"], "small")

    def test_longest_shared_border_is_recommended(self):
        shapes = {"small": box(20, 20, 30, 40), "left": box(0, 0, 20, 80), "right": box(30, 0, 100, 80),
                  "top": box(20, 0, 30, 20), "bottom": box(20, 40, 30, 80)}
        preview = diagnose_and_repair(map_from_regions([region(key) for key in shapes]), topology_from_shapes(shapes), smoothing=0)
        suggestion = next(item for item in preview["suggestions"] if item["source_id"] == "small")
        self.assertIn(suggestion["suggested_target_id"], {"left", "right"})
        self.assertEqual(suggestion["neighbors"][0]["shared_border"], 20)

    def test_attached_island_remains_separate_with_sea_between(self):
        main, island = box(5, 5, 35, 65), box(65, 20, 80, 35)
        sea = box(0, 0, 100, 80).difference(main.union(island))
        shapes = {"main": main, "island": island, "sea": sea}
        map_data = map_from_regions([region("main"), region("island", "coast"), region("sea", "sea")])
        preview = diagnose_and_repair(map_data, topology_from_shapes(shapes), smoothing=0)
        result = apply_operations(preview, [{"action": "attach", "source_id": "island", "target_id": "main", "name_resolution": "target"}])
        result_shapes = geometry_shapes(result["geometry_data"])
        self.assertEqual(result_shapes["main"].geom_type, "MultiPolygon")
        self.assertEqual(len(result_shapes["main"].geoms), 2)
        self.assertTrue(point_in_region(result["geometry_data"], "main", 70, 25))
        self.assertFalse(point_in_region(result["geometry_data"], "main", 50, 25))
        self.assertTrue(result_shapes["sea"].covers(Point(50, 25)))

    def test_removed_tiny_island_and_all_outline_pixels_become_sea(self):
        image = np.full((80, 100), 255, dtype=np.uint8)
        cv2.rectangle(image, (43, 33), (57, 47), 0, 4)
        map_data, topology, source, analyzed = self._import(image)
        sea_id = max(analyzed["regions"], key=lambda item: item["area_pixels"])["id"]
        island_id = min(analyzed["regions"], key=lambda item: item["area_pixels"])["id"]
        next(item for item in map_data["regions"] if item["id"] == sea_id)["terrain"] = "sea"
        preview = diagnose_and_repair(map_data, topology, source, smoothing=0)
        result = apply_operations(preview, [{"action": "remove", "source_id": island_id, "target_id": sea_id}])
        sea_shape = geometry_shapes(result["geometry_data"])[sea_id]
        self.assertEqual(sea_shape.area, 8000)
        self.assertEqual(len(sea_shape.interiors), 0)
        self.assertEqual(result["unassigned"], [])

    def test_pure_dark_island_is_a_candidate_and_removal_fills_sea_hole(self):
        image = np.full((80, 100), 255, dtype=np.uint8)
        # Thick outline consumes the tiny island's entire pale interior.
        cv2.circle(image, (50, 40), 2, 0, 3)
        map_data, topology, source, _ = self._import(image)
        map_data["regions"][0]["terrain"] = "sea"
        preview = diagnose_and_repair(map_data, topology, source, smoothing=0)
        candidates = [item for item in preview["unassigned"] if item["kind"] == "dark_island"]
        self.assertEqual(len(candidates), 1)
        self.assertNotIn("terrain", candidates[0])
        sea_id = map_data["regions"][0]["id"]
        result = apply_operations(preview, [{"action": "remove", "candidate_id": candidates[0]["id"], "target_id": sea_id}])
        sea_shape = geometry_shapes(result["geometry_data"])[sea_id]
        self.assertEqual(sea_shape.area, 8000)
        self.assertEqual(len(sea_shape.interiors), 0)
        self.assertTrue(sea_shape.covers(Point(50, 40)))

    def test_real_hole_stays_unassigned_until_person_classifies_it(self):
        land = box(0, 0, 100, 80).difference(box(35, 25, 65, 55))
        preview = diagnose_and_repair(map_from_regions([region("land")]), topology_from_shapes({"land": land}), smoothing=.75)
        self.assertEqual(len(preview["unassigned"]), 1)
        self.assertEqual(preview["unassigned"][0]["kind"], "unassigned_hole")
        land_shape = geometry_shapes(preview["geometry_data"])["land"]
        self.assertFalse(land_shape.covers(Point(50, 40)))
        self.assertFalse(point_in_region(preview["geometry_data"], "land", 50, 40))
        self.assertTrue(land_shape.covers(Point(*interior_position(land_shape))))

    def test_sc_position_on_second_polygon_is_preserved_and_hole_position_reset(self):
        mainland = box(0, 0, 35, 80).difference(box(10, 20, 20, 40))
        island = box(65, 20, 80, 35)
        sea = box(0, 0, 100, 80).difference(mainland.union(island))
        topology = topology_from_shapes({"main": mainland.union(island), "sea": sea})
        main_geometry = next(item for item in topology["objects"]["regions"]["geometries"] if item["id"] == "main")
        main_geometry["properties"]["sc_position"] = {"x": 70, "y": 25}
        map_data = map_from_regions([region("main", sc=True), region("sea", "sea")])
        preview = diagnose_and_repair(map_data, topology, smoothing=0)
        result_geometry = next(item for item in preview["geometry_data"]["objects"]["regions"]["geometries"] if item["id"] == "main")
        self.assertEqual(result_geometry["properties"]["sc_position"], {"x": 70, "y": 25})
        self.assertNotIn("sc_position", preview["map_data"]["regions"][0])
        main_geometry["properties"]["sc_position"] = {"x": 15, "y": 30}
        invalid = diagnose_and_repair(map_data, topology, smoothing=0)
        invalid_geometry = next(item for item in invalid["geometry_data"]["objects"]["regions"]["geometries"] if item["id"] == "main")
        self.assertNotIn("sc_position", invalid_geometry["properties"])
        self.assertTrue(any("tilbakestilt" in message for message in invalid["warnings"]))

    def test_sc_resolution_source_keeps_its_visual_position(self):
        topology = topology_from_shapes({"small": box(0, 0, 20, 80), "large": box(20, 0, 100, 80)})
        topology["objects"]["regions"]["geometries"][0]["properties"]["sc_position"] = {"x": 10, "y": 40}
        preview = diagnose_and_repair(map_from_regions([region("small", sc=True), region("large", sc=True)]), topology, smoothing=0)
        result = apply_operations(preview, [{"action": "merge", "source_id": "small", "target_id": "large",
            "name_resolution": "target", "sc_resolution": "source"}])
        geometry = result["geometry_data"]["objects"]["regions"]["geometries"][0]
        self.assertEqual(geometry["properties"]["sc_position"], {"x": 10, "y": 40})

    def test_terrain_mixing_and_unknown_sea_target_are_rejected(self):
        shapes = {"land": box(0, 0, 50, 80), "sea": box(50, 0, 100, 80)}
        preview = diagnose_and_repair(map_from_regions([region("land"), region("sea", "sea")]), topology_from_shapes(shapes), smoothing=0)
        # Since 15 November 2026 land and sea may be merged: the target keeps
        # its terrain and the change is reported. Removing sea into land is
        # still rejected, and so is attaching parts with different terrain.
        merged = apply_operations(preview, [{"action": "merge", "source_id": "land", "target_id": "sea", "name_resolution": "target"}])
        self.assertEqual({region["id"]: region["terrain"] for region in merged["map_data"]["regions"]}, {"sea": "sea"})
        self.assertTrue(any("får terrenget" in warning for warning in merged["warnings"]))
        with self.assertRaises(GeometryRepairError):
            apply_operations(preview, [{"action": "remove", "source_id": "sea", "target_id": "land"}])
        with self.assertRaises(GeometryRepairError):
            apply_operations(preview, [{"action": "attach", "source_id": "land", "target_id": "sea", "name_resolution": "target"}])

    def test_collision_in_setup_blocks_merge_and_island_removal(self):
        shapes = {"small": box(0, 0, 20, 80), "large": box(20, 0, 100, 80)}
        map_data = map_from_regions([region("small"), region("large")])
        map_data["start_setup"] = {"small": {"owner": "red"}, "large": {"owner": "blue"}}
        preview = diagnose_and_repair(map_data, topology_from_shapes(shapes), smoothing=0)
        result = apply_operations(preview, [{"action": "merge", "source_id": "small", "target_id": "large", "name_resolution": "target"}])
        self.assertTrue(result["conflicts"])
        self.assertEqual(result["removed_ids"], [])
        self.assertEqual(result["map_data"]["start_setup"], map_data["start_setup"])

    def test_recovered_island_can_be_attached_in_same_operation_batch(self):
        main, island = box(5, 5, 35, 65), box(65, 20, 80, 35)
        sea = box(0, 0, 100, 80).difference(main.union(island))
        preview = diagnose_and_repair(map_from_regions([region("main"), region("sea", "sea")]),
            topology_from_shapes({"main": main, "sea": sea}), smoothing=0)
        candidate_id = preview["unassigned"][0]["id"]
        result = apply_operations(preview, [{"action": "recover", "candidate_id": candidate_id, "terrain": "coast", "name": "Lita øy"},
            {"action": "attach", "source_id": candidate_id, "target_id": "main", "name_resolution": "target"}])
        self.assertEqual(result["conflicts"], [])
        self.assertEqual(geometry_shapes(result["geometry_data"])["main"].geom_type, "MultiPolygon")
        self.assertEqual(result["unassigned"], [])

    def test_empty_source_id_falls_back_to_candidate_id(self):
        land = box(0, 0, 100, 80).difference(box(45, 35, 55, 45))
        preview = diagnose_and_repair(map_from_regions([region("sea", "sea")]), topology_from_shapes({"sea": land}), smoothing=0)
        candidate_id = preview["unassigned"][0]["id"]
        result = apply_operations(preview, [{"action": "remove", "source_id": "", "candidate_id": candidate_id, "target_id": "sea"}])
        self.assertEqual(geometry_shapes(result["geometry_data"])["sea"].area, 8000)

    def test_custom_region_data_and_nested_references_are_preserved(self):
        shapes = {"small": box(0, 0, 20, 80), "large": box(20, 0, 80, 80), "other": box(80, 0, 100, 80)}
        map_data = map_from_regions([region(key) for key in shapes])
        map_data["regions"][0]["custom_owner"] = "red"
        map_data["regions"][2]["custom_neighbor"] = "small"
        preview = diagnose_and_repair(map_data, topology_from_shapes(shapes), smoothing=0)
        result = apply_operations(preview, [{"action": "merge", "source_id": "small", "target_id": "large", "name_resolution": "target"}])
        self.assertEqual(result["conflicts"], [])
        self.assertEqual(result["map_data"]["regions"][0]["custom_owner"], "red")
        self.assertEqual(result["map_data"]["regions"][1]["custom_neighbor"], "large")

    def test_conflicting_region_metadata_and_duplicate_setup_entries_are_blocked(self):
        shapes = {"small": box(0, 0, 20, 80), "large": box(20, 0, 100, 80)}
        map_data = map_from_regions([region("small"), region("large")])
        map_data["regions"][0]["owner"] = "red"
        map_data["regions"][1]["owner"] = "blue"
        map_data["home_regions"] = ["small", "large"]
        map_data["units"] = [{"region": "small", "owner": "red"}, {"region": "large", "owner": "blue"}]
        preview = diagnose_and_repair(map_data, topology_from_shapes(shapes), smoothing=0)
        result = apply_operations(preview, [{"action": "merge", "source_id": "small", "target_id": "large", "name_resolution": "target"}])
        self.assertEqual(result["removed_ids"], [])
        self.assertTrue(any(conflict["kind"] == "metadata_collision" for conflict in result["conflicts"]))
        self.assertTrue(any(conflict["kind"] == "reference_collision" for conflict in result["conflicts"]))
        self.assertEqual(result["map_data"]["units"], map_data["units"])

    def test_t_junction_vertices_are_shared_before_simplification(self):
        shapes = {"left": box(0, 0, 50, 80), "right_top": box(50, 0, 100, 40), "right_bottom": box(50, 40, 100, 80)}
        preview = diagnose_and_repair(map_from_regions([region(key) for key in shapes]), topology_from_shapes(shapes), smoothing=.75)
        self.assertEqual(preview["conflicts"], [])
        self.assertTrue(bool(coverage_is_valid(list(geometry_shapes(preview["geometry_data"]).values()))))

    def test_narrow_confirmed_sea_channel_and_real_lake_survive_smoothing(self):
        mainland = box(0, 0, 49, 80).difference(box(15, 25, 25, 35))
        otherland = box(51, 0, 100, 80)
        sea = box(0, 0, 100, 80).difference(mainland.union(otherland))
        shapes = {"left": mainland, "right": otherland, "sea": sea}
        map_data = map_from_regions([region("left"), region("right"), region("sea", "sea")])
        preview = diagnose_and_repair(map_data, topology_from_shapes(shapes), smoothing=2)
        result_shapes = geometry_shapes(preview["geometry_data"])
        self.assertEqual(result_shapes["sea"].geom_type, "MultiPolygon")
        self.assertTrue(result_shapes["sea"].contains(Point(50, 40)))
        self.assertTrue(result_shapes["sea"].contains(Point(20, 30)))
        self.assertFalse(result_shapes["left"].covers(Point(20, 30)))
        self.assertEqual(result_shapes["left"].boundary.intersection(result_shapes["right"].boundary).length, 0)

    def test_legacy_self_crossing_polygon_is_repaired_before_union(self):
        topology = build_topology(100, 80, [{"id": "legacy", "polygons": [
            [[[0, 0], [40, 40], [0, 40], [40, 0]]],
            [[[60, 0], [80, 0], [80, 40], [60, 40]]]], "center": [70, 20], "area_pixels": 1600}])
        shape = geometry_shapes(topology)["legacy"]
        self.assertTrue(shape.is_valid)
        self.assertGreater(shape.area, 0)

    def test_tiny_island_part_removal_preserves_region_id_rules_and_sea_gap(self):
        mainland, island = box(5, 5, 35, 65), box(65, 20, 70, 25)
        sea = box(0, 0, 100, 80).difference(mainland.union(island))
        shapes = {"archipelago": mainland.union(island), "sea": sea}
        map_data = map_from_regions([region("archipelago", "coast", sc=True), region("sea", "sea")])
        map_data["start_setup"] = {"archipelago": {"owner": "red", "unit": "army"}}
        topology = topology_from_shapes(shapes)
        topology["objects"]["regions"]["geometries"][0]["properties"]["sc_position"] = {"x": 67, "y": 22}
        preview = diagnose_and_repair(map_data, topology, smoothing=0)
        small_part = min(preview["island_parts"], key=lambda item: item["area_pixels"])
        self.assertEqual(small_part["source_id"], "archipelago")
        self.assertEqual(small_part["part_count"], 2)
        self.assertEqual(small_part["suggested_target_id"], "sea")
        result = apply_operations(preview, [{"action": "remove_part", "source_id": "archipelago",
            "part_index": small_part["part_index"], "target_id": "sea"}])
        result_shapes = geometry_shapes(result["geometry_data"])
        self.assertEqual(result["removed_ids"], [])
        self.assertEqual(result["id_map"], {})
        self.assertEqual(result["map_data"]["regions"], map_data["regions"])
        self.assertEqual(result["map_data"]["start_setup"], map_data["start_setup"])
        self.assertTrue(result_shapes["archipelago"].equals(mainland))
        self.assertTrue(result_shapes["sea"].contains(Point(67, 22)))
        self.assertTrue(result_shapes["sea"].contains(Point(50, 22)))
        self.assertFalse(result_shapes["archipelago"].covers(Point(50, 22)))
        self.assertEqual(result_shapes["archipelago"].union(result_shapes["sea"]).area, 8000)
        geometry = next(item for item in result["geometry_data"]["objects"]["regions"]["geometries"] if item["id"] == "archipelago")
        self.assertNotIn("sc_position", geometry["properties"])
        self.assertTrue(any("tilbakestilt" in warning for warning in result["warnings"]))
        self.assertEqual(len(result["removed_parts"]), 1)

    def test_single_land_part_cannot_be_deleted_with_remove_part(self):
        land = box(40, 30, 60, 50)
        sea = box(0, 0, 100, 80).difference(land)
        preview = diagnose_and_repair(map_from_regions([region("land"), region("sea", "sea")]),
            topology_from_shapes({"land": land, "sea": sea}), smoothing=0)
        with self.assertRaises(GeometryRepairError):
            apply_operations(preview, [{"action": "remove_part", "source_id": "land", "part_index": 0, "target_id": "sea"}])

    def test_small_accidental_overlap_does_not_assign_an_unknown_light_component(self):
        image = np.full((80, 100), 255, dtype=np.uint8)
        cv2.rectangle(image, (43, 33), (57, 47), 0, 4)
        source = cv2.imencode(".png", image)[1].tobytes()
        # A legacy approximate sea hole intrudes slightly into the pale island.
        sea = box(0, 0, 100, 80).difference(box(47, 33, 57, 47))
        preview = diagnose_and_repair(map_from_regions([region("sea", "sea")]),
            topology_from_shapes({"sea": sea}), source, smoothing=0)
        self.assertTrue(preview["unassigned"])
        self.assertFalse(geometry_shapes(preview["geometry_data"])["sea"].covers(Point(51, 40)))

    def test_reanalyze_after_dark_candidate_removed_preserves_sea(self):
        image = np.full((80, 100), 255, dtype=np.uint8)
        cv2.circle(image, (50, 40), 2, 0, 3)
        map_data, topology, source, _ = self._import(image)
        map_data["regions"][0]["terrain"] = "sea"
        preview = diagnose_and_repair(map_data, topology, source, smoothing=0)
        candidate = next(item for item in preview["unassigned"] if item["kind"] == "dark_island")
        sea_id = map_data["regions"][0]["id"]
        removed = apply_operations(preview, [{"action": "remove", "candidate_id": candidate["id"], "target_id": sea_id}])
        reanalyzed = diagnose_and_repair(removed["map_data"], removed["geometry_data"], source, smoothing=0)
        self.assertEqual(reanalyzed["unassigned"], [])
        self.assertEqual(geometry_shapes(reanalyzed["geometry_data"])[sea_id].area, 8000)
        self.assertEqual(len(geometry_shapes(reanalyzed["geometry_data"])[sea_id].interiors), 0)
        self.assertEqual(reanalyzed["geometry_data"]["resolved_candidates"][candidate["id"]]["target_id"], sea_id)

    def test_unresolved_dark_mark_inside_sea_is_still_proposed(self):
        image = np.full((80, 100), 255, dtype=np.uint8)
        cv2.circle(image, (50, 40), 2, 0, 3)
        source = cv2.imencode(".png", image)[1].tobytes()
        topology = topology_from_shapes({"sea": box(0, 0, 100, 80)})
        preview = diagnose_and_repair(map_from_regions([region("sea", "sea")]), topology, source, smoothing=0)
        self.assertTrue(any(candidate["kind"] == "dark_island" for candidate in preview["unassigned"]))

    def test_recovered_dark_island_deleted_later_is_not_reintroduced(self):
        image = np.full((80, 100), 255, dtype=np.uint8)
        cv2.circle(image, (50, 40), 2, 0, 3)
        map_data, topology, source, _ = self._import(image)
        map_data["regions"][0]["terrain"] = "sea"
        preview = diagnose_and_repair(map_data, topology, source, smoothing=0)
        candidate_id = preview["unassigned"][0]["id"]
        recovered = apply_operations(preview, [{"action": "recover", "candidate_id": candidate_id, "terrain": "coast", "name": "Øy"}])
        removed = apply_operations(recovered, [{"action": "remove", "source_id": candidate_id, "target_id": map_data["regions"][0]["id"]}])
        reanalyzed = diagnose_and_repair(removed["map_data"], removed["geometry_data"], source, smoothing=0)
        self.assertEqual(reanalyzed["unassigned"], [])
        self.assertEqual(reanalyzed["diagnostics"]["dark_island_count"], 0)

    def test_dark_island_attached_then_part_removed_is_not_reintroduced(self):
        image = np.full((80, 100), 255, dtype=np.uint8)
        cv2.rectangle(image, (5, 5), (35, 65), 0, 3)
        cv2.circle(image, (75, 40), 2, 0, 3)
        map_data, topology, source, analyzed = self._import(image)
        sea_id = max(analyzed["regions"], key=lambda item: item["area_pixels"])["id"]
        main_id = min(analyzed["regions"], key=lambda item: item["area_pixels"])["id"]
        next(item for item in map_data["regions"] if item["id"] == sea_id)["terrain"] = "sea"
        preview = diagnose_and_repair(map_data, topology, source, smoothing=0)
        candidate_id = next(item["id"] for item in preview["unassigned"] if item["kind"] == "dark_island")
        grouped = apply_operations(preview, [{"action": "recover", "candidate_id": candidate_id, "terrain": "coast", "name": "Øy"},
            {"action": "attach", "source_id": candidate_id, "target_id": main_id, "name_resolution": "target"}])
        part = min(grouped["island_parts"], key=lambda item: item["area_pixels"])
        removed = apply_operations(grouped, [{"action": "remove_part", "source_id": main_id,
            "part_index": part["part_index"], "target_id": sea_id}])
        reanalyzed = diagnose_and_repair(removed["map_data"], removed["geometry_data"], source, smoothing=0)
        self.assertEqual(reanalyzed["unassigned"], [])
        self.assertEqual(reanalyzed["diagnostics"]["dark_island_count"], 0)
        self.assertFalse(geometry_shapes(reanalyzed["geometry_data"])[main_id].covers(Point(75, 40)))
        self.assertTrue(geometry_shapes(reanalyzed["geometry_data"])[sea_id].covers(Point(75, 40)))
