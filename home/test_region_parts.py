"""An isolated sea speck can be repaired without recreating its source map."""
from copy import deepcopy
from unittest.mock import patch

from django.test import override_settings
from django.urls import reverse
from django.utils.translation import gettext, override
from shapely import union_all
from shapely.geometry import Point, box

from .cached_notices import localise_geometry_preview
from .connections import _analysis, set_region_coasts
from .geometry_repair import (
    GeometryRepairError, apply_operations, diagnose_and_repair, geometry_shapes,
)
from .geometry_views import current_region_parts
from .map_symbols import geometry_properties, selection_part_context
from .map_validation import prepare_completion
from .models import GeometryRepairDraft, MapTemplate
from .test_geometry_repair import topology_from_shapes
from .testing_helpers import NorwegianSimpleTestCase, NorwegianTestCase, login_local_editor


def enclosed_sea_fixture():
    speck = box(40, 30, 41, 31)
    land = box(20, 10, 80, 70)
    whole = box(0, 0, 100, 80)
    shapes = {"baltic": whole.difference(land).union(speck), "finland": land.difference(speck)}
    topology = topology_from_shapes(shapes)
    for geometry in topology["objects"]["regions"]["geometries"]:
        if geometry["id"] == "finland":
            geometry["properties"].update(sc_position={"x": 30, "y": 20}, unit_position={"x": 30, "y": 40})
    rules = {"schema_version": 1, "id": "3b67cf27-9ac0-478d-ad19-766b035413d3", "version": 7,
             "regions": [{"id": "baltic", "name": "Østerskjøen", "terrain": "sea", "region_kind": "sea", "coast_override": "auto", "supply_center": False},
                         {"id": "finland", "name": "Finland", "terrain": "coast", "region_kind": "land", "coast_override": "auto", "supply_center": True}],
             "connections": []}
    return rules, topology


def sea_preview():
    rules, topology = enclosed_sea_fixture()
    return diagnose_and_repair(rules, topology, smoothing=0, compute_terrain=True)


def sea_part(preview):
    return min((part for part in preview["island_parts"] if part["source_id"] == "baltic"), key=lambda part: part["area_pixels"])


def transfer(preview, **changes):
    return apply_operations(preview, [{"action": "transfer_part", "source_id": "baltic", "target_id": "finland",
                                      "part_index": sea_part(preview)["part_index"], **changes}])


class RegionPartGeometryTests(NorwegianSimpleTestCase):
    def test_sea_part_is_selectable_with_exact_surrounding_target_and_legacy_id(self):
        preview = sea_preview()
        part = sea_part(preview)
        self.assertEqual(part["area_pixels"], 1)
        self.assertEqual(part["id"], "islandpart-baltic-1")
        self.assertEqual(part["terrain"], "sea")
        self.assertEqual(part["enclosing_target_id"], "finland")
        self.assertEqual(part["enclosing_target_name"], "Finland")
        self.assertTrue(part["can_transfer"])
        self.assertTrue(part["can_detach"])
        rules, topology = enclosed_sea_fixture()
        self.assertIn(part["id"], [item["id"] for item in selection_part_context(topology, rules["regions"])])

    def test_transfer_fills_only_selected_hole_preserves_coverage_metadata_and_input(self):
        preview = sea_preview()
        before = deepcopy(preview)
        shapes_before = geometry_shapes(preview["geometry_data"])
        result = transfer(preview)
        shapes = geometry_shapes(result["geometry_data"])
        self.assertEqual(preview, before)
        self.assertEqual(result["map_data"]["regions"], before["map_data"]["regions"])
        self.assertTrue(shapes["finland"].equals(box(20, 10, 80, 70)))
        self.assertTrue(shapes["baltic"].equals(shapes_before["baltic"].difference(box(40, 30, 41, 31))))
        self.assertEqual(shapes["finland"].intersection(shapes["baltic"]).area, 0)
        self.assertEqual(union_all(list(shapes.values())).area, 8000)
        self.assertEqual(result["diagnostics"]["gap_area_after"], 0)
        self.assertEqual(result["diagnostics"]["overlapping_area_after"], 0)
        self.assertEqual(result["removed_ids"], [])
        self.assertEqual(result["id_map"], {})
        self.assertEqual(geometry_properties(result["geometry_data"], "finland")["sc_position"], {"x": 30, "y": 20})
        self.assertTrue(any("uttrykkelig omklassifisering" in message for message in result["warnings"]))
        self.assertFalse(any(issue["code"] == "disconnected_sea_region" for issue in result["map_data"]["connection_state"]["conflicts"]))

    def test_manual_connection_removal_and_setup_references_remain_and_graph_is_recalculated(self):
        preview = sea_preview()
        state = preview["map_data"]["connection_state"]
        state["overrides"] = [{"from": "baltic", "to": "finland", "mode": "fleet", "action": "remove"}]
        preview["map_data"]["start_setup"] = {"homes": {"red": ["finland"]}, "units": [{"region": "finland", "type": "Army"}]}
        result = transfer(preview)
        self.assertEqual(result["map_data"]["connection_state"]["overrides"], state["overrides"])
        self.assertEqual(result["map_data"]["start_setup"], preview["map_data"]["start_setup"])
        self.assertEqual(result["map_data"]["geographic_neighbors"], {"baltic": ["finland"], "finland": ["baltic"]})
        self.assertFalse(any("fleet" in edge["modes"] for edge in result["map_data"]["connections"]))

    def test_detach_keeps_sea_terrain_creates_new_id_without_copying_assignments_or_sc(self):
        preview = sea_preview()
        result = transfer(preview, action="detach_part", name="Innsjøen")
        record = result["detached_parts"][-1]
        new_id = record["target_id"]
        self.assertTrue(new_id.startswith("region-"))
        region = next(item for item in result["map_data"]["regions"] if item["id"] == new_id)
        self.assertEqual(region, {"id": new_id, "name": "Innsjøen", "terrain": "sea", "region_kind": "sea", "coast_override": "auto", "supply_center": False})
        shapes = geometry_shapes(result["geometry_data"])
        self.assertTrue(shapes[new_id].equals(box(40, 30, 41, 31)))
        self.assertFalse(shapes["baltic"].covers(Point(40.5, 30.5)))
        self.assertEqual(union_all(list(shapes.values())).area, 8000)
        self.assertEqual(len(result["map_data"]["regions"]), 3)

    def test_whole_region_invalid_part_and_blocked_target_are_rejected(self):
        preview = sea_preview()
        for fields in ({"source_id": "finland", "part_index": 0}, {"part_index": -1}, {"part_index": "nan"}, {"part_index": True}):
            with self.subTest(fields=fields), self.assertRaises(GeometryRepairError):
                transfer(preview, **fields)
        blocked = deepcopy(preview)
        blocked["map_data"]["regions"][1].update(terrain="blocked", region_kind="blocked", supply_center=False)
        with self.assertRaisesMessage(GeometryRepairError, "Blokkerte områder"):
            transfer(blocked)

    def test_displaced_fleet_position_resets_but_army_sc_and_remaining_manual_positions_stay(self):
        preview = sea_preview()
        props = geometry_properties(preview["geometry_data"], "baltic")
        props.update(fleet_position={"x": 40.5, "y": 30.5}, unit_position={"x": 5, "y": 5})
        result = transfer(preview)
        moved = geometry_properties(result["geometry_data"], "baltic")
        self.assertNotIn("fleet_position", moved)
        self.assertEqual(moved["unit_position"], {"x": 5, "y": 5})
        self.assertTrue(any("tilbakestilles" in message for message in result["warnings"]))

    def test_displaced_manual_label_is_reset_without_losing_font_or_rotation(self):
        preview = sea_preview()
        geometry_properties(preview["geometry_data"], "baltic").update(
            label_position=[40.5, 30.5], label_position_manual=True,
            label_font_size=11, label_rotation=15)
        result = transfer(preview)
        props = geometry_properties(result["geometry_data"], "baltic")
        self.assertNotIn("label_position_manual", props)
        self.assertNotEqual(props["label_position"], [40.5, 30.5])
        self.assertEqual((props["label_font_size"], props["label_rotation"]), (11, 15))

    def test_old_saved_draft_sea_parts_refresh_without_mutating_original_or_reimporting(self):
        preview = sea_preview()
        preview.pop("region_parts_version")
        preview["island_parts"] = [part for part in preview["island_parts"] if part["terrain"] != "sea"]
        before = deepcopy(preview)
        with patch("home.geometry_views.diagnose_and_repair") as analyse:
            parts = current_region_parts(preview)
        self.assertIn("islandpart-baltic-1", [part["id"] for part in parts])
        self.assertEqual(preview, before)
        analyse.assert_not_called()

    def test_named_coast_loses_only_the_removed_hole_assignment_and_can_complete(self):
        from .map_symbols import geometry_analysis
        preview = sea_preview()
        physical = _analysis(preview["map_data"], preview["geometry_data"], geometry_analysis(preview["geometry_data"]))
        components = physical["components"]["finland"]
        self.assertEqual(len(components), 2)
        preview["map_data"] = set_region_coasts(preview["map_data"], preview["geometry_data"], "finland", ["kyst1"],
            {part["id"]: "kyst1" for part in components}, names={"kyst1": "VE"}, allow_disconnected=True)
        old_rules = deepcopy(preview["map_data"])
        hole_id = next(part["id"] for part in components if part["line"].length == 4)
        outer_id = next(part["id"] for part in components if part["line"].length != 4)
        result = transfer(preview)
        self.assertEqual(result["map_data"]["regions"][1], old_rules["regions"][1])
        self.assertEqual(result["map_data"]["connection_state"]["coast_assignments"]["finland"], {outer_id: "kyst1"})
        self.assertEqual(result["map_data"]["connection_state"]["coast_groups"]["finland"], {"kyst1": [outer_id]})
        self.assertEqual(result["map_data"]["connection_state"]["conflicts"], [])
        completed = prepare_completion(result["map_data"], result["geometry_data"])
        self.assertTrue(completed["report"]["valid"], completed["report"]["errors"])
        self.assertTrue(any("Kysttilordningene" in message for message in result["warnings"]))
        self.assertIn(hole_id, old_rules["connection_state"]["coast_assignments"]["finland"])

    def test_unrelated_stale_coast_assignment_is_not_silently_removed(self):
        preview = sea_preview()
        preview["map_data"]["connection_state"]["coast_assignments"]["finland"] = {"shore-unknown": "kyst1"}
        result = transfer(preview)
        self.assertEqual(result["map_data"]["connection_state"]["coast_assignments"]["finland"], {"shore-unknown": "kyst1"})
        self.assertTrue(any(issue["code"] == "stale_coast_components" for issue in result["map_data"]["connection_state"]["conflicts"]))

    def test_corner_only_target_is_rejected_and_full_surrounding_detection_ignores_corner(self):
        rules, topology = enclosed_sea_fixture()
        shapes = geometry_shapes(topology)
        corner = box(41, 31, 50, 40)
        shapes["finland"] = shapes["finland"].difference(corner)
        shapes["corner"] = corner
        rules["regions"].append({"id": "corner", "name": "Hjørnenabo", "terrain": "land", "supply_center": False})
        preview = diagnose_and_repair(rules, topology_from_shapes(shapes), smoothing=0, compute_terrain=True)
        self.assertEqual(sea_part(preview)["enclosing_target_id"], "finland")
        with self.assertRaisesMessage(GeometryRepairError, "Hjørneberøring"):
            transfer(preview, target_id="corner")

    def test_ring_part_transfer_preserves_its_real_inner_region_and_does_not_claim_enclosure(self):
        whole, outer_land, selected_outer, inner_lake = box(0, 0, 100, 80), box(20, 10, 80, 70), box(40, 30, 50, 40), box(44, 34, 46, 36)
        selected_ring = selected_outer.difference(inner_lake)
        shapes = {"baltic": whole.difference(outer_land).union(selected_ring),
                  "finland": outer_land.difference(selected_outer), "lake": inner_lake}
        rules, _ = enclosed_sea_fixture()
        rules["regions"].append({"id": "lake", "name": "Ekte innsjø", "terrain": "sea", "supply_center": False})
        preview = diagnose_and_repair(rules, topology_from_shapes(shapes), smoothing=0, compute_terrain=True)
        self.assertEqual(sea_part(preview)["enclosing_target_id"], "")
        self.assertEqual(len(sea_part(preview)["polygons"][0]), 2)
        result = transfer(preview)
        after = geometry_shapes(result["geometry_data"])
        self.assertTrue(after["lake"].equals(inner_lake))
        self.assertTrue(after["finland"].equals(outer_land.difference(inner_lake)))
        self.assertFalse(after["finland"].covers(Point(45, 35)))
        self.assertEqual(union_all(list(after.values())).area, 8000)
        self.assertEqual(result["diagnostics"]["overlapping_area_after"], 0)

    def test_named_authored_edge_and_manual_override_survive_removed_shore_refresh(self):
        from .map_symbols import geometry_analysis
        preview = sea_preview()
        physical = _analysis(preview["map_data"], preview["geometry_data"], geometry_analysis(preview["geometry_data"]))
        preview["map_data"] = set_region_coasts(preview["map_data"], preview["geometry_data"], "finland", ["west"],
            {part["id"]: "west" for part in physical["components"]["finland"]}, names={"west": "Vest"}, allow_disconnected=True)
        edge = {"from": "baltic", "to": "finland/west", "modes": ["fleet"], "description": "Mitt navn 100%"}
        correction = {"from": "baltic", "to": "finland/west", "mode": "fleet", "action": "remove"}
        preview["map_data"]["connection_state"].update(authored_connections=[edge], overrides=[correction])
        result = transfer(preview)
        state = result["map_data"]["connection_state"]
        self.assertEqual(state["authored_connections"], [edge])
        self.assertEqual(state["overrides"], [correction])
        self.assertEqual(state["conflicts"], [])
        self.assertEqual(result["map_data"]["regions"][1]["coast_names"], {"west": "Vest"})


@override_settings(DEBUG=True)
class RegionPartDraftTests(NorwegianTestCase):
    def setUp(self):
        login_local_editor(self)
        rules, topology = enclosed_sea_fixture()
        self.map = MapTemplate.objects.create(name="Baltisk geometritest", map_data=rules, geometry_data=topology)
        self.before = deepcopy((rules, topology))
        self.assertEqual(self.client.post(reverse("geometry_preview", kwargs={"map_id": self.map.id}),
                         {"smoothing": "0", "minimum_area": "1"}).status_code, 302)
        self.draft = GeometryRepairDraft.objects.get(map_template=self.map)
        self.update = reverse("geometry_update", kwargs={"map_id": self.map.id, "draft_id": self.draft.id})
        self.review = reverse("geometry_review", kwargs={"map_id": self.map.id, "draft_id": self.draft.id})
        self.fields = {"action": "transfer_part", "source_id": "baltic", "part_index": "1", "target_id": "finland",
                       "selection_mode": "parts", "selected_part_id": "islandpart-baltic-1", "draft_revision": "0"}

    def test_confirmation_and_revision_are_required_without_mutating_map_or_draft(self):
        response = self.client.post(self.update, self.fields, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 400)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data.get("revision", 0), 0)
        stale = self.client.post(self.update, {**self.fields, "confirm_metadata": "on", "draft_revision": "8"}, HTTP_ACCEPT="application/json")
        self.assertEqual(stale.status_code, 409)
        self.map.refresh_from_db()
        self.assertEqual((self.map.map_data, self.map.geometry_data), self.before)

    def test_transfer_preview_reset_and_accept_preserve_real_map_until_confirmation(self):
        response = self.client.post(self.update, {**self.fields, "confirm_metadata": "on"}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.map.refresh_from_db()
        self.assertEqual((self.map.map_data, self.map.geometry_data), self.before)
        self.assertEqual(self.client.get(self.review).status_code, 200)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data["current"]["diagnostics"]["gap_area_after"], 0)
        self.assertEqual(self.client.post(self.update, {"action": "reset", "draft_revision": "1"}, HTTP_ACCEPT="application/json").status_code, 200)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data["current"], self.draft.preview_data["initial"])
        self.assertEqual(self.client.post(self.update, {**self.fields, "confirm_metadata": "on", "draft_revision": "2"}, HTTP_ACCEPT="application/json").status_code, 200)
        accept = reverse("geometry_accept", kwargs={"map_id": self.map.id, "draft_id": self.draft.id})
        self.assertEqual(self.client.post(accept, {"confirm_changes": "on", "draft_revision": "3"}, HTTP_ACCEPT="application/json").status_code, 200)
        self.map.refresh_from_db()
        self.assertEqual(self.map.map_data["version"], 8)
        self.assertTrue(geometry_shapes(self.map.geometry_data)["finland"].equals(box(20, 10, 80, 70)))
        self.assertTrue(self.map.map_data["regions"][1]["supply_center"])
        self.assertFalse(GeometryRepairDraft.objects.filter(id=self.draft.id).exists())
        self.assertEqual(self.client.get(reverse("map_editor", kwargs={"map_id": self.map.id})).status_code, 200)

    def test_old_draft_page_lists_sea_part_and_preserves_selection_without_saving_upgrade(self):
        current = self.draft.preview_data["current"]
        current.pop("region_parts_version")
        current["island_parts"] = [part for part in current["island_parts"] if part["terrain"] != "sea"]
        self.draft.preview_data["selection"] = {"mode": "parts", "multi": False, "ids": ["baltic"], "part_id": "islandpart-baltic-1"}
        self.draft.save(update_fields=["preview_data"])
        before = deepcopy(self.draft.preview_data)
        with patch("home.geometry_views.diagnose_and_repair") as analyse:
            page = self.client.get(self.review)
        self.assertEqual(page.status_code, 200)
        self.assertIn("islandpart-baltic-1", [part["id"] for part in page.context["island_parts"]])
        self.assertEqual(page.context["geometry_selection"]["part_id"], "islandpart-baltic-1")
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data, before)
        analyse.assert_not_called()

    def test_detach_tracks_new_id_in_operation_history_without_touching_source_map(self):
        response = self.client.post(self.update, {**self.fields, "action": "detach_part", "name": "Innsjøen", "confirm_metadata": "on"}, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.draft.refresh_from_db()
        operation = self.draft.preview_data["operations"][-1]
        self.assertTrue(operation["new_region_id"].startswith("region-"))
        self.assertEqual(self.draft.preview_data["current"]["map_data"]["regions"][-1]["id"], operation["new_region_id"])
        self.map.refresh_from_db()
        self.assertEqual((self.map.map_data, self.map.geometry_data), self.before)

    def test_persisted_transfer_notices_follow_both_languages_and_keep_region_names(self):
        with override("nb"):
            result = transfer(sea_preview())
        saved = deepcopy(result)
        with override("en-gb"):
            translated = localise_geometry_preview(result)
            movement = next(message for message in translated["warnings"] if "Both province IDs" in message)
            self.assertIn("Østerskjøen", movement)
            self.assertIn("Finland", movement)
        with override("nb"):
            self.assertEqual(localise_geometry_preview(translated)["warnings"], result["warnings"])
        self.assertEqual(result, saved)
