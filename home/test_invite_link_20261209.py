"""Invite links to a game, 9 December 2026.

The lobby has «Kopier lenke». In an open game the link is the lobby itself,
and the organiser and the players may copy it. In a password game only the
organiser gets a link, and it carries a secret: whoever opens it may join
without typing the password. The secret is bound to the password, so a new
password makes every earlier link stop working. Joining itself (country,
deadline, full game) works as before.
"""
import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.test import override_settings
from django.urls import reverse

from . import party_service
from .models import Party
from .party_service import invite_token, invite_url, join_party, open_registration, start_party
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianClient, NorwegianTestCase

SITE = "https://envoyatlas.example"


def english(client):
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
    return {"HTTP_ACCEPT_LANGUAGE": "en-gb"}


def link_in(page):
    match = re.search(r'<input id="party-invite-url" type="text" readonly value="([^"]+)"', page)
    return match.group(1) if match else ""


@override_settings(ACCOUNT_SITE_URL=SITE)
class InviteLinkTests(NorwegianTestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.password = "Ordinary-test-login-91209"
        cls.owner = users.create_user("invite-owner", password=cls.password)
        cls.player = users.create_user("invite-player", password=cls.password)
        cls.guest = users.create_user("invite-guest", password=cls.password)
        cls.board, cls.setup = fixture_setup(cls.owner, region_count=4, nation_count=3)

    def party(self, **changes):
        return open_registration(fixture_draft(self.owner, self.board, self.setup, **changes).pk, self.owner)

    def private(self):
        return self.party(access="password", party_password="secret-game-word")

    def lobby(self, party, user=None, **headers):
        client = NorwegianClient()
        if user:
            self.assertTrue(client.login(username=user.username, password=self.password))
        return client, client.get(reverse("party_lobby", args=[party.pk]), **headers).content.decode()

    def test_an_open_game_link_is_the_lobby_for_the_organiser_and_players(self):
        game = self.party()
        join_party(game.pk, self.player, nation="country1")
        expected = SITE + reverse("party_lobby", args=[game.pk])
        for user in (self.owner, self.player):
            _client, page = self.lobby(game, user)
            self.assertEqual(link_in(page), expected, user.username)
            self.assertIn('data-copy-invite>Kopier lenke</button>', page)
            self.assertIn("Alle med lenken kan se partiet og melde seg på.", page)
            self.assertIn('<script src="/static/home/party-invite-link.js" defer></script>', page)
        _client, page = self.lobby(game, self.guest)
        self.assertNotIn("party-invite-url", page)  # an outsider sees the admission page only

    def test_a_password_game_link_is_secret_and_only_for_the_organiser(self):
        game = self.private()
        join_party(game.pk, self.player, nation="country1", password="secret-game-word")
        _client, page = self.lobby(game, self.owner)
        link = link_in(page)
        self.assertEqual(link, SITE + reverse("party_invite", args=[game.pk, invite_token(game)]))
        self.assertRegex(invite_token(game), r"^[0-9a-f]{32}$")
        self.assertNotIn("secret-game-word", link)
        self.assertIn("Med lenken slipper de å skrive passordet", page)
        _client, page = self.lobby(game, self.player)
        self.assertEqual(link_in(page), "")  # players may not invite to a password game
        self.assertIn("Inviter en venn til partiet", page)

    def test_the_link_lets_an_invited_player_join_without_the_password(self):
        game = self.private()
        client = NorwegianClient()
        self.assertTrue(client.login(username=self.guest.username, password=self.password))
        page = client.get(reverse("party_lobby", args=[game.pk])).content.decode()
        self.assertIn('name="party_password"', page)
        response = client.get(reverse("party_invite", args=[game.pk, invite_token(game)]))
        self.assertRedirects(response, reverse("party_lobby", args=[game.pk]), fetch_redirect_response=False)
        self.assertEqual(response["Cache-Control"].count("no-cache") + response["Cache-Control"].count("no-store"), 2)
        page = client.get(reverse("party_lobby", args=[game.pk])).content.decode()
        self.assertIn("Du er invitert. Nå ser du kartet og kan melde deg på uten passord.", page)
        self.assertNotIn('name="party_password"', page)
        response = client.post(reverse("party_join", args=[game.pk]), {"nation": "country2"})
        self.assertRedirects(response, reverse("party_lobby", args=[game.pk]), fetch_redirect_response=False)
        self.assertTrue(game.participants.filter(user=self.guest, nation="country2").exists())

    def test_a_visitor_who_logs_in_afterwards_keeps_the_invitation(self):
        game = self.private()
        client = NorwegianClient()
        response = client.get(reverse("party_invite", args=[game.pk, invite_token(game)]))
        lobby = reverse("party_lobby", args=[game.pk])
        self.assertRedirects(response, reverse("login") + "?next=" + lobby, fetch_redirect_response=False)
        page = client.get(response["Location"]).content.decode()
        self.assertIn("Du er invitert. Logg inn eller opprett en konto, så kan du melde deg på uten passord.", page)
        self.assertIn(reverse("register") + "?next=" + lobby, page)
        response = client.post(reverse("login") + "?next=" + lobby, {"username": self.guest.username, "password": self.password,
                                                                     "next": lobby})
        self.assertRedirects(response, lobby, fetch_redirect_response=False)
        self.assertNotIn('name="party_password"', client.get(lobby).content.decode())
        client.post(reverse("party_join", args=[game.pk]), {"nation": "country0"})
        self.assertTrue(game.participants.filter(user=self.guest, nation="country0").exists())

    def test_a_new_visitor_can_create_an_account_and_keep_the_invitation(self):
        from django.core import mail
        game = self.private()
        lobby = reverse("party_lobby", args=[game.pk])
        client = NorwegianClient()
        client.get(reverse("party_invite", args=[game.pk, invite_token(game)]))
        response = client.post(reverse("register") + "?next=" + lobby, {
            "username": "newcomer", "password1": self.password, "password2": self.password,
            "email": "newcomer@example.invalid", "accept_terms": "on", "next": lobby})
        self.assertRedirects(response, reverse("account_email"), fetch_redirect_response=False)
        # The new account confirms its e-mail with the link in the message and
        # comes straight back to the game, still invited.
        token = re.search(r"/confirm/([^/]+)/", mail.outbox[-1].body).group(1)
        response = client.post(reverse("account_confirm_email", args=[token]))
        self.assertRedirects(response, lobby, fetch_redirect_response=False)
        self.assertNotIn('name="party_password"', client.get(lobby).content.decode())
        client.post(reverse("party_join", args=[game.pk]), {"nation": "country1"})
        self.assertTrue(game.participants.filter(user__username="newcomer", nation="country1").exists())

    def test_a_wrong_or_old_link_unlocks_nothing(self):
        game = self.private()
        old = invite_token(game)
        client = NorwegianClient()
        self.assertTrue(client.login(username=self.guest.username, password=self.password))
        response = client.get(reverse("party_invite", args=[game.pk, "0" * 32]), follow=True)
        self.assertIn("Invitasjonslenken virker ikke lenger. Be arrangøren om en ny lenke.", response.content.decode())
        client.post(reverse("party_join", args=[game.pk]), {"nation": "country0"})
        self.assertFalse(game.participants.filter(user=self.guest).exists())
        # The organiser changes the password: the old link stops working, a new one works.
        Party.objects.filter(pk=game.pk).update(password_hash=party_service.make_password("another-word"))
        game.refresh_from_db()
        self.assertNotEqual(invite_token(game), old)
        self.assertFalse(party_service.invite_token_valid(game, old))
        messages = [str(item) for item in get_messages(client.get(reverse("party_invite", args=[game.pk, old])).wsgi_request)]
        self.assertIn("Invitasjonslenken virker ikke lenger. Be arrangøren om en ny lenke.", messages)
        client.get(reverse("party_invite", args=[game.pk, invite_token(game)]))
        client.post(reverse("party_join", args=[game.pk]), {"nation": "country0"})
        self.assertTrue(game.participants.filter(user=self.guest, nation="country0").exists())

    def test_an_open_game_link_simply_opens_the_lobby(self):
        game = self.party()
        client = NorwegianClient()
        self.assertTrue(client.login(username=self.guest.username, password=self.password))
        response = client.get(reverse("party_invite", args=[game.pk, "anything"]))
        self.assertRedirects(response, reverse("party_lobby", args=[game.pk]), fetch_redirect_response=False)

    def test_no_link_once_the_game_has_started_or_for_discord_games(self):
        from .discord_models import DiscordGame, DiscordGuild
        game = self.party()
        join_party(game.pk, self.player, nation="country1")
        join_party(game.pk, self.guest, nation="country2")
        join_party(game.pk, self.owner, nation="country0")
        start_party(game.pk, self.owner)
        game.refresh_from_db()
        self.assertEqual(invite_url(game), "")
        _client, page = self.lobby(game, self.owner)
        self.assertNotIn("party-invite-url", page)
        discord = self.party(name="Discord game")
        guild = DiscordGuild.objects.create(guild_id="123456789012345678", name="Server")
        DiscordGame.objects.create(party=discord, guild=guild, server_only=True)
        _client, page = self.lobby(discord, self.owner)
        self.assertNotIn("party-invite-url", page)

    def test_the_invite_section_in_british_english(self):
        game = self.private()
        client = NorwegianClient()
        self.assertTrue(client.login(username=self.owner.username, password=self.password))
        page = client.get(reverse("party_lobby", args=[game.pk]), **english(client)).content.decode()
        for text in (">Invite players</h2>", ">Copy link</button>", ">Invite link</label>",
                     "With the link they do not need the password"):
            self.assertIn(text, page)
        guest = NorwegianClient()
        self.assertTrue(guest.login(username=self.guest.username, password=self.password))
        page = guest.get(reverse("party_invite", args=[game.pk, invite_token(game)]), follow=True,
                         **english(guest)).content.decode()
        self.assertIn("You have been invited. You can now see the map and join without the password.", page)
