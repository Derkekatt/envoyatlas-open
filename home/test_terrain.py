"""Geographic coast rules preserve choices without guessing over sea gaps."""
from copy import deepcopy
import json
from unittest.mock import patch

from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from shapely.geometry import MultiPolygon, box

from .image_import import build_topology
from .map_symbols import geometry_analysis
from .terrain import _shared_neighbors, analyze_geographic_neighbors, recompute_terrain, region_settings


def topology_from_shapes(shapes):
    regions = []
    for region_id, shape in shapes.items():
        parts = list(shape.geoms) if shape.geom_type == "MultiPolygon" else [shape]
        polygons = [[list(part.exterior.coords)] + [list(ring.coords) for ring in part.interiors] for part in parts]
        center = shape.representative_point()
        regions.append({"id": region_id, "polygons": polygons, "center": [center.x, center.y], "area_pixels": shape.area})
    return build_topology(100, 100, regions)


def map_from_shapes(shapes, sea_ids=()):
    return {"id": "stable-map-id", "version": 3, "regions": [
        {"id": region_id, "name": region_id.title(), "terrain": "sea" if region_id in sea_ids else "land", "supply_center": False}
        for region_id in shapes
    ], "connections": []}


def by_id(map_data):
    return {region["id"]: region for region in map_data["regions"]}


class AutomaticCoastTests(SimpleTestCase):
    def setUp(self):
        _shared_neighbors.cache_clear()

    def test_shared_line_gives_coast_but_corner_and_nearby_sea_do_not(self):
        shapes = {"coastal": box(0, 0, 10, 10), "corner": box(20, 20, 30, 30),
                  "nearby": box(11, 0, 21, 9), "sea": box(0, 10, 20, 20)}
        result = by_id(recompute_terrain(map_from_shapes(shapes, {"sea"}), topology_from_shapes(shapes)))
        self.assertEqual(result["coastal"]["terrain"], "coast")
        self.assertEqual(result["corner"]["terrain"], "land")
        self.assertEqual(result["nearby"]["terrain"], "land")
        self.assertEqual(result["sea"]["terrain"], "sea")

    def test_rule_graph_connections_are_not_geographic_neighbors(self):
        shapes = {"land": box(0, 0, 10, 10), "sea": box(50, 50, 70, 70)}
        data = map_from_shapes(shapes, {"sea"})
        data["connections"] = [{"from": "land", "to": "sea", "modes": ["fleet"]}]
        result = recompute_terrain(data, topology_from_shapes(shapes))
        self.assertEqual(by_id(result)["land"]["terrain"], "land")
        self.assertEqual(result["connections"], data["connections"])

    def test_unrepaired_import_gap_is_not_guessed_across(self):
        shapes = {"land": box(0, 0, 49, 100), "sea": box(51, 0, 100, 100)}
        data = map_from_shapes(shapes, {"sea"})
        result = recompute_terrain(data, topology_from_shapes(shapes))
        self.assertEqual(by_id(result)["land"]["terrain"], "land")
        self.assertEqual(analyze_geographic_neighbors(topology_from_shapes(shapes)), {"land": set(), "sea": set()})
        # Step 2 repairs the line gap into an explicit shared boundary first.
        shapes = {"land": box(0, 0, 50, 100), "sea": box(50, 0, 100, 100)}
        repaired = recompute_terrain(result, topology_from_shapes(shapes))
        self.assertEqual(by_id(repaired)["land"]["terrain"], "coast")

    def test_second_land_part_touching_sea_makes_whole_region_coastal(self):
        shapes = {"multipart": MultiPolygon([box(0, 0, 10, 10), box(40, 40, 50, 50)]),
                  "sea": box(40, 40, 70, 70).difference(box(40, 40, 50, 50))}
        geometry = topology_from_shapes(shapes)
        before = deepcopy(geometry)
        result = recompute_terrain(map_from_shapes(shapes, {"sea"}), geometry)
        self.assertEqual(by_id(result)["multipart"]["terrain"], "coast")
        self.assertEqual(geometry, before)

    def test_lake_hole_counts_only_when_an_actual_region_is_marked_sea(self):
        lake = box(30, 30, 60, 60)
        mainland = box(0, 0, 100, 100).difference(lake)
        unassigned = {"mainland": mainland}
        result = recompute_terrain(map_from_shapes(unassigned), topology_from_shapes(unassigned))
        self.assertEqual(by_id(result)["mainland"]["terrain"], "land")
        shapes = {"mainland": mainland, "lake": lake}
        result = recompute_terrain(map_from_shapes(shapes, {"lake"}), topology_from_shapes(shapes))
        self.assertEqual(by_id(result)["mainland"]["terrain"], "coast")
        self.assertEqual(by_id(result)["lake"]["terrain"], "sea")

    def test_island_and_sea_hole_share_the_exact_boundary(self):
        island = box(30, 30, 40, 40)
        shapes = {"island": island, "sea": box(0, 0, 100, 100).difference(island)}
        neighbors = analyze_geographic_neighbors(topology_from_shapes(shapes))
        self.assertEqual(neighbors, {"island": {"sea"}, "sea": {"island"}})
        result = by_id(recompute_terrain(map_from_shapes(shapes, {"sea"}), topology_from_shapes(shapes)))
        self.assertEqual(result["island"]["terrain"], "coast")

    def test_overrides_survive_json_reload_and_geometry_changes(self):
        shapes = {"inland": box(0, 0, 10, 10), "forced": box(30, 0, 40, 10), "sea": box(0, 10, 10, 20)}
        data = map_from_shapes(shapes, {"sea"})
        by_id(data)["inland"]["coast_override"] = "inland"
        by_id(data)["forced"]["coast_override"] = "coast"
        first = recompute_terrain(data, topology_from_shapes(shapes))
        self.assertEqual(by_id(first)["inland"]["terrain"], "land")
        self.assertEqual(by_id(first)["forced"]["terrain"], "coast")
        shapes["sea"] = box(30, 10, 40, 20)
        reloaded = json.loads(json.dumps(first))
        second = recompute_terrain(reloaded, topology_from_shapes(shapes))
        self.assertEqual(by_id(second)["inland"]["coast_override"], "inland")
        self.assertEqual(by_id(second)["forced"]["coast_override"], "coast")
        self.assertEqual(by_id(second)["inland"]["terrain"], "land")
        self.assertEqual(by_id(second)["forced"]["terrain"], "coast")

    def test_automatic_status_is_recomputed_after_sea_and_geometry_changes(self):
        shapes = {"land": box(0, 0, 10, 10), "neighbor": box(0, 10, 10, 20)}
        geometry = topology_from_shapes(shapes)
        data = recompute_terrain(map_from_shapes(shapes, {"neighbor"}), geometry)
        self.assertEqual(by_id(data)["land"]["terrain"], "coast")
        by_id(data)["neighbor"]["region_kind"] = "land"
        data = recompute_terrain(data, geometry)
        self.assertEqual(by_id(data)["land"]["terrain"], "land")
        by_id(data)["neighbor"]["region_kind"] = "sea"
        shapes["neighbor"] = box(0, 30, 10, 40)
        data = recompute_terrain(data, topology_from_shapes(shapes))
        self.assertEqual(by_id(data)["land"]["terrain"], "land")

    def test_sea_stays_sea_but_preserves_override_for_switch_back_to_land(self):
        shapes = {"region": box(0, 0, 10, 10)}
        data = map_from_shapes(shapes)
        by_id(data)["region"].update(region_kind="sea", coast_override="inland", supply_center=True)
        result = recompute_terrain(data, topology_from_shapes(shapes))
        self.assertEqual(by_id(result)["region"]["terrain"], "sea")
        self.assertFalse(by_id(result)["region"]["supply_center"])
        self.assertEqual(by_id(result)["region"]["coast_override"], "inland")
        by_id(result)["region"]["region_kind"] = "land"
        result = recompute_terrain(result, topology_from_shapes(shapes))
        self.assertEqual(by_id(result)["region"]["coast_override"], "inland")
        self.assertEqual(by_id(result)["region"]["terrain"], "land")

    def test_legacy_coast_is_preserved_as_manual_override(self):
        shapes = {"legacy": box(0, 0, 10, 10)}
        data = map_from_shapes(shapes)
        by_id(data)["legacy"]["terrain"] = "coast"
        result = by_id(recompute_terrain(data, topology_from_shapes(shapes)))
        self.assertEqual((result["legacy"]["coast_override"], result["legacy"]["terrain"]), ("coast", "coast"))
        auto = by_id(recompute_terrain(data, topology_from_shapes(shapes), initialize_legacy=False))
        self.assertEqual((auto["legacy"]["coast_override"], auto["legacy"]["terrain"]), ("auto", "land"))

    def test_reading_legacy_choices_does_not_update_region(self):
        legacy = {"id": "old-id", "terrain": "coast", "name": "My coast"}
        before = deepcopy(legacy)
        self.assertEqual(region_settings(legacy), ("land", "coast"))
        self.assertEqual(legacy, before)

    def test_all_existing_metadata_ids_and_input_are_preserved(self):
        shapes = {"land": box(0, 0, 10, 10), "sea": box(0, 10, 10, 20)}
        data = map_from_shapes(shapes, {"sea"})
        by_id(data)["land"].update(supply_center=True, nation="red", fleet_coasts=["north", "south"], owner="mine")
        data["start_setup"] = {"units": [{"region_id": "land", "type": "army"}]}
        before = deepcopy(data)
        result = recompute_terrain(data, topology_from_shapes(shapes))
        self.assertEqual(data, before)
        self.assertEqual(result["id"], data["id"])
        self.assertEqual(result["version"], 3)
        self.assertEqual(result["start_setup"], data["start_setup"])
        result["start_setup"]["units"][0]["type"] = "fleet"
        self.assertEqual(data["start_setup"]["units"][0]["type"], "army")
        for field in ("id", "name", "supply_center", "nation", "fleet_coasts", "owner"):
            self.assertEqual(by_id(result)["land"][field], by_id(data)["land"][field])

    def test_passed_analysis_and_repeated_terrain_edits_reuse_geometry_work(self):
        shapes = {"land": box(0, 0, 10, 10), "sea": box(0, 10, 10, 20)}
        topology = topology_from_shapes(shapes)
        analysis = geometry_analysis(topology)
        with patch("home.terrain.geometry_analysis") as decode:
            first = recompute_terrain(map_from_shapes(shapes, {"sea"}), topology, analysis=analysis)
            by_id(first)["land"]["coast_override"] = "inland"
            second = recompute_terrain(first, topology, analysis=analysis)
            decode.assert_not_called()
            self.assertEqual(by_id(second)["land"]["terrain"], "land")
        cache = _shared_neighbors.cache_info()
        self.assertEqual((cache.misses, cache.hits), (1, 1))
        neighbors = analyze_geographic_neighbors(topology, analysis=analysis)
        neighbors["land"].clear()
        self.assertEqual(analyze_geographic_neighbors(topology, analysis=analysis)["land"], {"sea"})

    def test_invalid_choices_are_rejected_without_touching_input(self):
        shapes = {"land": box(0, 0, 10, 10)}
        data = map_from_shapes(shapes)
        by_id(data)["land"]["coast_override"] = "guess"
        before = deepcopy(data)
        with self.assertRaisesMessage(ValueError, "Tving kyst"):
            recompute_terrain(data, topology_from_shapes(shapes))
        self.assertEqual(data, before)
        by_id(data)["land"].update(coast_override="auto", region_kind="unknown")
        with self.assertRaisesMessage(ValueError, "land eller sjø"):
            recompute_terrain(data, topology_from_shapes(shapes))
