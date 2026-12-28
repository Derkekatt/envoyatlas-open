"""The Discord bot (8 December 2026), with Discord replaced by a fake.

Requests are signed with a test key like Discord signs them. The fake Discord
records every call the bot makes and hands out new IDs for channels and
messages, so the whole game flow runs without the internet.
"""
import json
import re
import time
from unittest.mock import patch

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from . import discord_jobs
from .discord_accounts import make_code
from .discord_models import DiscordAccount, DiscordGame, DiscordGuild, DiscordJob, DiscordLinkCode, DiscordSeat
from .gameplay_models import PartyOrder
from .models import Party, PartyParticipant
from .test_parties import fixture_setup
from .testing_helpers import NorwegianTestCase as TestCase

KEY = Ed25519PrivateKey.generate()
PUBLIC = KEY.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw).hex()
APP = "100000000000000001"
GUILD, LOBBY = "900000000000000001", "900000000000000002"
SETTINGS = {"DISCORD_APPLICATION_ID": APP, "DISCORD_PUBLIC_KEY": PUBLIC, "DISCORD_BOT_TOKEN": "test-token",
            "ACCOUNT_SITE_URL": "https://envoyatlas.test"}


class FakeDiscord:
    def __init__(self):
        self.calls, self.next = [], 5000

    def __call__(self, method, path, payload=None, *, files=None, reason="", authorize=True, timeout=15):
        self.calls.append({"method": method, "path": path, "payload": payload, "files": files})
        if method == "GET":
            return {"id": path.rsplit("/", 1)[-1], "name": "Testserver"}
        if method == "POST" and (path.endswith(("/channels", "/messages")) or path == "/users/@me/channels"):
            self.next += 1
            return {"id": str(self.next)}
        return {}

    def posted(self, path_part):
        return [call for call in self.calls if call["method"] == "POST" and path_part in call["path"]]


def signed(client, payload, *, timestamp=None, key=KEY):
    body = json.dumps(payload).encode()
    stamp = str(int(time.time()) if timestamp is None else timestamp)
    signature = key.sign(stamp.encode() + body).hex()
    return client.post("/discord/interactions/", data=body, content_type="application/json",
                       HTTP_X_SIGNATURE_ED25519=signature, HTTP_X_SIGNATURE_TIMESTAMP=stamp)


def person(discord_id):
    return {"id": discord_id, "username": f"user{discord_id}", "global_name": f"Spiller {discord_id}"}


def command(discord_id, group, name, options=None, *, permissions=0, locale="no", channel="901"):
    return {"type": 2, "token": "interaction-token", "guild_id": GUILD, "channel_id": channel, "locale": locale,
            "member": {"user": person(discord_id), "permissions": str(permissions)}, "app_permissions": str((1 << 41) - 1),
            "data": {"name": group, "options": [{"type": 1, "name": name, "options": [
                {"name": key, "value": value} for key, value in (options or {}).items()]}]}}


def click(discord_id, custom_id, values=None, *, message=None, channel="901", locale="no"):
    return {"type": 3, "token": "interaction-token", "guild_id": GUILD, "channel_id": channel, "locale": locale,
            "member": {"user": person(discord_id), "permissions": "0"}, "app_permissions": "0",
            "message": message or {"id": "1", "flags": 0}, "data": {"custom_id": custom_id, "values": values or []}}


def custom_ids(data):
    found = []
    for row in data.get("components") or []:
        for item in row.get("components") or []:
            if item.get("custom_id"):
                found.append(item["custom_id"])
    return found


def menu(data):
    for row in data.get("components") or []:
        for item in row.get("components") or []:
            if item.get("type") == 3:
                return item
    return None


@override_settings(**SETTINGS)
class DiscordEndpointTests(TestCase):
    def test_ping_needs_a_valid_fresh_signature(self):
        response = signed(self.client, {"type": 1})
        self.assertEqual(response.json(), {"type": 1})
        self.assertEqual(signed(self.client, {"type": 1}, key=Ed25519PrivateKey.generate()).status_code, 401)
        self.assertEqual(signed(self.client, {"type": 1}, timestamp=int(time.time()) - 3600).status_code, 401)
        self.assertEqual(self.client.post("/discord/interactions/", data=b"{}", content_type="application/json").status_code, 401)

    @override_settings(DISCORD_BOT_TOKEN="")
    def test_the_bot_is_off_without_settings(self):
        self.assertEqual(signed(self.client, {"type": 1}).status_code, 404)

    @override_settings(ENFORCE_WRITE_LIMITS=True, WRITE_REQUESTS_PER_MINUTE=1)
    def test_discord_traffic_is_not_stopped_by_the_address_limit(self):
        for _ in range(6):
            self.assertEqual(signed(self.client, {"type": 1}).status_code, 200)

    def test_each_discord_user_has_a_limit(self):
        from . import discord_bot
        with patch.object(discord_bot, "ACTIONS_PER_MINUTE", 2):
            for _ in range(2):
                self.assertNotIn("for raskt", signed(self.client, command("11", "envoyatlas", "help")).json()["data"]["content"])
            self.assertIn("for raskt", signed(self.client, command("11", "envoyatlas", "help")).json()["data"]["content"])

    def test_commands_only_work_on_a_server(self):
        payload = command("11", "envoyatlas", "help")
        payload.pop("guild_id")
        self.assertIn("Discord-server", signed(self.client, payload).json()["data"]["content"])


@override_settings(**SETTINGS)
class DiscordAccountTests(TestCase):
    def test_an_account_with_one_click_after_accepting_the_terms(self):
        answer = signed(self.client, command("21", "envoyatlas", "account")).json()
        self.assertEqual(answer["data"]["flags"], 64)
        self.assertIn("ea:acct:new", custom_ids(answer["data"]))
        terms = signed(self.client, click("21", "ea:acct:new")).json()
        self.assertEqual(terms["type"], 7)
        self.assertIn("13", terms["data"]["content"])
        made = signed(self.client, click("21", "ea:acct:create")).json()
        self.assertIn("Kontoen er laget", made["data"]["content"])
        account = DiscordAccount.objects.get(discord_id="21")
        self.assertTrue(account.created_from_discord)
        self.assertFalse(account.user.has_usable_password())
        self.assertEqual(account.user.username, "user21")
        self.assertTrue(account.user.account_security.terms_accepted_at)
        signed(self.client, click("21", "ea:acct:create"))
        self.assertEqual(DiscordAccount.objects.filter(discord_id="21").count(), 1)

    def test_link_code_works_once_for_a_logged_in_account(self):
        user = get_user_model().objects.create_user("linkme", password="Account-password-1")
        url = make_code(person("22"), "link")
        self.assertNotIn(url.rsplit("/", 2)[-2], [row.code_hash for row in DiscordLinkCode.objects.all()])
        path = url.replace("https://envoyatlas.test", "")
        response = self.client.get(path)
        self.assertRedirects(response, "/discord/link/", fetch_redirect_response=False)
        self.assertEqual(self.client.get("/discord/link/").status_code, 302)  # log in first
        self.client.force_login(user)
        self.client.get(path)
        page = self.client.get("/discord/link/")
        self.assertContains(page, "user22")
        self.client.post("/discord/link/")
        self.assertEqual(DiscordAccount.objects.get(user=user).discord_id, "22")
        self.client.get(path)
        self.assertEqual(self.client.post("/discord/link/").status_code, 410)

    def test_login_link_is_for_ordinary_accounts_and_works_once(self):
        user = get_user_model().objects.create_user("player", password="Account-password-1")
        DiscordAccount.objects.create(user=user, discord_id="23", username="user23")
        path = make_code(person("23"), "login").replace("https://envoyatlas.test", "")
        self.client.get(path)
        self.client.post("/discord/login/")
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)
        self.client.logout()
        self.client.get(path)
        self.assertEqual(self.client.post("/discord/login/").status_code, 410)
        user.is_staff = True
        user.save()
        self.client.get(make_code(person("23"), "login").replace("https://envoyatlas.test", ""))
        self.assertEqual(self.client.post("/discord/login/").status_code, 410)

    def test_discord_only_account_cannot_be_unlinked_but_can_be_deleted_from_discord(self):
        signed(self.client, click("24", "ea:acct:create"))
        account = DiscordAccount.objects.get(discord_id="24")
        answer = signed(self.client, command("24", "envoyatlas", "account")).json()
        self.assertNotIn("ea:acct:unlink", custom_ids(answer["data"]))
        self.assertIn("ea:acct:delete", custom_ids(answer["data"]))
        signed(self.client, click("24", "ea:acct:erase"))
        account.user.refresh_from_db()
        self.assertFalse(account.user.is_active)
        self.assertFalse(DiscordAccount.objects.filter(discord_id="24").exists())

    def test_account_page_shows_and_unlinks_discord(self):
        user = get_user_model().objects.create_user("withpassword", password="Account-password-1")
        DiscordAccount.objects.create(user=user, discord_id="25", username="user25")
        self.client.force_login(user)
        self.assertContains(self.client.get("/accounts/"), "user25")
        self.client.post("/accounts/discord/unlink/")
        self.assertFalse(DiscordAccount.objects.filter(user=user).exists())


@override_settings(**SETTINGS)
class DiscordGameTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.owner = users.create_user("discord-owner", password="Account-password-1")
        self.alice = users.create_user("discord-alice", password="Account-password-1")
        self.bob = users.create_user("discord-bob", password="Account-password-1")
        for user, discord_id in ((self.owner, "31"), (self.alice, "32"), (self.bob, "33")):
            DiscordAccount.objects.create(user=user, discord_id=discord_id, username=f"user{discord_id}")
        self.source, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.guild = DiscordGuild.objects.create(guild_id=GUILD, lobby_channel_id=LOBBY, category_id="903")
        self.fake = FakeDiscord()
        patcher = patch("home.discord_api.call", self.fake)
        patcher.start()
        self.addCleanup(patcher.stop)

    def new_game(self, **options):
        values = {"name": "Prøveparti", "setup": str(self.setup.pk), "time": 60}
        values.update(options)
        answer = signed(self.client, command("31", "game", "new", values)).json()
        discord_jobs.run_due()
        return answer, DiscordGame.objects.select_related("party").get(party__name=values["name"])

    def running_game(self):
        _answer, game = self.new_game()
        lobby = {"id": game.lobby_message_id, "flags": 0}
        signed(self.client, click("32", f"ea:join:{game.pk}", ["country0"], message=lobby))
        signed(self.client, click("33", f"ea:join:{game.pk}", ["country1"], message=lobby))
        from .party_service import tick_auto_starts
        tick_auto_starts(now=timezone.now())
        discord_jobs.sync()
        discord_jobs.run_due()
        game.refresh_from_db()
        return game

    def test_setup_needs_server_rights_and_makes_the_lobby(self):
        DiscordGuild.objects.all().delete()
        answer = signed(self.client, command("31", "envoyatlas", "setup")).json()
        self.assertIn("administrere serveren", answer["data"]["content"])
        answer = signed(self.client, command("31", "envoyatlas", "setup", permissions=1 << 5)).json()
        self.assertEqual(answer["type"], 5)
        discord_jobs.run_due()
        guild = DiscordGuild.objects.get(guild_id=GUILD)
        self.assertTrue(guild.category_id and guild.lobby_channel_id)
        self.assertEqual(guild.name, "Testserver")
        edits = [call for call in self.fake.calls if call["method"] == "PATCH" and "@original" in call["path"]]
        self.assertIn(guild.lobby_channel_id, edits[-1]["payload"]["content"])

    def test_new_game_opens_registration_in_the_lobby(self):
        answer, game = self.new_game()
        self.assertIn(LOBBY, answer["data"]["content"])
        party = game.party
        self.assertEqual((party.status, party.start_mode, party.owner), ("waiting", "full", self.owner))
        self.assertTrue(party.rules["phase"]["early_finish"])
        self.assertEqual(party.rules["timers"]["movement"], 3600)
        self.assertTrue(game.lobby_message_id)
        lobby = self.fake.posted(f"/channels/{LOBBY}/messages")[-1]["payload"]
        self.assertEqual(menu(lobby)["custom_id"], f"ea:join:{game.pk}")
        again = signed(self.client, command("31", "game", "new", {"name": "Nummer to", "setup": str(self.setup.pk)})).json()
        self.assertIn("allerede et parti", again["data"]["content"])

    def test_discord_games_are_joined_from_discord_only(self):
        _answer, game = self.new_game()
        from .party_service import join_party
        with self.assertRaisesMessage(ValueError, "Discord-server"):
            join_party(game.party.pk, self.alice, nation="country0")
        self.client.force_login(self.alice)
        found = self.client.get(reverse("party_find"))
        self.assertNotContains(found, "Prøveparti")
        answer = signed(self.client, click("32", f"ea:join:{game.pk}", ["country0"],
                                           message={"id": game.lobby_message_id, "flags": 0})).json()
        self.assertEqual(answer["type"], 7)
        self.assertTrue(PartyParticipant.objects.filter(party=game.party, user=self.alice, nation="country0").exists())
        self.assertIn("<@32>", answer["data"]["embeds"][0]["description"])

    def test_unlinked_people_are_asked_to_make_an_account(self):
        _answer, game = self.new_game()
        answer = signed(self.client, click("99", f"ea:join:{game.pk}", ["country0"])).json()
        self.assertIn("ea:acct:new", custom_ids(answer["data"]))

    def test_full_game_starts_and_gets_channels_map_and_panels(self):
        game = self.running_game()
        self.assertEqual(game.party.status, "running")
        self.assertTrue(game.category_id and game.map_channel_id and game.public_channel_id and game.voice_channel_id)
        seats = {seat.nation: seat for seat in DiscordSeat.objects.filter(game=game)}
        self.assertEqual(set(seats), {"country0", "country1"})
        private = [call for call in self.fake.posted(f"/guilds/{GUILD}/channels") if call["payload"]["name"].startswith("ordre-")]
        self.assertEqual(len(private), 2)
        everyone = next(row for row in private[0]["payload"]["permission_overwrites"] if row["id"] == GUILD)
        self.assertEqual(int(everyone["deny"]) & (1 << 10), 1 << 10)
        pictures = [call for call in self.fake.posted(f"/channels/{game.map_channel_id}/messages") if call["files"]]
        self.assertTrue(pictures and pictures[0]["files"][0][1].startswith(b"\x89PNG"))
        panel = self.fake.posted(f"/channels/{seats['country0'].channel_id}/messages")[-1]["payload"]
        self.assertTrue(panel["content"].startswith("<@32>"))
        self.assertEqual(panel["allowed_mentions"]["users"], ["32"])
        self.assertTrue(seats["country0"].panel_message_id)
        self.assertEqual(game.announced_phase, __import__("home.gameplay", fromlist=["phase_key"]).phase_key(game.party))

    def test_orders_from_the_panel_follow_the_game_rules(self):
        game = self.running_game()
        party = Party.objects.get(pk=game.party.pk)
        seat = DiscordSeat.objects.get(game=game, nation="country0")
        own = {"id": seat.panel_message_id, "flags": 0}
        from .discord_orders import panel
        body = panel(game, party, "country0")
        units = menu(body)
        unit = signed(self.client, click("32", units["custom_id"], [units["options"][0]["value"]], message=own, channel=seat.channel_id)).json()
        self.assertEqual(unit["type"], 7)
        hold = next(item for item in custom_ids(unit["data"]) if item.endswith(":h"))
        saved = signed(self.client, click("32", hold, message=own, channel=seat.channel_id)).json()
        self.assertIn("Lagret", saved["data"]["embeds"][0]["description"])
        order = PartyOrder.objects.get(party=party, nation="country0")
        self.assertEqual(order.order["kind"], "hold")
        move = next(item for item in custom_ids(unit["data"]) if item.endswith(":m"))
        targets = signed(self.client, click("32", move, message=own, channel=seat.channel_id)).json()
        choice = menu(targets["data"])["options"][0]["value"]
        signed(self.client, click("32", menu(targets["data"])["custom_id"], [choice], message=own, channel=seat.channel_id))
        order.refresh_from_db()
        self.assertEqual(order.order["kind"], "move")
        ready = signed(self.client, click("32", f"ea:r:{game.pk}:{body['components'][0]['components'][0]['custom_id'].split(':')[3]}:1",
                                          message=own, channel=seat.channel_id)).json()
        self.assertIn("klar", ready["data"]["embeds"][0]["description"])

    def test_nobody_acts_for_another_country_or_sees_its_panel(self):
        game = self.running_game()
        seat = DiscordSeat.objects.get(game=game, nation="country0")
        # Bob clicks in Alice's channel: he gets his own panel, privately.
        answer = signed(self.client, click("33", f"ea:o:{game.pk}", message={"id": seat.panel_message_id, "flags": 0},
                                           channel=seat.channel_id)).json()
        self.assertEqual((answer["type"], answer["data"]["flags"]), (4, 64))
        self.assertIn("Land 1", answer["data"]["embeds"][0]["title"])
        outsider = signed(self.client, click("31", f"ea:o:{game.pk}")).json()
        self.assertIn("spiller ikke", outsider["data"]["content"])

    def test_a_panel_from_an_earlier_phase_changes_nothing(self):
        game = self.running_game()
        answer = signed(self.client, click("32", f"ea:k:{game.pk}:00000000:0:h")).json()
        self.assertIn("Fasen er endret", answer["data"]["embeds"][0]["description"])
        self.assertFalse(PartyOrder.objects.filter(party=game.party).exists())

    def test_map_and_talk_are_finished_by_the_worker(self):
        game = self.running_game()
        seat = DiscordSeat.objects.get(game=game, nation="country0")
        answer = signed(self.client, command("32", "game", "map", channel=seat.channel_id)).json()
        self.assertEqual((answer["type"], answer["data"]["flags"]), (5, 64))
        discord_jobs.run_due()
        picture = [call for call in self.fake.calls if call["method"] == "PATCH" and "@original" in call["path"]][-1]
        self.assertTrue(picture["files"][0][1].startswith(b"\x89PNG"))
        talk = signed(self.client, command("32", "game", "talk", channel=seat.channel_id)).json()
        options = menu(talk["data"])
        self.assertEqual([item["value"] for item in options["options"]], ["country1"])
        signed(self.client, click("32", options["custom_id"], ["country1"]))
        discord_jobs.run_due()
        press = [call for call in self.fake.posted(f"/guilds/{GUILD}/channels") if call["payload"]["name"].startswith("samtale-")]
        self.assertEqual([call["payload"]["type"] for call in press], [0, 2])
        members = {row["id"] for row in press[0]["payload"]["permission_overwrites"] if row["type"] == 1}
        self.assertEqual(members, {APP, "32", "33"})

    def test_new_phase_posts_results_once(self):
        game = self.running_game()
        from .gameplay import process_phase
        party = Party.objects.get(pk=game.party.pk)
        process_phase(party.pk, now=party.phase_deadline)
        before = len(self.fake.posted(f"/channels/{game.map_channel_id}/messages"))
        discord_jobs.sync()
        discord_jobs.sync()
        discord_jobs.run_due()
        posts = self.fake.posted(f"/channels/{game.map_channel_id}/messages")[before:]
        texts = [call["payload"]["content"] for call in posts]
        self.assertEqual(sum("Resultat" in text for text in texts), 1)
        self.assertEqual(sum("Ny fase" in text for text in texts), 1)

    def test_notifications_go_to_discord(self):
        from .notification_models import Notification
        from .notifications import choices_for, save_choices
        self.assertTrue(choices_for(self.alice)["deadline"]["discord"])
        save_choices(self.alice, {"deadline": {"email": True, "push": False}}, channels=("email", "push"))
        self.assertTrue(choices_for(self.alice)["deadline"]["discord"])
        game = self.running_game()
        new_phase = Notification.objects.create(user=self.alice, kind="new_phase", key="a", party=game.party)
        self.assertEqual(discord_jobs.notification_status(new_phase, True), "game")
        deadline = Notification.objects.create(user=self.alice, kind="deadline", key="b", party=game.party)
        self.assertEqual(discord_jobs.notification_status(deadline, True), "queued")
        discord_jobs.run_due()
        seat = DiscordSeat.objects.get(game=game, nation="country0")
        sent = self.fake.posted(f"/channels/{seat.channel_id}/messages")[-1]["payload"]
        self.assertTrue(sent["content"].startswith("<@32>"))
        social = Notification.objects.create(user=self.bob, kind="social", key="c", data={"sender": self.alice.pk})
        self.assertEqual(discord_jobs.notification_status(social, True), "queued")
        discord_jobs.run_due()
        self.assertTrue(self.fake.posted("/users/@me/channels"))
        self.assertEqual(Notification.objects.get(pk=social.pk).discord_status, "sent")

    def test_finished_game_closes_panels_and_posts_the_end(self):
        game = self.running_game()
        party = Party.objects.get(pk=game.party.pk)
        party.status = "finished"
        party.result = {"finished_at": timezone.now().isoformat(), "winners": []}
        party.save()
        discord_jobs.sync()
        discord_jobs.run_due()
        game.refresh_from_db()
        self.assertTrue(game.finished_posted)
        self.assertFalse(DiscordSeat.objects.exclude(panel_message_id="").exists())
        self.assertTrue(any("ferdig" in call["payload"]["content"] for call in self.fake.posted(f"/channels/{game.map_channel_id}/messages")))

    def test_jobs_retry_rate_limits_and_stop_on_missing_access(self):
        from .discord_api import DiscordError
        job = discord_jobs.enqueue("invite", {"game": 0})
        with patch.dict(discord_jobs.HANDLERS, {"invite": lambda job: (_ for _ in ()).throw(DiscordError(429, retry_after=2))}):
            discord_jobs.run_due()
        job.refresh_from_db()
        self.assertIsNone(job.done_at)
        self.assertEqual(job.attempts, 1)
        job.run_after = timezone.now()
        job.save()
        with patch.dict(discord_jobs.HANDLERS, {"invite": lambda job: (_ for _ in ()).throw(DiscordError(403, "Missing Access"))}):
            discord_jobs.run_due()
        job.refresh_from_db()
        self.assertTrue(job.done_at)
        self.assertIn("403", job.error)


@override_settings(**SETTINGS)
class DiscordPartsTests(TestCase):
    def test_commands_are_valid_for_discord(self):
        from .discord_commands import definitions
        name = re.compile(r"^[-_\w]{1,32}$")

        def walk(items):
            for item in items:
                self.assertRegex(item["name"], name)
                self.assertEqual(item["name"], item["name"].lower())
                for localized in item.get("name_localizations", {}).values():
                    self.assertRegex(localized, name)
                self.assertTrue(1 <= len(item["description"]) <= 100)
                self.assertTrue(1 <= len(item["description_localizations"]["no"]) <= 100)
                walk(item.get("options") or [])
        walk(definitions())

    def test_commands_are_registered_once_per_version(self):
        from .discord_commands import ensure_commands
        fake = FakeDiscord()
        with patch("home.discord_api.call", fake):
            self.assertTrue(ensure_commands())
            self.assertFalse(ensure_commands())
        self.assertEqual([call["method"] for call in fake.calls], ["PUT"])
        self.assertTrue(fake.calls[0]["path"].endswith(f"/applications/{APP}/commands"))

    def test_english_discord_gets_english_answers(self):
        answer = signed(self.client, command("41", "envoyatlas", "help", locale="en-GB")).json()
        self.assertIn("EnvoyAtlas on Discord", answer["data"]["content"])
        answer = signed(self.client, command("41", "envoyatlas", "help", locale="no")).json()
        self.assertIn("EnvoyAtlas på Discord", answer["data"]["content"])

    def test_map_picture_has_norwegian_letters_and_orders(self):
        from .discord_map import render_data
        data = {"map": {"width": 100, "height": 50, "border_path": "M0 0 L100 0 L100 50 L0 50 Z", "symbol_sizes": {},
                        "regions": [{"path": "M0 0 L50 0 L50 50 L0 50 Z", "fill": "#ccaa66", "name": "Ålesund", "label_x": 25, "label_y": 25,
                                     "label_lines": [{"text": "Ålesund", "dy": 0}], "supply_center": True, "sc_x": 10, "sc_y": 10,
                                     "sc_color": "#336699"},
                                    {"path": "M50 0 L100 0 L100 50 L50 50 Z", "fill": "#99bbdd", "name": "Bø", "label_x": 75, "label_y": 25}]},
                "units": [{"location": "a", "x": 25, "y": 30, "type": "Army", "color": "#336699", "nation": "n"}],
                "orders": [{"order": {"kind": "move", "from": "a", "to": "b"}, "nation_id": "n", "succeeded": False}],
                "locations": [{"id": "a", "x": 25, "y": 30}, {"id": "b", "x": 75, "y": 30}], "phase": {"type": "Movement"},
                "sc_counts": [{"name": "Norge", "color": "#336699", "count": 1}]}
        picture = render_data(data, title="Prøve æøå", subtitle="Vår 1901", long_side=400)
        self.assertTrue(picture.startswith(b"\x89PNG"))
        from io import BytesIO
        from PIL import Image
        self.assertEqual(Image.open(BytesIO(picture)).width, 400)

    def test_deleting_an_account_removes_the_discord_link(self):
        from .account_deletion import delete_account
        user = get_user_model().objects.create_user("goodbye", password="Account-password-1")
        DiscordAccount.objects.create(user=user, discord_id="51", username="user51")
        make_code(person("51"), "login")
        delete_account(user)
        self.assertFalse(DiscordAccount.objects.exists())
        self.assertFalse(DiscordLinkCode.objects.filter(discord_id="51").exists())

    def test_jobs_wait_while_the_bot_is_off(self):
        with override_settings(DISCORD_BOT_TOKEN=""):
            discord_jobs.enqueue("lobby", {"game": 1})
            self.assertEqual(discord_jobs.run_due(), 0)
        self.assertTrue(DiscordJob.objects.filter(done_at__isnull=True).exists())
