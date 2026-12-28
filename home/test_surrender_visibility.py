"""Ordinary players can explicitly surrender beyond the initial lobby phase."""
from copy import deepcopy
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from .gameplay import phase_key, process_phase, save_order
from .party_service import join_party, open_registration, start_party
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import VerifiedAdminClient


class SurrenderVisibilityTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_user("surrender-organiser")
        self.alice = users.objects.create_user("surrender-alice")
        self.bob = users.objects.create_user("surrender-bob")
        self.outsider = users.objects.create_user("surrender-outsider")
        self.board, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.party = open_registration(fixture_draft(self.owner, self.board, self.setup).pk, self.owner)
        join_party(self.party.pk, self.alice, nation="country0")
        join_party(self.party.pk, self.bob, nation="country1")
        self.party = start_party(self.party.pk, self.owner)
        self.play = reverse("party_play", kwargs={"party_id": self.party.pk})
        self.lobby = reverse("party_lobby", kwargs={"party_id": self.party.pk})
        self.info = self.lobby + "?info=1"
        self.surrender = reverse("party_surrender", kwargs={"party_id": self.party.pk})
        self.data = reverse("play_data", kwargs={"party_id": self.party.pk})
        self.client.force_login(self.alice)

    def assert_surrender_shown(self, url=None):
        response = self.client.get(url or self.play)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="play-surrender"', count=1)
        self.assertContains(response, f'action="{self.surrender}"')
        self.assertContains(response, 'name="csrfmiddlewaretoken"')
        self.assertContains(response, 'name="confirm" value="yes" required')
        return response

    def test_regular_player_sees_confirmation_on_game_screen_and_lobby_in_both_languages(self):
        for language, heading, button in (
            ("nb", "Overgi deg uttrykkelig", "Bekreft overgivelse"),
            ("en-gb", "Surrender", "Confirm surrender"),
        ):
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            self.assertRedirects(self.client.get(self.lobby), self.play)
            for url in (self.play, self.info):
                with self.subTest(language=language, url=url):
                    response = self.assert_surrender_shown(url)
                    self.assertContains(response, heading)
                    self.assertContains(response, button)

    def test_button_remains_after_real_first_round_and_repeated_reload(self):
        process_phase(self.party.pk, now=self.party.phase_deadline)
        self.party.refresh_from_db()
        self.assertGreater(self.party.movement_count, 0)
        self.assertTrue(self.party.phase_history.exists())
        for _ in range(2):
            self.assert_surrender_shown()
            self.assertRedirects(self.client.get(self.lobby), self.play)
            self.assert_surrender_shown(self.info)
        response = self.client.post(self.surrender, {"confirm": "yes"})
        self.assertRedirects(response, self.lobby, fetch_redirect_response=False)
        self.assertIsNotNone(self.party.participants.get(user=self.alice).surrendered_at)

    def test_surrender_available_in_all_running_phases_even_without_order_sources(self):
        for phase in ("StartUnits", "Movement", "Retreat", "Adjustment"):
            with self.subTest(phase=phase):
                self.party.position_data = {
                    "phase": {"year": 1903, "season": "Fall", "type": phase},
                    "units": {}, "dislodged": {}, "supply_centers": {},
                }
                self.party.movement_count = 4
                self.party.save(update_fields=["position_data", "movement_count"])
                self.assert_surrender_shown()
                self.assertRedirects(self.client.get(self.lobby), self.play)
                self.assert_surrender_shown(self.info)

    def test_expired_order_deadline_does_not_prevent_explicit_surrender(self):
        self.party.phase_deadline = timezone.now() - timedelta(seconds=1)
        self.party.save(update_fields=["phase_deadline"])
        self.assertFalse(self.client.get(self.data).json()["phase"]["can_edit"])
        self.assert_surrender_shown()
        self.client.post(self.surrender, {"confirm": "yes"})
        self.assertIsNotNone(self.party.participants.get(user=self.alice).surrendered_at)

    def test_surrender_clears_only_own_current_orders_and_never_alters_map_or_setup(self):
        before = deepcopy((self.party.map_snapshot, self.party.geometry_snapshot, self.party.setup_snapshot))
        save_order(self.party.pk, self.alice, "country0", {"kind": "hold", "from": "r0"}, phase_key(self.party))
        save_order(self.party.pk, self.bob, "country1", {"kind": "hold", "from": "r1"}, phase_key(self.party))
        self.client.post(self.surrender, {"confirm": "yes"})
        self.party.refresh_from_db()
        self.assertEqual(list(self.party.phase_orders.values_list("nation", flat=True)), ["country1"])
        self.assertEqual((self.party.map_snapshot, self.party.geometry_snapshot, self.party.setup_snapshot), before)
        self.assertEqual([row["event"] for row in self.party.result["events"]].count("surrender"), 1)
        self.assertNotContains(self.client.get(self.play), 'id="play-surrender"')
        self.assertNotContains(self.client.get(self.info), 'id="play-surrender"')

    def test_confirmation_post_and_csrf_remain_required(self):
        for payload in ({}, {"confirm": "no"}):
            self.assertEqual(self.client.post(self.surrender, payload).status_code, 302)
            self.assertIsNone(self.party.participants.get(user=self.alice).surrendered_at)
        self.assertEqual(self.client.get(self.surrender).status_code, 405)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.alice)
        self.assertEqual(protected.post(self.surrender, {"confirm": "yes"}).status_code, 403)
        self.assertIsNone(self.party.participants.get(user=self.alice).surrendered_at)
        response = protected.get(self.play)
        self.assertEqual(response.status_code, 200)
        token = protected.cookies[settings.CSRF_COOKIE_NAME].value
        self.assertEqual(protected.post(self.surrender, {"confirm": "yes", "csrfmiddlewaretoken": token}).status_code, 302)
        self.assertIsNotNone(self.party.participants.get(user=self.alice).surrendered_at)

    def test_finished_or_cancelled_games_do_not_offer_or_accept_surrender(self):
        for status in ("finished", "cancelled"):
            with self.subTest(status=status):
                self.party.status = status
                self.party.save(update_fields=["status"])
                self.assertNotContains(self.client.get(self.play), 'id="play-surrender"')
                self.assertNotContains(self.client.get(self.info), 'id="play-surrender"')
                self.client.post(self.surrender, {"confirm": "yes"})
                self.assertIsNone(self.party.participants.get(user=self.alice).surrendered_at)

    def test_nonparticipant_organiser_outsider_and_anonymous_have_no_surrender_right(self):
        self.client.force_login(self.owner)
        self.assertNotContains(self.client.get(self.play), 'id="play-surrender"')
        self.assertEqual(self.client.post(self.surrender, {"confirm": "yes"}).status_code, 403)
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(self.play).status_code, 403)
        self.assertEqual(self.client.post(self.surrender, {"confirm": "yes"}).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.play).status_code, 302)
        self.assertEqual(self.client.post(self.surrender, {"confirm": "yes"}).status_code, 302)
        self.assertFalse(self.party.participants.exclude(surrendered_at=None).exists())

    def test_historical_screen_is_readonly_and_keeps_current_identity(self):
        process_phase(self.party.pk, now=self.party.phase_deadline)
        record = self.party.phase_history.first()
        response = self.client.get(self.data, {"record": record.pk, "stage": "orders"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertIsNotNone(data["history_view"])
        self.assertFalse(data["phase"]["can_edit"])
        self.assertEqual(data["nation"]["id"], "country0")
        self.assertEqual(data["party"]["status"], "running")
