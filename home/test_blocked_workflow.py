"""Blocking is reviewed, atomic, neutral, and isolated from frozen games."""
from copy import deepcopy

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse

from .testing_helpers import VerifiedAdminClient
from .connections import recompute_connections
from .map_completion import complete_map
from .map_snapshots import snapshot_map
from .map_symbols import geometry_properties
from .geometry_repair import GeometryRepairError, apply_operations, diagnose_and_repair
from .models import MapTemplate, MapVersion, StartSetup
from .party_rules import default_rules, evaluate_victory, validate_rules
from .party_service import start_party
from .setup_service import validate_setup
from .test_game_service import create_test_game, fill_test_seats
from .test_parties import fixture_setup


class BlockedRegionWorkflowTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        self.owner = get_user_model().objects.create_user("blocked-workflow-owner", is_staff=True)
        self.other = get_user_model().objects.create_user("blocked-workflow-other")
        self.board, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        geometry_properties(self.board.geometry_data, "r2")["sc_position"] = {"x": 25, "y": 4}
        self.board.save(update_fields=["geometry_data"])
        self.client.force_login(self.owner)
        self.url = reverse("wizard_save", kwargs={"map_id": self.board.pk})

    def payload(self, changes=None, **extra):
        self.board.refresh_from_db()
        return {"step": 3, "revision": self.board.map_data["version"], "selected_region_id": "r2",
                "changes": changes or [{"id": "r2", "region_kind": "blocked"}], **extra}

    def post(self, payload):
        return self.client.post(self.url, payload, content_type="application/json")

    def block(self):
        payload = self.payload()
        review = self.post(payload)
        self.assertEqual(review.status_code, 409, review.content)
        self.assertTrue(review.json()["can_confirm"])
        payload["blocked_confirmation_token"] = review.json()["blocked_confirmation_token"]
        result = self.post(payload)
        self.assertEqual(result.status_code, 200, result.content)
        self.board.refresh_from_db()
        return result

    def test_sc_change_requires_review_and_cancel_changes_neither_geometry_nor_state(self):
        before = deepcopy((self.board.map_data, self.board.geometry_data, self.board.editor_state))
        response = self.post(self.payload())
        self.assertEqual(response.status_code, 409)
        row = response.json()["blocked_review"][0]
        self.assertEqual(row["name"], "Region 2")
        self.assertIn("supply_center", [item["code"] for item in row["items"]])
        self.assertIn("frozen_setups", [item["code"] for item in row["items"]])
        self.board.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data, self.board.editor_state), before)

    def test_confirmed_blocking_preserves_id_geometry_and_sc_coordinate_and_removes_edges(self):
        geometry = deepcopy(self.board.geometry_data)
        self.block()
        region = next(row for row in self.board.map_data["regions"] if row["id"] == "r2")
        self.assertEqual((region["name"], region["terrain"], region["region_kind"], region["supply_center"]),
                         ("Region 2", "blocked", "blocked", False))
        self.assertEqual(self.board.geometry_data, geometry)
        self.assertTrue(self.board.map_data["connection_state"]["blocked_archive"]["r2"]["supply_center"])
        self.assertEqual(self.board.map_data["geographic_neighbors"]["r2"], ["r1", "r3"])
        self.assertFalse(any("r2" in (edge["from"], edge["to"]) for edge in self.board.map_data["connections"]))
        self.assertFalse(any({edge["from"], edge["to"]} == {"r1", "r3"} for edge in self.board.map_data["connections"]))
        page = self.client.get(reverse("map_editor", kwargs={"map_id": self.board.pk}))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "terrain-blocked")
        preview = diagnose_and_repair(self.board.map_data, self.board.geometry_data, smoothing=0, compute_terrain=True)
        self.assertEqual(geometry_properties(preview["geometry_data"], "r2")["sc_position"], {"x": 25, "y": 4})
        self.assertFalse(any(item["source_id"] == "r2" for item in preview["suggestions"]))
        next(row for row in preview["map_data"]["regions"] if row["id"] == "r3")["terrain"] = "sea"
        with self.assertRaisesMessage(GeometryRepairError, "blokkerte områder"):
            apply_operations(preview, [{"action": "remove", "source_id": "r2", "target_id": "r3"}])

    def test_embedded_units_and_ownership_cannot_be_deleted_by_a_confirmation(self):
        for field, value in (("units", [{"region": "r2", "nation": "country0", "type": "Army"}]),
                             ("territories", {"r2": "country0"}), ("extra_rules", {"assigned": "r2"})):
            original = deepcopy(self.board.map_data)
            self.board.map_data[field] = value
            self.board.save(update_fields=["map_data"])
            payload = self.payload()
            response = self.post(payload)
            self.assertEqual(response.status_code, 409)
            self.assertFalse(response.json()["can_confirm"])
            self.assertTrue(any(item["code"] == "assigned_data" for row in response.json()["blocked_review"] for item in row["items"]))
            payload["blocked_confirmation_token"] = response.json()["blocked_confirmation_token"]
            self.assertEqual(self.post(payload).status_code, 409)
            self.board.refresh_from_db()
            self.assertEqual(self.board.map_data[field], value)
            self.board.map_data = original
            self.board.save(update_fields=["map_data"])

    def test_confirmation_is_invalidated_when_review_or_revision_changes(self):
        payload = self.payload()
        response = self.post(payload)
        token = response.json()["blocked_confirmation_token"]
        self.board.map_data["regions"][2]["name"] = "New name requiring a new review"
        self.board.save(update_fields=["map_data"])
        payload["blocked_confirmation_token"] = token
        response = self.post(payload)
        self.assertEqual(response.status_code, 409)
        self.assertNotEqual(response.json()["blocked_confirmation_token"], token)
        self.board.map_data["version"] += 1
        self.board.save(update_fields=["map_data"])
        self.assertEqual(self.post(payload).status_code, 409)

    def test_manual_connections_are_archived_after_confirmation_and_not_restored_on_unblocking(self):
        state = self.board.map_data["connection_state"]
        state["authored_connections"] = [{"from": "r1", "to": "r2", "modes": ["army"]}]
        state["overrides"] = [{"from": "r2", "to": "r3", "mode": "army", "action": "remove"}]
        self.board.save(update_fields=["map_data"])
        self.block()
        archive = self.board.map_data["connection_state"]["blocked_archive"]["r2"]
        self.assertEqual(len(archive["authored_connections"]), 1)
        self.assertEqual(len(archive["overrides"]), 1)
        self.assertEqual(self.board.map_data["connection_state"]["authored_connections"], [])
        self.assertEqual(self.board.map_data["connection_state"]["overrides"], [])
        response = self.post(self.payload([{"id": "r2", "region_kind": "land"}]))
        self.assertEqual(response.status_code, 200, response.content)
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data["connection_state"]["authored_connections"], [])
        self.assertEqual(self.board.map_data["connection_state"]["overrides"], [])
        self.assertTrue(self.board.map_data["connection_state"]["blocked_archive"]["r2"])

    def test_blocking_and_new_approval_leave_old_version_setup_and_test_party_untouched(self):
        complete_map(self.board.pk, self.board.map_data["version"])
        approved = MapVersion.objects.get(map_template=self.board)
        party = create_test_game(self.owner, self.setup)
        original = deepcopy((approved.map_rules, approved.geometry_data, self.setup.setup_data,
                             self.setup.map_rules, party.map_snapshot, party.setup_snapshot))
        self.block()
        complete_map(self.board.pk, self.board.map_data["version"])
        approved.refresh_from_db(); self.setup.refresh_from_db(); party.refresh_from_db()
        self.assertEqual((approved.map_rules, approved.geometry_data, self.setup.setup_data,
                          self.setup.map_rules, party.map_snapshot, party.setup_snapshot), original)
        self.assertEqual(MapVersion.objects.filter(map_template=self.board).count(), 2)
        new = snapshot_map(self.board)
        self.assertEqual(next(region for region in new["map_rules"]["regions"] if region["id"] == "r2")["terrain"], "blocked")

    def test_setup_rejects_each_assignment_and_each_unit_type_on_a_blocked_region(self):
        self.block()
        board = self.board.map_data
        before = deepcopy(self.setup.setup_data)
        for field in ("territories", "homes", "supply_centers"):
            data = deepcopy(before)
            data[field]["r2"] = "country0"
            with self.subTest(field=field), self.assertRaisesMessage(ValueError, "blokkert"):
                validate_setup(data, board)
        for kind in ("Army", "Fleet"):
            data = deepcopy(before)
            data["units"].append({"region": "r2", "nation": "country0", "type": kind})
            with self.subTest(kind=kind), self.assertRaisesMessage(ValueError, "blokkert"):
                validate_setup(data, board)
        self.assertEqual(self.setup.setup_data, before)

    def test_blocked_land_is_excluded_from_conquest_limits_and_full_control(self):
        self.block()
        complete_map(self.board.pk, self.board.map_data["version"])
        setup = StartSetup.objects.create(owner=self.owner, map_template=self.board, name="With mountain",
            setup_data=deepcopy(self.setup.setup_data), **snapshot_map(self.board))
        rules = default_rules(setup.map_rules, setup.setup_data)
        rules["victory"].update(sc=None, territories=4)
        with self.assertRaisesMessage(ValueError, "mellom 1 og 3"):
            validate_rules(rules, setup.map_rules, setup.setup_data)
        party = create_test_game(self.owner, setup)
        fill_test_seats(party.pk, self.owner)
        party = start_party(party.pk, self.owner)
        party.rules["victory"] = {"full": True}
        party.territories = {"r0": "country0", "r1": "country0", "r3": "country0"}
        party.position_data["supply_centers"] = deepcopy(party.territories)
        self.assertTrue(evaluate_victory(party, check_sc=True, check_territories=True))
        self.assertEqual(party.result["winners"], ["country0"])

    def test_legacy_form_and_unauthorized_wizard_cannot_bypass_conflict_review(self):
        before = deepcopy(self.board.map_data)
        self.client.post(reverse("map_editor", kwargs={"map_id": self.board.pk}),
                         {"region_id": "r2", "name": "Mountain", "terrain": "blocked"})
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data, before)
        self.client.force_login(self.other)
        self.assertEqual(self.post(self.payload()).status_code, 403)
