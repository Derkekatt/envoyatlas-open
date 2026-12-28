"""Completion checks preserve map edits and reuse direct-movement semantics."""
from copy import deepcopy
from unittest.mock import patch

from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from shapely.geometry import MultiPolygon, Polygon, box

from .connections import map_connection_context, set_connection_override, set_region_coasts
from .godip_export import export_map
from .image_import import polygons_to_svg_path
from .map_symbols import geometry_analysis
from .map_validation import prepare_completion, validation_report
from .test_connections import board, edges
from .test_terrain import topology_from_shapes


def codes(report, category="errors"):
    return {issue["code"] for issue in report[category]}


def island_map():
    islands = MultiPolygon([box(10, 10, 20, 20), box(60, 60, 70, 70)])
    shapes = {"islands": islands, "sea": box(0, 0, 100, 100).difference(islands)}
    data, geometry = board(shapes, {"sea"}), topology_from_shapes(shapes)
    data["regions"][0].update(name="Øygruppen", supply_center=True, region_kind="land", coast_override="auto")
    geometry["objects"]["regions"]["geometries"][0]["properties"]["sc_position"] = {"x": 15, "y": 15}
    return data, geometry


class MapCompletionValidationTests(SimpleTestCase):
    def test_single_isolated_land_without_sc_nations_or_units_can_finish(self):
        data = board({"only": box(0, 0, 100, 100)}, inland_ids={"only"})
        geometry = topology_from_shapes({"only": box(0, 0, 100, 100)})
        report = validation_report(data, geometry)
        self.assertTrue(report["valid"], report)
        self.assertEqual(report["errors"], [])
        self.assertIn("isolated_movement", codes(report, "warnings"))
        self.assertNotIn("nations", data)

    def test_auto_coasts_for_islands_preserve_all_geometry_terrain_names_sc_and_metadata(self):
        data, geometry = island_map()
        data["custom"] = {"keep": "original"}
        before_data, before_geometry = deepcopy(data), deepcopy(geometry)
        result = prepare_completion(data, geometry)
        self.assertTrue(result["report"]["valid"], result["report"])
        self.assertEqual(data, before_data)
        self.assertEqual(geometry, before_geometry)
        self.assertEqual(len(result["coast_proposals"]), 1)
        prepared = result["map_data"]
        self.assertEqual(prepared["regions"][0].get("coasts", []), [])
        self.assertEqual(prepared["regions"][0], data["regions"][0])
        self.assertEqual(prepared["custom"], data["custom"])
        self.assertEqual(edges(prepared, "fleet"), {frozenset({"islands", "sea"})})
        self.assertFalse(edges(prepared, "army"))
        self.assertTrue(validation_report(prepared, geometry)["valid"])
        self.assertEqual(export_map(prepared)["regions"][0].get("coasts", []), [])

    def test_existing_named_coasts_without_mapping_are_ambiguous_and_unchanged(self):
        data, geometry = island_map()
        data["regions"][0]["coasts"] = ["north", "south"]
        result = prepare_completion(data, geometry)
        self.assertFalse(result["report"]["valid"])
        self.assertIn("unassigned_coast_component", codes(result["report"]))
        self.assertEqual(result["coast_proposals"], [])
        self.assertEqual(result["map_data"]["regions"][0]["coasts"], ["north", "south"])
        self.assertTrue(any("Øygruppen" in issue["message"] and issue["region_ids"] == ["islands"] for issue in result["report"]["errors"]))

    def test_existing_named_reference_prevents_guessing_new_coast_ids(self):
        data, geometry = island_map()
        data["connections"] = [{"from": "islands/north", "to": "sea", "modes": ["fleet"]}]
        result = prepare_completion(data, geometry)
        self.assertFalse(result["report"]["valid"])
        self.assertIn("invalid_authored_connection", codes(result["report"]))
        self.assertEqual(result["coast_proposals"], [])
        self.assertEqual(result["map_data"]["connection_state"]["authored_connections"], data["connections"])

    def test_existing_single_named_coast_maps_its_only_component_without_renaming(self):
        shapes = {"land": box(0, 0, 50, 100), "sea": box(50, 0, 100, 100)}
        data, geometry = board(shapes, {"sea"}), topology_from_shapes(shapes)
        data["regions"][0]["coasts"] = ["east"]
        result = prepare_completion(data, geometry)
        self.assertTrue(result["report"]["valid"], result["report"])
        self.assertEqual(result["coast_proposals"][0]["coasts"], ["east"])
        self.assertEqual(edges(result["map_data"], "fleet"), {frozenset({"land/east", "sea"})})

    def test_manual_coast_mapping_and_removed_movement_survive_completion(self):
        data, geometry = island_map()
        components = map_connection_context(data, geometry)["regions"][0]["coast_components"]
        assignments = {item["id"]: name for item, name in zip(components, ["north", "south"])}
        data = set_region_coasts(data, geometry, "islands", ["north", "south"], assignments)
        data = set_connection_override(data, geometry, "islands/north", "sea", "fleet", "remove")
        result = prepare_completion(data, geometry)
        self.assertTrue(result["report"]["valid"], result["report"])
        self.assertEqual(result["coast_proposals"], [])
        self.assertEqual(result["map_data"]["connection_state"]["coast_assignments"], data["connection_state"]["coast_assignments"])
        self.assertEqual(result["map_data"]["connection_state"]["overrides"], data["connection_state"]["overrides"])
        self.assertNotIn(frozenset({"islands/north", "sea"}), edges(result["map_data"], "fleet"))

    def test_stale_manual_component_mapping_is_reported_without_replacement(self):
        data, geometry = island_map()
        data["regions"][0]["coasts"] = ["north", "south"]
        data["connection_state"] = {"coast_assignments": {"islands": {"old-component": "north"}}}
        result = prepare_completion(data, geometry)
        self.assertIn("stale_coast_components", codes(result["report"]))
        self.assertEqual(result["map_data"]["connection_state"]["coast_assignments"], data["connection_state"]["coast_assignments"])
        self.assertEqual(result["coast_proposals"], [])

    def test_overlap_has_both_names_ids_and_precise_problem_path(self):
        shapes = {"a": box(0, 0, 60, 100), "b": box(50, 0, 100, 100)}
        report = validation_report(board(shapes, inland_ids=shapes), topology_from_shapes(shapes))
        overlap = next(issue for issue in report["errors"] if issue["code"] == "overlap")
        self.assertEqual(overlap["region_ids"], ["a", "b"])
        self.assertIn("A og B", overlap["message"])
        self.assertTrue(overlap["path"].startswith("M"))
        self.assertFalse(report["valid"])

    def test_real_gap_and_unassigned_shapes_are_marked_instead_of_hidden(self):
        shapes = {"land": box(0, 0, 49, 100), "sea": box(51, 0, 100, 100)}
        data, geometry = board(shapes, {"sea"}), topology_from_shapes(shapes)
        report = validation_report(data, geometry)
        gap = next(issue for issue in report["errors"] if issue["code"] == "coverage_gap")
        self.assertTrue(gap["path"])
        shapes["unknown"] = box(49, 0, 51, 100)
        geometry = topology_from_shapes(shapes)
        geometry["unassigned"] = [{"id": "unknown", "name": "Ukjent stripe"}]
        report = validation_report(data, geometry)
        self.assertNotIn("coverage_gap", codes(report))
        unknown = next(issue for issue in report["errors"] if issue["code"] == "unassigned_area")
        self.assertEqual(unknown["region_ids"], ["unknown"])
        self.assertIn("Ukjent stripe", unknown["message"])
        self.assertTrue(unknown["path"])

    def test_invalid_raw_geometry_is_not_approved_by_display_make_valid(self):
        shapes = {"broken": Polygon([(0, 0), (100, 100), (0, 100), (100, 0), (0, 0)])}
        geometry = topology_from_shapes(shapes)
        report = validation_report(board(shapes, inland_ids=shapes), geometry)
        self.assertIn("invalid_geometry", codes(report))
        self.assertFalse(report["valid"])

    def test_candidate_stored_only_as_unassigned_polygons_has_original_diagnostic_path(self):
        shapes = {"land": box(0, 0, 40, 100), "sea": box(60, 0, 100, 100)}
        data, geometry = board(shapes, {"sea"}), topology_from_shapes(shapes)
        polygons = [[[[40, 0], [60, 0], [60, 100], [40, 100], [40, 0]],
                     [[45, 20], [55, 20], [55, 30], [45, 30], [45, 20]]]]
        geometry["unassigned"] = [{"id": "candidate-only", "name": "Manglende stripe", "polygons": polygons}]
        before = deepcopy(geometry)
        report = validation_report(data, geometry)
        issue = next(item for item in report["errors"] if item["code"] == "unassigned_area")
        self.assertEqual(issue["path"], polygons_to_svg_path(polygons))
        self.assertEqual(issue["region_ids"], ["candidate-only"])
        self.assertIn("Ufordelt område", issue["message"])
        self.assertIn("Manglende stripe", issue["message"])
        self.assertEqual(geometry, before)
        self.assertNotIn("candidate-only", geometry_analysis(geometry).shapes)

    def test_explicit_bounds_allow_nonplayable_outer_image_and_reject_region_outside(self):
        shapes = {"land": box(10, 10, 90, 90)}
        geometry = topology_from_shapes(shapes)
        geometry["playable_boundary"] = {"x": 10, "y": 10, "width": 80, "height": 80}
        data = board(shapes, inland_ids=shapes)
        self.assertTrue(validation_report(data, geometry)["valid"])
        geometry["playable_boundary"]["width"] = 70
        report = validation_report(data, geometry)
        outside = next(issue for issue in report["errors"] if issue["code"] == "outside_boundary")
        self.assertEqual(outside["region_ids"], ["land"])
        self.assertTrue(outside["path"])

    def test_invalid_dimensions_and_boundaries_are_actionable_errors(self):
        shapes = {"a": box(0, 0, 100, 100)}
        data = board(shapes, inland_ids=shapes)
        for width in (0, float("nan"), -1, "wrong"):
            geometry = topology_from_shapes(shapes)
            geometry["width"] = width
            with self.subTest(width=width):
                self.assertIn("invalid_boundary", codes(validation_report(data, geometry)))
        geometry = topology_from_shapes(shapes)
        geometry["playable_boundary"] = {"x": -1, "y": 0, "width": 100, "height": 100}
        self.assertIn("invalid_boundary", codes(validation_report(data, geometry)))

    def test_sc_position_on_any_island_is_valid_but_sea_and_holes_block(self):
        data, geometry = island_map()
        props = geometry["objects"]["regions"]["geometries"][0]["properties"]
        props["sc_position"] = {"x": 65, "y": 65}
        self.assertTrue(prepare_completion(data, geometry)["report"]["valid"])
        props["sc_position"] = {"x": 40, "y": 40}
        self.assertIn("invalid_sc_position", codes(prepare_completion(data, geometry)["report"]))

    def test_missing_reference_names_and_duplicate_ids_block_without_needing_setup(self):
        shapes = {"a": box(0, 0, 100, 100)}
        data, geometry = board(shapes, inland_ids=shapes), topology_from_shapes(shapes)
        data["homes"] = {"missing": "nation"}
        data["units"] = [{"region": "other/north", "type": "Fleet", "nation": "blue"}]
        data["regions"][0]["name"] = " "
        report = validation_report(data, geometry)
        self.assertIn("missing_region_name", codes(report))
        references = [issue["reference"] for issue in report["errors"] if issue["code"] == "invalid_reference"]
        self.assertEqual(references, ["missing", "other/north"])
        data["regions"].append(deepcopy(data["regions"][0]))
        self.assertIn("duplicate_region_id", codes(validation_report(data, geometry)))

    def test_shared_analysis_is_reused_and_graph_computed_once_during_preparation(self):
        data, geometry = island_map()
        analysis = geometry_analysis(geometry)
        from .connections import recompute_connections
        with patch("home.map_validation.geometry_analysis", side_effect=AssertionError("No repeated geometry decode")), patch("home.map_validation.recompute_connections", wraps=recompute_connections) as recompute:
            result = prepare_completion(data, geometry, analysis=analysis)
        self.assertTrue(result["report"]["valid"], result["report"])
        self.assertEqual(recompute.call_count, 1)

    def test_invalid_saved_coast_override_and_unknown_assigned_region_are_explicit(self):
        shapes = {"a": box(0, 0, 100, 100)}
        data, geometry = board(shapes, inland_ids=shapes), topology_from_shapes(shapes)
        data["regions"][0].update(name="Fastlandet", coast_override="invalid")
        data["connection_state"] = {"coast_assignments": {"missing": {"old": "north"}}}
        report = validation_report(data, geometry)
        self.assertIn("invalid_coast_override", codes(report))
        issue = next(item for item in report["errors"] if item["code"] == "invalid_coast_override")
        self.assertEqual(issue["region_ids"], ["a"])
        self.assertIn("Fastlandet", issue["message"])
        reference = next(item for item in report["errors"] if item["code"] == "invalid_reference")
        self.assertEqual(reference["field"], "coast_assignments")

    def test_malformed_geometry_or_connections_return_report_and_preserve_data(self):
        data, geometry = island_map()
        geometry["arcs"][0] = None
        before = deepcopy(geometry)
        report = validation_report(data, geometry)
        self.assertFalse(report["valid"])
        self.assertIn("geometry_decode", codes(report))
        self.assertEqual(geometry, before)
        data, geometry = island_map()
        data["connection_state"] = {"coast_assignments": []}
        result = prepare_completion(data, geometry)
        self.assertFalse(result["report"]["valid"])
        self.assertEqual(result["map_data"], data)
