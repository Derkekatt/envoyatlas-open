"""Explicit creator starts reuse the existing neutralisation pipeline safely."""
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from . import test_parties as fixtures
from .party_rules import party_rules, resolve_start_units
from .party_service import join_party, leave_party, open_registration, start_party, start_problem
from .testing_helpers import NorwegianTestCase as TestCase


class ManualPartyStartTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("manual-owner")
        cls.alice = users.create_user("manual-alice")
        cls.bob = users.create_user("manual-bob")
        cls.carol = users.create_user("manual-carol")
        cls.source, cls.setup = fixtures.fixture_setup(cls.owner, region_count=4, nation_count=3)

    def party(self, **changes):
        return open_registration(fixtures.fixture_draft(self.owner, self.source, self.setup, **changes).pk, self.owner)

    def two_players(self, party):
        for user, nation in ((self.alice, "country0"), (self.bob, "country1")):
            join_party(party.pk, user, nation=nation)
        party.refresh_from_db()
        return party

    def start(self, party, **changes):
        party.refresh_from_db()
        values = {"neutralize_unfilled": True, "expected_revision": party.admission_revision}
        values.update(changes)
        return start_party(party.pk, self.owner, **values)

    def snapshot(self, party):
        party.refresh_from_db()
        return deepcopy((party.status, party.admission_revision, party.setup_snapshot, party.setup_rules,
                         party.map_snapshot, party.geometry_snapshot, party.rules, party.position_data,
                         party.start_selections, list(party.participants.values_list("user_id", "nation")),
                         party.result, party.phase_deadline, party.started_at))

    def test_owner_starts_partial_before_or_after_deadline_in_every_start_mode(self):
        original = deepcopy((self.source.map_data, self.source.geometry_data, self.setup.setup_data,
                             self.setup.map_rules, self.setup.map_geometry))
        for mode in ("manual", "full", "at"):
            for offset in (-1, 1):
                with self.subTest(mode=mode, deadline_days=offset):
                    party = self.two_players(self.party(start_mode=mode))
                    party.registration_deadline = timezone.now() + timedelta(days=offset)
                    party.rules["auto"]["minimum"] = 3
                    party.save(update_fields=["registration_deadline", "rules"])
                    board = deepcopy((party.map_snapshot, party.geometry_snapshot))
                    now = timezone.now()
                    party = self.start(party, now=now)
                    self.assertEqual(party.status, "running")
                    self.assertEqual(party.started_at, now)
                    self.assertEqual(party.phase_deadline, now + timedelta(days=7))
                    self.assertEqual((party.map_snapshot, party.geometry_snapshot), board)
                    self.assertEqual(set(party.setup_rules["nations"]), {"country0", "country1"})
                    self.assertEqual(set(party.position_data["units"]), {"r0", "r1"})
                    self.assertEqual(party.position_data["supply_centers"]["r2"], "Neutral")
                    self.assertNotIn("r2", party.setup_snapshot["homes"])
                    self.assertNotIn("r2", party.territories)
                    self.assertEqual(party.rules["auto"]["minimum"], 2)
                    self.assertEqual(party.result["events"][-1]["neutralized_nations"], ["country2"])
                    self.assertFalse(party.result["events"][-1]["automatic"])
                    self.assertEqual(party.events.filter(kind="start").count(), 1)
        self.source.refresh_from_db()
        self.setup.refresh_from_db()
        self.assertEqual((self.source.map_data, self.source.geometry_data, self.setup.setup_data,
                          self.setup.map_rules, self.setup.map_geometry), original)

    def test_random_assignment_happens_before_unoccupied_nations_are_pruned(self):
        party = self.two_players(self.party(assignment="random", start_mode="at"))
        self.assertEqual(list(party.participants.values_list("nation", flat=True)), [None, None])
        with patch("home.party_service.secrets.SystemRandom.shuffle", side_effect=lambda values: values.reverse()):
            party = self.start(party)
        occupied = set(party.participants.values_list("nation", flat=True))
        self.assertEqual(occupied, {"country1", "country2"})
        self.assertEqual(set(party.setup_rules["nations"]), occupied)
        self.assertEqual(party.position_data["supply_centers"]["r0"], "Neutral")
        self.assertEqual(party.result["events"][-1]["neutralized_nations"], ["country0"])

    def test_manual_partial_start_needs_explicit_confirmation_and_current_revision(self):
        party = self.two_players(self.party())
        before = self.snapshot(party)
        with self.assertRaisesMessage(ValueError, "Alle 3 spillerplassene"):
            start_party(party.pk, self.owner, expected_revision=party.admission_revision)
        with self.assertRaisesMessage(ValueError, "Last inn lobbyen"):
            start_party(party.pk, self.owner, neutralize_unfilled=True)
        self.assertEqual(self.snapshot(party), before)
        stale = party.admission_revision
        join_party(party.pk, self.carol, nation="country2")
        leave_party(party.pk, self.carol)
        after_admission = self.snapshot(party)
        with self.assertRaisesMessage(ValueError, "Kontroller lobbyen"):
            start_party(party.pk, self.owner, neutralize_unfilled=True, expected_revision=stale)
        self.assertEqual(self.snapshot(party), after_admission)
        self.assertEqual(self.start(party).status, "running")

    def test_at_least_two_real_players_are_required_even_with_confirmation(self):
        party = self.party()
        for count in (0, 1):
            with self.subTest(count=count):
                if count:
                    join_party(party.pk, self.alice, nation="country0")
                before = self.snapshot(party)
                with self.assertRaisesMessage(ValueError, "Minst 2 deltakere"):
                    self.start(party)
                self.assertEqual(self.snapshot(party), before)
                self.assertIn("Minst 2 deltakere", start_problem(party, neutralize_unfilled=True))

    def test_full_manual_start_can_override_future_timed_start_without_neutralising(self):
        party = self.two_players(self.party(start_mode="at"))
        join_party(party.pk, self.carol, nation="country2")
        before = self.snapshot(party)
        with self.assertRaisesMessage(ValueError, "Starttidspunktet er ikke nådd"):
            start_party(party.pk, automatic=True)
        self.assertEqual(self.snapshot(party), before)
        party = start_party(party.pk, self.owner)
        self.assertEqual(party.status, "running")
        self.assertEqual(len(party.setup_rules["nations"]), 3)
        self.assertEqual(party.result["events"][-1]["neutralized_nations"], [])

    def test_manual_flag_does_not_relax_any_automatic_start_condition(self):
        for mode in ("manual", "full", "at"):
            with self.subTest(mode=mode):
                party = self.two_players(self.party(start_mode=mode))
                before = self.snapshot(party)
                with self.assertRaises(ValueError):
                    start_party(party.pk, automatic=True, neutralize_unfilled=True)
                self.assertEqual(self.snapshot(party), before)
        party = self.two_players(self.party(start_mode="at"))
        party.registration_deadline = timezone.now() - timedelta(seconds=1)
        party.rules["auto"] = {"unfilled": "neutralize", "minimum": 3}
        party.save(update_fields=["registration_deadline", "rules"])
        before = self.snapshot(party)
        with self.assertRaisesMessage(ValueError, "Minst 3 deltakere"):
            start_party(party.pk, automatic=True, neutralize_unfilled=True)
        self.assertEqual(self.snapshot(party), before)

    def test_only_owner_can_force_start_and_get_cannot_mutate(self):
        party = self.two_players(self.party())
        before = self.snapshot(party)
        with self.assertRaises(PermissionError):
            start_party(party.pk, self.alice, neutralize_unfilled=True, expected_revision=party.admission_revision)
        url = reverse("party_start", kwargs={"party_id": party.pk})
        self.client.force_login(self.alice)
        self.assertEqual(self.client.post(url, {"neutralize_unfilled": "yes", "start_revision": party.admission_revision}).status_code, 403)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(url).status_code, 405)
        self.assertEqual(self.snapshot(party), before)

    def test_owner_post_requires_checkbox_and_valid_current_revision_and_starts_once(self):
        party = self.two_players(self.party(start_mode="at"))
        self.client.force_login(self.owner)
        url = reverse("party_start", kwargs={"party_id": party.pk})
        before = self.snapshot(party)
        for payload in ({}, {"start_revision": party.admission_revision}, {"neutralize_unfilled": "yes"},
                        {"neutralize_unfilled": "yes", "start_revision": "invalid"},
                        {"neutralize_unfilled": "yes", "start_revision": party.admission_revision - 1}):
            with self.subTest(payload=payload):
                self.assertEqual(self.client.post(url, payload).status_code, 302)
                self.assertEqual(self.snapshot(party), before)
        payload = {"neutralize_unfilled": "yes", "start_revision": party.admission_revision}
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        started = self.snapshot(party)
        self.assertEqual(party.status, "running")
        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertEqual(self.snapshot(party), started)
        self.assertEqual(party.events.filter(kind="start").count(), 1)

    def test_player_start_choices_survive_for_retained_nations_only_and_resolve(self):
        party = self.two_players(self.party(start_units_mode="players"))
        kept = [{"region": "r0", "nation": "country0", "type": "Army"}]
        party.start_selections = {"country0": kept, "country2": [{"region": "stale-place", "type": "Army"}]}
        party.save(update_fields=["start_selections"])
        party = self.start(party)
        self.assertEqual(party.position_data["phase"]["type"], "StartUnits")
        self.assertEqual(party.start_selections, {"country0": kept})
        self.assertFalse(party.position_data["units"])
        resolve_start_units(party)
        party.refresh_from_db()
        self.assertEqual(party.position_data["phase"]["type"], "Movement")
        self.assertEqual(set(party.position_data["units"]), {"r0", "r1"})
        self.assertEqual(party.position_data["supply_centers"]["r2"], "Neutral")

    def test_invalid_retained_choices_roll_back_neutralisation_and_random_assignment(self):
        party = self.two_players(self.party(start_units_mode="players", assignment="random"))
        party.start_selections = {"country2": [{"region": "r0", "nation": "country2", "type": "Army"}]}
        party.save(update_fields=["start_selections"])
        before = self.snapshot(party)
        with patch("home.party_service.secrets.SystemRandom.shuffle", side_effect=lambda values: values.reverse()):
            with self.assertRaisesMessage(ValueError, "lagrede startenheter"):
                self.start(party)
        self.assertEqual(self.snapshot(party), before)

    def test_duplicate_country_assignments_are_not_accepted_by_partial_start(self):
        party = self.two_players(self.party())
        party.participants.filter(user=self.bob).update(nation=None)
        before = self.snapshot(party)
        with self.assertRaisesMessage(ValueError, "Landfordelingen"):
            self.start(party)
        self.assertEqual(self.snapshot(party), before)

    def test_lobby_exposes_explicit_impacts_and_only_randomised_counts_when_unknown(self):
        self.client.force_login(self.owner)
        party = self.two_players(self.party())
        page = self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}))
        self.assertTrue(page.context["can_start"])
        self.assertTrue(page.context["manual_start_needs_neutralization"])
        self.assertEqual(page.context["manual_start_unfilled_count"], 1)
        self.assertEqual(page.context["manual_start_revision"], party.admission_revision)
        self.assertEqual(page.context["manual_start_removed_nations"], [
            {"id": "country2", "name": "Land 2", "homes": 1, "units": 1, "supply_centres": 1}])
        party = self.two_players(self.party(assignment="random"))
        page = self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}))
        self.assertTrue(page.context["manual_start_random_assignment"])
        self.assertEqual(page.context["manual_start_removed_nations"], [])

