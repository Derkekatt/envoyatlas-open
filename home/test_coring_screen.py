"""Coring stays optional, private and usable through the real player API."""
from copy import deepcopy
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils.translation import override

from .gameplay import phase_key, process_phase, save_order
from .models import PartyOrder
from .party_service import join_party, open_registration, start_party
from .play_screen import legal_options, outcome_text, screen_data
from .test_parties import fixture_draft, fixture_setup


class CoringScreenTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_user("coring-screen-owner")
        self.alice = users.objects.create_user("coring-screen-alice")
        self.bob = users.objects.create_user("coring-screen-bob")
        board, setup = fixture_setup(self.owner, region_count=5, nation_count=2)
        self.party = open_registration(fixture_draft(self.owner, board, setup).pk, self.owner)
        join_party(self.party.pk, self.alice, nation="country0")
        join_party(self.party.pk, self.bob, nation="country1")
        self.party = start_party(self.party.pk, self.owner)
        self.party.position_data["units"] = {"r2": {"nation": "country0", "type": "Army"},
                                               "r1": {"nation": "country1", "type": "Army"}}
        self.party.position_data["supply_centers"]["r2"] = "country0"
        self.party.save(update_fields=["position_data"])
        self.url = reverse("play_data", kwargs={"party_id": self.party.pk})
        self.action = reverse("play_action", kwargs={"party_id": self.party.pk})
        self.client.force_login(self.alice)

    def enable(self):
        self.party.rules["variants"] = {"coring": True}
        self.party.save(update_fields=["rules"])

    def save_core(self):
        return self.client.post(self.action, {"action": "save", "phase_key": phase_key(self.party),
            "order": {"kind": "core", "from": "r2"}}, content_type="application/json")

    def advance(self):
        self.assertTrue(process_phase(self.party.pk, now=self.party.phase_deadline))
        self.party.refresh_from_db()

    def test_default_off_hides_and_rejects_core_without_go_order(self):
        data = self.client.get(self.url).json()
        self.assertFalse(data["coring"]["enabled"])
        self.assertNotIn("core", {row["id"] for row in data["order_kinds"]})
        self.assertFalse(data["sources"][0]["can_core"])
        with patch("home.engine_runtime.resolve_position") as engine:
            self.assertEqual(self.save_core().status_code, 400)
            response = self.client.get(self.url, {"options": 1, "from": "r2", "kind": "core"})
            self.assertEqual(response.status_code, 400)
            engine.assert_not_called()
        self.assertFalse(PartyOrder.objects.filter(party=self.party).exists())

    def test_explicit_orders_reload_and_do_not_reveal_another_players_order(self):
        self.enable()
        save_order(self.party.pk, self.bob, "country1", {"kind": "hold", "from": "r1"}, phase_key(self.party))
        for language, expected in (("nb", "Gjør til byggesenter"), ("en-gb", "Core supply centre")):
            self.client.cookies["envoyatlas_language"] = language
            data = self.client.get(self.url).json()
            self.assertEqual(data["orders"], [])
            self.assertIn(expected, next(row["name"] for row in data["order_kinds"] if row["id"] == "core"))
            self.assertTrue(next(row for row in data["sources"] if row["id"] == "r2")["can_core"])
            response = self.client.get(self.url, {"options": 1, "from": "r2", "kind": "core"})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["stage"], "none")
            self.assertEqual(response.json()["targets"], [])
            self.assertEqual(self.client.get(self.url, {"options": 1, "from": "r1", "kind": "core"}).status_code, 400)
        self.assertEqual(self.save_core().status_code, 200)
        data = self.client.get(self.url).json()
        self.assertEqual([row["order"] for row in data["orders"]], [{"kind": "core", "from": "r2"}])
        self.assertEqual(data["coring"]["progress"], [])  # Saving alone never advances coring.
        self.assertEqual(data["phase"]["missing_orders"], 0)

    def test_history_reads_its_own_progress_before_and_after_completion(self):
        self.enable()
        self.assertEqual(self.save_core().status_code, 200)
        self.advance()
        first = self.party.phase_history.filter(before__phase__type="Movement").order_by("id").first()
        live = screen_data(self.party, "country0")
        self.assertEqual(live["coring"]["progress"][0]["count"], 1)
        self.assertEqual(live["sources"][0]["core_progress"], 1)
        self.assertEqual(self.save_core().status_code, 200)
        self.advance()
        completed = deepcopy(self.party.phase_meta["coring"])
        self.assertEqual(completed["completed"]["country0"], ["r2"])
        self.assertEqual(screen_data(self.party, "country0")["coring"]["completed"]["country0"], ["r2"])
        before = screen_data(self.party, "country0", record=first, stage="before")
        after = screen_data(self.party, "country0", record=first, stage="after")
        self.assertFalse(before["coring"]["progress"])
        self.assertFalse(before["coring"]["completed"])
        self.assertEqual(after["coring"]["progress"][0]["count"], 1)
        self.assertFalse(after["coring"]["completed"])
        self.assertTrue(next(row for row in after["orders"] if row["order"]["kind"] == "core")["succeeded"])
        self.assertFalse(after["phase"]["can_edit"])
        self.assertEqual(self.party.phase_meta["coring"], completed)

    def test_interruption_is_visible_even_if_the_next_order_is_a_normal_hold(self):
        self.enable()
        self.save_core()
        self.advance()
        save_order(self.party.pk, self.alice, "country0", {"kind": "hold", "from": "r2"}, phase_key(self.party))
        self.advance()
        with override("en-gb"):
            data = screen_data(self.party, "country0")
        notice = data["coring"]["last_results"][0]
        self.assertEqual(notice["status"], "CoreInterrupted:not_ordered")
        self.assertIn("not ordered to core", notice["text"])
        self.assertEqual(notice["name"], "Region 2")
        self.assertFalse(data["coring"]["progress"])

    def test_build_options_validate_with_earned_rights_and_keep_original_homes(self):
        self.enable()
        homes = deepcopy(self.party.setup_rules["homes"])
        self.party.phase_meta["coring"] = {"completed": {"country0": ["r2"]}}
        self.party.position_data["phase"] = {"year": 1901, "season": "Fall", "type": "Adjustment"}
        self.party.position_data["units"] = {"r3": {"nation": "country0", "type": "Army"},
                                                "r1": {"nation": "country1", "type": "Army"}}
        options = legal_options(self.party, "country0", "r2", "build", unit_type="Army")
        self.assertEqual(options["targets"], ["r2"])
        self.assertEqual(self.party.setup_rules["homes"], homes)

    def test_targetless_fallback_post_preserves_the_same_private_core_order(self):
        self.enable()
        page = reverse("party_play", kwargs={"party_id": self.party.pk})
        response = self.client.post(page, {"action": "save", "phase_key": phase_key(self.party),
            "kind": "core", "from": "r2", "to": "r3", "target": "r1", "unit_type": "Fleet"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(self.party.phase_orders.get().order, {"kind": "core", "from": "r2"})
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(self.url).json()["orders"], [])

    def test_result_descriptions_and_fallback_are_translated(self):
        self.enable()
        page = reverse("party_play", kwargs={"party_id": self.party.pk})
        for language, action, result, history_heading in (
            ("nb", "Gjør til byggesenter", "Coring ble avbrutt av et angrep", "Historikk og resultater"),
            ("en-gb", "Core supply centre", "Coring was interrupted by another power's attack", "History and results"),
        ):
            self.client.cookies["envoyatlas_language"] = language
            response = self.client.get(page, {"view": "orders"})
            self.assertContains(response, action)
            self.assertContains(response, 'data-can-core="yes"')
            self.assertContains(response, 'data-unit-type="Army"')
            self.assertContains(response, 'id="phase-order-form"')
            self.assertContains(response, 'id="simple-play-history"')
            map_response = self.client.get(page)
            self.assertContains(map_response, history_heading)
            self.assertContains(map_response, 'href="#play-history"')
            self.assertContains(map_response, 'id="play-history"')
            self.assertNotContains(map_response, 'id="phase-order-form"')
            self.assertNotContains(map_response, 'id="play-fallback"')
            with override(language):
                self.assertIn(result, outcome_text("CoreInterrupted:attack"))
                self.assertNotIn("CoreInterrupted:", outcome_text("CoreInterrupted:unit_changed"))
