"""Round of 18 November 2026: the map before joining, the chat button and the privacy page.

- An open game shows its locked start map and every country before joining.
  A password game shows it only after the password, and the session holds a
  proof bound to the password hash, never the password itself.
- The chat button takes its colours from the theme (it was dark text on a
  dark button in dark mode).
- The privacy page names Helsinki, with its own update date.
"""
from datetime import date
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import Client
from django.urls import reverse

from .models import Party, PartyParticipant
from .party_service import admission_unlock_marker, join_party, open_registration
from .party_views import ADMISSION_SESSION_KEY, PASSWORD_ATTEMPTS, map_preview
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianTestCase as TestCase, close_response

STATIC = Path(settings.BASE_DIR) / "home" / "static" / "home"


class AdmissionMapTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("map-owner")
        cls.taker = users.create_user("map-taker")
        cls.visitor = users.create_user("map-visitor")
        cls.board, cls.setup = fixture_setup(cls.owner, region_count=5, nation_count=3)

    def party(self, **changes):
        return open_registration(fixture_draft(self.owner, self.board, self.setup, **changes).pk, self.owner)

    def lobby(self, party):
        return reverse("party_lobby", args=[party.pk])

    def join_url(self, party):
        return reverse("party_join", args=[party.pk])

    def test_open_game_shows_start_map_and_countries_but_not_who_plays(self):
        party = self.party()
        join_party(party.pk, self.taker, nation="country0")
        self.client.force_login(self.visitor)
        page = self.client.get(self.lobby(party))
        self.assertTemplateUsed(page, "home/party_admission.html")
        self.assertContains(page, "data-join-map")
        self.assertContains(page, 'data-nation="country1"')
        self.assertContains(page, 'data-join-nation="country2"')
        self.assertContains(page, "data-join-nation-select")
        self.assertContains(page, "home/party-join-map.js")
        rows = {row["id"]: row for row in page.context["admission_nations"]}
        self.assertTrue(rows["country0"]["taken"])
        self.assertFalse(rows["country1"]["taken"])
        self.assertEqual((rows["country1"]["supply_centres"], rows["country1"]["units"]), (1, 1))
        self.assertIn("Opptatt", rows["country0"]["summary"])
        # The taken country can be looked at, but not chosen in the form.
        choices = [value for value, _ in page.context["join_form"].fields["nation"].choices]
        self.assertEqual(choices, ["", "country1", "country2"])
        for private in (self.taker.username, self.owner.username, "play-bootstrap", 'id="party-chat"'):
            self.assertNotContains(page, private)

    def test_no_country_is_preselected_and_an_empty_choice_is_refused(self):
        party = self.party()
        self.client.force_login(self.visitor)
        self.assertContains(self.client.get(self.lobby(party)), '<option value="" selected>Velg et ledig land</option>', html=True)
        response = self.client.post(self.join_url(party), {"nation": ""})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(party.participants.filter(user=self.visitor).exists())
        self.client.post(self.join_url(party), {"nation": "country2"})
        self.assertEqual(party.participants.get(user=self.visitor).nation, "country2")

    def test_random_assignment_shows_the_map_without_a_country_choice(self):
        party = self.party(assignment="random")
        self.client.force_login(self.visitor)
        page = self.client.get(self.lobby(party))
        self.assertContains(page, "data-join-map")
        self.assertNotContains(page, "data-join-nation-select")
        self.assertContains(page, "Landet ditt fordeles tilfeldig når partiet starter.")

    def test_owner_lobby_links_its_map_to_the_join_choice(self):
        party = self.party()
        self.client.force_login(self.owner)
        page = self.client.get(self.lobby(party))
        self.assertTemplateUsed(page, "home/party_lobby.html")
        self.assertContains(page, "data-join-map")
        self.assertContains(page, "home/party-join-map.js")
        join_party(party.pk, self.owner, nation="country0")
        page = self.client.get(self.lobby(party))
        self.assertNotContains(page, "data-join-map")
        self.assertNotContains(page, "home/party-join-map.js")

    def test_start_map_marks_countries_only_outside_a_game_view(self):
        party = self.party()
        regions = {row["id"]: row for row in map_preview(party.map_snapshot, party.geometry_snapshot, party.setup_snapshot)["regions"]}
        self.assertEqual(regions["r1"]["nation"], "country1")
        self.assertEqual(regions["r4"]["nation"], "")
        game = map_preview(party.map_snapshot, party.geometry_snapshot, party.setup_snapshot, game_view=True)["regions"]
        self.assertTrue(all("nation" not in row for row in game))

    def test_find_a_game_card_shows_the_start_map_of_an_open_waiting_game(self):
        party = self.party(name="Open map game")
        self.client.force_login(self.visitor)
        page = self.client.get(reverse("party_find"))
        card = next(row for row in page.context["parties"] if row.pk == party.pk)
        self.assertTrue(card.catalog_can_view_map)
        self.assertIsNotNone(card.catalog_preview)


class PasswordAdmissionTests(TestCase):
    password = "venner-kart-18"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("lock-owner")
        cls.visitor = users.create_user("lock-visitor")
        board, setup = fixture_setup(cls.owner, region_count=4, nation_count=2)
        cls.party = open_registration(fixture_draft(cls.owner, board, setup, access="password",
                                                    party_password=cls.password).pk, cls.owner)

    def setUp(self):
        self.client.force_login(self.visitor)
        self.lobby = reverse("party_lobby", args=[self.party.pk])
        self.join = reverse("party_join", args=[self.party.pk])

    def unlock(self, password):
        return self.client.post(self.join, {"action": "unlock", "party_password": password}, follow=True)

    def test_locked_game_asks_for_the_password_before_showing_the_map(self):
        page = self.client.get(self.lobby)
        self.assertContains(page, 'name="action" value="unlock"')
        self.assertNotContains(page, "data-join-map")
        self.assertNotContains(page, "party-map-preview")
        self.assertIsNone(page.context.get("preview"))

    def test_wrong_password_keeps_the_map_hidden(self):
        page = self.unlock("feil")
        self.assertContains(page, "Feil partipassord.")
        self.assertNotContains(page, "party-map-preview")
        self.assertFalse(self.client.session.get(ADMISSION_SESSION_KEY))

    def test_right_password_shows_the_map_and_joins_without_asking_again(self):
        page = self.unlock(self.password)
        self.assertContains(page, "data-join-map")
        self.assertContains(page, 'data-nation="country1"')
        self.assertNotContains(page, 'name="party_password"')
        self.assertNotContains(page, self.password)
        marker = self.client.session[ADMISSION_SESSION_KEY][str(self.party.pk)]
        self.assertNotIn(self.password, marker)
        self.assertEqual(marker, admission_unlock_marker(self.party))
        self.client.post(self.join, {"nation": "country1"})
        self.assertEqual(self.party.participants.get(user=self.visitor).nation, "country1")
        # The proof is not kept after joining.
        self.assertNotIn(str(self.party.pk), self.client.session.get(ADMISSION_SESSION_KEY, {}))

    def test_a_new_password_from_the_organiser_locks_the_map_again(self):
        self.unlock(self.password)
        from django.contrib.auth.hashers import make_password
        Party.objects.filter(pk=self.party.pk).update(password_hash=make_password("nytt-passord-18"))
        page = self.client.get(self.lobby)
        self.assertNotContains(page, "data-join-map")
        response = self.client.post(self.join, {"nation": "country0"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(PartyParticipant.objects.filter(party=self.party, user=self.visitor).exists())

    def test_a_started_game_cannot_be_unlocked(self):
        Party.objects.filter(pk=self.party.pk).update(status="running")
        self.client.post(self.join, {"action": "unlock", "party_password": self.password})
        self.assertFalse(self.client.session.get(ADMISSION_SESSION_KEY))
        self.assertEqual(self.client.get(self.lobby).status_code, 403)

    def test_old_one_step_join_with_password_still_works(self):
        self.client.post(self.join, {"nation": "country0", "party_password": self.password})
        self.assertEqual(self.party.participants.get(user=self.visitor).nation, "country0")

    def test_password_attempts_are_limited_per_account_and_game(self):
        for _ in range(PASSWORD_ATTEMPTS):
            self.unlock("feil")
        page = self.unlock(self.password)
        self.assertContains(page, "For mange forsøk med partipassord.")
        self.assertNotContains(page, "data-join-map")
        # Another account in the same game (for example on the same school
        # network) is not affected.
        other = get_user_model().objects.create_user("lock-classmate")
        self.client.force_login(other)
        self.assertContains(self.unlock(self.password), "data-join-map")


class ChatButtonThemeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.alice = users.create_user("button-alice")
        cls.bob = users.create_user("button-bob")
        board, setup = fixture_setup(cls.alice, region_count=3, nation_count=2)
        cls.party = open_registration(fixture_draft(cls.alice, board, setup).pk, cls.alice)
        join_party(cls.party.pk, cls.alice, nation="country0")
        join_party(cls.party.pk, cls.bob, nation="country1")

    def test_chat_stylesheet_takes_its_colours_from_the_theme(self):
        css = (STATIC / "party-chat.css").read_text(encoding="utf-8")
        self.assertIn("--chat-ink: var(--ink)", css)
        self.assertNotRegex(css, r"--chat-ink:\s*#")
        self.assertIn(".party-chat .party-chat-toggle {", css)
        self.assertIn("background: var(--accent-strong)", css)

    def test_button_has_a_visible_label_icon_and_unread_count(self):
        self.client.force_login(self.bob)
        page = self.client.get(reverse("party_lobby", args=[self.party.pk]))
        self.assertContains(page, 'class="party-chat-icon"')
        self.assertContains(page, '<span class="party-chat-toggle-label">Chat</span>', html=True)
        self.assertContains(page, 'id="party-chat-total-unread"')

    def test_unread_count_script_names_the_count_for_screen_readers(self):
        script = (STATIC / "party-chat.js").read_text(encoding="utf-8")
        self.assertIn('ngettext("Chat, %(count)s ulest melding", "Chat, %(count)s uleste meldinger", total)', script)
        self.assertIn("unreadConversation()", script)


class PrivacyPageTests(TestCase):
    def test_privacy_page_names_helsinki_with_its_own_date(self):
        page = self.client.get(reverse("info_privacy"))
        self.assertContains(page, "Serveren står i Helsinki i Finland, innenfor EU/EØS.")
        self.assertEqual(page.context["privacy_updated"], date.fromisoformat(settings.LEGAL_PRIVACY_UPDATED))
        # The terms did not change, so their version and date stay.
        self.assertEqual(settings.LEGAL_TERMS_VERSION, "2026-11-16")
        self.assertEqual(self.client.get(reverse("info_terms")).context["legal_updated"], date(2026, 11, 16))

    def test_english_privacy_page(self):
        english = Client(HTTP_ACCEPT_LANGUAGE="en-gb")
        english.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        self.assertContains(english.get(reverse("info_privacy")), "The server is in Helsinki, Finland, within the EU/EEA.")


class ClosedResponseTests(TestCase):
    def test_closing_a_test_response_keeps_the_database_connection(self):
        # On PostgreSQL, closing a response used to close the test's own
        # connection, and every later query in the class failed.
        response = self.client.get(reverse("info_privacy"))
        close_response(response)
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            self.assertEqual(cursor.fetchone()[0], 1)
        self.assertTrue(get_user_model().objects.create_user("still-connected").pk)
