"""The example map (examples/), and the first steps in a copy on your own computer.

The map is our own, drawn from Natural Earth, so it is also in the open copy of
the project. There these tests stand in for the ones on the two classic boards
(testing_helpers.classic_board): the same map is imported, played by the
computer, exported to 5D Diplomacy and to the bot DiplomacyGM, and sent on as a
map package.
"""
from io import StringIO
from unittest.mock import patch
import getpass
import json
import warnings

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import override_settings
from django.urls import reverse

from . import practice
from .account_security import needs_verification
from .export_5d import game_board, game_files, game_pictures
from .gameplay import phase_key
from .management.commands import create_local_player
from .map_completion import completion_state
from .map_package import build_package, create_map, create_setups, read_package
from .models import MapTemplate, StartSetup
from .setup_service import publication_issues
from .stored_layout import compute_layout
from .test_export_5d_20261227 import load_problems, table
from .test_export_diplomacygm_20261228 import exported, original
from .testing_helpers import NorwegianClient, NorwegianTestCase as TestCase, _BoardLeftOut, classic_board

PASSWORD = "a-long-local-password!385"
LOCAL = {"DEBUG": True, "ALLOWED_HOSTS": ["127.0.0.1", "localhost", "[::1]"], "ACCOUNT_SITE_URL": "http://127.0.0.1:8001"}


def example():
    return read_package(create_local_player.EXAMPLE.read_bytes())


class LocalPlayerTests(TestCase):
    def make(self, name="anna", *extra, passwords=(PASSWORD, PASSWORD), **settings):
        output = StringIO()
        with override_settings(**{**LOCAL, **settings}), patch.object(create_local_player.getpass, "getpass", side_effect=list(passwords)):
            call_command("create_local_player", name, *extra, stdout=output)
        return output.getvalue()

    def test_from_nothing_to_a_game_against_the_computer(self):
        text = self.make()
        self.assertIn("Made the player anna with the map “Viking Age”.", text)
        self.assertIn("http://127.0.0.1:8001/practice/", text)
        self.assertNotIn(PASSWORD, text)
        user = get_user_model().objects.get(username="anna")
        self.assertFalse(user.is_staff or user.is_superuser or needs_verification(user))
        browser = NorwegianClient()
        self.assertRedirects(browser.post(reverse("login"), {"username": "anna", "password": PASSWORD}), reverse("party_mine"))
        setup = StartSetup.objects.get(owner=user)
        page = browser.get(reverse("practice_home")).content.decode()
        self.assertIn(str(setup.pk), page)
        self.assertIn("Norway", page)
        party = practice.start_practice(user, setup, setup.setup_data["nations"][0]["id"], "hard")
        for _ in range(3):
            before = phase_key(party)
            party = practice.play_round(party.pk, user, before)
            self.assertNotEqual(phase_key(party), before)
        self.assertContains(browser.get(reverse("practice_game", args=[party.pk])), "Norway")

    def test_without_go_the_player_is_made_and_told_what_to_do(self):
        with patch.object(create_local_player, "bridge_executable", side_effect=ValueError("Install Go.")):
            text = self.make("bo", "--no-map")
        self.assertIn("Made the player bo.", text)
        self.assertIn("go -C engine/godipbridge mod download", text)
        self.assertTrue(get_user_model().objects.filter(username="bo").exists())

    def test_only_the_account(self):
        self.assertNotIn("map", self.make("bo", "--no-map").splitlines()[0])
        self.assertFalse(MapTemplate.objects.filter(owner__isnull=False).exists())

    def test_never_on_a_site_that_others_can_reach(self):
        for settings in ({"DEBUG": False}, {"ALLOWED_HOSTS": ["play.example.org"]}, {"ALLOWED_HOSTS": ["*"]},
                         {"ACCOUNT_SITE_URL": "https://play.example.org"}):
            with self.subTest(settings=settings), self.assertRaisesMessage(CommandError, "Only for a site on your own computer"):
                self.make(**settings)
        self.assertFalse(get_user_model().objects.exists())

    def test_nothing_is_left_after_a_mistake(self):
        get_user_model().objects.create_user("Taken")
        for name, passwords, message in (("taken", (), "is taken"), ("deleted-1", (), "is taken"), ("not a name", (), "username"),
                                         ("eva", (PASSWORD, "another"), "different"), ("eva", ("123", "123"), "too short")):
            with self.subTest(name=name, message=message), self.assertRaisesMessage(CommandError, message):
                self.make(name, passwords=passwords)
        with patch.object(create_local_player, "create_setups", return_value=([], ["Viking Age"])), self.assertRaisesMessage(CommandError, "No account was made"):
            self.make("eva")
        self.assertEqual([user.username for user in get_user_model().objects.all()], ["Taken"])
        self.assertFalse(MapTemplate.objects.filter(owner__isnull=False).exists())

    def test_a_password_that_would_be_visible_is_refused(self):
        def shown(prompt):
            warnings.warn("no hidden input", category=getpass.GetPassWarning)
        with override_settings(**LOCAL), patch.object(create_local_player.getpass, "getpass", shown):
            with self.assertRaisesMessage(CommandError, "cannot hide the password"):
                call_command("create_local_player", "anna", stdout=StringIO())


class ExampleMapTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user("eier", password=PASSWORD)
        cls.package = example()
        cls.board, cls.approved = create_map(cls.owner, cls.package)
        cls.setups, cls.left_out = create_setups(cls.owner, cls.board, cls.package)

    def test_the_map_is_finished_and_says_where_it_comes_from(self):
        self.assertTrue(self.approved and completion_state(self.board)["current"])
        self.assertEqual((self.left_out, len(self.setups)), ([], 1))
        setup = self.setups[0]
        self.assertEqual(publication_issues(setup.setup_data, setup.map_rules), [])
        self.assertIn("Natural Earth (public domain)", self.board.description)
        self.assertEqual((len(self.board.map_data["regions"]), len(setup.setup_data["nations"]), len(setup.setup_data["units"])), (52, 5, 15))

    def test_it_goes_out_as_the_same_package_again(self):
        again = read_package(build_package(self.board, setups_of=self.owner))
        self.assertEqual(again["geometry_data"], self.package["geometry_data"])
        self.assertEqual([row["name"] for row in again["map_data"]["regions"]], [row["name"] for row in self.package["map_data"]["regions"]])
        self.assertEqual((again["description"], len(again["setups"]), again["approved"]), (self.package["description"], 1, True))

    def test_5d_diplomacy_would_start_with_it(self):
        setup = self.setups[0]
        layout = compute_layout(setup.map_rules, setup.map_geometry)
        board = game_board("Viking Age", setup.map_rules, setup.setup_data, layout)
        files = game_files(board, *game_pictures(board, layout, setup.map_geometry))
        self.assertEqual(load_problems(files), [])
        self.assertEqual([len(table(files, name)) for name in ("centres", "units")], [25, 15])
        # Nobody can enter Francia, so the game does not get it.
        self.assertEqual((len(board.provinces()), len(board.nations)), (51, 5))


    def test_the_bot_diplomacygm_would_have_the_same_moves(self):
        setup = self.setups[0]
        board, _, reading = exported(setup.map_rules, setup.setup_data, compute_layout(setup.map_rules, setup.map_geometry), setup.map_geometry, "Viking Age")
        for guess in (True, False):
            self.assertEqual(reading.moves(guess), original(setup.map_rules, board))
        self.assertEqual((board.folder, len(board.regions), len(board.nations), board.victory), ("viking_age", 51, 5, 13))
        self.assertEqual((len(board.units), board.commands), (15, []))


class TracedBoardTests(TestCase):
    def test_a_board_that_is_left_out_skips_the_test_that_uses_it(self):
        from unittest import SkipTest
        board = classic_board("not-in-this-copy.json")
        self.assertIsInstance(board, _BoardLeftOut)
        with self.assertRaisesRegex(SkipTest, "not-in-this-copy.json"):
            json.dumps(board["map_data"])
