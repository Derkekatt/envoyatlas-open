"""23 November 2026: what the user found in a test game.

1. A finished game named the winner by the country's ID. It now names the
   player with the country, and the lobby map shows how the game ended.
2. «Mine partier» keeps ongoing games apart from earlier ones.
3. A game invitation disappears once the game starts or is cancelled.
4. The organiser's settings, such as the round time, save through the real
   lobby form before the start; the lobby shows the saved deadlines and warns
   about changes that are not saved yet.
"""
import re
from copy import deepcopy
from datetime import timedelta
from html.parser import HTMLParser

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone, translation

from .models import Party, PartyDraft, PartyEvent
from .party_forms import PartySettingsForm
from .party_results import result_summary, winner_labels
from .party_service import cancel_party, join_party, open_registration, save_draft_settings, start_party
from .profiles import update_profile
from .social_models import PartyInvitation
from .system_messages import render_system_message
from .testing_helpers import NorwegianTestCase as TestCase
from . import social_service as social
from . import test_parties as fixtures


FINISHED_AT = '<time datetime="2026-11-23T14:05:00Z" data-local-time="plain">23.11.2026 15:05</time>'


class BrowserForm(HTMLParser):
    """The fields a browser submits for one form on a page (by its action):
    enabled inputs with their values, checked boxes, the selected option."""

    def __init__(self, action):
        super().__init__()
        self.action, self.inside, self.values = action, False, []
        self.select, self.options, self.textarea, self.text = None, [], None, ""

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            self.inside = attrs.get("action") == self.action
            return
        if not self.inside:
            return
        if "disabled" in attrs:
            if tag == "select":
                self.select = False
            return
        if tag == "input":
            kind = attrs.get("type", "text")
            if kind in {"checkbox", "radio"}:
                if "checked" in attrs:
                    self.values.append((attrs["name"], attrs.get("value", "on")))
            elif kind not in {"submit", "button"} and attrs.get("name"):
                self.values.append((attrs["name"], attrs.get("value", "")))
        elif tag == "select":
            self.select, self.options = attrs.get("name"), []
        elif tag == "option" and self.select:
            self.options.append((attrs.get("value", ""), "selected" in attrs))
        elif tag == "textarea":
            self.textarea, self.text = attrs.get("name"), ""

    def handle_data(self, data):
        if self.textarea:
            self.text += data

    def handle_endtag(self, tag):
        if tag == "form":
            self.inside = False
        elif tag == "select" and self.select is not None:
            if self.select:
                chosen = [value for value, selected in self.options if selected] or [self.options[0][0]]
                self.values.append((self.select, chosen[0]))
            self.select = None
        elif tag == "textarea" and self.textarea:
            self.values.append((self.textarea, self.text))
            self.textarea = None


class PartyFixesTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("fix-owner", password="Account-password")
        cls.alice = users.create_user("fix-alice", password="Account-password")
        cls.bob = users.create_user("fix-bob", password="Account-password")
        cls.carol = users.create_user("fix-carol", password="Account-password")
        cls.source, cls.setup = fixtures.fixture_setup(cls.owner, region_count=4, nation_count=2)

    def party(self, **changes):
        values = fixtures.settings_data(**{"movement_duration": 1, "movement_unit": "hours", "retreat_duration": 1,
                                           "retreat_unit": "hours", "build_duration": 1, "build_unit": "hours", **changes})
        form = PartySettingsForm(values, board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertTrue(form.is_valid(), form.errors)
        draft = PartyDraft.objects.create(owner=self.owner, map_template=self.source, setup=self.setup, step=4)
        save_draft_settings(draft, form.cleaned_data)
        draft.save()
        return open_registration(draft.pk, self.owner)

    def running(self, **changes):
        party = self.party(**changes)
        join_party(party.pk, self.alice, nation="country0")
        join_party(party.pk, self.bob, nation="country1")
        return start_party(party.pk, self.owner)

    def moved(self, party):
        """The army of Land 0 has moved from r0 to r2 since the start."""
        party.refresh_from_db()
        position = deepcopy(party.position_data)
        position["units"]["r2"] = position["units"].pop("r0")
        party.position_data = position
        party.territories = {**party.territories, "r2": "country0"}
        party.save(update_fields=["position_data", "territories"])
        return party

    def finished(self, **changes):
        party = self.moved(self.running(**changes))
        party.status, party.phase_deadline = "finished", None
        party.result = {**party.result, "winners": ["country0"], "condition": "surrender",
                        "finished_at": "2026-11-23T14:05:00+00:00", "movement_count": 2}
        party.save(update_fields=["status", "phase_deadline", "result"])
        return party

    @staticmethod
    def region(response, region_id):
        return next(region for region in response.context["preview"]["regions"] if region["id"] == region_id)

    # 1. The winner and the final map

    def test_finished_lobby_names_the_winning_player_and_shows_the_final_map(self):
        party = self.finished()
        self.client.force_login(self.owner)
        response = self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}))
        winners = re.search(r"data-party-winners>(.*?)</strong>", response.content.decode()).group(1)
        self.assertEqual(winners, "Vinner: fix-alice (Land 0).")
        self.assertNotIn("country0", winners)
        # 15:05 in Oslo, not the stored ISO text. The browser shows the reader's own time.
        self.assertContains(response, f"Avsluttet {FINISHED_AT}.")
        self.assertNotContains(response, "2026-11-23T14:05:00+00:00")
        self.assertContains(response, 'data-lobby-map="final"')
        self.assertContains(response, "Kartet da partiet ble avsluttet")
        self.assertNotContains(response, "Låst kart og startposisjoner")
        self.assertEqual(self.region(response, "r2")["unit_type"], "Army")
        self.assertEqual(self.region(response, "r0")["unit_type"], "")

    def test_running_lobby_shows_the_current_map_and_waiting_lobby_the_start(self):
        waiting = self.party(name="Venter")
        self.client.force_login(self.owner)
        response = self.client.get(reverse("party_lobby", kwargs={"party_id": waiting.pk}))
        self.assertContains(response, "Låst kart og startposisjoner")
        self.assertEqual(self.region(response, "r0")["unit_type"], "Army")
        running = self.moved(self.running(name="I gang"))
        response = self.client.get(reverse("party_lobby", kwargs={"party_id": running.pk}))
        self.assertContains(response, 'data-lobby-map="current"')
        self.assertContains(response, "Kartet nå")
        self.assertEqual(self.region(response, "r2")["unit_type"], "Army")
        self.assertEqual(self.region(response, "r0")["unit_type"], "")

    def test_game_page_and_play_data_name_the_winning_player(self):
        party = self.finished()
        self.client.force_login(self.alice)
        page = self.client.get(reverse("party_play", kwargs={"party_id": party.pk}))
        self.assertContains(page, "Vinner: fix-alice (Land 0).")
        self.assertContains(page, f"Avsluttet {FINISHED_AT}.")
        data = self.client.get(reverse("play_data", kwargs={"party_id": party.pk})).json()
        self.assertEqual(data["result"]["winner_names"], ["fix-alice (Land 0)"])
        self.assertEqual(data["result"]["summary"], "Vinner: fix-alice (Land 0).")
        self.assertEqual(data["result"]["winners"], ["country0"])

    def test_display_name_shared_win_english_and_anonymous_game(self):
        party = self.finished()
        update_profile(self.alice, display_name="Kari", show_presence=True)
        party.result = {**party.result, "winners": ["country0", "country1"]}
        party.save(update_fields=["result"])
        self.assertEqual(winner_labels(party), ["Kari (Land 0)", "fix-bob (Land 1)"])
        self.assertEqual(result_summary(winner_labels(party)), "Vinnere: Kari (Land 0), fix-bob (Land 1).")
        with translation.override("en-gb"):
            self.assertEqual(result_summary(winner_labels(party)), "Winners: Kari (Land 0), fix-bob (Land 1).")
            self.assertEqual(result_summary([]), "Finished without a winner.")
        # Spectator-style labels and anonymous games show only the countries.
        self.assertEqual(winner_labels(party, identities=False), ["Land 0", "Land 1"])
        party.rules = {**party.rules, "anonymous": True}
        party.save(update_fields=["rules"])
        self.assertEqual(winner_labels(party), ["Land 0", "Land 1"])

    # 2. «Mine partier»

    def test_my_games_keeps_ongoing_and_earlier_games_apart(self):
        waiting = self.party(name="Venterom")
        running = self.running(name="Spilles nå")
        finished = self.finished(name="Ferdig")
        cancelled = self.party(name="Avlyst")
        cancel_party(cancelled.pk, self.owner)
        self.client.force_login(self.owner)
        response = self.client.get(reverse("party_mine"))
        sections = {section["key"]: {item.name for item in section["items"]} for section in response.context["catalog_sections"]}
        self.assertEqual(sections, {"active": {waiting.name, running.name}, "previous": {finished.name, cancelled.name}})
        self.assertContains(response, "Pågående partier")
        self.assertContains(response, "Tidligere partier")
        self.assertContains(response, 'data-party-section="previous"')
        # A player sees the same split for games they joined.
        self.client.force_login(self.alice)
        response = self.client.get(reverse("party_mine"))
        sections = {section["key"]: {item.name for item in section["items"]} for section in response.context["catalog_sections"]}
        self.assertEqual(sections, {"active": {running.name}, "previous": {finished.name}})
        # An empty section says so in its own words.
        self.client.force_login(self.carol)
        self.assertContains(self.client.get(reverse("party_mine")), "Ingen avsluttede eller avlyste partier ennå.")

    # 3. Invitations

    def befriend(self, user, other):
        social.respond_friend(other, social.request_friend(user, other).pk, True)

    def invitation_count(self, user):
        self.client.force_login(user)
        return self.client.get(reverse("social_notifications")).json()["party_invitations"]

    def test_invitation_disappears_when_the_game_starts(self):
        party = self.party(name="Snart i gang")
        self.befriend(self.owner, self.carol)
        invitation = social.invite_to_party(self.owner, self.carol, party)
        self.assertEqual(self.invitation_count(self.carol), 1)
        self.assertContains(self.client.get(reverse("friends")), "Snart i gang")
        join_party(party.pk, self.alice, nation="country0")
        join_party(party.pk, self.bob, nation="country1")
        start_party(party.pk, self.owner)
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, "expired")
        self.assertEqual(self.invitation_count(self.carol), 0)
        page = self.client.get(reverse("friends"))
        self.assertNotContains(page, "Snart i gang")
        self.assertContains(page, "Ingen nye partiinvitasjoner.")

    def test_invitation_disappears_when_the_game_is_cancelled(self):
        party = self.party(name="Blir avlyst")
        self.befriend(self.owner, self.carol)
        invitation = social.invite_to_party(self.owner, self.carol, party)
        cancel_party(party.pk, self.owner)
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, "expired")
        self.assertEqual(self.invitation_count(self.carol), 0)

    def test_older_invitations_to_closed_games_or_joined_games_are_hidden(self):
        # Rows from before this change stayed «pending» after the start.
        started = self.running(name="Startet før")
        stale = PartyInvitation.objects.create(party=started, sender=self.owner, recipient=self.carol)
        # A friend who joined without opening the invitation is already in.
        waiting = self.party(name="Allerede med")
        joined = PartyInvitation.objects.create(party=waiting, sender=self.owner, recipient=self.carol)
        join_party(waiting.pk, self.carol, nation="country0")
        self.assertEqual(self.invitation_count(self.carol), 0)
        page = self.client.get(reverse("friends"))
        self.assertNotContains(page, "Startet før")
        self.assertNotContains(page, "Allerede med")
        self.assertEqual({stale.status, joined.status}, {"pending"})

    # 4. Settings before the start

    def test_lobby_settings_form_saves_a_new_round_time_before_the_start(self):
        party = self.party(name="Europe opent for alle")
        join_party(party.pk, self.owner, nation="country0")
        join_party(party.pk, self.alice, nation="country1")
        self.client.force_login(self.owner)
        lobby = reverse("party_lobby", kwargs={"party_id": party.pk})
        page = self.client.get(lobby)
        self.assertContains(page, "Lagrede frister: 1 time til bevegelsesordrer, 1 time til retrett og 1 time til bygging og fjerning.")
        self.assertContains(page, "party-unsaved-settings.js")
        self.assertContains(page, "data-settings-unsaved")
        self.assertContains(page, "data-start-unsaved")
        browser = BrowserForm(reverse("party_settings", kwargs={"party_id": party.pk}))
        browser.feed(page.content.decode())
        data = dict(browser.values)
        self.assertEqual((data["movement_duration"], data["movement_unit"]), ("1", "hours"))
        data["movement_duration"] = "24"
        response = self.client.post(reverse("party_settings", kwargs={"party_id": party.pk}), data)
        self.assertRedirects(response, lobby)
        party.refresh_from_db()
        self.assertEqual(party.rules["timers"]["movement"], 24 * 3600)
        self.assertEqual(party.rules["timers"]["retreat"], 3600)
        self.assertContains(self.client.get(lobby), "Lagrede frister: 1 dag til bevegelsesordrer, 1 time til retrett")
        # A rejected form is shown again with the rejected values; the page
        # marks it as not saved, so the start waits for a valid save.
        rejected = self.client.post(reverse("party_settings", kwargs={"party_id": party.pk}), {**data, "movement_duration": "0"})
        self.assertEqual(rejected.status_code, 400)
        self.assertContains(rejected, "data-settings-rejected", status_code=400)
        self.assertNotContains(self.client.get(lobby), "data-settings-rejected")
        party.refresh_from_db()
        self.assertEqual(party.rules["timers"]["movement"], 24 * 3600)
        # Only the organiser of a waiting game gets the unsaved-changes guard.
        self.client.force_login(self.alice)
        self.assertNotContains(self.client.get(lobby), "party-unsaved-settings.js")
        started = start_party(party.pk, self.owner)
        self.assertEqual(started.phase_deadline - started.started_at, timedelta(hours=24))

    def test_neutral_countries_are_named_in_the_start_event(self):
        _, three = fixtures.fixture_setup(self.owner, source=self.source, nation_count=3)
        values = fixtures.settings_data(name="Tre land")
        form = PartySettingsForm(values, board=three.map_rules, setup=three.setup_data)
        self.assertTrue(form.is_valid(), form.errors)
        draft = PartyDraft.objects.create(owner=self.owner, map_template=self.source, setup=three, step=4)
        save_draft_settings(draft, form.cleaned_data)
        draft.save()
        party = open_registration(draft.pk, self.owner)
        join_party(party.pk, self.alice, nation="country0")
        join_party(party.pk, self.bob, nation="country1")
        party.refresh_from_db()
        start_party(party.pk, self.owner, neutralize_unfilled=True, expected_revision=party.admission_revision)
        event = PartyEvent.objects.get(party=party, kind="neutralized")
        self.assertEqual(event.message, "Ubesatte land gjort nøytrale: Land 2")

    def test_administrator_round_time_notice_is_translated(self):
        text = "Administrator endret tiden per fase til 24 timer. Ny frist: 24.11.2026 15:57 (Europe/Oslo)."
        self.assertEqual(render_system_message(text), text)
        with translation.override("en-gb"):
            self.assertEqual(render_system_message(text),
                             "An administrator changed the time per phase to 24 hours. New deadline: 24.11.2026 15:57 (Europe/Oslo).")
