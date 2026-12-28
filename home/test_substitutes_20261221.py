"""Substitutes (21 December 2026): a new player takes over a country that
its player left (home/substitutes.py).

Real GoDip phases on small temporary boards; ordinary test databases only.
"""
from copy import deepcopy
from datetime import timedelta
from unittest import mock
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from . import chat_service as chat
from . import discord_jobs, substitutes
from .chat_models import ChatConversation, ChatMembership
from .community_links_views import _save_substitute_channel
from .discord_models import DiscordGame, DiscordGuild, DiscordJob
from .gameplay import phase_key, save_order
from .inactivity import missed_rounds
from .models import Party, PartyEvent
from .party_forms import PartySettingsForm
from .party_rules import default_rules, validate_rules
from .party_service import surrender_causes, surrender_party
from .party_settings_text import settings_text
from .site_email import email_configuration
from .system_messages import render_system_message
from .test_parties import fixture_setup, settings_data
from .test_round_20261118_chat_inactive import GameMixin
from .testing_helpers import NorwegianTestCase as TestCase, VerifiedAdminClient

CHANNEL = "123456789012345001"
DISCORD = {"DISCORD_APPLICATION_ID": "123456789012345678", "DISCORD_PUBLIC_KEY": "00" * 32, "DISCORD_BOT_TOKEN": "test-token"}


class SubstituteBase(GameMixin, TestCase):
    def setUp(self):
        model = get_user_model()
        self.owner, self.alice, self.bob, self.carol, self.dave, self.erin = (
            model.objects.create_user(f"sub-{name}") for name in ("owner", "alice", "bob", "carol", "dave", "erin"))
        self.board, self.setup = fixture_setup(self.owner, region_count=6, nation_count=3)

    def start(self, **changes):
        changes.setdefault("substitutes", "open")
        return self.game(self.board, self.setup, [(self.alice, "country0"), (self.bob, "country1"), (self.carol, "country2")], **changes)

    def leave(self, party, user=None):
        surrender_party(party.pk, user or self.carol)
        party.refresh_from_db()
        return party

    def common(self, party, user):
        return next(row["id"] for row in chat.overview(party.pk, user)["conversations"] if row["kind"] == "common")

    def send(self, party, user, conversation, text):
        return chat.act(party.pk, user, {"action": "send", "conversation_id": conversation, "text": text,
                                         "client_id": str(uuid.uuid4())})

    def lobby(self, party):
        return reverse("party_lobby", kwargs={"party_id": party.pk})

    def take(self, party, nation="country2", **data):
        return self.client.post(reverse("party_substitute", kwargs={"party_id": party.pk}),
                                {"nation": nation, "confirm": "yes", **data})


class SettingTests(SubstituteBase):
    def test_form_default_validation_and_parties_from_before(self):
        board, setup = self.setup.map_rules, self.setup.setup_data
        self.assertEqual(PartySettingsForm(board=board, setup=setup).fields["substitutes"].initial, "open")
        for mode in substitutes.MODES:
            form = PartySettingsForm(settings_data(substitutes=mode), board=board, setup=setup)
            self.assertTrue(form.is_valid(), form.errors)
            self.assertEqual(form.cleaned_data["rules"]["substitutes"], {"mode": mode})
        # A form without the field (an old browser tab) means "off".
        form = PartySettingsForm(settings_data(), board=board, setup=setup)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["rules"]["substitutes"], {"mode": "off"})
        self.assertFalse(PartySettingsForm(settings_data(substitutes="sometimes"), board=board, setup=setup).is_valid())
        rules = default_rules(board, setup)
        self.assertEqual(rules["substitutes"], {"mode": "open"})
        for value in ({"mode": "sometimes"}, {"mode": None}):
            rules["substitutes"] = value
            with self.assertRaises(ValueError):
                validate_rules(deepcopy(rules), board, setup)
        # Parties created before this round have no section: no substitutes.
        party = self.start()
        Party.objects.filter(pk=party.pk).update(rules={key: value for key, value in party.rules.items() if key != "substitutes"})
        party.refresh_from_db()
        self.assertEqual(substitutes.substitute_mode(party), "off")
        party = self.leave(party)
        self.assertEqual(substitutes.open_nations(party), [])

    def test_rule_is_shown_in_the_summary_and_the_copied_settings(self):
        party = self.start(substitutes="discord")
        self.assertIn("Innbyttere: Tillat innbyttere og lys ut på Discord", settings_text(party))
        with override("en-gb"):
            self.assertIn("Substitutes: Allow substitutes and announce on Discord", settings_text(party))
        self.client.force_login(self.alice)
        response = self.client.get(self.lobby(party) + "?info=1")
        self.assertContains(response, "data-substitutes-rule")
        self.assertContains(response, "Med tåke i krigen ser innbytteren bare det landet ser.")


class TakeOverTests(SubstituteBase):
    def test_an_outsider_takes_over_with_the_country_and_its_chats(self):
        party = self.start()
        alice = party.participants.get(user=self.alice)
        self.send(party, self.carol, self.common(party, self.carol), "Hei alle sammen")
        private = chat.act(party.pk, self.carol, {"action": "create", "user_ids": [f"p{alice.pk}"]})["conversation_id"]
        self.send(party, self.carol, private, "Hemmelig plan mot Land 1")
        group = chat.act(party.pk, self.alice, {"action": "create", "name": "Allianse",
                                                "user_ids": [f"p{party.participants.get(user=self.carol).pk}",
                                                             f"p{party.participants.get(user=self.bob).pk}"]})["conversation_id"]
        party = self.leave(party)
        self.assertEqual(surrender_causes(party), {"country2": "player"})
        self.assertEqual(substitutes.open_nations(party), ["country2"])
        self.assertTrue(party.phase_meta["substitutes"]["seeking"])

        seat = substitutes.take_over(party.pk, self.dave, "country2")
        party.refresh_from_db()
        self.assertEqual((seat.user, seat.nation, seat.surrendered_at), (self.dave, "country2", None))
        self.assertEqual(substitutes.open_nations(party), [])
        self.assertFalse(party.phase_meta["substitutes"]["seeking"])
        self.assertEqual(party.phase_meta["substitutes"]["former"], [self.carol.pk])
        self.assertTrue(PartyEvent.objects.filter(party=party, kind="substitute", message="Land 2 har fått en ny spiller.").exists())
        self.assertEqual([event["event"] for event in party.result["events"]][-1], "substitute")
        # The chats follow the country; the old player has none left.
        self.assertFalse(ChatMembership.objects.filter(conversation__party=party, user=self.carol).exists())
        with self.assertRaises(chat.ChatError):
            chat.overview(party.pk, self.carol)
        rows = {row["id"]: row for row in chat.overview(party.pk, self.dave)["conversations"]}
        self.assertIn(private, rows)
        self.assertIn(group, rows)
        texts = [row["text"] for row in chat.messages(party.pk, private, self.dave)["messages"]]
        self.assertIn("Hemmelig plan mot Land 1", texts)
        self.assertIn("Land 2 har fått en ny spiller.", [row["text"] for row in chat.messages(party.pk, self.common(party, self.dave), self.dave)["messages"]])
        with override("en-gb"):
            self.assertEqual(render_system_message("Land 2 har fått en ny spiller."), "Land 2 has a new player.")
        # The same two countries keep one private conversation.
        again = chat.act(party.pk, self.dave, {"action": "create", "user_ids": [f"p{alice.pk}"]})
        self.assertEqual((again["conversation_id"], again["created"]), (private, False))
        self.send(party, self.dave, private, "Jeg er ny her")
        # The new player gives orders as the country.
        self.order(party, self.dave, "country2", {"kind": "hold", "from": "r2"})
        party.refresh_from_db()
        with self.assertRaises(Exception):
            save_order(party.pk, self.carol, "country2", {"kind": "hold", "from": "r2"}, phase_key(party),
                       now=party.phase_deadline - timedelta(seconds=5))

    def test_who_may_take_over(self):
        party = self.leave(self.start())
        for user, message in ((self.alice, "Du er allerede med i dette partiet."),):
            with self.assertRaisesMessage(ValueError, message):
                substitutes.take_over(party.pk, user, "country2")
        substitutes.take_over(party.pk, self.dave, "country2")
        # First come, first served.
        with self.assertRaisesMessage(ValueError, "Ingen land i dette partiet venter på en innbytter nå."):
            substitutes.take_over(party.pk, self.erin, "country2")
        # A player who left may not come back as another country.
        party = self.leave(party, self.bob)
        self.assertEqual(substitutes.open_nations(party), ["country1"])
        with self.assertRaisesMessage(ValueError, "Du har spilt et land i dette partiet før og kan ikke ta over et nytt."):
            substitutes.take_over(party.pk, self.carol, "country1")
        with self.assertRaisesMessage(ValueError, "Landet er ikke ledig lenger."):
            substitutes.take_over(party.pk, self.erin, "country0")
        substitutes.take_over(party.pk, self.erin, "country1")
        party.refresh_from_db()
        self.assertEqual(sorted(party.phase_meta["substitutes"]["former"]), sorted([self.carol.pk, self.bob.pk]))

    def test_off_game_master_commitment_and_finished_games(self):
        off = self.leave(self.start(substitutes="off"))
        self.assertEqual(substitutes.open_nations(off), [])
        with self.assertRaises(ValueError):
            substitutes.take_over(off.pk, self.dave, "country2")
        self.client.force_login(self.dave)
        self.assertEqual(self.client.get(self.lobby(off)).status_code, 403)

        led = self.leave(self.start(game_master=True))
        with self.assertRaisesMessage(ValueError, "Du er spilleder i dette partiet"):
            substitutes.take_over(led.pk, self.owner, "country2")

        demanding = self.leave(self.start(commitment_minimum_enabled=True, commitment_minimum=50))
        with mock.patch("home.commitment.commitment_score", return_value=10):
            with self.assertRaisesMessage(ValueError, "Partiet krever minst 50 i engasjement."):
                substitutes.take_over(demanding.pk, self.dave, "country2")

        # When the game ends, nothing is open any more.
        ended = self.leave(self.start(victory_surrender=True, rules_version="1", victory_sc_enabled=True, victory_sc_target=4))
        self.assertEqual(substitutes.open_nations(ended), ["country2"])
        ended = self.leave(ended, self.bob)
        self.assertEqual(ended.status, "finished")
        self.assertEqual(substitutes.open_nations(ended), [])
        self.assertFalse(Party.objects.filter(substitutes.seeking_q(), pk=ended.pk).exists())

    def test_a_country_without_units_and_centres_is_not_open(self):
        party = self.start()
        position = deepcopy(party.position_data)
        position["units"] = {region: unit for region, unit in position["units"].items() if unit["nation"] != "country2"}
        position["supply_centers"] = {region: ("country0" if owner == "country2" else owner) for region, owner in position["supply_centers"].items()}
        Party.objects.filter(pk=party.pk).update(position_data=position)
        party = self.leave(party)
        self.assertEqual(substitutes.open_nations(party), [])

    def test_games_played_in_discord_are_left_out(self):
        party = self.start()
        guild = DiscordGuild.objects.create(guild_id="111111111111111111")
        DiscordGame.objects.create(party=party, guild=guild)
        party = self.leave(party)
        self.assertEqual(substitutes.open_nations(party), [])

    def test_automatic_surrender_for_inactivity_opens_the_country(self):
        party = self.start(inactivity_enabled=True, inactivity_rounds=1)
        self.order(party, self.alice, "country0", {"kind": "hold", "from": "r0"})
        self.order(party, self.bob, "country1", {"kind": "hold", "from": "r1"})
        party = self.process(party)
        self.assertEqual(surrender_causes(party), {"country2": "inactivity"})
        self.assertEqual(substitutes.open_nations(party), ["country2"])
        substitutes.take_over(party.pk, self.dave, "country2")
        party.refresh_from_db()
        self.assertEqual(missed_rounds(party, "country2"), 0)
        self.assertEqual(party.status, "running")
        # The new player is counted from now on, like everyone else.
        self.order(party, self.alice, "country0", {"kind": "hold", "from": "r0"})
        self.order(party, self.bob, "country1", {"kind": "hold", "from": "r1"})
        self.order(party, self.dave, "country2", {"kind": "hold", "from": "r2"})
        party = self.process(party)
        self.assertIsNone(party.participants.get(user=self.dave).surrendered_at)

    def test_anonymous_chat_stays_anonymous(self):
        party = self.start(anonymous_chat=True)
        self.send(party, self.carol, self.common(party, self.carol), "Hilsen fra Land 2")
        party = self.leave(party)
        substitutes.take_over(party.pk, self.dave, "country2")
        messages = chat.messages(party.pk, self.common(party, self.dave), self.alice)["messages"]
        text = repr(messages)
        self.assertNotIn("sub-carol", text)
        self.assertNotIn("sub-dave", text)
        self.assertIn("Land 2 har fått en ny spiller.", [row["text"] for row in messages])


class PageTests(SubstituteBase):
    def test_substitute_page_takes_over_and_leads_to_the_game(self):
        party = self.leave(self.start())
        self.client.force_login(self.dave)
        page = self.client.get(self.lobby(party))
        self.assertTemplateUsed(page, "home/party_substitute.html")
        self.assertContains(page, "SØKER INNBYTTER")
        self.assertContains(page, 'name="nation" value="country2"')
        self.assertContains(page, "Forsyningssentre: 1")
        self.assertNotContains(page, "sub-alice")
        self.assertNotContains(page, "sub-carol")
        self.assertIn("preview", page.context)
        # The box must be ticked.
        response = self.take(party, confirm="")
        self.assertRedirects(response, self.lobby(party), fetch_redirect_response=False)
        self.assertFalse(party.participants.filter(user=self.dave).exists())
        response = self.take(party)
        self.assertRedirects(response, reverse("party_play", kwargs={"party_id": party.pk}), fetch_redirect_response=False)
        self.assertEqual(party.participants.get(nation="country2").user, self.dave)
        # Now Dave is a player like the others, and Erin gets a 403 as a stranger.
        self.assertRedirects(self.client.get(self.lobby(party)), reverse("party_play", kwargs={"party_id": party.pk}),
                             fetch_redirect_response=False)
        self.assertTemplateUsed(self.client.get(self.lobby(party) + "?info=1"), "home/party_lobby.html")
        self.client.force_login(self.erin)
        self.assertEqual(self.client.get(self.lobby(party)).status_code, 403)

    def test_page_in_english_and_lobby_badge(self):
        party = self.leave(self.start())
        self.client.force_login(self.dave)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        page = self.client.get(self.lobby(party))
        self.assertContains(page, "LOOKING FOR A SUBSTITUTE")
        self.assertContains(page, "Take over the country")
        self.assertContains(page, "Supply centres: 1")
        self.client.force_login(self.alice)
        self.assertContains(self.client.get(self.lobby(party) + "?info=1"), "Waiting for a substitute")

    def test_fog_of_war_hides_the_map_until_the_new_player_is_in(self):
        party = self.leave(self.start(fog_mode="territory"))
        self.client.force_login(self.dave)
        page = self.client.get(self.lobby(party))
        self.assertContains(page, "Partiet har tåke i krigen.")
        self.assertNotIn("preview", page.context)
        self.take(party)
        self.assertEqual(party.participants.get(nation="country2").user, self.dave)

    def test_password_game_asks_for_the_password_first(self):
        party = self.start()
        Party.objects.filter(pk=party.pk).update(access="password", password_hash=make_password("hemmelig-ord"))
        party = self.leave(party)
        self.client.force_login(self.dave)
        page = self.client.get(self.lobby(party))
        self.assertContains(page, "Skriv partipassordet")
        self.assertNotContains(page, 'name="nation"')
        self.assertNotIn("preview", page.context)
        # Taking over without the password does not work either.
        self.take(party)
        self.assertFalse(party.participants.filter(user=self.dave).exists())
        url = reverse("party_substitute", kwargs={"party_id": party.pk})
        self.client.post(url, {"action": "unlock", "party_password": "feil"})
        self.assertNotContains(self.client.get(self.lobby(party)), 'name="nation"')
        self.client.post(url, {"action": "unlock", "party_password": "hemmelig-ord"})
        self.assertContains(self.client.get(self.lobby(party)), 'name="nation" value="country2"')
        self.take(party)
        self.assertEqual(party.participants.get(nation="country2").user, self.dave)

    def test_find_a_game_lists_open_games_that_need_a_substitute(self):
        party = self.leave(self.start())
        hidden = self.start()
        Party.objects.filter(pk=hidden.pk).update(access="password", password_hash=make_password("hemmelig-ord"))
        self.leave(hidden)
        self.client.force_login(self.dave)
        page = self.client.get(reverse("party_find"), {"free": "yes"})
        self.assertContains(page, "Søker innbytter: Land 2")
        self.assertContains(page, "Ta over et land")
        self.assertContains(page, self.lobby(party))
        self.assertNotContains(page, self.lobby(hidden))
        substitutes.take_over(party.pk, self.erin, "country2")
        self.assertNotContains(self.client.get(reverse("party_find"), {"free": "yes"}), self.lobby(party))

    def test_join_on_a_running_game_goes_back_to_the_lobby(self):
        party = self.leave(self.start())
        self.client.force_login(self.dave)
        response = self.client.post(reverse("party_join", kwargs={"party_id": party.pk}), {"nation": "country2"})
        self.assertRedirects(response, self.lobby(party), fetch_redirect_response=False)
        self.assertFalse(party.participants.filter(user=self.dave).exists())


@override_settings(**DISCORD)
class DiscordTests(SubstituteBase):
    def setUp(self):
        super().setUp()
        _save_substitute_channel(self.owner, CHANNEL)

    def run_jobs(self, **calls):
        with mock.patch("home.discord_api.send_message", return_value={"id": "999"}) as send, \
                mock.patch("home.discord_api.edit_message", return_value={}) as edit:
            discord_jobs.run_due(now=timezone.now() + timedelta(seconds=1))
        return send, edit

    def test_open_country_is_posted_and_the_post_closed_when_taken(self):
        party = self.leave(self.start(substitutes="discord"))
        job = DiscordJob.objects.get(kind="substitute_post")
        self.assertEqual(job.key, f"substitute-post:{party.pk}:country2:1")
        send, _edit = self.run_jobs()
        channel, payload = send.call_args.args
        self.assertEqual(channel, CHANNEL)
        self.assertIn("needs a substitute for **Land 2**", payload["content"])
        self.assertIn("Take over the country", repr(payload["components"]))
        self.assertIn(self.lobby(party), repr(payload["components"]))
        job.refresh_from_db()
        self.assertEqual((job.data["message"], job.data["channel"]), ("999", CHANNEL))

        substitutes.take_over(party.pk, self.dave, "country2")
        close = DiscordJob.objects.get(kind="substitute_close")
        self.assertTrue(close.data["taken"])
        _send, edit = self.run_jobs()
        channel, message, payload = edit.call_args.args
        self.assertEqual((channel, message), (CHANNEL, "999"))
        self.assertIn("Land 2 has a new player. Thank you!", payload["content"])
        self.assertEqual(payload["components"], [])

    def test_no_post_for_open_mode_without_a_channel_or_without_the_bot(self):
        self.leave(self.start(substitutes="open"))
        self.assertFalse(DiscordJob.objects.filter(kind="substitute_post").exists())
        _save_substitute_channel(self.owner, "")
        self.leave(self.start(substitutes="discord"))
        self.assertFalse(DiscordJob.objects.filter(kind="substitute_post").exists())
        _save_substitute_channel(self.owner, CHANNEL)
        with override_settings(DISCORD_BOT_TOKEN=""):
            self.leave(self.start(substitutes="discord"))
        self.assertFalse(DiscordJob.objects.filter(kind="substitute_post").exists())

    def test_post_is_skipped_when_the_country_was_taken_first(self):
        party = self.leave(self.start(substitutes="discord"))
        substitutes.take_over(party.pk, self.dave, "country2")
        send, edit = self.run_jobs()
        send.assert_not_called()
        edit.assert_not_called()

    def test_administrator_saves_the_channel(self):
        admin = get_user_model().objects.create_superuser("sub-admin", "sub-admin@example.com", "testpassword")
        client = VerifiedAdminClient()
        client.force_login(admin)
        url = reverse("moderation_community_links")
        self.assertContains(client.get(url), "Innbyttere på Discord")
        response = client.post(url, {"action": "substitute_channel", "discord_substitute_channel": "123"})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(email_configuration().discord_substitute_channel, CHANNEL)
        client.post(url, {"action": "substitute_channel", "discord_substitute_channel": "123456789012345002"})
        self.assertEqual(email_configuration().discord_substitute_channel, "123456789012345002")
        client.post(url, {"action": "substitute_channel", "discord_substitute_channel": ""})
        self.assertEqual(email_configuration().discord_substitute_channel, "")
