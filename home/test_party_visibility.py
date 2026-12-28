"""Admission, public viewing and immutable rules are separate choices."""
from copy import deepcopy

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianClient as Client, NorwegianTestCase as TestCase
from django.urls import reverse

from .models import Party
from .party_forms import PartySettingsForm
from .party_service import open_registration
from .test_parties import fixture_draft, fixture_setup, settings_data


class PartyVisibilityTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("organizer")
        self.visitor = get_user_model().objects.create_user("visitor")
        self.board, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.party = open_registration(fixture_draft(self.owner, self.board, self.setup, start_year=1815).pk, self.owner)
        self.client.force_login(self.owner)
        self.url = reverse("party_spectators", kwargs={"party_id": self.party.pk})

    def test_password_admission_cannot_accidentally_enable_public_viewing(self):
        form = PartySettingsForm(settings_data(access="password", party_password="a-password", public_spectators="on"))
        self.assertFalse(form.is_valid())
        self.assertIn("public_spectators", form.errors)

    def test_spectator_toggle_can_change_after_start_without_touching_rules_or_year(self):
        self.party.status = "running"
        self.party.save(update_fields=["status"])
        before = deepcopy((self.party.map_snapshot, self.party.geometry_snapshot, self.party.setup_snapshot,
                           self.party.rules, self.party.position_data, self.party.phase_deadline))
        self.client.post(self.url, {"public_spectators": "yes", "start_year": 9999})
        self.party.refresh_from_db()
        self.assertTrue(self.party.public_spectators)
        self.assertEqual(self.party.start_year, 1815)
        self.assertEqual(before, (self.party.map_snapshot, self.party.geometry_snapshot, self.party.setup_snapshot,
                                 self.party.rules, self.party.position_data, self.party.phase_deadline))
        page = reverse("spectator_detail", kwargs={"party_id": self.party.pk})
        self.assertEqual(Client().get(page).status_code, 200)
        self.client.post(self.url, {})
        self.assertEqual(Client().get(page).status_code, 404)

    def test_only_owner_and_csrf_protected_post_can_toggle(self):
        self.assertEqual(self.client.get(self.url).status_code, 405)
        self.client.force_login(self.visitor)
        self.assertEqual(self.client.post(self.url, {"public_spectators": "yes"}).status_code, 403)
        protected = Client(enforce_csrf_checks=True)
        protected.force_login(self.owner)
        self.assertEqual(protected.post(self.url, {"public_spectators": "yes"}).status_code, 403)
        self.party.refresh_from_db()
        self.assertFalse(self.party.public_spectators)

    def test_password_and_cancelled_games_cannot_be_made_public(self):
        for changes in ({"access": "password"}, {"access": "open", "status": "cancelled"}):
            Party.objects.filter(pk=self.party.pk).update(**changes)
            self.client.post(self.url, {"public_spectators": "yes"})
            self.party.refresh_from_db()
            self.assertFalse(self.party.public_spectators)

    def test_mine_and_open_party_search_do_not_leak_password_parties(self):
        password_party = open_registration(fixture_draft(self.owner, self.board, self.setup,
            name="Hidden password game", access="password", party_password="a-password").pk, self.owner)
        self.client.force_login(self.visitor)
        page = self.client.get(reverse("party_find"), {"q": "Skole"})
        self.assertContains(page, self.party.name)
        self.assertNotContains(page, password_party.name)
        overview = self.client.get(reverse("party_find"))
        mine = next(section for section in overview.context["catalog_sections"] if section["key"] == "mine")
        self.assertFalse(mine["items"])
        self.assertNotContains(overview, password_party.name)
        self.assertNotContains(self.client.get(reverse("party_find"), {"q": "does-not-match"}), self.party.name)

    def test_wizard_summary_displays_year_and_spectator_choice(self):
        draft = fixture_draft(self.owner, self.board, self.setup, start_year=1815, public_spectators=True)
        page = self.client.get(reverse("party_wizard", kwargs={"draft_id": draft.pk}))
        self.assertContains(page, "1815 (bare visning)")
        self.assertContains(page, "<dt>Offentlige tilskuere</dt><dd>Tillatt</dd>", html=True)
