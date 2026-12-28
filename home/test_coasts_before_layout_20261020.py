"""Prepare fleet coasts before label/marker placement, without altering maps."""
from copy import deepcopy
from unittest import skipUnless
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import translation

from .connections import _physical_graph, set_connection_override
from .engine_runtime import resolve_position
from .godip_export import export_map
from .map_completion import complete_map
from .map_snapshots import snapshot_map
from .map_symbols import geometry_properties
from .map_validation import coast_preparation_signature, prepare_coasts
from .models import MapTemplate, MapVersion, StartSetup
from .setup_service import empty_setup
from .test_coast_names import coast_board
from .test_connections import edges, report_by_id, split_port
from .test_godip_export import GO, topology_from_shapes
from .test_logical_coasts import mainland_and_island, split_with_island
from .testing_helpers import NorwegianTestCase as TestCase


class CoastsBeforeLayoutTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("coast-layout-author")
        self.client.force_login(self.owner)
        shapes, data, _ = split_port()
        geometry = topology_from_shapes(shapes, width=30, height=30)
        self.board = self.create_board(data, geometry)

    def create_board(self, data, geometry):
        return MapTemplate.objects.create(owner=self.owner, name="Coast placement fixture", map_data=data,
            geometry_data=geometry, editor_state={"step": 4, "import_accepted": True})

    def save(self, *, step=4, changes=(), board=None, **extra):
        board = board or self.board
        board.refresh_from_db()
        return self.client.post(reverse("wizard_save", kwargs={"map_id": board.id}), {
            "revision": board.map_data["version"], "step": step,
            "selected_region_id": board.map_data["regions"][0]["id"], "changes": list(changes), "ui": {}, **extra,
        }, content_type="application/json")

    def test_legacy_step_four_prepares_coasts_without_reimport_or_full_validation(self):
        before = deepcopy(self.board.geometry_data)
        original_regions = deepcopy(self.board.map_data["regions"])
        with patch("home.map_validation.prepare_completion") as full_check:
            response = self.save()
        self.assertEqual(response.status_code, 200, response.content)
        full_check.assert_not_called()
        self.board.refresh_from_db()
        self.assertEqual(self.board.geometry_data, before)
        for region, original in zip(self.board.map_data["regions"], original_regions):
            self.assertEqual({key: region[key] for key in original}, original)
        port = self.board.map_data["regions"][0]
        self.assertEqual(len(port["coasts"]), 2)
        self.assertEqual(self.board.approved_versions.count(), 0)
        self.assertEqual(self.board.editor_state["step"], 4)
        self.assertEqual(self.board.editor_state["coast_preparation"],
            coast_preparation_signature(self.board.map_data, self.board.geometry_data))
        payload = response.json()
        self.assertTrue(payload["graph"]["saved"])
        self.assertEqual(len(payload["coast_display"]["port"]), 2)
        self.assertTrue(all("port/" + coast in payload["unit_anchors"] for coast in port["coasts"]))
        self.assertIn("visual_layout", payload)
        self.assertEqual(len(payload["coast_proposals"]), 1)

    def test_ready_navigation_and_name_sc_edits_do_not_repeat_geometry_work(self):
        self.assertEqual(self.save(step=3).status_code, 200)
        self.board.refresh_from_db()
        version = self.board.map_data["version"]
        with patch("home.editor_workflow.render_geometry") as render, patch("home.editor_workflow.geometry_analysis") as analysis:
            for step in (4, 5, 6, 4, 3, 2):
                self.assertEqual(self.save(step=step).status_code, 200)
            response = self.save(changes=[{"id": "port", "name": "A new name", "supply_center": True}])
            self.assertEqual(response.status_code, 200, response.content)
            render.assert_not_called()
            analysis.assert_not_called()
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data["version"], version + 1)

    def test_shared_request_computes_physical_shores_only_once(self):
        _physical_graph.cache_clear()
        response = self.save()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(_physical_graph.cache_info().misses, 1)

    def test_mixed_terrain_and_new_coast_marker_are_validated_after_all_changes(self):
        # Coast code ordering is stable and independent of the patch order.
        proposed = prepare_coasts(self.board.map_data, self.board.geometry_data)["map_data"]
        north = next(component["coast"] for component in report_by_id(proposed, self.board.geometry_data)["port"]["coast_components"]
                     if component["sea_ids"] == ["north_sea"])
        response = self.save(changes=[
            {"id": "port", "coast_positions": {north: {"x": 15, "y": 18}}},
            {"id": "north_sea", "region_kind": "sea"},
        ])
        self.assertEqual(response.status_code, 200, response.content)
        self.board.refresh_from_db()
        self.assertEqual(geometry_properties(self.board.geometry_data, "port")["coast_positions"][north], {"x": 15, "y": 18})
        self.assertEqual(response.json()["unit_anchors"]["port/" + north]["y"], 18)

    def test_invalid_mixed_change_rolls_back_coasts_terrain_and_geometry(self):
        before = deepcopy((self.board.map_data, self.board.geometry_data, self.board.editor_state))
        response = self.save(changes=[{"id": "port", "coast_positions": {"kyst1": {"x": 40, "y": 40}}},
                                      {"id": "north_sea", "region_kind": "sea"}])
        self.assertEqual(response.status_code, 400, response.content)
        self.board.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data, self.board.editor_state), before)

    def test_safe_island_shores_stay_one_location_and_ambiguous_islands_require_review(self):
        for fixture, ambiguous in ((mainland_and_island, False), (lambda: split_with_island(ambiguous=True), True)):
            with self.subTest(ambiguous=ambiguous):
                data, geometry = fixture()
                other = self.create_board(data, geometry)
                response = self.save(board=other)
                self.assertEqual(response.status_code, 200, response.content)
                other.refresh_from_db()
                self.assertEqual(other.map_data["regions"][0].get("coasts", []), [])
                conflicts = {item["code"] for item in response.json()["graph"]["conflicts"]}
                self.assertEqual("island_coast_assignment_required" in conflicts, ambiguous)
                self.assertEqual(other.geometry_data, geometry)
                if not ambiguous:
                    self.assertEqual(edges(other.map_data, "fleet"), {frozenset({"land", "sea"})})

    def test_manual_coast_names_ids_connections_and_positions_are_preserved(self):
        data, geometry, _ = coast_board()
        data = set_connection_override(data, geometry, "port/north", "north_sea", "fleet", "remove")
        positions = {"unit_position": {"x": 12, "y": 15}, "sc_position": {"x": 13, "y": 13},
                     "coast_positions": {"north": {"x": 15, "y": 18}, "south": {"x": 15, "y": 12}}}
        geometry_properties(geometry, "port").update(deepcopy(positions))
        other = self.create_board(data, geometry)
        before = deepcopy(data)
        response = self.save(board=other)
        self.assertEqual(response.status_code, 200, response.content)
        other.refresh_from_db()
        self.assertEqual(other.map_data, before)
        self.assertEqual(other.geometry_data, geometry)
        self.assertEqual(response.json()["coast_display"]["port"]["north"]["name"], "Nordkysten")
        self.assertEqual(response.json()["unit_anchors"]["port/north"]["y"], 18)
        self.assertEqual(response.json()["regions"][0]["coast_names"], before["regions"][0]["coast_names"])

    def test_geometry_change_invalidates_preparation_but_does_not_overwrite_authored_coasts(self):
        data, geometry, _ = coast_board()
        other = self.create_board(data, geometry)
        self.assertEqual(self.save(board=other).status_code, 200)
        other.refresh_from_db()
        original = deepcopy(other.map_data["connection_state"]["coast_assignments"])
        shapes, _, _ = split_port()
        # Same IDs, scaled vectors: the author must review old coast mappings.
        from shapely.affinity import scale
        other.geometry_data = topology_from_shapes({rid: scale(shape, xfact=2, yfact=2, origin=(0, 0)) for rid, shape in shapes.items()}, 60, 60)
        other.save(update_fields=["geometry_data"])
        response = self.save(board=other)
        self.assertEqual(response.status_code, 200, response.content)
        other.refresh_from_db()
        self.assertEqual(other.map_data["regions"][0]["coasts"], ["north", "south"])
        self.assertEqual(other.map_data["connection_state"]["coast_assignments"], original)
        self.assertIn("stale_coast_components", {item["code"] for item in response.json()["graph"]["conflicts"]})

    def test_coast_name_post_returns_fresh_names_and_anchors_in_both_languages(self):
        self.assertEqual(self.save().status_code, 200)
        self.board.refresh_from_db()
        port = self.board.map_data["regions"][0]
        names = dict(zip(port["coasts"], ["User North", "User South"]))
        for language in ("nb", "en-gb"):
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            with translation.override(language):
                response = self.client.post(reverse("map_connections", kwargs={"map_id": self.board.id}), {
                    "revision": self.board.map_data["version"], "action": "define_coasts", "region_id": "port",
                    "coasts": port["coasts"], "assignments": self.board.map_data["connection_state"]["coast_assignments"]["port"],
                    "coast_names": names}, content_type="application/json", HTTP_ACCEPT_LANGUAGE=language)
            self.assertEqual(response.status_code, 200, response.content)
            self.board.refresh_from_db()
            payload = response.json()
            self.assertEqual({code: info["name"] for code, info in payload["coast_display"]["port"].items()}, names)
            self.assertTrue(all("port/" + code in payload["unit_anchors"] for code in names))
            self.assertIn("visual_layout", payload)

    def test_approved_versions_and_setup_snapshots_are_not_changed(self):
        data, geometry, _ = coast_board()
        other = self.create_board(data, geometry)
        approved, _, _, _ = complete_map(other.id, data["version"])
        frozen = MapVersion.objects.get(map_template=other)
        frozen_data = deepcopy((frozen.map_data, frozen.map_rules, frozen.geometry_data))
        setup = StartSetup.objects.create(owner=self.owner, map_template=other, name="Frozen coast setup",
                                         setup_data=empty_setup(), **snapshot_map(approved))
        snapshot = deepcopy((setup.map_rules, setup.map_geometry, setup.setup_data))
        response = self.save(board=other, changes=[{"id": "port", "unit_position": {"x": 15, "y": 15}}])
        self.assertEqual(response.status_code, 200, response.content)
        frozen.refresh_from_db()
        setup.refresh_from_db()
        self.assertEqual((frozen.map_data, frozen.map_rules, frozen.geometry_data), frozen_data)
        self.assertEqual((setup.map_rules, setup.map_geometry, setup.setup_data), snapshot)

    @skipUnless(GO, "Go is needed for the prepared-coast movement regression.")
    def test_prepared_editor_coasts_export_with_legal_and_illegal_direct_moves(self):
        for region in self.board.map_data["regions"]:
            if region["id"] in {"west", "east"}:
                region["supply_center"] = True
        self.board.save(update_fields=["map_data"])
        self.assertEqual(self.save().status_code, 200)
        self.board.refresh_from_db()
        graph = report_by_id(self.board.map_data, self.board.geometry_data)["port"]
        north = next(component["coast"] for component in graph["coast_components"] if component["sea_ids"] == ["north_sea"])
        south = next(component["coast"] for component in graph["coast_components"] if component["sea_ids"] == ["south_sea"])
        rules = export_map(self.board.map_data, self.board.geometry_data)
        setup = {"id": "coast-preparation-test", "map_id": rules["id"], "map_version": rules["version"],
                 "nations": ["Red", "Blue"], "homes": {"Red": ["west"], "Blue": ["east"]}}
        for unit_type, source, target, legal in (("Fleet", "north_sea", "port/" + north, True),
                ("Fleet", "north_sea", "port/" + south, False), ("Army", "west", "port", True),
                ("Army", "west", "north_sea", False)):
            with self.subTest(unit=unit_type, source=source, target=target):
                result = resolve_position(rules, setup, {"phase": {"year": 1901, "season": "Spring", "type": "Movement"},
                    "units": {source: {"nation": "Red", "type": unit_type}}}, [{"kind": "move", "from": source, "to": target}])
                self.assertIn(target if legal else source, result["units"])
                self.assertEqual(result["resolutions"][source] == "OK", legal)
