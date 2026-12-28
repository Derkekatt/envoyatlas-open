"""Alternative starts, victory timing, password separation and actual worker starts."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from io import StringIO
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password
from django.core.management import call_command
from django.db import OperationalError, close_old_connections
from .testing_helpers import NorwegianTestCase as TestCase, NorwegianTransactionTestCase as TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from . import test_parties as fixtures
from .models import Party, PartyParticipant
from .party_forms import PartySettingsForm
from .party_rules import (default_rules, evaluate_victory, party_rules, record_phase_result,
                          resolve_start_units, validate_start_selection)
from .party_service import (join_party, open_registration, save_draft_settings, start_party,
                            submit_start_units, surrender_party, tick_auto_starts, update_settings)


class PartyRulesTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("rules-owner", password="Account-only-password")
        self.alice = get_user_model().objects.create_user("rules-alice")
        self.bob = get_user_model().objects.create_user("rules-bob")
        self.source, self.setup = fixtures.fixture_setup(self.owner, region_count=4, nation_count=3)

    def party(self, **changes):
        return open_registration(fixtures.fixture_draft(self.owner, self.source, self.setup, **changes).pk, self.owner)

    def full(self, party):
        for i, user in enumerate((self.owner, self.alice, self.bob)):
            join_party(party.pk, user, nation=f"country{i}")

    def test_player_start_phase_defaults_and_reloaded_choices_use_actual_engine(self):
        party = self.party()
        source_before, setup_before = deepcopy(self.source.map_data), deepcopy(self.setup.setup_data)
        party.rules = default_rules(party.map_snapshot, party.setup_snapshot)
        party.rules["start_units"]["mode"] = "players"
        party.save()
        self.full(party)
        now = timezone.now()
        party = start_party(party.pk, self.owner, now=now)
        self.assertEqual(party.position_data["phase"]["type"], "StartUnits")
        self.assertFalse(party.position_data["units"])
        self.assertEqual(party.phase_deadline, now + timedelta(hours=48))
        submit_start_units(party.pk, self.alice, "country1", [{"region": "r1", "type": "Army"}])
        party.refresh_from_db()
        self.assertEqual(party.start_selections["country1"][0]["nation"], "country1")
        resolve_start_units(party, now=now + timedelta(hours=48))
        party.refresh_from_db()
        self.assertEqual(party.position_data["phase"], {"year": 1901, "season": "Spring", "type": "Movement"})
        self.assertEqual(len(party.position_data["units"]), 3)
        self.assertEqual(party.movement_count, 0)
        self.assertEqual(party.phase_deadline, now + timedelta(hours=48, days=7))
        self.assertEqual(party.result["events"][-1]["default_nations"], ["country0", "country2"])
        self.source.refresh_from_db(); self.setup.refresh_from_db()
        self.assertEqual(self.source.map_data, source_before)
        self.assertEqual(self.setup.setup_data, setup_before)
        with self.assertRaises(ValueError):
            resolve_start_units(party)

    def test_player_choices_reject_other_country_duplicate_and_expired(self):
        party = self.party()
        party.rules["start_units"]["mode"] = "players"
        party.save()
        self.full(party)
        party = start_party(party.pk, self.owner)
        with self.assertRaises(PermissionError):
            submit_start_units(party.pk, self.alice, "country0", [{"region": "r0", "type": "Army"}])
        for units in ([{"region": "r0", "type": "Army"}], [{"region": "r1", "type": "Fleet"}],
                      [{"region": "r1", "type": "Army"}, {"region": "r1", "type": "Army"}]):
            with self.assertRaises(ValueError):
                submit_start_units(party.pk, self.alice, "country1", units)
        party.phase_deadline = timezone.now() - timedelta(seconds=1)
        party.save(update_fields=["phase_deadline"])
        with self.assertRaisesMessage(ValueError, "utløpt"):
            submit_start_units(party.pk, self.alice, "country1", [{"region": "r1", "type": "Army"}])

    def test_start_fleet_requires_explicit_valid_coast_and_one_unit_per_province(self):
        party = self.party()
        region = party.map_snapshot["regions"][0]
        region.update(terrain="coast", coasts=["north", "south"])
        party.rules["start_units"]["mode"] = "players"
        for location in ("r0", "r0/missing"):
            with self.assertRaises(ValueError):
                validate_start_selection(party, "country0", [{"region": location, "type": "Fleet"}])
        self.assertEqual(validate_start_selection(party, "country0", [{"region": "r0/north", "type": "Fleet"}])[0]["region"], "r0/north")
        # Two source-defined places make two choices valid in count, so the
        # following assertion reaches the one-unit-per-province check.
        party.setup_snapshot["units"].append({"region": "r3", "nation": "country0", "type": "Army"})
        party.setup_snapshot["homes"]["r3"] = "country0"
        party.setup_snapshot["supply_centers"]["r3"] = "country0"
        with self.assertRaisesMessage(ValueError, "høyst én"):
            validate_start_selection(party, "country0", [{"region": "r0/north", "type": "Fleet"}, {"region": "r0/south", "type": "Fleet"}])

    def test_alternative_start_does_not_require_preplaced_template_units(self):
        self.setup.setup_data["units"] = []
        self.setup.save()
        party = self.party(start_units_mode="players")
        self.full(party)
        party = start_party(party.pk, self.owner)
        self.assertEqual(party.position_data["phase"]["type"], "StartUnits")
        self.assertEqual(party.setup_snapshot["units"], [])
        resolve_start_units(party)
        self.assertEqual(len(party.position_data["units"]), 3)
        self.setup.refresh_from_db()
        self.assertEqual(self.setup.setup_data["units"], [])

    def test_victory_form_limits_and_multiple_conditions(self):
        data = fixtures.settings_data(rules_version="1", victory_sc_enabled="on", victory_sc_target=5)
        form = PartySettingsForm(data, board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertFalse(form.is_valid())
        self.assertIn("mellom 1 og 4", str(form.errors))
        data.update(victory_sc_target=3, victory_territories_enabled="on", victory_territories_target=2, victory_surrender="on")
        form = PartySettingsForm(data, board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["rules"]["victory"]["sc"], 3)
        self.assertEqual(form.cleaned_data["rules"]["victory"]["territories"], 2)
        self.assertTrue(form.cleaned_data["rules"]["victory"]["surrender"])

    def running(self, **victory):
        party = self.party()
        self.full(party)
        party = start_party(party.pk, self.owner)
        party.rules["victory"] = {"sc": None, "territories": None, "full": False, "movement_limit": None, "surrender": False, **victory}
        party.save()
        return party

    def test_sc_checked_only_after_autumn_retreat_and_shared_winners(self):
        party = self.running(sc=1)
        party.position_data["phase"] = {"year": 1901, "season": "Spring", "type": "Retreat"}
        self.assertFalse(record_phase_result(party, previous_phase={"type": "Movement", "season": "Spring"}))
        self.assertEqual(party.movement_count, 1)
        party.position_data["phase"] = {"year": 1901, "season": "Fall", "type": "Movement"}
        self.assertFalse(record_phase_result(party, previous_phase={"type": "Retreat", "season": "Spring"}))
        party.position_data["phase"]["type"] = "Retreat"
        self.assertFalse(record_phase_result(party, previous_phase={"type": "Movement", "season": "Fall"}))
        party.position_data["phase"]["type"] = "Adjustment"
        self.assertTrue(record_phase_result(party, previous_phase={"type": "Retreat", "season": "Fall"}))
        self.assertEqual(party.result["winners"], ["country0", "country1", "country2"])
        self.assertEqual(party.result["condition"], "sc")
        self.assertEqual(party.status, "finished")

    def test_successful_occupation_ownership_persists_after_unit_leaves(self):
        party = self.running(territories=4)
        party.position_data["units"] = {"r3": {"nation": "country0", "type": "Army"}}
        party.position_data["phase"]["type"] = "Retreat"
        record_phase_result(party, previous_phase={"type": "Movement", "season": "Spring"})
        self.assertEqual(party.territories["r3"], "country0")
        party.position_data["units"] = {}
        party.position_data["phase"]["type"] = "Movement"
        record_phase_result(party, previous_phase={"type": "Retreat", "season": "Spring"})
        self.assertEqual(party.territories["r3"], "country0")
        party.position_data["units"] = {"r3": {"nation": "country1", "type": "Army"}}
        record_phase_result(party, previous_phase={"type": "Movement", "season": "Spring"})
        self.assertEqual(party.territories["r3"], "country1")

    def test_territories_ends_after_retreat_and_move_limit_uses_tied_sc(self):
        party = self.running(territories=2)
        party.position_data["units"] = {"r3": {"nation": "country0", "type": "Army"}}
        party.position_data["phase"]["type"] = "Retreat"
        self.assertFalse(record_phase_result(party, previous_phase={"type": "Movement", "season": "Spring"}))
        party.position_data["phase"]["type"] = "Movement"
        self.assertTrue(record_phase_result(party, previous_phase={"type": "Retreat", "season": "Spring"}))
        self.assertEqual(party.result["winners"], ["country0"])
        second = self.running(movement_limit=1)
        second.position_data["phase"]["type"] = "Retreat"
        self.assertFalse(record_phase_result(second, previous_phase={"type": "Movement", "season": "Fall"}))
        second.position_data["phase"]["type"] = "Adjustment"
        self.assertTrue(record_phase_result(second, previous_phase={"type": "Retreat", "season": "Fall"}))
        self.assertEqual(second.movement_count, 1)
        self.assertEqual(second.result["winners"], ["country0", "country1", "country2"])

    def test_full_control_ignores_sea_and_requires_all_centers(self):
        party = self.running(full=True)
        party.map_snapshot["regions"].append({"id": "sea", "terrain": "sea", "supply_center": False})
        party.territories = {f"r{i}": "country0" for i in range(4)}
        self.assertFalse(evaluate_victory(party, check_sc=True, check_territories=True))
        party.position_data["supply_centers"] = {f"r{i}": "country0" for i in range(4)}
        self.assertTrue(evaluate_victory(party, check_sc=True, check_territories=True))
        self.assertEqual(party.result["winners"], ["country0"])

    def test_surrender_explicit_only_and_no_winner_if_all_have_surrendered(self):
        party = self.running(surrender=True)
        self.assertFalse(evaluate_victory(party, check_surrender=True))
        surrender_party(party.pk, self.alice)
        party.refresh_from_db(); self.assertEqual(party.status, "running")
        surrender_party(party.pk, self.bob)
        party.refresh_from_db(); self.assertEqual(party.result["winners"], ["country0"])
        second = self.running(surrender=True)
        second.participants.update(surrendered_at=timezone.now())
        self.assertTrue(evaluate_victory(second, check_surrender=True))
        self.assertEqual(second.result["winners"], [])

    def test_rules_locked_at_start_and_password_never_account_password(self):
        party = self.party(access="password", party_password="Only-game-password")
        account_hash = self.owner.password
        party, errors = update_settings(party.pk, self.owner, fixtures.settings_data(access="password", party_password=""))
        self.assertIsNone(errors)
        self.assertTrue(check_password("Only-game-password", party.password_hash))
        party, errors = update_settings(party.pk, self.owner, fixtures.settings_data(access="open"))
        self.assertIsNone(errors); self.assertEqual(party.access, "open"); self.assertEqual(party.password_hash, "")
        self.owner.refresh_from_db(); self.assertEqual(self.owner.password, account_hash)
        self.full(party); start_party(party.pk, self.owner)
        with self.assertRaisesMessage(ValueError, "før partiet starter"):
            update_settings(party.pk, self.owner, fixtures.settings_data())

    def test_neutralize_random_assigns_before_removal_preserves_originals_and_neutral_sc(self):
        party = self.party(assignment="random", start_mode="at")
        party.rules["auto"] = {"minimum": 2, "unfilled": "neutralize"}
        party.registration_deadline = timezone.now() - timedelta(seconds=1)
        party.save()
        source, setup = deepcopy(self.source.map_data), deepcopy(self.setup.setup_data)
        join_party(party.pk, self.alice); join_party(party.pk, self.bob)
        outcome = tick_auto_starts()
        self.assertEqual(outcome, {"started": 1, "errors": []})
        party.refresh_from_db()
        occupied = set(party.participants.values_list("nation", flat=True))
        self.assertEqual(set(party.setup_rules["nations"]), occupied)
        self.assertEqual(len(occupied), 2)
        self.assertEqual(len(party.setup_rules["units"]), 2)
        self.assertEqual(set(party.setup_rules["homes"]), occupied)
        self.assertEqual(len(party.map_snapshot["regions"]), 4)
        self.assertEqual(sum(owner == "Neutral" for owner in party.position_data["supply_centers"].values()), 2)
        self.assertTrue(all(owner in occupied for owner in party.territories.values()))
        self.assertEqual(tick_auto_starts()["started"], 0)
        self.source.refresh_from_db(); self.setup.refresh_from_db()
        self.assertEqual(self.source.map_data, source); self.assertEqual(self.setup.setup_data, setup)

    def test_at_time_wait_keeps_admission_open_and_minimum_blocks(self):
        party = self.party(start_mode="at")
        party.registration_deadline = timezone.now() - timedelta(seconds=1)
        party.save()
        join_party(party.pk, self.alice, nation="country0")
        self.assertEqual(tick_auto_starts()["started"], 0)
        party.rules["auto"]["unfilled"] = "neutralize"
        party.rules["auto"]["minimum"] = 3
        party.save()
        join_party(party.pk, self.bob, nation="country1")
        self.assertEqual(tick_auto_starts()["started"], 0)
        join_party(party.pk, self.owner, nation="country2")
        self.assertEqual(tick_auto_starts()["started"], 1)

    def test_worker_once_starts_a_full_game_without_any_browser_request(self):
        party = self.party(start_mode="full")
        self.full(party)
        output = StringIO()
        # The worker closes stale connections between rounds; inside this test
        # transaction that would close the test's own PostgreSQL connection.
        with patch("home.management.commands.run_game_worker.close_old_connections"):
            call_command("run_game_worker", once=True, stdout=output)
        party.refresh_from_db()
        self.assertEqual(party.status, "running")
        self.assertIn("startet 1", output.getvalue())
        self.assertEqual(party.events.filter(kind="start").count(), 1)

    def test_player_start_form_roundtrip_permissions_and_escaped_password(self):
        party = self.party(start_units_mode="players")
        self.full(party)
        party = start_party(party.pk, self.owner)
        self.client.force_login(self.alice)
        url = reverse("party_lobby", kwargs={"party_id": party.pk}) + "?info=1"
        page = self.client.get(url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Lagre startenheter")
        self.assertContains(page, 'name="start_unit_r1"')
        self.assertNotContains(page, 'name="start_unit_r0"')
        response = self.client.post(reverse("party_start_units", kwargs={"party_id": party.pk}), {"start_unit_r1": "Army:r1"})
        self.assertEqual(response.status_code, 302)
        party.refresh_from_db()
        self.assertEqual(party.start_selections["country1"][0]["region"], "r1")
        self.assertTrue(self.client.get(url).context["start_units_saved"])
        self.assertFalse(self.client.get(url).context["can_choose_start_units"])
        self.assertContains(self.client.get(url + "&edit_start=1"), 'value="Army:r1" selected')
        self.client.force_login(self.owner)
        denied = self.client.post(reverse("party_start_units", kwargs={"party_id": party.pk}), {"start_unit_r1": "Army:r1"})
        self.assertEqual(denied.status_code, 302)
        party.refresh_from_db()
        self.assertNotIn("country0", party.start_selections)

    def test_password_attributes_and_neutralization_impact_are_real_server_fields(self):
        party = self.party(access="password", party_password="Party-only-not-account")
        self.client.force_login(self.owner)
        page = self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'autocomplete="new-password"')
        self.assertNotContains(page, 'name="remove_password"')
        self.assertContains(page, 'name="access"')
        self.assertContains(page, "Hjemmesentre / enheter som fjernes")
        self.assertNotContains(page, "Party-only-not-account")
        self.assertNotContains(page, self.owner.password)
        data = fixtures.settings_data(start_mode="at", unfilled_action="neutralize", minimum_players=2)
        form = PartySettingsForm(data, board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertFalse(form.is_valid())
        self.assertIn("confirm_neutralize", form.errors)
        data["confirm_neutralize"] = "on"
        form = PartySettingsForm(data, board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertTrue(form.is_valid(), form.errors)

    def test_test_parties_are_hidden_and_normal_post_routes_cannot_access_them(self):
        party = self.party()
        party.is_test = True
        party.save()
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get(reverse("party_mine")), party.name)
        for route in ("party_lobby", "party_start", "party_join", "party_settings", "party_surrender", "party_start_units"):
            url = reverse(route, kwargs={"party_id": party.pk})
            result = self.client.get(url) if route == "party_lobby" else self.client.post(url, {})
            self.assertEqual(result.status_code, 404, route)
        with self.assertRaises(PermissionError):
            start_party(party.pk, self.owner)


class ConcurrentAutomaticStartTests(TransactionTestCase):
    def test_two_workers_start_once_or_retry_sqlite_lock(self):
        owner = get_user_model().objects.create_user("parallel-owner")
        alice = get_user_model().objects.create_user("parallel-alice")
        source, setup = fixtures.fixture_setup(owner, region_count=2, nation_count=2)
        party = open_registration(fixtures.fixture_draft(owner, source, setup, start_mode="full").pk, owner)
        join_party(party.pk, owner, nation="country0"); join_party(party.pk, alice, nation="country1")
        barrier = Barrier(2)
        def run():
            close_old_connections(); barrier.wait()
            try:
                start_party(party.pk, automatic=True)
                return "started"
            except (ValueError, OperationalError):
                return "retry-or-already-started"
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: run(), range(2)))
        if "started" not in results:
            start_party(party.pk, automatic=True)
        party.refresh_from_db()
        self.assertEqual(party.status, "running")
        self.assertEqual(party.events.filter(kind="start").count(), 1)
        self.assertEqual(len(party.position_data["units"]), 2)
