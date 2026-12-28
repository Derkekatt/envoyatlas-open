"""Visual orders use real GoDip validation and preserve private server state."""
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone
from shapely.geometry import Point

from .testing_helpers import VerifiedAdminClient
from .gameplay import phase_key, process_phase, save_order
from .models import PartyOrder
from .party_service import join_party, open_registration, start_party
from .play_screen import location_geometry, screen_data
from .test_coast_names import coast_board
from .test_game_service import create_test_game, fill_test_seats
from .test_parties import fixture_draft, fixture_setup
from .coast_names import snapshot_coast_metadata
from .godip_export import export_map
from .map_symbols import geometry_analysis


class VisualPlayTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model()
        self.admin = users.objects.create_user("visual-admin", is_staff=True)
        self.alice = users.objects.create_user("visual-alice")
        self.bob = users.objects.create_user("visual-bob")
        self.outside = users.objects.create_user("visual-outside")
        self.board, self.setup = fixture_setup(self.admin, region_count=4, nation_count=2)
        self.party = open_registration(fixture_draft(self.admin, self.board, self.setup).pk, self.admin)
        join_party(self.party.pk, self.alice, nation="country0")
        join_party(self.party.pk, self.bob, nation="country1")
        self.party = start_party(self.party.pk, self.admin)
        self.url = reverse("play_data", kwargs={"party_id": self.party.pk})
        self.action = reverse("play_action", kwargs={"party_id": self.party.pk})
        self.client.force_login(self.alice)

    def post(self, action="save", **values):
        return self.client.post(self.action, {"action": action, "phase_key": phase_key(self.party), **values}, content_type="application/json")

    def test_map_order_options_save_read_change_delete_and_readiness(self):
        data = self.client.get(self.url).json()
        self.assertTrue(data["phase"]["can_edit"])
        self.assertIn("forhandling og ordre", data["phase"]["label"])
        self.assertEqual(data["phase"]["missing_orders"], 1)
        self.assertEqual(len(data["units"]), 2)
        self.assertEqual({unit["selectable"] for unit in data["units"] if unit["nation"] == "country1"}, {False})
        options = self.client.get(self.url, {"options": 1, "from": "r0", "kind": "move"}).json()
        self.assertEqual(options["targets"], ["r1"])
        response = self.post(order={"kind": "move", "from": "r0", "to": "r1"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["data"]["phase"]["missing_orders"], 0)
        self.assertIn("Hæren i Region 0 flytter til Region 1", response.json()["data"]["orders"][0]["text"])
        self.assertEqual(self.client.get(self.url).json()["orders"][0]["order"]["to"], "r1")
        self.assertTrue(self.post("ready", ready=True).json()["ok"])
        self.assertIn("country0", self.client.get(self.url).json()["readiness"]["ready_nations"])
        self.assertEqual(self.post(order={"kind": "hold", "from": "r0"}).status_code, 200)
        self.assertNotIn("country0", self.client.get(self.url).json()["readiness"]["ready_nations"])
        self.assertEqual(PartyOrder.objects.filter(party=self.party).count(), 1)
        self.assertEqual(self.post("delete", province="r0").status_code, 200)
        self.assertFalse(self.client.get(self.url).json()["orders"])

    def test_play_response_prepares_coast_points_once(self):
        # The layout is computed once and stored (stored_layout.py); the next
        # response reads it and computes nothing.
        from .coast_names import coast_display_context
        from .map_layout import unit_anchor_context
        from .stored_layout import clear_memory
        clear_memory()
        for expected in (1, 0):
            with patch("home.coast_names.coast_display_context", wraps=coast_display_context) as coasts, \
                    patch("home.map_layout.unit_anchor_context", wraps=unit_anchor_context) as anchors:
                response = self.client.get(self.url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(coasts.call_count, expected)
            self.assertEqual(anchors.call_count, expected)
            self.assertTrue(response.json()["locations"])
            self.assertTrue(response.json()["map"]["regions"])
            clear_memory()

    def test_invalid_move_and_foreign_unit_options_cannot_be_saved(self):
        for order in ({"kind": "move", "from": "r0", "to": "r3"}, {"kind": "hold", "from": "r1"}):
            with self.subTest(order=order):
                self.assertIn(self.post(order=order).status_code, (400, 403))
        self.assertFalse(self.party.phase_orders.exists())
        self.assertEqual(self.client.get(self.url, {"options": 1, "from": "r1", "kind": "move"}).status_code, 400)

    def test_other_orders_never_appear_in_json_or_options(self):
        save_order(self.party.pk, self.bob, "country1", {"kind": "move", "from": "r1", "to": "r2"}, phase_key(self.party))
        self.assertEqual(self.client.get(self.url).json()["orders"], [])
        self.assertEqual(self.client.get(self.url, {"nation": "country1"}).status_code, 403)
        self.assertEqual(self.post(nation="country1", order={"kind": "hold", "from": "r1"}).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(self.url).json()["orders"], [])
        self.assertEqual(self.post(nation="country1", order={"kind": "hold", "from": "r1"}).status_code, 403)
        self.client.force_login(self.outside)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_options_support_other_country_without_reading_their_orders(self):
        options = self.client.get(self.url, {"options": 1, "from": "r0", "kind": "support_hold"}).json()
        self.assertEqual(options["units"], ["r1"])
        response = self.post(order={"kind": "support_hold", "from": "r0", "target": "r1"})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("støtter enheten i Region 1", response.json()["data"]["orders"][0]["text"])

    def test_history_is_complete_public_readonly_and_cannot_cross_parties(self):
        save_order(self.party.pk, self.bob, "country1", {"kind": "move", "from": "r1", "to": "r2"}, phase_key(self.party))
        process_phase(self.party.pk, now=self.party.phase_deadline)
        self.party.refresh_from_db()
        record = self.party.phase_history.first()
        data = self.client.get(self.url, {"record": record.pk, "stage": "before"}).json()
        self.assertFalse(data["phase"]["can_edit"])
        self.assertTrue(any(row["order"].get("to") == "r2" for row in data["orders"]))
        before = deepcopy((self.party.position_data, self.party.territories))
        after = self.client.get(self.url, {"record": record.pk, "stage": "after"}).json()
        self.assertTrue(any(unit["location"] == "r2" for unit in after["units"]))
        self.assertTrue(after["history_view"]["outcomes"])
        other = create_test_game(self.admin, self.setup)
        fill_test_seats(other.pk, self.admin)
        other = start_party(other.pk, self.admin)
        process_phase(other.pk, now=other.phase_deadline)
        self.assertEqual(self.client.get(self.url, {"record": other.phase_history.first().pk}).status_code, 404)
        self.party.refresh_from_db()
        self.assertEqual((self.party.position_data, self.party.territories), before)

    def test_expired_and_stale_phase_reject_json_without_changing_orders(self):
        self.party.phase_deadline = timezone.now() - timedelta(seconds=1)
        self.party.save(update_fields=["phase_deadline"])
        self.assertEqual(self.post(order={"kind": "hold", "from": "r0"}).status_code, 400)
        self.assertEqual(self.post("ready", ready=True).status_code, 400)
        self.assertFalse(self.party.phase_orders.exists())
        self.assertEqual(self.post(phase_key="older-phase", order={"kind": "hold", "from": "r0"}).status_code, 409)

    def test_json_actions_keep_csrf_protection(self):
        from django.test import Client
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.alice)
        self.assertEqual(protected.post(self.action, {"action": "ready", "ready": True, "phase_key": phase_key(self.party)}, content_type="application/json").status_code, 403)

    def test_admin_can_switch_test_countries_but_regular_user_cannot(self):
        party = create_test_game(self.admin, self.setup)
        fill_test_seats(party.pk, self.admin)
        party = start_party(party.pk, self.admin)
        url = reverse("test_play_data", kwargs={"party_id": party.pk})
        action = reverse("test_play_action", kwargs={"party_id": party.pk})
        self.assertEqual(self.client.get(url).status_code, 403)
        self.client.force_login(self.admin)
        for nation, source in (("country0", "r0"), ("country1", "r1")):
            response = self.client.post(action, {"action": "save", "nation": nation, "phase_key": phase_key(party),
                                                "order": {"kind": "hold", "from": source}}, content_type="application/json")
            self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(len(self.client.get(url).json()["orders"]), 2)

    def test_start_confirmation_rechecks_phase_after_an_intervening_restart(self):
        party = create_test_game(self.admin, self.setup)
        party.rules["start_units"]["mode"] = "players"
        party.save(update_fields=["rules"])
        fill_test_seats(party.pk, self.admin)
        party = start_party(party.pk, self.admin)
        old = deepcopy(party)
        # An administrator restart happens between the initial view read and
        # the service's write lock. A late confirmation belongs to the old game.
        party.started_at += timedelta(seconds=1)
        party.save(update_fields=["started_at"])
        self.client.force_login(self.admin)
        with patch("home.play_api._access", return_value=(old, "country0")):
            response = self.client.post(reverse("test_play_action", kwargs={"party_id": party.pk}),
                {"action": "start_units", "phase_key": phase_key(old), "nation": "country0",
                 "units": [{"region": "r0", "type": "Army", "nation": "country0"}]}, content_type="application/json")
        self.assertEqual(response.status_code, 400)
        party.refresh_from_db()
        self.assertEqual(party.start_selections, {})


class CoastPlacementTests(TestCase):
    def test_named_fleets_have_distinct_inside_anchors_away_from_sc(self):
        from types import SimpleNamespace
        board, geometry, _ = coast_board()
        snapshot = snapshot_coast_metadata(board, geometry)
        party = SimpleNamespace(map_snapshot=export_map(board, geometry), geometry_snapshot=snapshot)
        before = deepcopy(snapshot)
        locations, coasts = location_geometry(party)
        shape = geometry_analysis(snapshot).shapes["port"]
        north, south = locations["port/north"], locations["port/south"]
        self.assertTrue(shape.contains(Point(north["x"], north["y"])))
        self.assertTrue(shape.contains(Point(south["x"], south["y"])))
        self.assertGreater(north["y"], south["y"])
        self.assertNotEqual((north["x"], north["y"]), (south["x"], south["y"]))
        self.assertEqual(coasts["port"]["north"]["x"], north["x"])
        self.assertEqual(snapshot, before)

