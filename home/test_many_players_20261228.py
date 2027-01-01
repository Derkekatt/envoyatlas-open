"""Many games, players and spectators at the same time (28 December 2026).

A review found pages and background jobs that cost more the more games there
were, because each of them read whole maps from the database. These tests look
at what the site really asks the database for and what it sends, so it does not
come back. They also hold what was put right on the way: a chat message that
could disappear, a limit on new content, and that an outsider cannot disturb a
game.
"""
from collections import Counter
from copy import deepcopy
from datetime import timedelta
import gzip
from io import StringIO
import json
from pathlib import Path
import re
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import uuid

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection
from django.http import HttpResponse, StreamingHttpResponse
from django.test import RequestFactory
from django.test.utils import CaptureQueriesContext, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from . import chat_service as chat
from . import spectator_views
from . import catalog_facts
from .account_deletion import delete_account, deletion_blockers
from .blocked_regions import BlockedRegionReview, prepare_blocked_regions
from .catalog import catalog_context, published_setup
from .catalog_official import official_confirmation
from .chat_models import ChatMembership
from .commitment import commitment_history
from .commitment_models import CommitmentRecord
from .compression import LONGEST_NAME, WORTH_IT, compressed_page
from .coring import engine_rights
from .discord_accounts import make_code
from .discord_models import DiscordAccount
from .engine_runtime import resolve_position
from .gameplay import KINDS, order_sources, phase_key, process_phase, save_order
from .models import MapTemplate, ModerationAction, Party, StartSetup
from .party_rules import party_rules
from .party_service import join_party, leave_party, open_registration, start_party
from .play_screen import legal_options, static_map_key
from .script_texts import script_texts_url
from .test_discord_20261208 import SETTINGS as DISCORD_SETTINGS
from .test_discord_20261208 import person
from .test_game_service import create_test_game, fill_test_seats
from .test_light_lists_20261227 import SETUP_MAPS, SOURCE_MAPS, fetched
from .test_notifications_20261208 import PUSH
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianTestCase as TestCase

DRAWN_MAP = {"home_party.geometry_snapshot"}
GAME_MAPS = DRAWN_MAP | {"home_party.map_snapshot"}


class RunningGame(TestCase):
    def setUp(self):
        users = get_user_model()
        self.organiser, self.alice, self.bob, self.outsider = (
            users.objects.create_user(f"many-{name}", password="testpassword") for name in ("organiser", "alice", "bob", "outsider"))
        self.board, self.setup = fixture_setup(self.organiser, region_count=4, nation_count=2)
        self.party = self.game()

    def game(self, *, start=True, **settings_changes):
        party = open_registration(fixture_draft(self.organiser, self.board, self.setup, **settings_changes).pk, self.organiser)
        if start:
            join_party(party.pk, self.alice, nation="country0")
            join_party(party.pk, self.bob, nation="country1")
            party = start_party(party.pk, self.organiser)
        return party

    def watch(self, party=None, public=True):
        Party.objects.filter(pk=(party or self.party).pk).update(public_spectators=public)

    def reads(self, ask):
        """What the database had to give for ``ask()``, and its answer."""
        with CaptureQueriesContext(connection) as queries:
            answer = ask()
        return fetched(queries.captured_queries), answer

    def at(self, name, party=None, **more):
        return reverse(name, kwargs={"party_id": (party or self.party).pk, **more})


class NoMapsTests(RunningGame):
    """Only what draws a map reads one."""

    def worker_round(self):
        with tempfile.TemporaryDirectory() as folder, override_settings(GAME_WORKER_HEARTBEAT_PATH=Path(folder) / "beat"), \
                patch("home.management.commands.run_game_worker.close_old_connections"):
            call_command("run_game_worker", once=True, stdout=StringIO())

    def test_the_helper_sees_a_fetched_map(self):
        self.assertLessEqual(GAME_MAPS, self.reads(lambda: list(Party.objects.all()))[0])

    def test_a_round_of_the_game_worker_reads_no_maps(self):
        """Every ten seconds, for every game there is."""
        waiting = self.game(start=False, start_mode="full")
        soon = self.game()
        # One gets its new phase announced, one its deadline, one waits for players and one has ended.
        Party.objects.filter(pk=soon.pk).update(phase_deadline=timezone.now() + timedelta(minutes=5))
        ended = self.game()
        Party.objects.filter(pk=ended.pk).update(status="finished", result={"finished_at": timezone.now().isoformat(), "winners": []})
        news, _nothing = self.reads(self.worker_round)
        self.assertFalse(news & DRAWN_MAP)
        for _ in range(2):  # What was new is told; now it only looks.
            self.assertFalse(self.reads(self.worker_round)[0] & GAME_MAPS)
        waiting.refresh_from_db()
        self.assertEqual(waiting.status, "waiting")

    def test_the_rules_of_a_game_are_the_same_without_reading_its_map(self):
        for stored in (self.party.rules, {}, {"victory": {"territories": 3}}, {"victory": {"sc": None, "full": True}}):
            Party.objects.filter(pk=self.party.pk).update(rules=stored)
            whole = Party.objects.get(pk=self.party.pk)
            light = Party.objects.defer(*(name.split(".")[1] for name in GAME_MAPS)).get(pk=self.party.pk)
            read, rules = self.reads(lambda: party_rules(light))
            self.assertEqual(rules, party_rules(whole))
            needs = bool(stored) and "sc" not in stored["victory"]
            self.assertEqual(read & GAME_MAPS, {"home_party.map_snapshot"} if needs else set())
            self.assertEqual(rules["victory"]["sc"], 3 if needs or not stored else stored["victory"]["sc"])

    def test_what_an_open_game_asks_for_again_and_again(self):
        self.client.force_login(self.alice)
        self.client.get(self.at("party_chat_data"))
        self.client.get(self.at("party_play"))  # The first visit finds out which map it is.
        state = self.client.get(self.at("play_data"), {"format": "state"})
        for name, options in (("party_chat_data", {}), ("play_data", {"format": "state"}), ("party_play", {})):
            with self.subTest(name):
                read, answer = self.reads(lambda: self.client.get(self.at(name), options))
                self.assertEqual(answer.status_code, 200)
                self.assertFalse(read & DRAWN_MAP)
        read, answer = self.reads(lambda: self.client.get(self.at("play_data"), {"format": "state"}, HTTP_IF_NONE_MATCH=state["ETag"]))
        self.assertEqual(answer.status_code, 304)
        self.assertFalse(read & DRAWN_MAP)

    def test_saving_an_order(self):
        order = {"kind": "move", "from": "r0", "to": "r1"}
        read, _party = self.reads(lambda: save_order(self.party.pk, self.alice, "country0", order, phase_key(self.party)))
        self.assertFalse(read & DRAWN_MAP)
        self.assertEqual(self.party.phase_orders.get().order, order)

    def test_pages_with_lists_of_games(self):
        self.client.force_login(self.alice)
        self.watch()
        for name in ("friends", "party_mine", "party_find", "spectator_list"):
            with self.subTest(name):
                self.client.get(reverse(name))  # The first visit may make a preview.
                read, answer = self.reads(lambda: self.client.get(reverse(name)))
                self.assertEqual(answer.status_code, 200)
                self.assertFalse(read & (GAME_MAPS if name == "friends" else DRAWN_MAP))

    def test_the_history_on_the_account_page(self):
        CommitmentRecord.objects.create(user=self.alice, party=self.party, phase_key="1", score=95, change=-5, reason="missed",
                                        phase={"year": 1901, "season": "Spring", "type": "Movement"})
        read, rows = self.reads(lambda: commitment_history(self.alice))
        self.assertEqual([(row["party"], row["score"]) for row in rows], [(self.party.name, 95)])
        self.assertFalse(read & GAME_MAPS)


class AdministratorListTests(RunningGame):
    """With a hundred games in a list, their maps would be more than the server's memory."""

    def setUp(self):
        super().setUp()
        self.admin = get_user_model().objects.create_superuser("many-admin", "many-admin@example.invalid", "testpassword")
        ModerationAction.objects.create(actor=self.admin, user=self.alice, kind="chat_timeout", reason="Prøve", party=self.party,
                                        expires_at=timezone.now() + timedelta(days=1))
        create_test_game(self.admin, self.setup)
        factor = patch("home.email_factor.requires_email_factor", return_value=False)
        factor.start()
        self.addCleanup(factor.stop)
        self.client.force_login(self.admin)

    def test_lists_read_no_maps(self):
        lists = [reverse(name) for name in ("test_games", "moderation_parties", "moderation_sanctions", "admin:home_party_changelist",
                                            "admin:home_startsetup_changelist", "admin:home_maptemplate_changelist")]
        for path in (*lists, reverse("moderation_user", args=[self.alice.pk])):
            with self.subTest(path):
                read, answer = self.reads(lambda: self.client.get(path))
                self.assertEqual(answer.status_code, 200)
                self.assertFalse(read & (GAME_MAPS | SETUP_MAPS | SOURCE_MAPS))

    def test_the_list_of_setups_for_a_test_game_still_shows_the_maps_version(self):
        self.setup.map_rules["version"] = 7
        self.setup.save(update_fields=["map_rules"])
        self.assertContains(self.client.get(reverse("test_games")), "versjon 7")


class ChatTests(RunningGame):
    def setUp(self):
        super().setUp()
        self.clock = 1_800_000_000
        clock = patch("home.chat_service.time", SimpleNamespace(time=lambda: self.clock))
        clock.start()
        self.addCleanup(clock.stop)
        self.common = chat.overview(self.party.pk, self.alice)["conversations"][0]["id"]
        chat.overview(self.party.pk, self.bob)

    def send(self, user, text):
        return chat.act(self.party.pk, user, {"action": "send", "conversation_id": self.common, "text": text, "client_id": str(uuid.uuid4())})["message"]

    def read(self, user, message):
        chat.act(self.party.pk, user, {"action": "read", "conversation_id": self.common, "message_id": message["id"]})

    def unread(self, user):
        return next(row["unread"] for row in chat.overview(self.party.pk, user)["conversations"] if row["id"] == self.common)

    def ask(self, user, seen, **headers):
        self.client.force_login(user)
        return self.client.get(self.at("party_chat_data"), {"seen": seen}, **headers)

    def test_a_page_that_has_everything_hears_only_that(self):
        mark = chat.overview(self.party.pk, self.alice)["mark"]
        answer = self.ask(self.alice, mark)
        self.assertEqual(answer.json(), {"unchanged": True})
        self.assertLess(len(answer.content), 50)
        # A page from before this gets everything, as always.
        self.assertIn("conversations", self.client.get(self.at("party_chat_data")).json())

    def test_whatever_is_new_is_told_at_once(self):
        def renamed():
            Party.objects.filter(pk=self.party.pk).update(status="finished")

        def later():
            self.clock += chat.QUIET_SECONDS
        message = []
        for happens in (lambda: message.append(self.send(self.bob, "Hei")), lambda: self.read(self.alice, message[0]),
                        lambda: self.send(self.alice, "Hallo"), later, renamed):
            mark = chat.overview(self.party.pk, self.alice)["mark"]
            self.assertEqual(chat.overview(self.party.pk, self.alice, seen=mark), {"unchanged": True})
            happens()
            fresh = chat.overview(self.party.pk, self.alice, seen=mark)
            self.assertNotEqual(fresh.get("mark", mark), mark)
        self.assertFalse(fresh["party"]["writable"])

    def test_messages_from_the_game_are_news_too(self):
        third, fourth = (get_user_model().objects.create_user(f"many-{name}") for name in ("third", "fourth"))
        _board, setup = fixture_setup(self.organiser, source=self.board, nation_count=4)
        party = open_registration(fixture_draft(self.organiser, self.board, setup).pk, self.organiser)
        for number, user in enumerate((self.alice, self.bob, third, fourth)):
            join_party(party.pk, user, nation=f"country{number}")
        others = [row["user_id"] for row in chat.overview(party.pk, self.alice)["participants"]][1:]
        chat.act(party.pk, self.alice, {"action": "create", "name": "Gruppe", "user_ids": others})
        mark = chat.overview(party.pk, self.bob)["mark"]
        self.assertEqual(chat.overview(party.pk, self.bob, seen=mark), {"unchanged": True})
        leave_party(party.pk, fourth)  # The group is told by the game, not by a player.
        group = next(row for row in chat.overview(party.pk, self.bob, seen=mark)["conversations"] if row["kind"] == "group")
        self.assertIn("Forlot partiet", group["last_message"]["text"])

    def test_the_mark_belongs_to_one_person_and_one_language(self):
        mark = chat.overview(self.party.pk, self.alice)["mark"]
        self.assertIn("conversations", self.ask(self.bob, mark).json())
        self.assertIn("conversations", self.ask(self.alice, mark, HTTP_ACCEPT_LANGUAGE="en-gb").json())

    def test_the_mark_opens_nothing(self):
        mark = chat.overview(self.party.pk, self.alice)["mark"]
        self.assertEqual(self.ask(self.outsider, mark).status_code, 403)
        self.party.participants.filter(user=self.alice).delete()
        self.assertEqual(self.ask(self.alice, mark).status_code, 403)

    def test_another_players_message_just_before_ones_own_is_not_lost(self):
        """Both write at the same moment. The other's message was marked as read, and never shown."""
        self.read(self.alice, self.send(self.bob, "Først"))
        theirs = self.send(self.bob, "Angrip Burgund nå")
        mine = self.send(self.alice, "Hva gjør vi?")  # Written before Alice's page had heard of it.
        self.assertEqual(self.unread(self.alice), 1)
        self.read(self.alice, theirs)
        self.assertEqual(self.unread(self.alice), 0)
        self.send(self.alice, "Greit")
        self.assertEqual(self.unread(self.alice), 0)
        self.assertGreater(ChatMembership.objects.get(conversation=self.common, user=self.alice).last_read_id, mine["id"])
        self.assertEqual(self.unread(self.bob), 2)

    def test_news_costs_the_same_however_many_talk(self):
        users = [self.alice, *(get_user_model().objects.create_user(f"many-player-{number}") for number in range(9))]
        party = Party.objects.create(owner=self.organiser, name="Stort parti", registration_deadline=timezone.now() + timedelta(days=1), victory_sc=9,
                                     setup_snapshot={"nations": [{"id": f"n{number}", "name": f"Land {number}"} for number in range(10)]})
        for number, user in enumerate(users):
            party.participants.create(user=user, nation=f"n{number}")
        people = [row["user_id"] for row in chat.overview(party.pk, self.alice)["participants"]]

        def talk(*who):
            made = chat.act(party.pk, self.alice, {"action": "create", "name": "Gruppe", "user_ids": [people[number] for number in who]})
            chat.act(party.pk, self.alice, {"action": "send", "conversation_id": made["conversation_id"], "text": "Hei",
                                            "client_id": str(uuid.uuid4())})

        def cost():
            with CaptureQueriesContext(connection) as queries:
                rows = chat.overview(party.pk, self.alice)["conversations"]
            return len(rows), len(queries)
        talk(1)
        talk(1, 2)
        few, queries = cost()
        for number in range(2, 10):
            talk(number)
        for pair in ((3, 4), (5, 6), (7, 8), (9, 1)):
            talk(*pair)
        many, queries_then = cost()
        self.assertEqual((few, many), (3, 15))
        self.assertLessEqual(queries_then, queries)


class CompressedPageTests(TestCase):
    TEXT = "Et kart med mange grenser. " * 200

    def answer(self, view, **headers):
        return compressed_page(view)(RequestFactory().get("/", **headers))

    def packed(self, view):
        return self.answer(view, HTTP_ACCEPT_ENCODING="br, gzip")

    def test_the_same_page_only_smaller(self):
        answer = self.packed(lambda request: HttpResponse(self.TEXT))
        self.assertEqual(answer["Content-Encoding"], "gzip")
        self.assertEqual(answer["Vary"], "Accept-Encoding")
        self.assertEqual(gzip.decompress(answer.content).decode(), self.TEXT)
        self.assertLess(len(answer.content), len(self.TEXT) // 5)

    def test_the_size_says_little_about_the_page(self):
        sizes = {len(self.packed(lambda request: HttpResponse(self.TEXT)).content) for _ in range(60)}
        self.assertGreater(len(sizes), 10)
        self.assertLessEqual(max(sizes) - min(sizes), LONGEST_NAME)

    def test_what_is_left_as_it_is(self):
        plain = self.answer(lambda request: HttpResponse(self.TEXT))
        self.assertEqual(plain.content.decode(), self.TEXT)
        self.assertEqual(plain["Vary"], "Accept-Encoding")  # So that nobody is given a packed one from a cache.
        small = HttpResponse("x" * (WORTH_IT - 1))
        ready = HttpResponse(gzip.compress(self.TEXT.encode()), headers={"Content-Encoding": "gzip"})
        for response in (small, ready):
            before = response.content
            self.assertEqual(self.packed(lambda request: response).content, before)
        self.assertFalse(self.packed(lambda request: StreamingHttpResponse([self.TEXT])).has_header("Content-Encoding"))

    def test_large_pages_are_sent_compressed(self):
        owner = get_user_model().objects.create_user("compressed-owner")
        board, setup = fixture_setup(owner, region_count=4, nation_count=2)
        party = open_registration(fixture_draft(owner, board, setup).pk, owner)
        self.client.force_login(owner)
        one = {"map_id": board.pk}
        for path in (reverse("party_mine"), reverse("party_find"), reverse("party_lobby", args=[party.pk]), reverse("practice_home"),
                     reverse("setup_list"), reverse("setup_create"), reverse("setup_editor", args=[setup.pk]), reverse("workshop"),
                     reverse("map_editor", kwargs=one), reverse("map_validation", kwargs=one), reverse("map_connections", kwargs=one),
                     reverse("spectator_list")):
            with self.subTest(path):
                answer = self.client.get(path, HTTP_ACCEPT_ENCODING="gzip")
                self.assertEqual((answer.status_code, answer["Content-Encoding"]), (200, "gzip"))
                self.assertGreater(len(gzip.decompress(answer.content)), WORTH_IT)


class CatalogueTests(RunningGame):
    """The lists stay fast with many maps, setups and games (home/catalog_facts.py)."""
    OPENED = re.compile(r'"(?:home_startsetup|home_maptemplate|home_party)"\."(?:published_data|map_data|geometry_data|editor_state|'
                        r'map_rules|map_geometry|setup_data|map_snapshot|geometry_snapshot|setup_rules)"')

    def setUp(self):
        super().setUp()
        for store in (*catalog_facts._KNOWN.values(), *catalog_facts._ORIGINS.values()):
            store.clear()
        self.admin = get_user_model().objects.create_superuser("many-chief", "many-chief@example.invalid", "testpassword")
        self.publish()

    def publish(self):
        self.client.force_login(self.organiser)
        self.client.post(reverse("map_share", args=[self.board.pk]), {"shared": "yes"})
        self.client.post(reverse("setup_share", args=[self.setup.pk]), {"shared": "yes", "confirm_map_share": "yes"})
        self.settle()

    def settle(self):
        """As when nobody has changed anything for a while."""
        for model in (MapTemplate, StartSetup):
            model.objects.update(updated_at=timezone.now() - timedelta(hours=1))
        self.board.refresh_from_db()
        self.setup.refresh_from_db()

    def seen(self, user, kind="setup", **query):
        request = RequestFactory().get("/setups/", query)
        request.user = user
        context = catalog_context(request, kind)
        return {(row.catalog_name, row.catalog_usage) for row in context["catalog_items"]}

    def opened(self, ask):
        with CaptureQueriesContext(connection) as queries:
            answer = ask()
        return [query["sql"] for query in queries.captured_queries if self.OPENED.search(query["sql"])], answer

    def test_the_lists_open_no_map_that_is_known(self):
        search = "?q=o&creator=many&sort=regions_desc&min_regions=1&players=2"
        paths = [reverse("workshop"), reverse("setup_list"), reverse("setup_create"), reverse("practice_home"), reverse("workshop") + search,
                 reverse("setup_list") + search, reverse("setup_list") + "?sort=published", reverse("setup_list") + "?sort=updated&page_mine=1"]
        for user in (self.organiser, self.outsider):
            self.client.force_login(user)
            for path in paths:
                with self.subTest(path=path, user=user.username):
                    self.client.get(path)  # The first visit reads what is new.
                    opened, answer = self.opened(lambda: self.client.get(path))
                    self.assertEqual(answer.status_code, 200)
                    # The practice page shows the countries of the one chosen setup.
                    self.assertEqual(len(opened), 1 if path == reverse("practice_home") else 0, opened)

    def test_each_game_is_opened_once(self):
        self.seen(self.outsider)
        self.game()
        opened, seen = self.opened(lambda: self.seen(self.outsider))
        self.assertEqual((len(opened), seen), (1, {(self.setup.name, 2)}))
        self.assertEqual(self.opened(lambda: self.seen(self.outsider)), ([], seen))

    def test_only_started_games_count_and_a_setup_can_change_before_the_start(self):
        waiting = self.game(start=False)
        create_test_game(self.admin, self.setup)
        self.assertEqual(self.seen(self.outsider), {(self.setup.name, 1)})
        self.assertEqual(self.seen(self.outsider, "map"), {(self.board.name, 1)})
        # Another setup was chosen while the game waited for players.
        Party.objects.filter(pk=waiting.pk).update(setup_rules={"id": str(uuid.uuid4())}, started_at=timezone.now())
        self.assertEqual(self.seen(self.outsider), {(self.setup.name, 1)})
        self.assertEqual(self.seen(self.outsider, "map"), {(self.board.name, 2)})
        # An identity can be written without dashes, and an old game may lack one.
        for identity in (self.setup.pk.hex, None, "not an identity"):
            party = self.game()
            Party.objects.filter(pk=party.pk).update(setup_rules={"id": identity} if identity else {})
        self.assertEqual(self.seen(self.outsider), {(self.setup.name, 2)})

    @patch.object(catalog_facts, "SETTLED", timedelta(minutes=10))  # Also on a machine that is busy with other things.
    def test_everybody_sees_the_right_name_and_numbers_at_once(self):
        published, mine = self.setup.name, "Nytt navn"
        self.assertEqual(self.seen(self.outsider, q=published), self.seen(self.organiser, q=published))
        # The organiser goes on working: others see what was published.
        self.setup.name, self.setup.description = mine, "Ny tekst"
        self.setup.setup_data["nations"].append({"id": "country2", "name": "Land 2", "color": "#336699"})
        self.setup.save()
        for user, name, players in ((self.organiser, mine, 3), (self.outsider, published, 2)):
            with self.subTest(user.username):
                self.assertEqual(self.seen(user), {(name, 1)})
                self.assertEqual(self.seen(user, players=players), {(name, 1)})
                self.assertEqual(self.seen(user, players=5 - players), set())
                self.assertEqual(self.seen(user, q=name), {(name, 1)})
                self.assertEqual(self.seen(user, q={mine: published, published: mine}[name]), set())
        self.assertEqual((self.seen(self.organiser, q="Ny tekst"), self.seen(self.outsider, q="Ny tekst")), ({(mine, 1)}, set()))
        # Published again, right after: two changes within one tick of the clock.
        same_time = StartSetup.objects.get(pk=self.setup.pk).updated_at
        self.setup.published_data = {**self.setup.published_data, "name": mine, "setup_data": self.setup.setup_data}
        self.setup.save()
        StartSetup.objects.filter(pk=self.setup.pk).update(updated_at=same_time)
        self.assertEqual(self.seen(self.outsider, players=3), {(mine, 1)})

    def test_every_change_of_a_map_or_setup_is_dated(self):
        """``updated_at`` tells the lists to look again, so whatever they remember may not change without it."""
        remembered = {"name", "description", "published_data", "map_data", "map_rules", "setup_data"}
        found = []
        for path in sorted(Path(__file__).parent.glob("*.py")):
            if path.name.startswith("test"):
                continue
            code = path.read_text("utf-8")
            changes = [set(re.findall(r'"(\w+)"', fields)) for fields in re.findall(r"update_fields=\[([^\]]*)\]", code)]
            changes += [set(re.findall(r"(\w+)=(?!F\()", values)) for values in
                        re.findall(r"(?:MapTemplate|StartSetup)\.objects\.filter\([^)]*\)\.update\((.*?)\)\n", code, re.DOTALL)]
            found += [(path.name, sorted(names)) for names in changes if names & remembered]
        self.assertGreater(len(found), 12)
        self.assertEqual([row for row in found if "updated_at" not in row[1]], [])

    def test_a_blocked_region_counts_the_games_without_reading_them(self):
        for _ in range(2):
            create_test_game(self.admin, self.setup)
        create_test_game(self.admin, fixture_setup(self.organiser, region_count=3, nation_count=2)[1])
        candidate = deepcopy(self.board.map_data)
        candidate["regions"][3].update(region_kind="blocked", terrain="blocked")

        def ask():
            with self.assertRaises(BlockedRegionReview) as caught:
                prepare_blocked_regions(self.board, candidate)
            return [item["message"] for row in caught.exception.review for item in row["items"] if item["code"] == "frozen_parties"]
        read, messages = self.reads(ask)
        self.assertEqual(messages, ["3 partier eller testpartier bruker en låst kopi av kartet."])
        self.assertFalse(read & GAME_MAPS)

    def test_the_choice_of_an_official_map_to_replace_reads_only_names(self):
        official = []
        for number in range(3):
            board, _setup = fixture_setup(self.organiser, region_count=3, nation_count=2)
            board.name, board.is_builtin, board.published_data = f"Kart {number}", True, {"name": f"Offisielt {number}", "map_data": board.map_data}
            board.save()
            official.append(board)
        self.settle()
        request = SimpleNamespace(user=self.admin)
        for _ in range(2):  # The first time the names are looked up.
            opened, answer = self.opened(lambda: official_confirmation(request, self.board, "map"))
        self.assertEqual(opened, [])
        self.assertEqual(answer["official_replaceable"], [{"id": str(board.pk), "name": f"Offisielt {number}"} for number, board in enumerate(official)])

    def test_an_account_with_many_maps_is_deleted_without_reading_them(self):
        """All of them at once would be more than the server's memory."""
        maker = get_user_model().objects.create_user("many-maker", password="testpassword")
        kept, locked = fixture_setup(maker, region_count=3, nation_count=2)
        Party.objects.create(owner=self.organiser, name="Venter", map_name="Kart", setup_name="Oppsett", status="waiting", victory_sc=2,
                             registration_deadline=timezone.now() + timedelta(days=1)).participants.create(user=maker)
        copy = MapTemplate.objects.create(owner=self.outsider, name="Kopi", attribution={"creator": "many-maker", "source_id": str(kept.pk)})
        read, blockers = self.reads(lambda: deletion_blockers(maker))
        self.assertEqual(len(blockers), 1)
        self.assertFalse(read & GAME_MAPS)
        maker.partyparticipant_set.all().delete()
        self.organiser.startsetup_set.create(map_template=kept, name="Bygget på kartet", map_name="Kart")
        read, _user = self.reads(lambda: delete_account(maker))
        self.assertFalse(read & (SETUP_MAPS | SOURCE_MAPS | GAME_MAPS))
        self.assertFalse(StartSetup.objects.filter(pk=locked.pk).exists())
        kept.refresh_from_db()
        self.assertIsNotNone(kept.archived_at)  # Somebody else's setup needs it.
        self.assertEqual(len(kept.map_data["regions"]), 3)
        copy.refresh_from_db()
        self.assertEqual(copy.attribution["creator"], "")


class ScriptTextTests(TestCase):
    """106 kB that every page waited for, sent again each time."""

    def address(self, language):
        with translation.override(language):
            return script_texts_url()

    def test_pages_ask_for_the_file_in_their_own_language(self):
        self.assertNotEqual(self.address("nb"), self.address("en-gb"))
        for language in ("nb", "en-gb"):
            page = self.client.get(reverse("home"), HTTP_ACCEPT_LANGUAGE=language).content.decode()
            self.assertEqual(re.findall(r'src="(/i18n/javascript/[^"]*)"', page), [self.address(language)])

    def test_the_browser_keeps_it_until_a_text_changes(self):
        for language, word in (("nb", None), ("en-gb", b"Drawing the map")):
            answer = self.client.get(self.address(language), HTTP_ACCEPT_LANGUAGE="nb")
            self.assertEqual(answer["Cache-Control"], "private, max-age=31536000, immutable")
            self.assertEqual(answer["Content-Language"], language)  # What the address says, not what the visitor prefers.
            self.assertTrue(answer["Content-Type"].startswith("text/javascript"))
            self.assertIn(b"gettext", answer.content)
            if word:
                self.assertIn(word, answer.content)
            packed = self.client.get(self.address(language), HTTP_ACCEPT_ENCODING="gzip")
            self.assertEqual(gzip.decompress(packed.content), answer.content)
            self.assertLess(len(packed.content), len(answer.content) // 2)

    def test_an_address_without_or_with_an_old_version_is_asked_for_again(self):
        plain = reverse("javascript-catalog")
        for address in (plain, plain + "?v=en-gb-0123456789abcdef", plain + "?v=<x>-1"):
            answer = self.client.get(address, HTTP_ACCEPT_LANGUAGE="en-gb")
            self.assertEqual((answer.status_code, answer["Cache-Control"], answer["Content-Language"]), (200, "private, no-cache", "en-gb"))
            again = self.client.get(address, HTTP_ACCEPT_LANGUAGE="en-gb", HTTP_IF_NONE_MATCH=answer["ETag"])
            self.assertEqual((again.status_code, again.content), (304, b""))


class SpectatorTests(RunningGame):
    """Many can watch one game: what they see is made once."""

    def setUp(self):
        super().setUp()
        spectator_views._ANSWERS.clear()
        self.addCleanup(spectator_views._ANSWERS.clear)
        self.watch()

    def position(self, **options):
        return self.client.get(self.at("spectator_data"), options)

    def test_the_page_comes_without_the_map(self):
        read, page = self.reads(lambda: self.client.get(self.at("spectator_detail")))
        self.assertContains(page, self.party.name)
        self.assertContains(page, f'data-url="{self.at("spectator_data")}"')
        self.assertFalse(read & GAME_MAPS)
        self.assertNotContains(page, "Region 0")
        self.assertIn("Region 0", self.position().content.decode())

    def test_the_second_visitor_costs_no_map(self):
        first = self.position()
        read, second = self.reads(self.position)
        self.assertEqual(first.content, second.content)
        self.assertFalse(read & GAME_MAPS)

    def test_a_new_phase_is_shown_at_once(self):
        before = self.position().json()
        self.assertTrue(process_phase(self.party.pk, now=self.party.phase_deadline))
        after = self.position()
        self.assertNotEqual(after.json()["phase"]["label"], before["phase"]["label"])
        self.assertEqual(self.client.get(self.at("spectator_data"), HTTP_IF_NONE_MATCH=after["ETag"]).status_code, 304)
        record = self.party.phase_history.first()
        page = self.client.get(self.at("spectator_detail"), {"record": record.pk, "stage": "before"})
        self.assertContains(page, f'data-record="{record.pk}"')
        self.assertContains(page, '<option value="before" selected>')
        self.assertEqual(self.position(record=record.pk, stage="before").json()["history_view"]["id"], record.pk)

    def test_a_game_that_is_no_longer_public_is_gone_at_once(self):
        self.position()
        self.watch(public=False)
        for name in ("spectator_detail", "spectator_data"):
            self.assertEqual(self.client.get(self.at(name)).status_code, 404)

    def test_a_phase_of_another_game_is_never_shown(self):
        other = self.game()
        process_phase(other.pk, now=other.phase_deadline)
        record = other.phase_history.first()
        for name in ("spectator_detail", "spectator_data"):
            self.assertEqual(self.client.get(self.at(name), {"record": record.pk}).status_code, 404)

    def test_the_kept_answers_stay_within_their_limit(self):
        with patch.object(spectator_views, "ANSWER_BYTES", 1):
            for language in ("nb", "en-gb"):
                self.client.get(self.at("spectator_data"), HTTP_ACCEPT_LANGUAGE=language)
                self.assertEqual(len(spectator_views._ANSWERS), 1)


class LegalMovesTests(TestCase):
    """The engine used to be started once for each place: up to 760 ms for one convoy."""

    def setUp(self):
        self.admin = get_user_model().objects.create_user("many-legal", is_staff=True)
        _board, setup = fixture_setup(self.admin, region_count=6, nation_count=2)
        party = create_test_game(self.admin, setup)
        party.rules["start_units"]["mode"] = "setup"
        party.rules["victory"] = {"movement_limit": 100}
        party.save(update_fields=["rules"])
        fill_test_seats(party.pk, self.admin)
        self.party = start_party(party.pk, self.admin)
        self.party.position_data["units"]["r2"] = {"nation": "country0", "type": "Army"}
        self.party.save(update_fields=["position_data"])

    def order(self, nation, **order):
        save_order(self.party.pk, self.admin, nation, order, phase_key(self.party), test_admin=True)

    def advance(self, phase):
        self.assertTrue(process_phase(self.party.pk, now=self.party.phase_deadline))
        self.party.refresh_from_db()
        self.assertEqual(self.party.position_data["phase"]["type"], phase)

    def alone(self, **order):
        answer = resolve_position(self.party.map_snapshot, self.party.setup_rules, self.party.position_data, [order],
                                  validate=True, **engine_rights(self.party))
        return answer["validations"].get(order["from"]) == "OK"

    def everything(self, *, starts=None):
        """Every choice every unit has now, and what the engine says about each place alone."""
        phase, places = self.party.position_data["phase"]["type"], [region["id"] for region in self.party.map_snapshot["regions"]]
        real, calls, found = resolve_position, Counter(), {}

        def counted(*arguments, **options):
            calls["engine"] += 1
            answer = real(*arguments, **options)
            if starts == "older":
                answer.pop("order_validations", None)
            return answer
        for nation in ("country0", "country1"):
            for source, unit in order_sources(self.party, nation).items():
                for kind in sorted(KINDS[phase] & {"move", "retreat", "build", "support_hold", "support_move"}):
                    units = [None]
                    if kind == "support_move":
                        units = [place for place in self.party.position_data["units"] if place != source]
                    for supported in units:
                        extra = {"supported_from": supported} if supported else {}
                        kinds = {"unit_type": "Army"} if kind == "build" else {}
                        calls.clear()
                        with patch("home.engine_runtime.resolve_position", counted):
                            answer = legal_options(self.party, nation, source, kind, **extra, **kinds)
                        if starts != "older":
                            self.assertLessEqual(calls["engine"], 1, (kind, source))
                        if kind == "support_hold":
                            expected = [place for place in self.party.position_data["units"] if place != source
                                        and self.alone(kind=kind, target=place, **{"from": source})]
                            shown = answer["units"]
                        elif kind == "build":
                            expected = [source] if self.alone(kind=kind, unit_type="Army", **{"from": source}) else []
                            shown = answer["targets"]
                        else:
                            expected = [place for place in places if place != source and self.alone(kind=kind, to=place, **extra, **{"from": source})]
                            shown = answer["targets"]
                        self.assertEqual(sorted(shown), sorted(expected), (phase, nation, kind, source, supported))
                        found[phase, nation, kind, source, supported] = shown
        return found

    def test_one_start_gives_the_same_answer_as_one_for_each_place(self):
        moves = self.everything()
        self.assertEqual(moves["Movement", "country0", "move", "r0", None], ["r1"])
        self.assertEqual(moves["Movement", "country0", "support_hold", "r0", None], ["r1"])
        self.assertEqual(moves["Movement", "country0", "support_move", "r0", "r2"], ["r1"])
        self.assertEqual(self.everything(starts="older"), moves)

    def test_retreats_and_builds(self):
        self.party.position_data["units"] = {"r0": {"nation": "country0", "type": "Army"}, "r2": {"nation": "country0", "type": "Army"},
                                             "r1": {"nation": "country1", "type": "Army"}}
        connections = self.party.map_snapshot["connections"]
        connections.append({**connections[0], "from": "r1", "to": "r4"})
        self.party.save(update_fields=["position_data", "map_snapshot"])
        self.order("country0", **{"kind": "move", "from": "r0", "to": "r1"})
        self.order("country0", **{"kind": "support_move", "from": "r2", "supported_from": "r0", "to": "r1"})
        self.advance("Retreat")
        self.assertEqual(self.everything(), {("Retreat", "country1", "retreat", "r1", None): ["r4"]})
        self.order("country1", **{"kind": "retreat", "from": "r1", "to": "r4"})
        self.advance("Movement")
        self.advance("Adjustment")
        builds = self.everything()
        self.assertTrue(builds)
        self.assertEqual(self.everything(starts="older"), builds)


class NewContentTests(TestCase):
    """Each map or setup can be megabytes. One account must not fill the disk for everybody."""

    def setUp(self):
        self.user = get_user_model().objects.create_user("many-maker")
        self.board, self.setup = fixture_setup(self.user, region_count=4, nation_count=2)
        self.client.force_login(self.user)

    def copies(self):
        return StartSetup.objects.filter(owner=self.user).count()

    def copy(self, **headers):
        return self.client.post(reverse("setup_copy", args=[self.setup.pk]), follow=True, **headers)

    @override_settings(ENFORCE_WRITE_LIMITS=True)
    @patch("home.access.NEW_CONTENT_PER_DAY", 2)
    def test_after_the_days_limit_nothing_more_is_made_and_the_page_says_why(self):
        self.copy()
        self.copy()
        made, maps = self.copies(), MapTemplate.objects.count()
        self.assertEqual(made, 3)
        self.assertContains(self.copy(), "Du har laget 2 nye kart, startoppsett og partier det siste døgnet.")
        self.assertContains(self.copy(HTTP_ACCEPT_LANGUAGE="en-gb"), "You have made 2 new maps, starting setups and games in the last 24 hours.")
        draft = fixture_draft(self.user, self.board, self.setup)
        with self.assertRaisesRegex(ValueError, "det siste døgnet"):
            open_registration(draft.pk, self.user)
        self.assertEqual((self.copies(), Party.objects.count()), (made, 0))
        self.assertEqual(MapTemplate.objects.count(), maps)

    @override_settings(ENFORCE_WRITE_LIMITS=False)
    @patch("home.access.NEW_CONTENT_PER_DAY", 1)
    def test_the_program_on_a_pc_has_no_limit(self):
        for _ in range(3):
            self.copy()
        self.assertEqual(self.copies(), 4)


class SmallThingsTests(RunningGame):
    def test_an_outsider_who_leaves_changes_nothing(self):
        waiting = self.game(start=False)
        before = Party.objects.filter(pk=waiting.pk).values().get()
        leave_party(waiting.pk, self.outsider)
        self.assertEqual(Party.objects.filter(pk=waiting.pk).values().get(), before)

    def test_a_shown_setup_can_be_changed_without_changing_the_original(self):
        self.setup.published_data = {"name": "Vist", "description": "", "map_name": "", "map_rules": self.setup.map_rules,
                                     "map_geometry": self.setup.map_geometry, "setup_data": self.setup.setup_data, "revision": 1}
        for original in (self.setup, StartSetup.objects.get(pk=self.setup.pk)):
            source = original.published_data or {field: getattr(original, field) for field in ("map_rules", "setup_data")}
            before = deepcopy((source["map_rules"], source["setup_data"]))
            shown = published_setup(original)
            shown["name"] = "Endret"
            shown["map_rules"]["regions"].clear()
            shown["setup_data"]["nations"][0]["name"] = "Endret"
            self.assertEqual((source["map_rules"], source["setup_data"]), before)
            self.assertNotEqual((original.published_data or {}).get("name"), "Endret")

    @PUSH
    def test_a_push_address_that_is_not_json_is_refused_and_not_an_error_page(self):
        self.client.force_login(self.alice)
        for body, kind in ((b"\xff\xfe", "application/json"), (b"[1]", "application/json"), (b"endpoint=x", "application/x-www-form-urlencoded")):
            with self.subTest(kind):
                self.assertEqual(self.client.post(reverse("push_subscribe"), body, content_type=kind).status_code, 400)

    @override_settings(**DISCORD_SETTINGS)
    def test_the_discord_link_says_who_can_then_play(self):
        """Somebody else may have asked for the link and sent it on."""
        for number, (language, warning, reason) in enumerate((
                ("nb", "Koble bare til hvis du selv ba om denne lenken på Discord.", "kan spille for deg og logge inn på kontoen din."),
                ("en-gb", "Only connect if you asked for this link on Discord yourself.", "can play for you and log in to your account."))):
            self.client.force_login(self.alice)
            self.client.get(make_code(person(str(900 + number)), "link").replace("https://envoyatlas.test", ""))
            page = self.client.get("/discord/link/", HTTP_ACCEPT_LANGUAGE=language)
            self.assertContains(page, warning)
            self.assertContains(page, reason)
        self.assertFalse(DiscordAccount.objects.filter(user=self.alice).exists())
