"""Ordinary players can reach their own startup map from a scheduled lobby."""
from copy import deepcopy
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from .gameplay import phase_key
from .party_service import join_party, open_registration, start_party
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianTestCase as TestCase


class StartUnitsNavigationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("startup-navigation-owner")
        cls.guest = users.create_user("startup-navigation-guest")
        cls.other = users.create_user("startup-navigation-other")
        cls.board, cls.setup = fixture_setup(cls.owner, region_count=4, nation_count=3)

    def draft(self, **changes):
        values = dict(start_mode="at", start_units_mode="players", minimum_players=2,
                      unfilled_action="neutralize", confirm_neutralize="on",
                      movement_duration=10, movement_unit="minutes",
                      start_units_duration=48, start_units_unit="hours")
        values.update(changes)
        return fixture_draft(self.owner, self.board, self.setup, **values)

    def running(self, *, owner_plays=True, **changes):
        party = open_registration(self.draft(**changes).pk, self.owner)
        join_party(party.pk, self.owner if owner_plays else self.other, nation="country0")
        join_party(party.pk, self.guest, nation="country1")
        party.registration_deadline = timezone.now() - timedelta(seconds=1)
        party.save(update_fields=["registration_deadline"])
        return start_party(party.pk, automatic=True)

    def test_creator_with_one_start_place_can_open_map_and_save_own_unit(self):
        party = self.running()
        self.client.force_login(self.owner)
        self.assertRedirects(self.client.get(reverse("party_lobby", args=[party.pk])),
                             reverse("party_play", args=[party.pk]), fetch_redirect_response=False)
        lobby = self.client.get(reverse("party_lobby", args=[party.pk]) + "?info=1")
        self.assertEqual(lobby.status_code, 200)
        self.assertTrue(lobby.context["can_choose_start_units"])
        self.assertEqual(lobby.context["start_unit_count"], 1)
        self.assertContains(lobby, 'id="start-units-open-map"')
        self.assertContains(lobby, 'href="' + reverse("party_play", args=[party.pk]) + '"')
        self.assertContains(lobby, 'name="start_unit_r0"')
        self.assertNotContains(lobby, 'name="start_unit_r1"')
        self.assertEqual(self.client.get(reverse("party_play", args=[party.pk])).status_code, 200)
        data = self.client.get(reverse("play_data", args=[party.pk])).json()
        self.assertEqual(data["nation"]["id"], "country0")
        self.assertTrue(data["phase"]["can_edit"])
        self.assertEqual([row["id"] for row in data["start"]["rows"]], ["r0"])
        response = self.client.post(reverse("play_action", args=[party.pk]), {
            "action": "start_units", "nation": "country0", "phase_key": phase_key(party),
            "units": [{"type": "Army", "region": "r0", "nation": "country0"}]},
            content_type="application/json")
        self.assertEqual(response.status_code, 200)
        party.refresh_from_db()
        self.assertEqual(party.start_selections["country0"][0]["region"], "r0")
        self.assertEqual(set(party.setup_rules["nations"]), {"country0", "country1"})

    def test_guest_has_the_same_map_link_and_owner_without_seat_gains_no_country(self):
        party = self.running(owner_plays=False)
        self.client.force_login(self.guest)
        guest = self.client.get(reverse("party_lobby", args=[party.pk]) + "?info=1")
        self.assertContains(guest, 'id="start-units-open-map"')
        self.client.force_login(self.owner)
        owner = self.client.get(reverse("party_lobby", args=[party.pk]))
        self.assertEqual(owner.status_code, 200)
        self.assertFalse(owner.context["can_choose_start_units"])
        self.assertNotContains(owner, 'id="start-units-open-map"')
        data = self.client.get(reverse("play_data", args=[party.pk])).json()
        self.assertIsNone(data["nation"]["id"])
        self.assertFalse(data["phase"]["can_edit"])

    def test_startup_lobby_shows_its_own_duration_and_preserves_deadline(self):
        party = self.running()
        before = deepcopy((party.phase_deadline, party.rules, party.setup_snapshot,
                           party.setup_rules, party.position_data, party.start_selections))
        self.client.force_login(self.owner)
        response = self.client.get(reverse("party_lobby", args=[party.pk]) + "?info=1")
        self.assertEqual(response.context["phase_durations"]["start_units"], "2 dager")
        self.assertEqual(response.context["phase_durations"]["movement"], "10 minutter")
        self.assertContains(response, "Du har 2 dager fra partistart")
        self.assertContains(response, "uavhengig av bevegelsesfasen")
        party.refresh_from_db()
        self.assertEqual((party.phase_deadline, party.rules, party.setup_snapshot,
                          party.setup_rules, party.position_data, party.start_selections), before)

    def test_review_lists_startup_duration_only_for_player_selected_units(self):
        self.client.force_login(self.owner)
        for mode in ("players", "setup"):
            with self.subTest(mode=mode):
                draft = self.draft(start_units_mode=mode)
                response = self.client.get(reverse("party_wizard", args=[draft.pk]))
                self.assertEqual(response.status_code, 200)
                if mode == "players":
                    self.assertContains(response, "Tid til valg av startenheter")
                    self.assertContains(response, "2 dager")
                else:
                    self.assertNotContains(response, "Tid til valg av startenheter")
                self.assertEqual(response.context["summary"]["movement_duration_label"], "10 minutter")
