"""The computer in empty seats of ordinary games (home/computer_seats.py):
the setting, how it is announced, and the start."""
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from . import discord_jobs
from .chat_models import ChatConversation
from .computer_seats import computer_enabled, computer_info, computer_names, computer_nations
from .models import Party, PartyDraft
from .party_forms import PartySettingsForm
from .party_rules import default_rules, party_rules, validate_rules
from .party_service import (join_party, open_registration, start_party, start_problem, submit_start_units,
                            tick_auto_starts, update_settings)
from .party_settings_text import settings_text
from .system_messages import render_system_message
from .test_discord_20261208 import GUILD, LOBBY, SETTINGS, FakeDiscord, click, custom_ids, signed
from .test_parties import fixture_draft, fixture_setup, settings_data
from .testing_helpers import NorwegianTestCase as TestCase, VerifiedAdminClient


class ComputerSeatsBase(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        model = get_user_model()
        self.owner, self.alice, self.bob, self.carol = (
            model.objects.create_user(f"seat-{name}") for name in ("owner", "alice", "bob", "carol"))
        self.board, self.setup = fixture_setup(self.owner, region_count=8, nation_count=4)

    def waiting(self, players=(), **changes):
        """An open game. ``players`` choose country0, country1 …, or none when the countries are random."""
        changes.setdefault("computer_players", True)
        changes.setdefault("computer_level", "easy")
        party = open_registration(fixture_draft(self.owner, self.board, self.setup, **changes).pk, self.owner)
        for index, user in enumerate(players):
            join_party(party.pk, user, nation=None if changes.get("assignment") == "random" else f"country{index}")
        party.refresh_from_db()
        return party

    def start(self, party, **options):
        options.setdefault("neutralize_unfilled", True)
        start_party(party.pk, self.owner, expected_revision=Party.objects.get(pk=party.pk).admission_revision, **options)
        party.refresh_from_db()
        return party

    def running(self, **changes):
        return self.start(self.waiting([self.alice, self.bob], **changes))

    def notices(self, party):
        common = ChatConversation.objects.filter(party=party, kind="common").first()
        return list(common.messages.filter(kind="system").values_list("text", flat=True)) if common else []

    def lobby(self, party):
        return reverse("party_lobby", kwargs={"party_id": party.pk})


class SettingTests(ComputerSeatsBase):
    def form(self, **changes):
        return PartySettingsForm(settings_data(**changes), board=self.setup.map_rules, setup=self.setup.setup_data)

    def test_off_unless_the_organiser_asks_for_it(self):
        blank = PartySettingsForm(board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertFalse(blank["computer_players"].value())
        self.assertEqual(blank["computer_level"].value(), "normal")
        self.assertFalse(default_rules(self.setup.map_rules, self.setup.setup_data)["computer"]["enabled"])
        # A form without the field (an old browser tab, the Discord bot) means off.
        form = self.form()
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["rules"]["computer"], {"enabled": False, "level": "normal"})
        # So does a party saved before the setting existed.
        party = self.waiting(computer_players=False)
        party.rules.pop("computer")
        self.assertFalse(computer_enabled(party) or party_rules(party)["computer"]["enabled"] or computer_nations(party))
        self.assertEqual(computer_info(party)["key"], "off")

    def test_the_choice_and_level_are_saved(self):
        form = self.form(computer_players=True, computer_level="hard")
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["rules"]["computer"], {"enabled": True, "level": "hard"})
        party = self.waiting(computer_level="hard")
        self.assertEqual(party.rules["computer"], {"enabled": True, "level": "hard"})

    def test_choices_that_do_not_fit_are_explained(self):
        for changes, text in (({"fog_mode": "units"}, "Tåke i krigen".lower()), ({"start_mode": "manual", "start_triggers": ["full"], "start_triggers_shown": "1"}, "Når kan partiet starte?")):
            form = self.form(computer_players=True, **changes)
            self.assertFalse(form.is_valid())
            self.assertIn(text, " ".join(form.errors["computer_players"]))
        _board, two = fixture_setup(self.owner, region_count=4, nation_count=2)
        form = PartySettingsForm(settings_data(computer_players=True), board=two.map_rules, setup=two.setup_data)
        self.assertFalse(form.is_valid())
        self.assertIn("bare to land", " ".join(form.errors["computer_players"]))

    def test_free_seats_are_not_made_neutral_as_well(self):
        choice = {"start_mode": "at", "unfilled_action": "neutralize"}
        self.assertIn("confirm_neutralize", self.form(**choice).errors)
        form = self.form(computer_players=True, **choice)
        self.assertTrue(form.is_valid(), form.errors)
        # Never confirmed, so it must not become active if the computer is switched off later.
        self.assertEqual(form.cleaned_data["rules"]["auto"]["unfilled"], "wait")

    def test_only_valid_rules_are_accepted(self):
        board, setup = self.setup.map_rules, self.setup.setup_data
        for section in ({"enabled": "ja"}, {"enabled": True, "level": "umulig"}, [], {"enabled": True, "nations": ["ukjent"]}):
            rules = default_rules(board, setup)
            rules["computer"] = section
            with self.assertRaises(ValueError):
                validate_rules(rules, board, setup)
        rules = default_rules(board, setup)
        rules["computer"]["enabled"], rules["fog"]["mode"] = True, "units"
        with self.assertRaisesMessage(ValueError, "ser hele kartet"):
            validate_rules(rules, board, setup)

    def test_the_wizard_explains_it_and_the_review_shows_it(self):
        self.client.force_login(self.owner)
        self.client.get(reverse("party_create"))
        draft = PartyDraft.objects.latest("created_at")
        wizard = reverse("party_wizard", kwargs={"draft_id": draft.pk})
        self.client.post(wizard, {"step": 2, "action": "next", "setup": str(self.setup.pk)})
        page = self.client.get(wizard + "?step=3")
        self.assertContains(page, "Datamaskinen i tomme plasser")
        self.assertContains(page, "Vanligvis spiller bare mennesker mot hverandre.")
        self.assertContains(page, "skriver ikke i chatten og inngår ingen avtaler")
        self.assertNotRegex(page.content.decode(), r'name="computer_players"[^>]*checked')
        for chosen, key in (({}, "off"), ({"computer_players": "on", "computer_level": "hard"}, "on")):
            self.client.post(wizard, {**settings_data(), **chosen, "step": 3, "action": "next"})
            review = self.client.get(wizard + "?step=4")
            self.assertContains(review, f'data-computer-rule="{key}"')
        self.assertContains(review, "Nivå: Vanskelig.")
        self.client.post(wizard, {"step": 4, "action": "create"})
        self.assertEqual(Party.objects.latest("created_at").rules["computer"], {"enabled": True, "level": "hard"})


class InformationTests(ComputerSeatsBase):
    def test_everyone_is_told_before_joining_in_both_languages(self):
        party = self.waiting([self.alice])
        self.client.force_login(self.carol)
        page = self.client.get(self.lobby(party))
        self.assertContains(page, "data-computer-notice")
        self.assertContains(page, "Datamaskinen kan bli med i dette partiet")
        self.assertContains(page, "Nivå: Lett.")
        self.client.force_login(self.alice)
        page = self.client.get(self.lobby(party))
        self.assertContains(page, "data-computer-notice")
        self.assertContains(page, "Ledig – datamaskinen spiller landet hvis ingen tar det", count=3)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        page = self.client.get(self.lobby(party))
        self.assertContains(page, "The computer may join this game")
        self.assertContains(page, "Level: Easy.")
        self.assertNotContains(page, "atamaskinen")

    def test_a_game_without_it_only_says_off_among_the_rules(self):
        party = self.waiting([self.alice], computer_players=False)
        self.client.force_login(self.carol)
        page = self.client.get(self.lobby(party))
        self.assertNotContains(page, "data-computer-notice")
        self.assertContains(page, 'data-computer-rule="off"')
        self.assertNotIn("atamaskin", settings_text(party))

    def test_find_games_shows_it_and_can_leave_it_out(self):
        self.waiting([self.alice], name="Med maskin")
        self.waiting([self.alice], name="Bare folk", computer_players=False)
        old = self.waiting([self.alice], name="Gammelt parti", computer_players=False)
        old.rules.pop("computer")
        old.save(update_fields=["rules"])
        full = self.waiting([self.alice, self.bob, self.carol, self.owner], name="Fullt parti", public_spectators=True)
        self.start(full)
        self.client.force_login(get_user_model().objects.create_user("seat-visitor"))
        page = self.client.get(reverse("party_find"))
        self.assertContains(page, "Datamaskinen: På – spiller landene som er ledige ved start")

        def names(value):
            response = self.client.get(reverse("party_find"), {"computer": value})
            return {party.name for section in response.context["catalog_sections"] for party in section["items"]}
        self.assertEqual(names("yes"), {"Med maskin"})
        self.assertEqual(names("no"), {"Bare folk", "Gammelt parti", "Fullt parti"})

    def test_the_copied_settings_mention_it(self):
        party = self.waiting([self.alice])
        self.assertIn("Datamaskinen: På – spiller landene som er ledige ved start · Lett", settings_text(party))
        with override("en-gb"):
            self.assertIn("The computer: On – plays the powers that are free at the start · Easy", settings_text(party))

    def test_a_password_game_does_not_name_the_countries_to_outsiders(self):
        party = self.running()
        self.assertEqual(computer_info(party)["names"], ["Land 2", "Land 3"])
        hidden = computer_info(party, show_names=False)
        self.assertEqual(hidden["names"], [])
        self.assertNotIn("Land", hidden["label"] + hidden["heading"] + settings_text(party, show_map=False).split("Datamaskinen:")[1].splitlines()[0])

    def test_players_hear_about_a_change_after_they_joined(self):
        party = self.waiting(computer_players=False)
        update_settings(party.pk, self.owner, settings_data(computer_players=True))
        self.assertEqual(self.notices(party), [])  # nobody had joined yet
        join_party(party.pk, self.alice, nation="country0")
        update_settings(party.pk, self.owner, settings_data(computer_players=True, name="Nytt navn"))
        self.assertEqual(self.notices(party), [])
        update_settings(party.pk, self.owner, settings_data())
        update_settings(party.pk, self.owner, settings_data(computer_players=True))
        texts = self.notices(party)
        self.assertEqual(["slått av" in texts[0], "slått på" in texts[1], len(texts)], [True, True, 2])
        with override("en-gb"):
            self.assertIn("switched on the computer", render_system_message(texts[1]))


class StartTests(ComputerSeatsBase):
    def test_the_organiser_starts_with_the_computer_in_the_free_countries(self):
        party = self.waiting([self.alice, self.bob])
        self.assertTrue(start_problem(party))
        self.client.force_login(self.owner)
        page = self.client.get(self.lobby(party))
        self.assertContains(page, "Datamaskinen er slått på og spiller landene uten spiller. Nivå: Lett.")
        self.assertNotContains(page, "Disse ubesatte landene blir nøytrale")
        post = {"start_revision": page.context["manual_start_revision"]}
        refused = self.client.post(reverse("party_start", args=[party.pk]), post, follow=True)
        self.assertContains(refused, "Bekreft at datamaskinen skal spille de ubesatte landene")
        before = deepcopy(party.setup_snapshot)
        self.client.post(reverse("party_start", args=[party.pk]), {**post, "neutralize_unfilled": "yes"})
        party.refresh_from_db()
        self.assertEqual((party.status, party.rules["computer"]["nations"]), ("running", ["country2", "country3"]))
        # Nothing was made neutral: every country keeps its units and centres.
        self.assertEqual(party.setup_snapshot, before)
        self.assertEqual({unit["nation"] for unit in party.position_data["units"].values()}, {f"country{i}" for i in range(4)})
        self.assertFalse(party.events.filter(kind="neutralized").exists())
        self.assertEqual(party.participants.count(), 2)

    def test_everyone_is_told_at_the_start_and_in_the_game(self):
        party = self.running()
        texts = self.notices(party)
        self.assertEqual(texts, ["Datamaskinen spiller Land 2, Land 3 i dette partiet. Den gir ordre i hver runde, men skriver ikke i chatten og inngår ingen avtaler."])
        with override("en-gb"):
            self.assertIn("The computer plays Land 2, Land 3 in this game.", render_system_message(texts[0]))
        self.assertTrue(party.events.filter(kind="computer").exists())
        self.client.force_login(self.alice)
        page = self.client.get(self.lobby(party) + "?info=1")
        self.assertContains(page, "Datamaskinen spiller i dette partiet: Land 2, Land 3.")
        self.assertContains(page, "data-computer-nation", count=2)
        rows = self.client.get(reverse("play_data", args=[party.pk])).json()["leaderboard"]["rows"]
        self.assertEqual({row["nation"]: row["status"] for row in rows},
                         {"country0": "Aktiv", "country1": "Aktiv", "country2": "Datamaskinen", "country3": "Datamaskinen"})

    def test_the_deadline_start_uses_the_computer_but_needs_two_people(self):
        party = self.waiting([self.alice], start_mode="at", assignment="random")
        later = party.registration_deadline + timedelta(seconds=1)
        self.assertEqual(tick_auto_starts(now=later)["started"], 0)
        with patch("home.party_service.timezone.now", return_value=later):
            join_party(party.pk, self.bob)
        self.assertEqual(tick_auto_starts(now=party.registration_deadline - timedelta(minutes=1))["started"], 0)
        self.assertEqual(tick_auto_starts(now=later), {"started": 1, "errors": []})
        party.refresh_from_db()
        people = set(party.participants.values_list("nation", flat=True))
        self.assertEqual(len(people), 2)
        self.assertEqual(computer_nations(party), {f"country{i}" for i in range(4)} - people)

    def test_a_full_game_has_no_computer(self):
        party = self.start(self.waiting([self.alice, self.bob, self.carol, self.owner]))
        self.assertEqual(party.rules["computer"]["nations"], [])
        self.assertEqual(computer_info(party)["key"], "unused")
        self.assertEqual((self.notices(party), computer_names(party)), ([], []))

    def test_without_it_free_countries_become_neutral_as_before(self):
        party = self.running(computer_players=False)
        self.assertEqual([row["id"] for row in party.setup_snapshot["nations"]], ["country0", "country1"])
        self.assertEqual(self.notices(party), [])
        self.assertNotIn("nations", party.rules["computer"])

    def test_the_computer_places_its_own_start_units(self):
        party = self.waiting([self.alice, self.bob], start_units_mode="players")
        for index, user in enumerate((self.alice, self.bob)):
            submit_start_units(party.pk, user, f"country{index}", [{"region": f"r{index}", "type": "Army", "nation": f"country{index}"}])
        self.start(party)
        # Everybody had chosen before the start, so nobody waits for the computer.
        self.assertEqual(party.position_data["phase"]["type"], "Movement")
        self.assertEqual({unit["nation"] for unit in party.position_data["units"].values()}, {f"country{i}" for i in range(4)})

    def test_a_failure_in_the_placement_does_not_stop_the_start(self):
        party = self.waiting([self.alice, self.bob], start_units_mode="players")
        with patch("home.computer_player.choose_start_units", side_effect=RuntimeError("nei")), self.assertLogs("home.computer_seats", "ERROR"):
            self.start(party)
        self.assertEqual((party.status, party.position_data["phase"]["type"], party.start_selections), ("running", "StartUnits", {}))


@override_settings(**SETTINGS)
class DiscordTests(ComputerSeatsBase):
    def test_the_bot_says_what_happens_to_the_free_countries(self):
        from .discord_models import DiscordAccount, DiscordGame, DiscordGuild
        party = self.waiting([self.alice, self.bob])
        DiscordAccount.objects.create(user=self.owner, discord_id="31", username="user31")
        guild = DiscordGuild.objects.create(guild_id=GUILD, lobby_channel_id=LOBBY, category_id="903")
        game = DiscordGame.objects.create(party=party, guild=guild, server_only=True)
        with patch("home.discord_api.call", FakeDiscord()):
            self.assertIn("Datamaskinen: På", str(discord_jobs.lobby_message(game)))
            answer = signed(self.client, click("31", f"ea:start:{game.pk}")).json()
            self.assertIn("Datamaskinen spiller landene uten spiller", answer["data"]["content"])
            self.assertIn(f"ea:start2:{game.pk}", custom_ids(answer["data"]))
            signed(self.client, click("31", f"ea:start2:{game.pk}"))
        party.refresh_from_db()
        self.assertEqual((party.status, computer_names(party)), ("running", ["Land 2", "Land 3"]))

    def test_the_bot_can_start_without_the_free_countries_too(self):
        from .discord_models import DiscordAccount, DiscordGame, DiscordGuild
        party = self.waiting([self.alice, self.bob], computer_players=False)
        DiscordAccount.objects.create(user=self.owner, discord_id="31", username="user31")
        guild = DiscordGuild.objects.create(guild_id=GUILD, lobby_channel_id=LOBBY, category_id="903")
        game = DiscordGame.objects.create(party=party, guild=guild, server_only=True)
        with patch("home.discord_api.call", FakeDiscord()):
            self.assertIn("blir nøytrale", signed(self.client, click("31", f"ea:start:{game.pk}")).json()["data"]["content"])
            signed(self.client, click("31", f"ea:start2:{game.pk}"))
        party.refresh_from_db()
        self.assertEqual((party.status, len(party.setup_snapshot["nations"])), ("running", 2))
