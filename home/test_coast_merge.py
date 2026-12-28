"""Explicit coast merging preserves draft data and frozen rule versions."""
from copy import deepcopy
import json
from unittest import skipUnless

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from shapely.affinity import scale
from shapely.geometry import MultiPolygon, box

from .coast_merge import plan_coast_merge, verify_merge_token
from .coast_names import coast_display_context, snapshot_coast_metadata
from .connections import coast_audit, map_connection_context, recompute_connections, set_connection_override, set_region_coasts
from .engine_runtime import resolve_position
from .godip_export import export_map
from .map_completion import complete_map
from .map_layout import unit_anchor_context
from .map_snapshots import snapshot_map
from .map_symbols import geometry_analysis, geometry_properties
from .map_validation import prepare_coasts
from .models import MapTemplate, MapVersion, StartSetup
from .setup_service import empty_setup
from .test_coast_names import coast_board
from .test_connections import board, edges, report_by_id
from .test_godip_export import GO, topology_from_shapes
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase, NorwegianTestCase as TestCase


def merge(data, geometry, *, coasts=None, target="north"):
    return plan_coast_merge(data, geometry, "port", coasts or ["north", "south"], target)


def three_islands():
    islands = [box(index * 10 + 2, 2, index * 10 + 4, 4) for index in range(3)]
    shapes = {"port": MultiPolygon(islands), **{"sea" + str(index): box(index * 10, 0, index * 10 + 10, 10).difference(island) for index, island in enumerate(islands)}}
    geometry = topology_from_shapes(shapes, 30, 10)
    data = board(shapes, {"sea0", "sea1", "sea2"})
    parts = report_by_id(data, geometry)["port"]["coast_components"]
    assignments = {part["id"]: {"sea0": "north", "sea1": "south", "sea2": "east"}[part["sea_ids"][0]] for part in parts}
    return set_region_coasts(data, geometry, "port", ["north", "south", "east"], assignments,
                             names={"north": "Northern isles", "south": "Southern isles", "east": "Eastern isles"}), geometry


def same_sea_coasts():
    shapes = {"port": box(0, 0, 20, 10), "sea": box(0, 10, 20, 20).difference(box(9, 10, 10, 11)), "finger": box(9, 10, 10, 11)}
    geometry = topology_from_shapes(shapes, 20, 20)
    data = board(shapes, {"sea"}, {"finger"})
    components = report_by_id(data, geometry)["port"]["coast_components"]
    data = set_region_coasts(data, geometry, "port", ["north", "south"], {part["id"]: code for part, code in zip(components, ["north", "south"])})
    return data, geometry


class CoastMergeRulesTests(SimpleTestCase):
    def test_collapse_has_one_unnamed_fleet_node_and_keeps_army_graph_and_geometry(self):
        data, geometry, _ = coast_board()
        before = deepcopy((data, geometry))
        plan = merge(data, geometry)
        self.assertTrue(plan["summary"]["can_apply"], plan["summary"])
        self.assertTrue(plan["summary"]["collapsed"])
        self.assertEqual(plan["summary"]["retained_location"], "port")
        self.assertEqual(plan["map_data"]["regions"][0]["coasts"], [])
        self.assertNotIn("coast_names", plan["map_data"]["regions"][0])
        self.assertEqual(plan["geometry_data"]["arcs"], geometry["arcs"])
        self.assertEqual(plan["geometry_data"]["transform"], geometry["transform"])
        self.assertEqual(edges(plan["map_data"], "army"), edges(data, "army"))
        self.assertIn(frozenset({"port", "north_sea"}), edges(plan["map_data"], "fleet"))
        self.assertIn(frozenset({"port", "south_sea"}), edges(plan["map_data"], "fleet"))
        self.assertNotIn(frozenset({"north_sea", "south_sea"}), edges(plan["map_data"], "fleet"))
        graph = report_by_id(plan["map_data"], geometry)["port"]
        self.assertTrue(graph["single_coast_confirmed"])
        self.assertEqual([item["id"] for item in graph["fleet_locations"]], ["port"])
        self.assertEqual((data, geometry), before)

    def test_partial_merge_preserves_target_id_name_marker_and_other_coast(self):
        data, geometry = three_islands()
        geometry_properties(geometry, "port")["coast_positions"] = {"north": {"x": 3, "y": 3}, "south": {"x": 13, "y": 3}, "east": {"x": 23, "y": 3}}
        plan = merge(data, geometry)
        self.assertTrue(plan["summary"]["can_apply"], plan["summary"])
        region = plan["map_data"]["regions"][0]
        self.assertEqual(region["coasts"], ["north", "east"])
        self.assertEqual(region["coast_names"], {"north": "Northern isles", "east": "Eastern isles"})
        self.assertEqual(geometry_properties(plan["geometry_data"], "port")["coast_positions"], {"north": {"x": 3, "y": 3}, "east": {"x": 23, "y": 3}})
        self.assertIn(frozenset({"port/north", "sea1"}), edges(plan["map_data"], "fleet"))
        self.assertIn(frozenset({"port/east", "sea2"}), edges(plan["map_data"], "fleet"))
        self.assertNotIn(frozenset({"port/north", "sea2"}), edges(plan["map_data"], "fleet"))

    def test_collapse_promotes_only_selected_manual_fleet_marker(self):
        data, geometry, _ = coast_board()
        data["regions"][0]["supply_center"] = True
        props = geometry_properties(geometry, "port")
        props.update(sc_position={"x": 13, "y": 13}, unit_position={"x": 12, "y": 15}, label_position=[14, 16],
                     label_font_size=12, label_rotation=5,
                     coast_positions={"north": {"x": 15, "y": 18}, "south": {"x": 15, "y": 12}},
                     coast_label_styles={"north": {"font_size": 9}, "south": {"font_size": 10}})
        plan = merge(data, geometry)
        result = geometry_properties(plan["geometry_data"], "port")
        self.assertTrue(plan["summary"]["can_apply"], plan["summary"])
        self.assertEqual(result["fleet_position"], {"x": 15, "y": 18})
        for field in ("sc_position", "unit_position", "label_position", "label_font_size", "label_rotation"):
            self.assertEqual(result[field], props[field])
        self.assertNotIn("coast_positions", result)
        self.assertNotIn("coast_label_styles", result)
        anchor = unit_anchor_context(plan["map_data"], plan["geometry_data"])["port"]
        self.assertEqual((anchor["fleet_x"], anchor["fleet_y"]), (15, 18))

    def test_collapse_keeps_the_chosen_visible_automatic_fleet_marker(self):
        data, geometry, _ = coast_board()
        visual = snapshot_coast_metadata(data, geometry)
        original = unit_anchor_context(data, visual, analysis=geometry_analysis(visual))["port/south"]
        plan = merge(data, geometry, target="south")
        self.assertTrue(plan["summary"]["can_apply"], plan["summary"])
        self.assertEqual(geometry_properties(plan["geometry_data"], "port")["fleet_position"], {"x": original["x"], "y": original["y"]})
        again = snapshot_coast_metadata(plan["map_data"], plan["geometry_data"])
        anchor = unit_anchor_context(plan["map_data"], again)["port"]
        self.assertEqual((anchor["fleet_x"], anchor["fleet_y"]), (original["x"], original["y"]))

    def test_existing_base_marker_is_resolved_by_explicit_target_choice_with_preview_warning(self):
        data, geometry, _ = coast_board()
        geometry_properties(geometry, "port").update(fleet_position={"x": 14, "y": 14}, coast_positions={"north": {"x": 15, "y": 18}})
        before = deepcopy(geometry)
        plan = merge(data, geometry)
        self.assertTrue(plan["summary"]["can_apply"], plan["summary"])
        self.assertTrue(any("(14, 14)" in item and "(15, 18)" in item for item in plan["summary"]["warnings"]))
        self.assertEqual(geometry_properties(plan["geometry_data"], "port")["fleet_position"], {"x": 15, "y": 18})
        self.assertEqual(geometry, before)

    def test_manual_removal_authored_edges_and_unit_references_are_remapped(self):
        data, geometry, _ = coast_board()
        data = set_connection_override(data, geometry, "port/north", "north_sea", "fleet", "remove")
        data["connection_state"]["authored_connections"] = [{"from": "port/south", "to": "south_sea", "modes": ["fleet"], "note": "Keep my authored link"}]
        data["units"] = [{"region": "port/north", "nation": "Red", "type": "Fleet", "name": "port/north"}]
        plan = merge(data, geometry)
        self.assertTrue(plan["summary"]["can_apply"], plan["summary"])
        result = json.loads(json.dumps(plan["map_data"]))
        result = recompute_connections(result, plan["geometry_data"])
        self.assertEqual(result["connection_state"]["overrides"], [{"from": "north_sea", "to": "port", "mode": "fleet", "action": "remove"}])
        self.assertNotIn(frozenset({"port", "north_sea"}), edges(result, "fleet"))
        self.assertEqual(result["connection_state"]["authored_connections"][0]["note"], "Keep my authored link")
        self.assertEqual(result["units"][0]["region"], "port")
        self.assertEqual(result["units"][0]["name"], "port/north")

    def test_conflicting_manual_add_remove_and_metadata_block(self):
        data, geometry = same_sea_coasts()
        data = set_connection_override(data, geometry, "port/north", "sea", "fleet", "add")
        data = set_connection_override(data, geometry, "port/south", "sea", "fleet", "remove")
        self.assertIn("coast_override_collision", {item["code"] for item in merge(data, geometry)["summary"]["conflicts"]})
        data["connection_state"]["overrides"] = []
        data["connection_state"]["authored_connections"] = [{"from": "port/" + coast, "to": "sea", "modes": ["fleet"], "note": coast} for coast in ("north", "south")]
        self.assertIn("coast_edge_metadata_collision", {item["code"] for item in merge(data, geometry)["summary"]["conflicts"]})

    def test_unknown_extra_references_and_colliding_units_block_but_names_are_kept(self):
        data, geometry, _ = coast_board()
        data["custom_refs"] = {"destination": "port/north"}
        self.assertIn("unsupported_coast_reference", {item["code"] for item in merge(data, geometry)["summary"]["conflicts"]})
        data.pop("custom_refs")
        data["units"] = [{"region": "port/north", "nation": "Red"}, {"region": "port/south", "nation": "Blue"}]
        self.assertIn("coast_reference_collision", {item["code"] for item in merge(data, geometry)["summary"]["conflicts"]})
        data.pop("units")
        data["description"] = "port/north"
        data["regions"][0]["name"] = "port/north"
        plan = merge(data, geometry)
        self.assertTrue(plan["summary"]["can_apply"], plan["summary"])
        self.assertEqual(plan["map_data"]["description"], "port/north")
        self.assertEqual(plan["map_data"]["regions"][0]["name"], "port/north")

    def test_unknown_identifiers_inside_otherwise_supported_refs_and_edges_block(self):
        data, geometry, _ = coast_board()
        data["units"] = [{"region": "port/north", "nation": "Red", "custom_anchor": "port/south"}]
        self.assertIn("unsupported_coast_reference", {item["code"] for item in merge(data, geometry)["summary"]["conflicts"]})
        data.pop("units")
        data["connection_state"]["authored_connections"] = [{"from": "port/north", "to": "north_sea", "modes": ["fleet"], "custom_anchor": "port/south"}]
        self.assertIn("unsupported_coast_reference", {item["code"] for item in merge(data, geometry)["summary"]["conflicts"]})

    def test_equal_manual_overrides_and_authored_edge_metadata_deduplicate(self):
        data, geometry = same_sea_coasts()
        data = set_connection_override(data, geometry, "port/north", "sea", "fleet", "remove")
        data = set_connection_override(data, geometry, "port/south", "sea", "fleet", "remove")
        data["connection_state"]["authored_connections"] = [{"from": "port/" + code, "to": "sea", "modes": ["fleet"], "note": "A shared authored rule"} for code in ("north", "south")]
        plan = merge(data, geometry)
        self.assertTrue(plan["summary"]["can_apply"], plan["summary"])
        self.assertEqual(len(plan["map_data"]["connection_state"]["authored_connections"]), 1)
        self.assertEqual(len(plan["map_data"]["connection_state"]["overrides"]), 1)
        self.assertNotIn(frozenset({"port", "sea"}), edges(plan["map_data"], "fleet"))

    def test_reload_preparation_snapshot_and_audit_do_not_recreate_named_coasts(self):
        data, geometry, _ = coast_board()
        plan = merge(data, geometry)
        reloaded = json.loads(json.dumps(plan["map_data"]))
        prepared = prepare_coasts(reloaded, plan["geometry_data"])
        self.assertEqual(prepared["map_data"], reloaded)
        self.assertEqual(prepared["coast_proposals"], [])
        visual = snapshot_coast_metadata(reloaded, plan["geometry_data"])
        rules = export_map(reloaded, visual)
        self.assertEqual(coast_display_context(rules, visual)["port"], {})
        self.assertFalse(coast_audit(rules, visual))
        self.assertNotIn("coasts", rules["regions"][0])

    def test_geometry_drift_invalidates_consent_without_recreating_coast_ids(self):
        data, geometry, _ = coast_board()
        plan = merge(data, geometry)
        shapes = geometry_analysis(geometry).shapes
        changed = topology_from_shapes({key: scale(value, xfact=2, yfact=2, origin=(0, 0)) for key, value in shapes.items()}, 60, 60)
        result = recompute_connections(plan["map_data"], changed)
        self.assertIn("stale_single_coast_group", {item["code"] for item in result["connection_state"]["conflicts"]})
        self.assertEqual(prepare_coasts(result, changed)["map_data"]["regions"][0]["coasts"], [])
        self.assertFalse(report_by_id(result, changed)["port"]["single_coast_confirmed"])
        with self.assertRaises(ValueError):
            export_map(result, changed)

    def test_preview_token_binds_map_geometry_selection_and_target(self):
        data, geometry, _ = coast_board()
        plan = merge(data, geometry)
        self.assertTrue(verify_merge_token(plan["summary"]["token"], plan["fingerprint"]))
        other = merge(data, geometry, target="south")
        self.assertFalse(verify_merge_token(plan["summary"]["token"], other["fingerprint"]))
        self.assertFalse(verify_merge_token("not-signed", plan["fingerprint"]))

    def test_invalid_selection_rejected(self):
        data, geometry, _ = coast_board()
        for coasts, target in (([], "north"), (["north"], "north"), (["north", "north"], "north"), (["north", "south"], "wrong"), (["north", "wrong"], "north")):
            with self.subTest(coasts=coasts, target=target), self.assertRaises(ValueError):
                plan_coast_merge(data, geometry, "port", coasts, target)


class CoastMergeEndpointTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("coast-merge-author")
        self.other = get_user_model().objects.create_user("coast-merge-other")
        self.client.force_login(self.owner)
        self.data, self.geometry, _ = coast_board()
        self.board = MapTemplate.objects.create(owner=self.owner, name="Coast merge fixture", map_data=self.data, geometry_data=self.geometry,
                                                editor_state={"step": 4, "selected_region_id": "port", "import_accepted": True, "ui": {}})
        self.url = reverse("map_connections", kwargs={"map_id": self.board.pk})

    def request(self, action="preview_coast_merge", **changes):
        self.board.refresh_from_db()
        return self.client.post(self.url, {"revision": self.board.map_data["version"], "region_id": "port", "coasts": ["north", "south"], "target_coast": "north", "action": action, **changes}, content_type="application/json")

    def state(self):
        self.board.refresh_from_db()
        return deepcopy((self.board.map_data, self.board.geometry_data, self.board.editor_state))

    def test_preview_is_readonly_then_confirmed_merge_persists_and_reloads(self):
        geometry_properties(self.board.geometry_data, "port")["coast_positions"] = {"north": {"x": 15, "y": 18}}
        self.board.save(update_fields=["geometry_data"])
        before = self.state()
        preview = self.request()
        self.assertEqual(preview.status_code, 200, preview.content)
        self.assertEqual(self.state(), before)
        self.assertIn("unit_anchors", preview.json()["trial"])
        result = self.request("merge_coasts", token=preview.json()["coast_merge"]["token"], confirmed=True)
        self.assertEqual(result.status_code, 200, result.content)
        self.assertTrue(result.json()["coast_merge"]["applied"])
        self.assertEqual(result.json()["regions"][0]["visual"]["fleet_position"], {"x": 15, "y": 18})
        self.assertEqual(self.state()[0]["version"], before[0]["version"] + 1)
        self.assertEqual(self.state()[2], before[2])
        graph = self.client.get(self.url).json()["graph"]
        self.assertTrue(graph["saved"])
        self.assertTrue(graph["export_ready"])
        self.assertTrue(graph["regions"][0]["single_coast_confirmed"])
        self.assertEqual(self.client.get(reverse("godip_export", kwargs={"map_id": self.board.pk})).status_code, 200)
        # Subsequent step-four autosave must not manufacture separate coasts.
        result = self.client.post(reverse("wizard_save", kwargs={"map_id": self.board.pk}), {"revision": self.state()[0]["version"], "step": 4, "changes": [], "ui": {}, "selected_region_id": "port"}, content_type="application/json")
        self.assertEqual(result.status_code, 200, result.content)
        self.assertEqual(self.state()[0]["regions"][0]["coasts"], [])

    def test_revision_token_confirmation_and_ownership_are_required(self):
        preview = self.request().json()["coast_merge"]
        before = self.state()
        for changes in ({}, {"token": preview["token"]}, {"token": "wrong", "confirmed": True}, {"token": preview["token"], "confirmed": "true"}, {"token": preview["token"], "confirmed": True, "target_coast": "south"}, {"token": preview["token"], "confirmed": True, "revision": 0}):
            self.assertEqual(self.request("merge_coasts", **changes).status_code, 409)
            self.assertEqual(self.state(), before)
        self.client.force_login(self.other)
        self.assertEqual(self.request().status_code, 403)
        self.assertEqual(self.state(), before)

    def test_conflicts_are_visible_and_cannot_be_committed(self):
        self.board.map_data["custom_refs"] = ["port/south"]
        self.board.save(update_fields=["map_data"])
        before = self.state()
        response = self.request()
        self.assertEqual(response.status_code, 200, response.content)
        summary = response.json()["coast_merge"]
        self.assertFalse(summary["can_apply"])
        self.assertTrue(summary["conflicts"])
        self.assertEqual(self.request("merge_coasts", token=summary["token"], confirmed=True).status_code, 400)
        self.assertEqual(self.state(), before)

    def test_existing_base_marker_is_only_replaced_after_the_reviewed_confirmation(self):
        geometry_properties(self.board.geometry_data, "port").update(fleet_position={"x": 14, "y": 14}, coast_positions={"north": {"x": 15, "y": 18}})
        self.board.save(update_fields=["geometry_data"])
        before = self.state()
        for language, warning in (("nb", "Det tidligere flåtemerket"), ("en-gb", "The previous fleet marker")):
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            preview = self.request().json()["coast_merge"]
            self.assertTrue(preview["can_apply"])
            self.assertTrue(any(warning in item for item in preview["warnings"]))
            self.assertEqual(self.state(), before)
            self.assertEqual(self.request("merge_coasts", token=preview["token"]).status_code, 409)
            self.assertEqual(self.state(), before)
        accepted = self.request("merge_coasts", token=preview["token"], confirmed=True)
        self.assertEqual(accepted.status_code, 200, accepted.content)
        self.assertEqual(geometry_properties(self.state()[1], "port")["fleet_position"], {"x": 15, "y": 18})

    def test_approved_versions_and_existing_setup_are_unchanged(self):
        approved, _, _, _ = complete_map(self.board.pk, self.board.map_data["version"])
        frozen = MapVersion.objects.get(map_template=self.board)
        setup = StartSetup.objects.create(owner=self.owner, name="Frozen before coast merge", map_template=self.board, setup_data=empty_setup(), **snapshot_map(approved))
        before = deepcopy((frozen.map_data, frozen.map_rules, frozen.geometry_data, setup.map_rules, setup.map_geometry, setup.setup_data))
        preview = self.request().json()["coast_merge"]
        self.assertEqual(self.request("merge_coasts", token=preview["token"], confirmed=True).status_code, 200)
        frozen.refresh_from_db(); setup.refresh_from_db()
        self.assertEqual((frozen.map_data, frozen.map_rules, frozen.geometry_data, setup.map_rules, setup.map_geometry, setup.setup_data), before)
        self.board.refresh_from_db()
        complete_map(self.board.pk, self.board.map_data["version"])
        self.assertEqual(MapVersion.objects.filter(map_template=self.board).count(), 2)
        self.assertEqual(snapshot_map(self.board)["map_rules"]["regions"][0].get("coasts", []), [])

    @skipUnless(GO, "Go is needed for the real editor-coast merger regression.")
    def test_editor_merged_coast_loads_in_godip_and_obeys_direct_movement(self):
        for region in self.board.map_data["regions"]:
            if region["id"] in {"west", "east"}:
                region["supply_center"] = True
        self.board.save(update_fields=["map_data"])
        preview = self.request().json()["coast_merge"]
        self.assertEqual(self.request("merge_coasts", token=preview["token"], confirmed=True).status_code, 200)
        rules = self.client.get(reverse("godip_export", kwargs={"map_id": self.board.pk})).json()
        setup = {"id": "coast-merge-test", "map_id": rules["id"], "map_version": rules["version"], "nations": ["Red", "Blue"], "homes": {"Red": ["west"], "Blue": ["east"]}}
        cases = (("Fleet", "north_sea", "port", True), ("Fleet", "port", "south_sea", True),
                 ("Fleet", "north_sea", "south_sea", False), ("Fleet", "port", "west", False),
                 ("Army", "west", "port", True), ("Army", "west", "north_sea", False))
        for kind, source, target, legal in cases:
            with self.subTest(kind=kind, source=source, target=target):
                position = {"phase": {"year": 1901, "season": "Spring", "type": "Movement"}, "units": {source: {"type": kind, "nation": "Red"}}}
                resolved = resolve_position(rules, setup, position, [{"kind": "move", "from": source, "to": target}])
                self.assertEqual(resolved["resolutions"][source] == "OK", legal, resolved)
                self.assertIn(target if legal else source, resolved["units"])

    def test_both_languages_show_errors_without_translating_user_coast_names(self):
        for language, expected in (("nb", "Velg minst to"), ("en-gb", "Select at least two")):
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            invalid = self.request(coasts=["north"])
            self.assertEqual(invalid.status_code, 400, invalid.content)
            self.assertIn(expected, invalid.json()["error"])
            preview = self.request()
            self.assertEqual(preview.json()["coast_merge"]["source_coasts"][0]["name"], "Nordkysten")
