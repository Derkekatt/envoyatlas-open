"""Shared home centres in Discord and in the two other games, 29 December 2026.

The rule is the same everywhere: only the country that owns the centre can
build there, and only when it is empty. Our own bot follows the judge. The
downloads for DiplomacyGM and 5D Diplomacy are checked here as files; the two
scripts/try_in_… play them in the other programs.
"""
from unittest.mock import patch
import re

from django.contrib.auth import get_user_model
from django.test import override_settings
from django.utils import translation

from .discord_jobs import lobby_message
from .discord_models import DiscordAccount, DiscordGame, DiscordGuild, DiscordSeat
from .discord_orders import number, panel, token
from .export_5d import _read_me as read_me_5d, game_board
from .export_diplomacygm import _read_me as read_me_bot, bot_files, bot_map, steps
from .gameplay import phase_key, process_phase, save_order
from .gameplay_models import PartyOrder
from .party_rules import party_rules, shared_homes_text
from .party_service import open_registration, start_party
from .party_settings_text import settings_text
from .setup_service import set_homes
from .substitutes import discord_text
from .test_discord_20261208 import GUILD, SETTINGS, FakeDiscord, click, menu, signed
from .test_export_5d_20261227 import load_problems, made_up, stub
from .test_export_diplomacygm_20261228 import SPECIAL, shared_canal
from .test_game_service import create_test_game, fill_test_seats
from .test_parties import fixture_draft, fixture_setup
from .test_shared_homes_20261229 import war_board
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase

RULE = {"nb": "Et land kan bare bygge der når det selv eier senteret og ingen står der.",
        "en-gb": "A power can only build there while it owns the centre itself and no unit stands there."}


class SharedHomesTextTests(TestCase):
    """What people read in Discord before they join, and what they copy."""
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user("shared-lobby")
        cls.board, cls.setup = fixture_setup(cls.owner, region_count=6, nation_count=3)
        set_homes(cls.setup.setup_data, {"r0": ["country0", "country1"], "r1": ["country1"], "r2": ["country2"],
                                         "r4": ["country0", "country1", "country2"], "r5": ["country0", "country1", "country2"]})
        cls.setup.save(update_fields=["setup_data"])
        cls.guild = DiscordGuild.objects.create(guild_id=GUILD, lobby_channel_id="902")

    def party(self, *, sharing=True, **options):
        draft = fixture_draft(self.owner, self.board, self.setup, **options)
        party = open_registration(draft.pk, self.owner)
        if not sharing:
            party.setup_snapshot.pop("shared_homes")
        return party

    def field(self, party):
        """The row about shared centres in the lobby message, or None."""
        embed = lobby_message(DiscordGame(party=party, guild=self.guild, pk=7))["embeds"][0]
        self.assertLessEqual(max(len(row["value"]) for row in embed["fields"]), 1024)
        rows = [row for row in embed["fields"] if row["name"] in ("Delte hjemmesentre", "Shared home centres")]
        return rows[0]["value"] if rows else None

    def test_the_lobby_in_discord_says_who_shares_and_who_can_build(self):
        party = self.party()
        self.assertEqual(self.field(party), "• Region 0 (Land 0, Land 1)\n• Region 4, Region 5 (Land 0, Land 1, Land 2)\n"
                                            "Flere land har disse sentrene som hjemmesenter. " + RULE["nb"])
        with translation.override("en-gb"):
            self.assertTrue(self.field(party).endswith("Several powers have these supply centres as home centres. " + RULE["en-gb"]))
        self.assertIsNone(self.field(self.party(sharing=False)))

    def test_the_copied_settings_and_the_call_for_a_substitute_name_them(self):
        party = self.party()
        line = "Region 0 (Land 0, Land 1) · Region 4, Region 5 (Land 0, Land 1, Land 2)"
        self.assertIn("Delte hjemmesentre: " + line, settings_text(party).splitlines())
        self.assertIn("Delte hjemmesentre: " + line, discord_text(party, "country1").splitlines())
        with translation.override("en-gb"):
            self.assertIn("Shared home centres: " + line, settings_text(party).splitlines())
        # A password game that still hides its map does not tell what is on it.
        self.assertNotIn("Region", settings_text(party, show_map=False))
        self.assertNotIn("Delte hjemmesentre", settings_text(self.party(sharing=False)))

    def test_nothing_is_said_when_every_owned_centre_is_a_build_site(self):
        party = self.party(build_rule="anywhere")
        self.assertIsNone(self.field(party))
        self.assertNotIn("Delte hjemmesentre", settings_text(party))

    def test_a_long_list_ends_before_discord_cuts_it(self):
        party = self.party()
        party.setup_snapshot["nations"] = [{"id": f"n{index}", "name": f"The {'Very ' * 15}Great Empire {index:02}", "color": "#112233"} for index in range(40)]
        party.map_snapshot["regions"] = [{"id": f"p{index}", "name": f"{'Upper ' * 13}Region {index:02}", "terrain": "land", "supply_center": True} for index in range(39)]
        set_homes(party.setup_snapshot, {f"p{index}": [f"n{index}", f"n{index + 1}"] for index in range(39)})
        for room in (400, 700):
            text = shared_homes_text(party, party_rules(party), room=room)
            self.assertLessEqual(len(text), room)
            self.assertTrue(text.endswith(" · …"), text[-60:])
        self.assertTrue(self.field(party).endswith("\n• …\nFlere land har disse sentrene som hjemmesenter. " + RULE["nb"]))
        # One group alone can be too long, too.
        set_homes(party.setup_snapshot, {"p0": [f"n{index}" for index in range(40)]})
        text = shared_homes_text(party, party_rules(party), room=400)
        self.assertEqual((len(text), text[-1]), (400, "…"))
        self.assertTrue(self.field(party).endswith(RULE["nb"]))


@override_settings(**SETTINGS)
class DiscordBuildTests(TestCase):
    """Builds through the bot. ``x`` is home for red and blue, and red's at the start."""
    def setUp(self):
        users = get_user_model().objects
        self.admin = users.create_user("shared-discord-admin", is_staff=True)
        party = create_test_game(self.admin, war_board())
        party.rules["victory"] = {"sc": None, "territories": None, "full": False, "movement_limit": 100, "surrender": False}
        party.save(update_fields=["rules"])
        self.people = {"red": "41", "blue": "42", "green": "43"}
        self.game = DiscordGame.objects.create(party=party, guild=DiscordGuild.objects.create(guild_id=GUILD, lobby_channel_id="902"))
        fill_test_seats(party.pk, self.admin)
        self.party = start_party(party.pk, self.admin)
        # From here on it is an ordinary game with three players. The bot only lets people order for the country they play.
        self.party.test_seats.all().delete()
        self.party.is_test = False
        self.party.save(update_fields=["is_test"])
        self.players = {nation: users.create_user(f"shared-{nation}") for nation in self.people}
        for nation, user in self.players.items():
            discord_id = self.people[nation]
            DiscordAccount.objects.create(user=user, discord_id=discord_id, username=nation)
            self.party.participants.create(user=user, nation=nation)
            DiscordSeat.objects.create(game=self.game, user=user, nation=nation, channel_id="95" + discord_id, panel_message_id="96" + discord_id)
        patcher = patch("home.discord_api.call", FakeDiscord())
        patcher.start()
        self.addCleanup(patcher.stop)

    def winter(self, *moves):
        """Spring moves, a quiet autumn, and then the winter."""
        self.party.refresh_from_db()
        if self.party.position_data["phase"]["type"] == "Adjustment":
            self.next_phase()
        for nation, source, target in moves:
            save_order(self.party.pk, self.players[nation], nation, {"kind": "move", "from": source, "to": target}, phase_key(self.party))
        while True:
            self.next_phase()
            if self.party.position_data["phase"]["type"] == "Adjustment":
                return

    def next_phase(self):
        self.assertTrue(process_phase(self.party.pk, now=self.party.phase_deadline))
        self.party.refresh_from_db()

    def offered(self, nation):
        """The centres in the player's own panel."""
        choices = menu(panel(self.game, self.party, nation))
        return [row["label"] for row in choices["options"]] if choices else []

    def build(self, nation, place="x"):
        """A click on «Bygg hær», also when the panel never showed the button. Returns the answer and whether an order was saved."""
        discord_id = self.people[nation]
        answer = signed(self.client, click(discord_id, f"ea:k:{self.game.pk}:{token(self.party)}:{number(self.party, place)}:ba",
                                           message={"id": "96" + discord_id, "flags": 0}, channel="95" + discord_id)).json()
        saved = PartyOrder.objects.filter(party=self.party, phase_key=phase_key(self.party), nation=nation, province=place)
        return answer["data"]["embeds"][0]["description"], [row.order["kind"] for row in saved]

    def assertRefused(self, *nations):
        for nation in nations:
            with self.subTest(nation=nation):
                self.assertNotIn("Bygg · X", self.offered(nation))
                answer, saved = self.build(nation)
                self.assertIn("Enheten kan ikke få ordre nå.", answer)
                self.assertEqual(saved, [])

    def test_only_the_owner_is_offered_the_shared_centre(self):
        self.winter(("blue", "b1", "n1"))
        self.assertEqual({nation: self.offered(nation) for nation in self.people}, {"red": ["Bygg · X"], "blue": ["Bygg · B1"], "green": []})
        self.assertRefused("blue", "green")
        answer, saved = self.build("red")
        self.assertIn("Lagret", answer)
        self.assertEqual(saved, ["build"])
        self.next_phase()
        self.assertEqual(self.party.position_data["units"]["x"], {"nation": "red", "type": "Army"})

    def test_the_right_follows_the_owner(self):
        self.winter(("blue", "b1", "x"), ("red", "r1", "n2"))
        # Blue has taken the centre and stands there, so nobody can build in it.
        self.assertEqual(self.party.position_data["supply_centers"]["x"], "blue")
        self.assertRefused("red", "blue", "green")
        self.winter(("blue", "x", "m"))
        self.assertRefused("red", "green")
        self.assertIn("Bygg · X", self.offered("blue"))
        self.assertEqual(self.build("blue")[1], ["build"])
        self.next_phase()
        self.assertEqual(self.party.position_data["units"]["x"], {"nation": "blue", "type": "Army"})

    def test_nobody_builds_while_a_third_country_holds_the_centre(self):
        self.winter(("green", "g1", "x"), ("red", "r1", "n2"), ("blue", "b1", "n1"))
        self.winter(("green", "x", "m"))
        self.assertEqual((self.party.position_data["supply_centers"]["x"], "x" in self.party.position_data["units"]), ("green", False))
        self.assertRefused("red", "blue", "green")


class DiplomacyGMTests(SimpleTestCase):
    """The bot has room for one home country for each centre, so the game master gives it to the new owner."""
    def test_there_is_a_line_for_every_country_that_shares(self):
        rules, setup, layout, _ = shared_canal()
        board = bot_map("Canal", rules, setup, layout)
        self.assertEqual(board.shared, {"The Canal": {"Red": "set_core The_Canal Red", "Blue": "set_core The_Canal Blue"}})
        # Until somebody takes the canal, the config names the first of them. Nobody owns it, so nobody can build there.
        self.assertEqual({row["id"]: row["home"] for row in board.regions if row["centre"]},
                         {"west": "red", "fort": None, "canal": "red", "delta": "green", "east": "blue"})
        rules, setup, layout, _ = SPECIAL["shared homes"]()
        board = bot_map("Homes", rules, setup, layout)
        self.assertEqual({row["id"]: row["home"] for row in board.regions}, {"west": "red", "suez": "red", "cairo": "blue", "jaffa": "blue", "east": "blue"})
        self.assertEqual({centre: list(lines) for centre, lines in board.shared.items()}, {name: ["Red", "Blue"] for name in ("Suez", "Cairo", "Jaffa")})

    def test_the_guide_tells_the_game_master_when_and_how(self):
        rules, setup, layout, _ = shared_canal()
        for language, heading, step, note in (
                ("nb", "DELTE HJEMMESENTRE", "Hver gang en vinter begynner:", "The Canal (Red, Blue). Den som leder partiet, bytter hjemland"),
                ("en-gb", "SHARED HOME CENTRES", "Each time a winter begins:", "The Canal (Red, Blue). The game master changes the home power")):
            with self.subTest(language=language), translation.override(language):
                board = bot_map("Canal", rules, setup, layout)
                text = read_me_bot(board, "")
                self.assertTrue(steps(board)[-1].startswith(step))
                self.assertIn(heading, steps(board)[-1])
                self.assertIn(note, text)
                self.assertRegex(text, rf"\n{heading}\n\n[^\n]+\n\nset_core The_Canal Red\nset_core The_Canal Blue\n\n")
                if language == "en-gb":
                    self.assertNotRegex(text, "[«»æøåÆØÅ]")

    def test_other_maps_get_no_line_and_no_step(self):
        for name in ("waiting", "corrected"):
            rules, setup, layout, geometry = SPECIAL[name]()
            board = bot_map(name, rules, setup, layout)
            self.assertEqual(board.shared, {})
            text = read_me_bot(board, "") + "".join(steps(board)) + str(bot_files(board, layout, geometry))
            self.assertNotRegex(text, "set_core|DELTE HJEMMESENTRE|Hver gang en vinter")


class FiveDTests(SimpleTestCase):
    """The other game lets a country build where it starts. The ZIP changes that rule when the setup says something else."""
    PLACES = {"a": "land*", "b": "land*", "c": "land*", "d": "land*", "e": "land*"}

    def board(self, **setup):
        """Red starts in a and b, and blue in c. d and e are nobody's."""
        return made_up(self.PLACES, ["a-b", "b-c", "c-d", "d-e"], supply_centers={"a": "red", "b": "red", "c": "blue"},
                       units=[{"region": "a", "nation": "red", "type": "Army"}, {"region": "c", "nation": "blue", "type": "Army"}], **setup)[1]

    def test_the_server_and_the_page_get_the_same_list(self):
        # b is home for both, c for red although blue has it, d for blue although nobody has it, and a has its own country as usual.
        board = self.board(homes={"a": "red", "b": "red", "c": "red", "d": "blue"}, shared_homes={"b": ["blue"]})
        self.assertEqual([(row["name"], row["homes"]) for row in board.own_homes()], [("B", ["red", "blue"]), ("C", ["red"]), ("D", ["blue"])])
        files = stub(board)
        self.assertEqual(load_problems(files), [])
        code = {row["name"]: row["code"] for row in board.regions}
        wanted = {code["B"]: "[Nation.Red, Nation.Blue]", code["C"]: "[Nation.Red]", code["D"]: "[Nation.Blue]"}
        server = dict(re.findall(r'^        \["(\w+)"\] = (\[.*?\]),$', files["server/Enums/Nation.cs"], re.MULTILINE))
        page = dict(re.findall(r"^  (\w+): \{.*, homeNations: (\[.*?\]) \},$", files["client/src/data/regions.ts"], re.MULTILINE))
        self.assertEqual((server, page), (wanted, wanted))
        self.assertIn("Region & { homeNations?: Nation[] }", files["client/src/data/regions.ts"])
        # What the server asks for is what the list answers to, and both builds stop if the game has changed.
        self.assertIn("HomeCentres.Include(originalCentre.Location.RegionId, originalCentre.Owner, unit.Owner)", files["server/Directory.Build.targets"])
        self.assertIn("public static bool Include(string centre, Nation? first, Nation nation)", files["server/Enums/Nation.cs"])
        self.assertIn("<Error Condition=", files["server/Directory.Build.targets"])
        self.assertIn("this.error(", files["client/vite.config.js"])

    def test_a_centre_can_be_home_for_nobody(self):
        board = self.board(homes={"a": "red", "c": "blue"})
        self.assertEqual([(row["name"], row["homes"]) for row in board.own_homes()], [("B", [])])
        files = stub(board)
        self.assertRegex(files["server/Enums/Nation.cs"], r'\["\w+"\] = \[\],')
        self.assertIn("homeNations: [] }", files["client/src/data/regions.ts"])
        self.assertTrue(board.notes[-1].startswith("I disse forsyningssentrene bestemmer startoppsettet hvem som kan bygge, også i 5D Diplomacy: B (ingen land). "))

    def test_an_ordinary_map_changes_no_rule(self):
        board = self.board(homes={"a": "red", "b": "red", "c": "blue"})
        self.assertEqual((board.own_homes(), board.notes), ([], []))
        files = stub(board)
        self.assertNotIn("client/vite.config.js", files)
        self.assertFalse([path for path, text in files.items() if re.search("homeNations|HomeCentres|HVEM KAN BYGGE", text)])
        self.assertNotIn("HVEM KAN BYGGE", read_me_5d(board, ""))
        # The list in a map that somebody had before is replaced, because both files are in every ZIP.
        self.assertLessEqual({"server/Enums/Nation.cs", "server/Directory.Build.targets", "client/src/data/regions.ts"}, set(files))

    def test_the_guide_lists_who_can_build_where(self):
        rules, setup, layout, _ = shared_canal()
        for language, heading, nobody in (("nb", "HVEM KAN BYGGE HVOR", "ingen land"), ("en-gb", "WHO CAN BUILD WHERE", "no power")):
            with self.subTest(language=language), translation.override(language):
                text = read_me_5d(game_board("Canal", rules, setup, layout), "")
                self.assertRegex(text, rf"\n{heading}\n\n[^\n]+\n\n\w+ +Fort: {nobody}\n\w+ +The Canal: Red, Blue\n\n")
                self.assertIn(RULE[language], text)
                self.assertIn("client/vite.config.js", text)
                if language == "en-gb":
                    self.assertNotRegex(text, "[«»æøåÆØÅ]")
