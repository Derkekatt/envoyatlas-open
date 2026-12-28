"""Ordinary scheduled games retain organiser placement and expire once."""
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from .gameplay import phase_key, process_due_parties
from .models import PhaseRecord
from .party_service import join_party, open_registration, submit_start_units, tick_auto_starts
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianTestCase as TestCase


class ScheduledPlayerStartTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("scheduled-owner")
        cls.guest = users.create_user("scheduled-guest")
        cls.board, cls.setup = fixture_setup(cls.owner, region_count=4, nation_count=3)
        cls.setup.map_rules["regions"][0]["terrain"] = "coast"
        cls.setup.setup_data["units"] = []
        for field in ("territories", "homes", "supply_centers"):
            cls.setup.setup_data[field]["r3"] = "country0"
        cls.setup.save()

    def scheduled(self, *, assignment="choose", short_start=True):
        changes = {"assignment": assignment, "start_units_mode": "players", "start_mode": "at",
                   "minimum_players": 2, "unfilled_action": "neutralize", "confirm_neutralize": "on",
                   "movement_duration": 10, "movement_unit": "minutes",
                   "retreat_duration": 10, "retreat_unit": "minutes",
                   "build_duration": 10, "build_unit": "minutes"}
        if short_start:
            changes.update(start_units_duration=10, start_units_unit="minutes")
        party = open_registration(fixture_draft(self.owner, self.board, self.setup, **changes).pk, self.owner)
        join_party(party.pk, self.owner, nation="country0")
        join_party(party.pk, self.guest, nation="country1")
        scheduled_at = timezone.now()
        party.registration_deadline = scheduled_at
        party.save(update_fields=["registration_deadline"])
        with patch("home.party_service.secrets.SystemRandom.shuffle", side_effect=lambda values: None):
            self.assertEqual(tick_auto_starts(now=scheduled_at), {"started": 1, "errors": []})
        party.refresh_from_db()
        self.assertEqual(party.position_data["phase"]["type"], "StartUnits")
        self.assertEqual(set(party.setup_rules["nations"]), {"country0", "country1"})
        self.assertEqual(party.participants.get(user=self.owner).nation, "country0")
        return party

    def test_scheduled_partial_start_owner_can_place_army_and_fleet_then_worker_advances_once(self):
        source = deepcopy((self.board.map_data, self.board.geometry_data, self.setup.setup_data,
                           self.setup.map_rules, self.setup.map_geometry))
        for assignment in ("choose", "random"):
            with self.subTest(assignment=assignment):
                party = self.scheduled(assignment=assignment)
                self.client.force_login(self.owner)
                self.assertRedirects(self.client.get(reverse("party_lobby", args=[party.pk])),
                                     reverse("party_play", args=[party.pk]), fetch_redirect_response=False)
                lobby = self.client.get(reverse("party_lobby", args=[party.pk]) + "?info=1")
                self.assertTrue(lobby.context["can_choose_start_units"])
                self.assertEqual({row["id"] for row in lobby.context["start_unit_rows"]}, {"r0", "r3"})
                response = self.client.post(reverse("party_start_units", args=[party.pk]),
                                            {"start_unit_r0": "Fleet:r0", "start_unit_r3": "Army:r3"})
                self.assertEqual(response.status_code, 302)
                submit_start_units(party.pk, self.guest, "country1", [{"region": "r1", "type": "Army"}])
                party.refresh_from_db()
                self.assertEqual(party.start_selections["country0"][0]["type"], "Fleet")
                self.assertEqual(party.phase_deadline, party.started_at + timedelta(minutes=10))
                previous_key = phase_key(party)
                deadline = party.phase_deadline
                self.assertEqual(process_due_parties(now=deadline-timedelta(seconds=1)), {"processed": 0, "errors": 0})
                self.assertEqual(process_due_parties(now=deadline), {"processed": 1, "errors": 0})
                party.refresh_from_db()
                self.assertEqual(party.position_data["phase"]["type"], "Movement")
                self.assertEqual(party.position_data["units"]["r0"], {"nation": "country0", "type": "Fleet"})
                self.assertEqual(party.position_data["units"]["r3"], {"nation": "country0", "type": "Army"})
                self.assertEqual(party.position_data["supply_centers"]["r2"], "Neutral")
                self.assertEqual(party.phase_deadline, deadline+timedelta(minutes=10))
                self.assertEqual(PhaseRecord.objects.filter(party=party, phase_key=previous_key).count(), 1)
                self.assertEqual(process_due_parties(now=deadline), {"processed": 0, "errors": 0})
        self.board.refresh_from_db()
        self.setup.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data, self.setup.setup_data,
                          self.setup.map_rules, self.setup.map_geometry), source)

    def test_timeout_uses_default_armies_for_organiser_without_blocking_other_player(self):
        party = self.scheduled()
        submit_start_units(party.pk, self.guest, "country1", [{"region": "r1", "type": "Army"}])
        self.assertEqual(process_due_parties(now=party.phase_deadline), {"processed": 1, "errors": 0})
        party.refresh_from_db()
        self.assertEqual(party.position_data["phase"]["type"], "Movement")
        self.assertEqual(set(party.position_data["units"]), {"r0", "r1", "r3"})
        self.assertTrue(all(unit["type"] == "Army" for unit in party.position_data["units"].values()))
        self.assertEqual(party.result["events"][-1]["default_nations"], ["country0"])

    def test_start_choice_deadline_is_independent_of_movement_retreat_and_build_timers(self):
        party = self.scheduled(short_start=False)
        self.assertEqual(party.rules["timers"]["movement"], 600)
        self.assertEqual(party.rules["timers"]["retreat"], 600)
        self.assertEqual(party.rules["timers"]["build"], 600)
        self.assertEqual(party.phase_deadline, party.started_at+timedelta(hours=48))
        self.assertEqual(process_due_parties(now=party.started_at+timedelta(minutes=11)),
                         {"processed": 0, "errors": 0})
        self.assertEqual(process_due_parties(now=party.phase_deadline), {"processed": 1, "errors": 0})
        party.refresh_from_db()
        self.assertEqual(party.position_data["phase"]["type"], "Movement")
