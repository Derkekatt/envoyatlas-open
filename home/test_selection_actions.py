"""Multiple-region edits must preserve coverage and resolve data atomically."""
from copy import deepcopy

from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from shapely import coverage_is_valid
from shapely.geometry import Point, box
from shapely.ops import unary_union

from .geometry_repair import diagnose_and_repair, geometry_shapes, interior_position, shape_to_polygons
from .image_import import build_topology
from .map_symbols import geometry_properties
from .selection_actions import merge_selected


def land(region_id, *, sc=False, override="auto"):
    return {"id": region_id, "name": region_id.title(), "terrain": "land", "supply_center": sc,
            "region_kind": "land", "coast_override": override}


def sea(region_id="sea"):
    return {"id": region_id, "name": "Havet", "terrain": "sea", "supply_center": False,
            "region_kind": "sea", "coast_override": "auto"}


def preview_from_shapes(shapes, regions, *, positions=None, **metadata):
    topology = build_topology(100, 80, [{"id": region_id, "polygons": shape_to_polygons(shape),
        "center": interior_position(shape), "area_pixels": shape.area} for region_id, shape in shapes.items()])
    for geometry in topology["objects"]["regions"]["geometries"]:
        if geometry["id"] in (positions or {}):
            geometry["properties"]["sc_position"] = deepcopy(positions[geometry["id"]])
    map_data = {"id": "selection-test", "version": 7, "regions": regions, "connections": [], **metadata}
    return diagnose_and_repair(map_data, topology, smoothing=0, compute_terrain=True)


def chain_shapes():
    return {"target": box(0, 0, 20, 80), "middle": box(20, 0, 40, 80),
            "far": box(40, 0, 60, 80), "sea": box(60, 0, 100, 80)}


def operation(**changes):
    return {"action": "merge_many", "source_ids": ["far", "middle"], "target_id": "target",
            "name_resolution": "target", "sc_resolution": "none", "coast_resolution": "auto", **changes}


class SelectionActionTests(SimpleTestCase):
    def test_reversed_source_order_merges_a_connected_chain_with_exact_coverage(self):
        preview = preview_from_shapes(chain_shapes(), [land("target"), land("middle"), land("far"), sea()])
        before = deepcopy(preview)
        result = merge_selected(preview, operation())
        shapes = geometry_shapes(result["geometry_data"])

        self.assertEqual(result["conflicts"], [])
        self.assertEqual(set(shapes), {"target", "sea"})
        self.assertEqual(result["removed_ids"], ["middle", "far"])
        self.assertEqual(result["id_map"], {"middle": "target", "far": "target"})
        self.assertTrue(shapes["target"].equals(box(0, 0, 60, 80)))
        self.assertFalse(shapes["target"].boundary.covers(Point(20, 40)))
        self.assertFalse(shapes["target"].boundary.covers(Point(40, 40)))
        self.assertEqual(shapes["target"].intersection(shapes["sea"]).area, 0)
        self.assertTrue(coverage_is_valid(list(shapes.values())))
        self.assertTrue(unary_union(list(shapes.values())).equals(box(0, 0, 100, 80)))
        self.assertEqual(next(region for region in result["map_data"]["regions"] if region["id"] == "target")["terrain"], "coast")
        self.assertEqual(preview, before)

    def test_a_late_metadata_conflict_rolls_back_the_whole_selection(self):
        target, middle, far = land("target"), land("middle"), land("far")
        target["owner"] = middle["owner"] = "red"
        far["owner"] = "blue"
        preview = preview_from_shapes(chain_shapes(), [target, middle, far, sea()])
        before = deepcopy(preview)
        result = merge_selected(preview, operation())

        self.assertTrue(any(conflict["kind"] == "metadata_collision" for conflict in result["conflicts"]))
        # The middle region could merge, but it must survive the later failure.
        expected = deepcopy(before)
        expected["conflicts"] = result["conflicts"]
        self.assertEqual(result, expected)
        self.assertEqual(result["removed_ids"], [])
        self.assertEqual(preview, before)

    def test_attach_preserves_sea_between_three_parts_and_a_real_sea_hole(self):
        main = box(5, 5, 35, 65).difference(box(12, 15, 20, 25))
        first, second = box(55, 20, 65, 30), box(80, 45, 90, 55)
        ocean = box(0, 0, 100, 80).difference(main.union(first).union(second))
        preview = preview_from_shapes({"target": main, "middle": first, "far": second, "sea": ocean},
            [land("target"), land("middle"), land("far"), sea()])
        result = merge_selected(preview, operation(action="attach_many"))
        shapes = geometry_shapes(result["geometry_data"])

        self.assertEqual(result["conflicts"], [])
        self.assertEqual(shapes["target"].geom_type, "MultiPolygon")
        self.assertEqual(len(shapes["target"].geoms), 3)
        self.assertTrue(shapes["target"].equals(main.union(first).union(second)))
        self.assertTrue(shapes["sea"].equals(ocean))
        for point in (Point(45, 25), Point(16, 20), Point(75, 50)):
            self.assertFalse(shapes["target"].covers(point))
            self.assertTrue(shapes["sea"].covers(point))
        self.assertTrue(coverage_is_valid(list(shapes.values())))
        self.assertEqual(result["unassigned"], [])

    def test_early_conflict_stops_before_a_later_source_loses_its_shared_border(self):
        target, middle, far = land("target"), land("middle"), land("far")
        target["owner"], middle["owner"] = "red", "blue"
        preview = preview_from_shapes(chain_shapes(), [target, middle, far, sea()])
        result = merge_selected(preview, operation())
        self.assertEqual([item["kind"] for item in result["conflicts"]], ["metadata_collision"])
        expected = deepcopy(preview)
        expected["conflicts"] = result["conflicts"]
        self.assertEqual(result, expected)

    def test_merge_rejects_separate_parts_and_corner_contact(self):
        for source in (box(65, 20, 80, 35), box(35, 65, 50, 75)):
            with self.subTest(source=source.wkt):
                target = box(5, 5, 35, 65)
                ocean = box(0, 0, 100, 80).difference(target.union(source))
                preview = preview_from_shapes({"target": target, "middle": source, "sea": ocean},
                    [land("target"), land("middle"), sea()])
                before = deepcopy(preview)
                with self.assertRaisesRegex(ValueError, "henger ikke sammen gjennom felles grenser"):
                    merge_selected(preview, operation(source_ids=["middle"]))
                self.assertEqual(preview, before)

    def test_coast_override_conflict_requires_resolution_and_preserves_original_choices(self):
        preview = preview_from_shapes(chain_shapes(), [land("target", override="inland"),
            land("middle"), land("far", override="coast"), sea()])
        before = deepcopy(preview)
        unresolved = operation()
        unresolved.pop("coast_resolution")
        with self.assertRaisesRegex(ValueError, "ulike kystoverstyringer"):
            merge_selected(preview, unresolved)
        for resolution, expected_override, expected_terrain in (
            ("target", "inland", "land"), ("region:far", "coast", "coast"), ("auto", "auto", "coast")):
            with self.subTest(resolution=resolution):
                result = merge_selected(preview, operation(coast_resolution=resolution))
                target = next(region for region in result["map_data"]["regions"] if region["id"] == "target")
                self.assertEqual(result["conflicts"], [])
                self.assertEqual((target["coast_override"], target["terrain"]), (expected_override, expected_terrain))
                originals = {region["id"]: region for region in before["map_data"]["regions"]}
                for snapshot in result["removed_region_data"]:
                    self.assertEqual(snapshot, originals[snapshot["id"]])
        self.assertEqual(preview, before)

    def test_explicit_source_sc_choice_keeps_one_sc_and_its_original_map_position(self):
        preview = preview_from_shapes(chain_shapes(), [land("target", sc=True), land("middle"),
            land("far", sc=True), sea()], positions={"target": {"x": 10, "y": 40}, "far": {"x": 50, "y": 30}})
        before = deepcopy(preview)
        unresolved = operation()
        unresolved.pop("sc_resolution")
        with self.assertRaisesRegex(ValueError, "hvilket SC"):
            merge_selected(preview, unresolved)
        result = merge_selected(preview, operation(sc_resolution="region:far", name_resolution="custom", resolved_name="  Samlet land  "))

        self.assertEqual(result["conflicts"], [])
        centers = [region for region in result["map_data"]["regions"] if region["supply_center"]]
        self.assertEqual([region["id"] for region in centers], ["target"])
        self.assertEqual(centers[0]["name"], "Samlet land")
        self.assertEqual(geometry_properties(result["geometry_data"], "target")["sc_position"], {"x": 50, "y": 30})
        self.assertTrue(geometry_shapes(result["geometry_data"])["target"].covers(Point(50, 30)))
        self.assertEqual(preview, before)

    def test_nested_references_are_rewritten_and_removed_metadata_snapshots_stay_original(self):
        target, middle, far, ocean = land("target"), land("middle"), land("far"), sea()
        middle["owner"] = "red"
        far["notes"] = {"home": "far", "neighbor": "middle"}
        ocean["custom_neighbor"] = "far"
        preview = preview_from_shapes(chain_shapes(), [target, middle, far, ocean],
            start_setup={"far": {"owner": "red"}}, units=[{"region": "far", "owner": "red"}],
            connections=[{"from": "far", "to": "sea", "modes": ["fleet"]}])
        before = deepcopy(preview)
        result = merge_selected(preview, operation())
        retained = {region["id"]: region for region in result["map_data"]["regions"]}

        self.assertEqual(result["conflicts"], [])
        self.assertEqual(result["map_data"]["start_setup"], {"target": {"owner": "red"}})
        self.assertEqual(result["map_data"]["units"], [{"region": "target", "owner": "red"}])
        self.assertEqual(retained["target"]["owner"], "red")
        self.assertEqual(retained["target"]["notes"], {"home": "target", "neighbor": "target"})
        self.assertEqual(retained["sea"]["custom_neighbor"], "target")
        for connection in result["map_data"]["connections"]:
            self.assertTrue({connection["from"], connection["to"]} <= {"target", "sea"})
            self.assertNotEqual(connection["from"], connection["to"])
        originals = {region["id"]: region for region in before["map_data"]["regions"]}
        self.assertEqual(result["removed_region_data"], [originals["middle"], originals["far"]])
        self.assertEqual(preview, before)
