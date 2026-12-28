"""Real GoDip lifecycle: readiness, no-action phases, failures and large games."""
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianTestCase as TestCase
from django.utils import timezone

from .gameplay import (PhaseEngineError, delete_order, phase_action_nations, phase_key,
                       process_due_parties, process_phase, readiness, save_order, set_ready)
from .models import Party, PartyDraft, PartyEvent, PartyOrder
from .party_forms import PartySettingsForm
from .party_rules import default_rules
from .party_service import (open_registration, save_draft_settings, settings_initial,
                            start_party, submit_start_units)
from .test_game_service import create_test_game, fill_test_seats
from .test_parties import fixture_setup, settings_data


class PhaseLifecycleTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user("lifecycle-admin", is_staff=True)
        self.outsider = get_user_model().objects.create_user("lifecycle-other")
        self.source, self.setup = fixture_setup(self.admin, region_count=6, nation_count=2)

    def game(self, *, players=False, early=False, setup=None):
        party = create_test_game(self.admin, setup or self.setup)
        party.rules["start_units"]["mode"] = "players" if players else "setup"
        party.rules["phase"] = {"early_finish": early}
        party.rules["timers"] = {"movement": 180, "retreat": 60, "build": 120, "start_units": 300}
        party.rules["victory"] = {"movement_limit": 100}
        party.save(update_fields=["rules"])
        fill_test_seats(party.pk, self.admin)
        return start_party(party.pk, self.admin)

    def ready(self, party, nation, ready=True, **kwargs):
        return set_ready(party.pk, self.admin, nation, phase_key(party), ready=ready, test_admin=True, **kwargs)

    def order(self, party, nation, order):
        return save_order(party.pk, self.admin, nation, order, phase_key(party), test_admin=True)

    def advance(self, party):
        deadline = party.phase_deadline
        self.assertTrue(process_phase(party.pk, now=deadline))
        party.refresh_from_db()
        return deadline

    def test_early_finish_is_opt_in_and_readiness_is_persistent_reversible(self):
        party = self.game()
        key, deadline = phase_key(party), party.phase_deadline
        self.ready(party, "country0")
        self.ready(party, "country1")
        party.refresh_from_db()
        self.assertTrue(readiness(party)["all_ready"])
        self.assertFalse(readiness(party)["early_finish_enabled"])
        self.assertFalse(process_phase(party.pk))
        self.assertEqual(process_due_parties()["processed"], 0)
        self.assertEqual(party.phase_deadline, deadline)
        self.ready(party, "country1", False)
        party.refresh_from_db()
        self.assertEqual(readiness(party)["ready_nations"], ["country0"])
        self.assertEqual(phase_key(party), key)

    def test_worker_discovers_all_ready_before_deadline_and_never_reuses_readiness(self):
        party = self.game(early=True)
        key = phase_key(party)
        self.ready(party, "country0")
        self.assertEqual(process_due_parties()["processed"], 0)
        self.ready(party, "country1")
        now = timezone.now()
        self.assertEqual(process_due_parties(now=now), {"processed": 1, "errors": 0})
        party.refresh_from_db()
        self.assertEqual(party.position_data["phase"], {"year": 1901, "season": "Fall", "type": "Movement"})
        self.assertEqual(party.phase_deadline, now + timedelta(minutes=3))
        self.assertEqual(readiness(party)["ready_nations"], [])
        self.assertEqual(party.phase_history.count(), 2)
        self.assertTrue(party.phase_history.last().after["processing"]["skipped"])
        self.assertFalse(process_phase(party.pk, expected_phase=key, force=True, test_admin=self.admin))
        self.assertEqual(process_due_parties(now=now)["processed"], 0)

    def test_order_changes_revoke_only_own_ready_and_invalid_order_changes_nothing(self):
        party = self.game()
        self.ready(party, "country0")
        self.ready(party, "country1")
        with self.assertRaises(ValueError):
            self.order(party, "country0", {"kind": "move", "from": "r0", "to": "r5"})
        party.refresh_from_db()
        self.assertTrue(readiness(party)["all_ready"])
        self.order(party, "country0", {"kind": "hold", "from": "r0"})
        party.refresh_from_db()
        self.assertEqual(readiness(party)["ready_nations"], ["country1"])
        self.ready(party, "country0")
        delete_order(party.pk, self.admin, "country0", "r0", phase_key(party), test_admin=True)
        party.refresh_from_db()
        self.assertEqual(readiness(party)["ready_nations"], ["country1"])
        self.assertFalse(PartyOrder.objects.filter(party=party).exists())

    def test_readiness_authorization_stale_phase_and_deadline_are_server_checked(self):
        party = self.game()
        key = phase_key(party)
        with self.assertRaises(PermissionError):
            set_ready(party.pk, self.outsider, "country0", key, test_admin=True)
        with self.assertRaises(PermissionError):
            set_ready(party.pk, self.admin, "country0", key)
        with self.assertRaisesMessage(ValueError, "Fasen"):
            set_ready(party.pk, self.admin, "country0", "stale", test_admin=True)
        with self.assertRaisesMessage(ValueError, "utløpt"):
            self.ready(party, "country0", now=party.phase_deadline)
        with self.assertRaisesMessage(ValueError, "sann"):
            self.ready(party, "country0", ready="false")
        party.refresh_from_db()
        self.assertEqual(readiness(party)["ready_nations"], [])

    def test_start_choices_ready_revoke_and_start_phase_never_counts_as_movement(self):
        party = self.game(players=True, early=True)
        # This fixture permits a real army-to-fleet change. Re-sending the
        # same army selection is idempotent and must not revoke readiness.
        party.map_snapshot["regions"][0]["terrain"] = "coast"
        party.save(update_fields=["map_snapshot"])
        with self.assertRaises(ValueError):
            self.ready(party, "country0")  # A ready start requires actual saved choices.
        for i in range(2):
            submit_start_units(party.pk, self.admin, f"country{i}",
                [{"region": f"r{i}", "type": "Army"}], allow_test_admin=True)
            self.ready(party, f"country{i}")
        submit_start_units(party.pk, self.admin, "country0", [{"region": "r0", "type": "Army"}], allow_test_admin=True)
        party.refresh_from_db()
        self.assertEqual(readiness(party)["ready_nations"], ["country0", "country1"])
        submit_start_units(party.pk, self.admin, "country0", [{"region": "r0", "type": "Fleet"}], allow_test_admin=True)
        party.refresh_from_db()
        self.assertEqual(readiness(party)["ready_nations"], ["country1"])
        self.ready(party, "country0")
        self.assertEqual(process_due_parties()["processed"], 1)
        party.refresh_from_db()
        self.assertEqual(party.position_data["phase"]["type"], "Movement")
        self.assertEqual(party.movement_count, 0)
        self.assertEqual(party.phase_history.count(), 1)
        self.assertEqual(len(party.phase_history.get().orders), 2)
        self.assertEqual(readiness(party)["ready_nations"], [])
        self.advance(party)
        self.assertEqual(party.movement_count, 1)
        self.assertEqual(party.phase_history.count(), 3)

    def test_missing_start_choices_default_deterministically_without_requiring_page_open(self):
        party = self.game(players=True)
        selected = [{"region": "r0", "type": "Army"}]
        submit_start_units(party.pk, self.admin, "country0", selected, allow_test_admin=True)
        deadline = party.phase_deadline
        self.assertEqual(process_due_parties(now=deadline)["processed"], 1)
        party.refresh_from_db()
        self.assertEqual(party.position_data["units"], {
            "r0": {"nation": "country0", "type": "Army"}, "r1": {"nation": "country1", "type": "Army"}})
        self.assertEqual(party.result["events"][-1]["default_nations"], ["country1"])
        self.assertEqual(party.phase_deadline, deadline + timedelta(minutes=3))

    def supported_attack_game(self, *, allow_retreat=True):
        setup = deepcopy(self.setup.setup_data)
        setup["homes"] = {"r0": "country0", "r2": "country0", "r3": "country1"}
        setup["supply_centers"] = deepcopy(setup["homes"])
        setup["territories"] = {**setup["homes"], "r1": "country1"}
        setup["units"] = [{"region": "r0", "nation": "country0", "type": "Army"},
                          {"region": "r2", "nation": "country0", "type": "Army"},
                          {"region": "r1", "nation": "country1", "type": "Army"}]
        self.setup.setup_data = setup
        if allow_retreat:
            self.setup.map_rules["connections"].append({"from": "r1", "to": "r4", "modes": ["army"]})
        self.setup.save(update_fields=["setup_data", "map_rules"])
        party = self.game()
        self.order(party, "country0", {"kind": "move", "from": "r0", "to": "r1"})
        self.order(party, "country0", {"kind": "support_move", "from": "r2", "supported_from": "r0", "to": "r1"})
        return party

    def test_real_full_year_keeps_required_retreat_build_timers_and_complete_history(self):
        party = self.supported_attack_game()
        source = deepcopy((self.setup.map_rules, self.setup.setup_data))
        at = self.advance(party)
        self.assertEqual(party.position_data["phase"]["type"], "Retreat")
        self.assertEqual(party.phase_deadline, at + timedelta(minutes=1))
        self.assertEqual(phase_action_nations(party), {"country1"})
        self.assertEqual(party.position_data["dislodged"]["r1"]["nation"], "country1")
        self.order(party, "country1", {"kind": "retreat", "from": "r1", "to": "r4"})
        at = self.advance(party)
        self.assertEqual(party.position_data["phase"]["type"], "Movement")
        self.assertEqual(party.phase_deadline, at + timedelta(minutes=3))
        at = self.advance(party)  # Missing movement orders hold all three units.
        self.assertEqual(party.position_data["phase"]["type"], "Adjustment")
        self.assertEqual(party.phase_deadline, at + timedelta(minutes=2))
        self.assertEqual(phase_action_nations(party), {"country0", "country1"})
        self.order(party, "country0", {"kind": "build", "from": "r0", "unit_type": "Army"})
        self.order(party, "country1", {"kind": "build", "from": "r3", "unit_type": "Army"})
        at = self.advance(party)
        self.assertEqual(party.position_data["phase"], {"year": 1902, "season": "Spring", "type": "Movement"})
        self.assertEqual(len(party.position_data["units"]), 5)
        self.assertEqual(party.movement_count, 2)
        self.assertEqual(party.phase_history.count(), 5)
        self.assertEqual(party.phase_history.filter(after__processing__skipped=True).count(), 1)
        self.assertIn("territories", party.phase_history.first().before)
        self.assertIn("territories", party.phase_history.last().after)
        self.setup.refresh_from_db()
        self.assertEqual((self.setup.map_rules, self.setup.setup_data), source)

    def test_no_legal_retreat_is_disbanded_by_engine_without_waiting(self):
        party = self.supported_attack_game(allow_retreat=False)
        self.advance(party)
        self.assertEqual(party.position_data["phase"]["type"], "Movement")
        self.assertFalse(party.position_data.get("dislodged"))
        self.assertFalse(any(unit["nation"] == "country1" for unit in party.position_data["units"].values()))
        self.assertTrue(party.phase_history.last().after["processing"]["skipped"])

    def test_missing_retreat_disbands_missing_build_waives_and_required_removal_is_automatic(self):
        party = self.supported_attack_game()
        self.advance(party)
        self.advance(party)  # Deliberately no retreat order.
        self.assertFalse(any(unit["nation"] == "country1" for unit in party.position_data["units"].values()))
        self.advance(party)
        self.assertEqual(party.position_data["phase"]["type"], "Adjustment")
        self.advance(party)  # Deliberately no build orders: waive, no invented units.
        self.assertEqual(len(party.position_data["units"]), 2)
        party.position_data["phase"] = {"year": 1902, "season": "Fall", "type": "Adjustment"}
        party.position_data["supply_centers"] = {region["id"]: "Neutral" for region in party.map_snapshot["regions"]}
        party.position_data["supply_centers"]["r0"] = "country0"
        party.phase_meta = {}
        party.save(update_fields=["position_data", "phase_meta"])
        self.assertEqual(phase_action_nations(party), {"country0"})
        self.advance(party)  # Default removal selects according to GoDip.
        self.assertEqual(len(party.position_data["units"]), 1)

    def test_adjustment_with_surplus_but_no_free_owned_home_is_skipped(self):
        party = self.game()
        # Country0 owns an extra non-home SC, but its only home is occupied.
        party.position_data["phase"] = {"year": 1901, "season": "Fall", "type": "Retreat"}
        party.position_data["supply_centers"]["r2"] = "country0"
        party.save(update_fields=["position_data"])
        self.advance(party)
        self.assertEqual(party.position_data["phase"], {"year": 1902, "season": "Spring", "type": "Movement"})
        self.assertEqual(len(party.position_data["units"]), 2)
        self.assertTrue(party.phase_history.last().after["processing"]["skipped"])

    def test_order_count_cannot_exceed_adjustment_balance(self):
        party = self.game()
        party.setup_rules["homes"]["country0"] = ["r0", "r2"]
        party.position_data["phase"] = {"year": 1901, "season": "Fall", "type": "Adjustment"}
        party.position_data["units"] = {"r4": {"nation": "country0", "type": "Army"}}
        party.position_data["supply_centers"]["r2"] = "country0"
        party.phase_meta = {}
        party.save(update_fields=["setup_rules", "position_data", "phase_meta"])
        self.order(party, "country0", {"kind": "build", "from": "r0", "unit_type": "Army"})
        with self.assertRaisesMessage(ValueError, "bare gi 1"):
            self.order(party, "country0", {"kind": "build", "from": "r2", "unit_type": "Army"})
        self.assertEqual(party.phase_orders.count(), 1)

    def test_engine_error_rolls_back_prior_skips_logs_once_then_retries_safely(self):
        party = self.game()
        before = deepcopy((party.position_data, party.phase_deadline, party.movement_count, party.territories, party.phase_meta))
        from .gameplay import resolve_position as actual
        calls = []
        def fail_second(*args, **kwargs):
            calls.append(1)
            if len(calls) == 2:
                raise ValueError("Midlertidig motorfeil")
            return actual(*args, **kwargs)
        with patch("home.gameplay.resolve_position", side_effect=fail_second), self.assertLogs("home.gameplay", level="ERROR"):
            self.assertEqual(process_due_parties(now=party.phase_deadline), {"processed": 0, "errors": 1})
        party.refresh_from_db()
        self.assertEqual((party.position_data, party.phase_deadline, party.movement_count, party.territories, party.phase_meta), before)
        self.assertFalse(party.phase_history.exists())
        self.assertEqual(party.events.filter(kind="phase_error").count(), 1)
        self.advance(party)
        self.assertEqual(party.movement_count, 1)
        self.assertEqual(party.phase_history.count(), 2)

    def test_thirty_country_editor_map_resolves_actual_orders_and_other_party_stays_independent(self):
        _, large = fixture_setup(self.admin, region_count=60, nation_count=30)
        # Alternate starting provinces leave an empty destination for every
        # army, so this exercises 30 actual simultaneous moves, not 30 holds.
        for field in ("territories", "supply_centers", "homes"):
            large.setup_data[field] = {f"r{2 * i}": f"country{i}" for i in range(30)}
        large.setup_data["units"] = [{"region": f"r{2 * i}", "nation": f"country{i}", "type": "Army"} for i in range(30)]
        large.save(update_fields=["setup_data"])
        party = self.game(setup=large)
        other = self.game()
        untouched = deepcopy((other.position_data, other.phase_deadline))
        key = phase_key(party)
        for i in range(30):
            self.order(party, f"country{i}", {"kind": "move", "from": f"r{2*i}", "to": f"r{2*i+1}"})
        self.advance(party)
        self.assertEqual(len(party.phase_history.get(phase_key=key).orders), 30)
        for i in range(30):
            self.assertEqual(party.position_data["units"][f"r{2*i+1}"]["nation"], f"country{i}")
        self.assertEqual(party.movement_count, 1)
        self.assertEqual(party.position_data["phase"]["season"], "Fall")
        other.refresh_from_db()
        self.assertEqual((other.position_data, other.phase_deadline), untouched)

    def test_early_finish_form_roundtrips_and_legacy_rule_defaults_to_off(self):
        values = settings_data(early_finish="on")
        form = PartySettingsForm(values, board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertTrue(form.is_valid(), form.errors)
        draft = PartyDraft.objects.create(owner=self.admin, map_template=self.source, setup=self.setup)
        save_draft_settings(draft, form.cleaned_data)
        draft.save()
        draft.refresh_from_db()
        self.assertTrue(settings_initial(draft)["early_finish"])
        party = open_registration(draft.pk, self.admin)
        self.assertTrue(party.rules["phase"]["early_finish"])
        party.rules.pop("phase")
        party.save(update_fields=["rules"])
        self.assertFalse(readiness(party)["early_finish_enabled"])
