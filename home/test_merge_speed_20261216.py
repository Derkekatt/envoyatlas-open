"""Merging regions in step 2 only measures the map around the merge.

The local result must be the same as measuring the whole map again: the same
map data, suggestions, diagnostics, unassigned areas and shapes. Only the
point where an unchanged outline starts may differ.
"""
from copy import deepcopy
from unittest import mock

from django.utils import translation
from shapely import normalize
from shapely.geometry import box

from . import geometry_repair, unassigned_actions
from .geometry_repair import apply_operations, geometry_shapes, polygons_to_shape
from .map_symbols import geometry_analysis, json_copy
from .selection_actions import _selected_neighbors, merge_selected
from .terrain import analyze_geographic_neighbors
from .test_selection_actions import land, preview_from_shapes, sea
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase


def grid(*, hole=False):
    """Four columns of land and one of sea, 20 x 20 each; optionally one hole."""
    shapes, regions = {}, []
    for column in range(5):
        for row in range(4):
            if hole and (column, row) == (2, 2):
                continue
            region_id = f"r{column}{row}"
            shapes[region_id] = box(column * 20, row * 20, column * 20 + 20, row * 20 + 20)
            regions.append(sea(region_id) if column == 4 else land(region_id))
    return shapes, regions


def merge(target, *sources):
    return {"action": "merge_many", "target_id": target, "source_ids": list(sources),
            "name_resolution": "target", "sc_resolution": "target", "coast_resolution": "auto"}


def full_copy(preview):
    copy = json_copy(preview)
    copy.pop("coverage_noded", None)
    return copy


def same_outline(first, second):
    return normalize(first).equals_exact(normalize(second), 0)


class MergeSpeedTests(SimpleTestCase):
    def assertEquivalent(self, local, full):
        for key in set(local) | set(full):
            if key not in {"geometry_data", "island_parts", "unassigned"}:
                self.assertEqual(local.get(key), full.get(key), key)
        local_geometry, full_geometry = local["geometry_data"], full["geometry_data"]
        for key in set(local_geometry) | set(full_geometry):
            if key not in {"arcs", "objects", "shared_border_path", "unassigned"}:
                self.assertEqual(local_geometry.get(key), full_geometry.get(key), key)
        for local_list, full_list in ((local["unassigned"], full["unassigned"]), (local_geometry["unassigned"], full_geometry["unassigned"])):
            self.assertEqual([{key: value for key, value in item.items() if key not in {"path", "polygons"}} for item in local_list],
                             [{key: value for key, value in item.items() if key not in {"path", "polygons"}} for item in full_list])
            for first, second in zip(local_list, full_list):
                self.assertTrue(same_outline(polygons_to_shape(first["polygons"]), polygons_to_shape(second["polygons"])))
        local_items = local_geometry["objects"]["regions"]["geometries"]
        full_items = full_geometry["objects"]["regions"]["geometries"]
        self.assertEqual([item["id"] for item in local_items], [item["id"] for item in full_items])
        self.assertEqual([item["properties"] for item in local_items], [item["properties"] for item in full_items])
        local_shapes, full_shapes = geometry_shapes(local_geometry), geometry_shapes(full_geometry)
        for region_id, shape in full_shapes.items():
            self.assertTrue(same_outline(local_shapes[region_id], shape), region_id)
        self.assertEqual([item["id"] for item in local["island_parts"]], [item["id"] for item in full["island_parts"]])
        for first, second in zip(local["island_parts"], full["island_parts"]):
            self.assertEqual({key: value for key, value in first.items() if key not in {"path", "polygons"}},
                             {key: value for key, value in second.items() if key not in {"path", "polygons"}})
            self.assertTrue(same_outline(polygons_to_shape(first["polygons"]), polygons_to_shape(second["polygons"])))

    def test_a_new_copy_is_one_noded_coverage(self):
        shapes, regions = grid()
        self.assertIs(preview_from_shapes(shapes, regions)["coverage_noded"], True)

    def test_a_merge_measures_only_the_regions_around_it(self):
        shapes, regions = grid()
        preview = preview_from_shapes(shapes, regions)
        before = deepcopy(preview)
        calls = []
        original = unassigned_actions._enclosing_target
        def counted(part, available, area):
            calls.append(part.bounds)
            return original(part, available, area)
        with mock.patch.object(unassigned_actions, "_enclosing_target", counted):
            local = merge_selected(preview, merge("r00", "r10"))
            local_calls = len(calls)
            calls.clear()
            full = merge_selected(full_copy(preview), merge("r00", "r10"))
            full_calls = len(calls)
        self.assertEqual(preview, before)
        self.assertEqual(local["conflicts"], [])
        self.assertIs(local["coverage_noded"], True)
        self.assertEquivalent(local, full)
        # 19 regions are left; only the merged one and those whose box meets it
        # or the removed one are measured again.
        self.assertEqual(full_calls, 19)
        self.assertLess(local_calls, 10)
        far = [item for item in before["island_parts"] if item["source_id"] in {"r33", "r43", "r32"}]
        self.assertEqual(far, [item for item in local["island_parts"] if item["source_id"] in {"r33", "r43", "r32"}])
        self.assertTrue(geometry_shapes(local["geometry_data"])["r00"].equals(box(0, 0, 40, 20)))

    def test_several_merges_in_a_row_stay_equal_to_the_full_calculation(self):
        shapes, regions = grid(hole=True)
        local = preview_from_shapes(shapes, regions)
        self.assertTrue(local["unassigned"])
        self.assertIs(local["coverage_noded"], True)
        for step in (merge("r00", "r10"), merge("r21", "r31", "r11"), merge("r40", "r41"), merge("r12", "r13", "r23")):
            full = merge_selected(full_copy(local), step)
            local = merge_selected(local, step)
            self.assertEqual(local["conflicts"], [])
            self.assertEquivalent(local, full)
        # The last merge touches the hole; it stays one unassigned area.
        self.assertEqual(len(local["unassigned"]), 1)
        self.assertEqual(local["diagnostics"]["region_count_after"], 13)

    def test_removing_an_island_into_the_sea_matches_the_full_calculation(self):
        shapes = {"sea": box(60, 0, 100, 80).difference(box(70, 30, 80, 40)), "island": box(70, 30, 80, 40)}
        for column in range(3):
            shapes[f"west{column}"] = box(column * 20, 0, column * 20 + 20, 80)
        regions = [sea("sea"), land("island"), *[land(f"west{column}") for column in range(3)]]
        preview = preview_from_shapes(shapes, regions)
        self.assertIs(preview["coverage_noded"], True)
        step = [{"action": "remove", "source_id": "island", "target_id": "sea"}]
        full = apply_operations(full_copy(preview), step)
        with mock.patch.object(geometry_repair, "_node_around", wraps=geometry_repair._node_around) as around:
            local = apply_operations(preview, step)
        self.assertTrue(around.called)
        self.assertEqual(local["conflicts"], [])
        self.assertNotIn("island", geometry_shapes(local["geometry_data"]))
        self.assertTrue(geometry_shapes(local["geometry_data"])["sea"].equals(box(60, 0, 100, 80)))
        self.assertEquivalent(local, full)

    def test_other_tools_and_uncertain_copies_measure_the_whole_map(self):
        shapes, regions = grid(hole=True)
        preview = preview_from_shapes(shapes, regions)
        candidate = preview["unassigned"][0]["id"]
        with mock.patch("home.geometry_repair._node_around", side_effect=AssertionError("local")):
            recovered = apply_operations(preview, [{"action": "recover", "candidate_id": candidate, "terrain": "land", "name": "Ny"}])
            uncertain = dict(json_copy(preview), coverage_noded=False)
            merged = merge_selected(uncertain, merge("r00", "r10"))
            old = full_copy(preview)
            older = merge_selected(old, merge("r00", "r10"))
        self.assertEqual(recovered["conflicts"], [])
        self.assertIs(recovered["coverage_noded"], True)
        self.assertIs(merged["coverage_noded"], True)
        # A draft saved before this change gets the flag after its first edit.
        self.assertIs(older["coverage_noded"], True)

    def test_a_copy_that_is_not_one_clean_coverage_is_not_marked(self):
        shapes, regions = grid()
        shapes["r00"] = box(0, 0, 25, 20)
        preview = preview_from_shapes(shapes, regions)
        self.assertIs(preview["coverage_noded"], False)
        # As in step 2, where each edit starts without the old conflicts.
        preview["conflicts"] = []
        with mock.patch("home.geometry_repair._node_around", side_effect=AssertionError("local")):
            result = merge_selected(preview, merge("r01", "r02"))
        self.assertEqual(result["conflicts"], [])
        self.assertNotIn("r02", geometry_shapes(result["geometry_data"]))
        self.assertIs(result["coverage_noded"], False)

    def test_kept_part_names_follow_the_current_language(self):
        shapes, regions = grid()
        preview = preview_from_shapes(shapes, regions)
        with translation.override("en-gb"):
            result = merge_selected(preview, merge("r00", "r10"))
        far = next(item for item in result["island_parts"] if item["source_id"] == "r33")
        self.assertEqual(far["name"], "R33 – part 1")

    def test_the_merge_order_uses_the_same_borders_as_the_whole_map(self):
        shapes, regions = grid()
        analysis = geometry_analysis(preview_from_shapes(shapes, regions)["geometry_data"])
        selected = ["r00", "r11", "r10", "r33", "r43"]
        whole = analyze_geographic_neighbors({}, analysis=analysis)
        expected = {region_id: whole.get(region_id, set()) & set(selected) for region_id in selected}
        self.assertEqual(_selected_neighbors(analysis.shapes, selected), expected)
        # Corner contact is not a border.
        self.assertEqual(expected["r11"], {"r10"})
        self.assertEqual(expected["r33"], {"r43"})
