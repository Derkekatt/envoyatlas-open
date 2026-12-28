"""«Øv mot datamaskinen»: the computer players, the practice games and who may see them."""
from collections import Counter
from datetime import timedelta
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch
import json
import random

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from . import computer_player
from .engine_runtime import initialize_position, resolve_position, simulate_position
from .gameplay import phase_key, process_due_parties, save_order
from .models import Party, PartyOrder, PracticeGame, StartSetup
from .open_sea import engine_board
from . import practice
from .practice import MAX_GAMES, computer_choices, play_round, player_nation, purge_idle, restart_practice, start_practice
from .setup_service import export_setup
from .test_parties import fixture_setup
from .testing_helpers import NorwegianTestCase as TestCase, VerifiedAdminClient, classic_board

EUROPE = classic_board("traditional_europe.json")


def europe():
    """The site's own Europe map with its setup, as a setup object."""
    return SimpleNamespace(id="europe", name="Traditional Europe", map_name="Europe", setup_data=EUROPE["setup_snapshot"],
                           map_rules=EUROPE["map_snapshot"], map_geometry=EUROPE["geometry_snapshot"])


class ComputerPlayerTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.rules = EUROPE["map_snapshot"]
        cls.setup_rules = export_setup(EUROPE["setup_snapshot"], cls.rules, setup_id="europe")
        cls.board = computer_player.Board(engine_board(cls.rules))
        cls.nations = set(cls.setup_rules["nations"])

    def movement(self, position, seed, level):
        return computer_player.choose_movement(self.board, position, self.nations, random.Random(seed), level=level,
            simulate=lambda batch: simulate_position(self.rules, self.setup_rules, position, batch))

    def test_whole_games_use_only_legal_orders_and_take_centres(self):
        for level in computer_player.LEVELS:
            with self.subTest(level=level):
                rng = random.Random(7)
                position = initialize_position(self.rules, self.setup_rules)
                before = Counter(position["supply_centers"].values())
                kinds = Counter()
                while position["phase"]["year"] < 1904:
                    kind = position["phase"]["type"]
                    if kind == "Movement":
                        chosen = self.movement(position, rng.random(), level)
                        self.assertEqual({nation: len(rows) for nation, rows in chosen.items()},
                                         dict(Counter(unit["nation"] for unit in position["units"].values())))
                    elif kind == "Retreat":
                        chosen = computer_player.choose_retreats(self.board, position, self.nations, rng, lambda orders: resolve_position(
                            self.rules, self.setup_rules, position, orders, validate=True)["order_validations"])
                    else:
                        chosen = computer_player.choose_adjustments(self.board, position, self.nations,
                                                                    lambda nation: self.setup_rules["homes"][nation], rng)
                    orders = [order for rows in chosen.values() for order in rows]
                    kinds.update(order["kind"] for order in orders)
                    if orders:
                        checked = resolve_position(self.rules, self.setup_rules, position, orders, validate=True)
                        self.assertEqual(set(checked["order_validations"]), {"OK"}, position["phase"])
                    position = resolve_position(self.rules, self.setup_rules, position, orders)
                after = Counter(position["supply_centers"].values())
                self.assertGreater(sum(after[nation] for nation in self.nations), 1.5 * sum(before[nation] for nation in self.nations))
                self.assertTrue(kinds["move"] and kinds["build"] and kinds["support_move"] + kinds["support_hold"], kinds)

    def test_the_same_chance_gives_the_same_game(self):
        position = initialize_position(self.rules, self.setup_rules)
        for level in computer_player.LEVELS:
            self.assertEqual(self.movement(position, 3, level), self.movement(position, 3, level))

    def test_without_the_engine_batch_every_country_still_gets_orders(self):
        position = initialize_position(self.rules, self.setup_rules)
        chosen = computer_player.choose_movement(self.board, position, self.nations, random.Random(1), level="hard")
        self.assertEqual(sum(map(len, chosen.values())), len(position["units"]))

    def test_a_supported_attack_beats_a_lone_defender(self):
        army = ["army"]
        rules = {"schema_version": 1, "id": "tiny", "version": 1,
                 "regions": [{"id": key, "name": key, "terrain": "land", "supply_center": key in "ac"} for key in "abcd"],
                 "connections": [{"from": left, "to": right, "modes": army} for left, right in ("ab", "ac", "bc", "cd")]}
        setup = {"id": "tiny", "map_id": "tiny", "map_version": 1, "nations": ["Red", "Blue"], "homes": {"Red": ["a"], "Blue": ["c"]},
                 "supply_centers": {"a": "Red", "c": "Blue"}, "units": []}
        position = {"phase": {"year": 1901, "season": "Fall", "type": "Movement"}, "supply_centers": setup["supply_centers"],
                    "units": {"a": {"nation": "Red", "type": "Army"}, "b": {"nation": "Red", "type": "Army"}, "c": {"nation": "Blue", "type": "Army"}}}
        chosen = computer_player.choose_movement(computer_player.Board(rules), position, {"Red"}, random.Random(5), level="hard",
                                                 simulate=lambda batch: simulate_position(rules, setup, position, batch))
        self.assertEqual(set(chosen), {"Red"})
        after = resolve_position(rules, setup, position, chosen["Red"])
        self.assertEqual(after["units"]["c"]["nation"], "Red")

    def test_removals_and_builds_follow_the_balance_and_the_rights(self):
        position = initialize_position(self.rules, self.setup_rules)
        first, second = sorted(self.nations)[:2]
        homes = self.setup_rules["homes"]
        position["phase"] = {"year": 1901, "season": "Fall", "type": "Adjustment"}
        lost = [place for place, owner in position["supply_centers"].items() if owner == first][:2]
        for place in lost:
            position["supply_centers"][place] = second
        gone = next(place for place, unit in position["units"].items() if unit["nation"] == second and place.split("/")[0] in homes[second])
        del position["units"][gone]
        chosen = computer_player.choose_adjustments(self.board, position, {first, second}, lambda nation: homes[nation], random.Random(2))
        self.assertEqual([order["kind"] for order in chosen[first]], ["disband", "disband"])
        self.assertEqual([order["from"].split("/")[0] for order in chosen[second]], [gone.split("/")[0]])

    def test_players_own_start_units_become_a_mix_on_allowed_places(self):
        homes = {nation: {"count": 3, "allowed": places} for nation, places in self.setup_rules["homes"].items()}
        chosen = computer_player.choose_start_units(self.board, self.setup_rules["supply_centers"], homes, random.Random(4))
        for nation, units in chosen.items():
            self.assertEqual(len({unit["region"].split("/")[0] for unit in units}), min(3, len(homes[nation]["allowed"])))
            self.assertLessEqual({unit["region"].split("/")[0] for unit in units}, set(homes[nation]["allowed"]))
        self.assertEqual({unit["type"] for units in chosen.values() for unit in units}, {"Army", "Fleet"})


class PracticeGameTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model()
        self.user = users.objects.create_user("over", password="testpassword")
        self.other = users.objects.create_user("annen", password="testpassword")
        self.admin = users.objects.create_user("sjef", password="testpassword", is_staff=True, is_superuser=True)
        self.source, self.setup = fixture_setup(self.user, region_count=6, nation_count=2)
        self.client.force_login(self.user)

    def start(self, nation="country0", level="easy", setup=None):
        return start_practice(self.user, setup or self.setup, nation, level)

    def act(self, party, **fields):
        return self.client.post(reverse("practice_action", args=[party.pk]), json.dumps(
            {"nation": player_nation(party), "phase_key": phase_key(party), "format": "state", **fields}), content_type="application/json")

    def test_start_gives_the_player_one_country_and_the_computer_the_rest(self):
        party = self.start()
        self.assertEqual((party.status, party.is_test, party.name), ("running", True, self.setup.name))
        self.assertEqual(list(party.participants.values_list("user", "nation")), [(self.user.pk, "country0")])
        self.assertEqual(list(party.test_seats.values_list("nation", flat=True)), ["country1"])
        self.assertGreater(party.phase_deadline, timezone.now() + timedelta(days=300))
        self.assertEqual(party.practice.nation_name, "Land 0")
        self.assertEqual((party.rules["victory"]["sc"], party.rules["victory"]["surrender"]), (4, False))
        # The game worker leaves it alone, also when the player is «ready».
        self.assertEqual(process_due_parties()["processed"], 0)
        self.assertIn(player_nation(self.start(nation="")), {"country0", "country1"})

    def test_bad_choices_give_clear_messages_and_no_game(self):
        for nation, level, text in (("country9", "easy", "Landet finnes ikke"), ("country0", "umulig", "Velg hvor god")):
            with self.assertRaisesMessage(ValueError, text):
                self.start(nation, level)
        for _ in range(MAX_GAMES):
            self.start()
        with self.assertRaisesMessage(ValueError, "Slett et av dem"):
            self.start()
        self.assertEqual(Party.objects.count(), MAX_GAMES)
        self.assertContains(self.client.get(reverse("practice_home")), "Du kan ha 3 øvingspartier om gangen")

    def test_the_round_is_played_at_once_and_only_shows_the_players_orders_before(self):
        party = self.start()
        saved = self.act(party, action="save", order={"kind": "move", "from": "r0", "to": "r0"})
        self.assertEqual(saved.status_code, 400)
        self.assertEqual(self.act(party, action="save", order={"kind": "hold", "from": "r0"}).status_code, 200)
        key = phase_key(party)
        answer = self.act(party, action="ready", ready=True)
        self.assertEqual(answer.status_code, 200, answer.content)
        data = answer.json()["data"]
        self.assertNotEqual(data["phase"]["key"], key)
        self.assertEqual(data["phase"]["type"], "Movement")
        self.assertTrue(data["phase"]["can_edit"])
        self.assertEqual(data["orders"], [])
        record = party.phase_history.get(phase_key=key)
        self.assertEqual({order["from"] for order in record.orders}, {"r0", "r1"})
        self.assertEqual(set(PartyOrder.objects.filter(phase_key=key).values_list("nation", flat=True)), {"country0", "country1"})
        # The computer's orders exist, but never in an answer before the phase is processed.
        PartyOrder.objects.create(party=party, phase_key=data["phase"]["key"], province="r1", nation="country1",
                                  order={"kind": "hold", "from": "r1"}, submitted_by=self.user)
        shown = self.client.get(reverse("practice_data", args=[party.pk])).json()
        self.assertEqual(shown["orders"], [])
        # A second click with the old phase changes nothing.
        again = self.client.post(reverse("practice_action", args=[party.pk]), json.dumps({"phase_key": key, "action": "ready", "ready": True}), content_type="application/json")
        self.assertEqual(again.status_code, 409)

    def test_a_busy_computer_asks_the_browser_to_come_back(self):
        party = self.start()
        key = phase_key(party)
        with patch("home.practice.WAIT_SECONDS", 0), practice._thinking:
            answer = self.act(party, action="ready", ready=True)
            self.assertEqual((answer.status_code, answer.json()["busy"]), (409, True))
            page = self.client.post(reverse("practice_game", args=[party.pk]) + "?view=orders", {"action": "round", "phase_key": key}, follow=True)
            self.assertContains(page, "Datamaskinen er opptatt")
        party.refresh_from_db()
        self.assertEqual(phase_key(party), key)
        self.assertEqual(self.act(party, action="ready", ready=True).status_code, 200)

    def test_the_second_of_two_quick_clicks_does_not_make_the_computer_think(self):
        party = self.start()
        key = phase_key(party)
        play_round(party.pk, self.user, key)
        with patch("home.practice.computer_choices") as choices, self.assertRaisesMessage(ValueError, "Fasen er endret"):
            play_round(party.pk, self.user, key)
        choices.assert_not_called()

    def test_the_computer_does_not_read_the_players_orders(self):
        party = self.start(setup=europe(), nation=EUROPE["setup_snapshot"]["nations"][0]["id"], level="normal")
        nation = player_nation(party)
        empty = computer_choices(party, nation, rng=random.Random(11))
        mine = next(place for place, unit in party.position_data["units"].items() if unit["nation"] == nation)
        save_order(party.pk, self.user, nation, {"kind": "hold", "from": mine}, phase_key(party))
        with patch("home.practice.PartyOrder.objects") as orders:
            self.assertEqual(computer_choices(party, nation, rng=random.Random(11)), empty)
        orders.assert_not_called()
        self.assertNotIn(nation, empty[0])

    def test_some_years_on_the_europe_map_stop_only_where_the_player_decides(self):
        party = self.start(setup=europe(), nation=EUROPE["setup_snapshot"]["nations"][1]["id"], level="normal")
        nation = player_nation(party)
        for _ in range(9):
            party = play_round(party.pk, self.user, phase_key(party))
            if party.status != "running":
                break
            from .gameplay import phase_action_nations
            self.assertIn(nation, phase_action_nations(party))
        self.assertGreaterEqual(party.phase_history.count(), 9)
        self.assertFalse(party.events.filter(kind="phase_error").exists())

    def test_only_the_owner_can_open_or_play_it(self):
        party = self.start()
        pages = [reverse(name, args=[party.pk]) for name in ("practice_game", "practice_data", "practice_map")]
        for url in pages:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        hidden = [*pages, *(reverse(name, args=[party.pk]) for name in ("test_game", "test_play_data", "test_play_map", "party_play", "play_data"))]
        for user in (self.other, self.admin):
            self.client.force_login(user)
            for url in hidden[:3] + (hidden[3:] if user == self.admin else hidden[6:]):
                self.assertEqual(self.client.get(url).status_code, 404, (user.username, url))
            self.assertEqual(self.act(party, action="ready", ready=True).status_code, 404)
            with self.assertRaises(PermissionError):
                play_round(party.pk, user, phase_key(party))
            with self.assertRaises(PermissionError):
                restart_practice(party.pk, user)
        self.assertNotContains(self.client.get(reverse("test_games")), str(party.pk))
        self.client.logout()
        self.assertEqual(self.client.get(pages[0]).status_code, 302)

    def test_it_stays_out_of_the_ordinary_lists(self):
        party = self.start()
        for name in ("party_mine", "party_find", "spectator_list"):
            self.assertNotContains(self.client.get(reverse(name)), str(party.pk))
        self.assertContains(self.client.get(reverse("practice_home")), str(party.pk))

    def test_the_game_ends_when_the_player_is_out(self):
        party = self.start()
        party.position_data = {**party.position_data, "phase": {"year": 1901, "season": "Fall", "type": "Movement"},
            "units": {"r1": {"nation": "country1", "type": "Army"}, "r0": {"nation": "country1", "type": "Army"},
                      "r3": {"nation": "country0", "type": "Army"}, "r4": {"nation": "country1", "type": "Army"}, "r2": {"nation": "country1", "type": "Army"}},
            "supply_centers": {"r0": "country0", "r1": "country1"}}
        # One centre more than the player can defend: the computer stands in it already.
        party.save()
        for _ in range(6):
            party = play_round(party.pk, self.user, phase_key(party))
            if party.status == "finished":
                break
        self.assertEqual(party.status, "finished")
        self.assertIn(party.result["condition"], {"eliminated", "sc"})
        page = self.client.get(reverse("practice_game", args=[party.pk]))
        self.assertContains(page, "Spill et nytt øvingsparti")
        with self.assertRaisesMessage(ValueError, "er ferdig"):
            play_round(party.pk, self.user, phase_key(party))

    def test_eliminated_player_gets_a_result_text(self):
        from .practice import _play_phase
        party = self.start()
        party.position_data = {**party.position_data, "units": {"r1": {"nation": "country1", "type": "Army"}}, "supply_centers": {"r1": "country1"}}
        party.save()
        done = _play_phase(party, self.user)
        self.assertEqual((done.status, done.result["condition"], done.result["winners"]), ("finished", "eliminated", []))
        self.assertContains(self.client.get(reverse("practice_game", args=[party.pk])), "Landet ditt er slått ut")

    def test_restart_and_delete_on_the_page(self):
        party = self.start(nation="country1")
        play_round(party.pk, self.user, phase_key(party))
        url = reverse("practice_game", args=[party.pk])
        self.client.post(url, {"action": "restart"})
        self.assertTrue(party.phase_history.exists())
        self.client.post(url, {"action": "restart", "confirm": "yes"})
        party.refresh_from_db()
        self.assertFalse(party.phase_history.exists())
        self.assertEqual((party.status, player_nation(party), party.movement_count), ("running", "country1", 0))
        self.assertEqual(party.position_data["phase"], {"year": 1901, "season": "Spring", "type": "Movement"})
        self.assertEqual(set(party.position_data["units"]), {"r0", "r1"})
        self.assertRedirects(self.client.post(url, {"action": "remove", "confirm": "yes"}), reverse("practice_home"))
        self.assertFalse(Party.objects.exists() or PracticeGame.objects.exists())

    def test_orders_and_rounds_without_the_map(self):
        party = self.start()
        url = reverse("practice_game", args=[party.pk]) + "?view=orders"
        self.assertContains(self.client.get(url), "Send ordrene og spill runden")
        self.client.post(url, {"action": "save", "kind": "hold", "from": "r0", "phase_key": phase_key(party)})
        self.assertEqual(party.phase_orders.count(), 1)
        self.assertRedirects(self.client.post(url, {"action": "round", "phase_key": phase_key(party)}), url)
        self.assertTrue(party.phase_history.exists())

    def test_players_choose_start_units_first(self):
        setup = europe()
        setup.setup_data = {**setup.setup_data, "units": []}
        nation = setup.setup_data["nations"][0]["id"]
        party = self.start(setup=setup, nation=nation)
        self.assertEqual(party.position_data["phase"]["type"], "StartUnits")
        page = self.client.get(reverse("practice_data", args=[party.pk])).json()
        rows, count = page["start"]["rows"], page["start"]["count"]
        units = [{"nation": nation, "region": row["id"], "type": "Army"} for row in rows[:count]]
        self.assertEqual(self.act(party, action="start_units", units=units).status_code, 200)
        party.refresh_from_db()
        self.assertEqual(self.act(party, action="ready", ready=True).status_code, 200)
        party.refresh_from_db()
        self.assertEqual(party.position_data["phase"]["type"], "Movement")
        placed = [unit for unit in party.position_data["units"].values()]
        self.assertEqual({unit["type"] for unit in placed if unit["nation"] == nation}, {"Army"})
        self.assertIn("Fleet", {unit["type"] for unit in placed})
        restart_practice(party.pk, self.user)
        party.refresh_from_db()
        self.assertEqual((party.position_data["phase"]["type"], party.start_selections), ("StartUnits", {}))

    def test_the_game_goes_on_when_the_computer_cannot_think_ahead(self):
        party = self.start(level="normal")
        with patch("home.engine_runtime.simulate_position", side_effect=ValueError("nei")), self.assertLogs("home.computer_seats", "ERROR"):
            party = play_round(party.pk, self.user, phase_key(party))
        self.assertEqual(party.position_data["phase"]["season"], "Fall")

    def test_a_visitor_sees_official_maps_and_comes_back_after_login(self):
        self.setup.is_shared = True
        self.setup.save()
        official = StartSetup.objects.get(pk=fixture_setup(self.admin, region_count=4, nation_count=3)[1].pk)
        official.name, official.is_builtin = "Offisielt øvingskart", True
        official.save()
        self.client.logout()
        page = self.client.get(reverse("practice_home"))
        self.assertContains(page, "Offisielt øvingskart")
        self.assertNotContains(page, self.setup.name)
        self.assertContains(page, "Logg inn og start")
        answer = self.client.post(reverse("practice_home"), {"setup": str(official.pk), "nation": "country2", "level": "hard"})
        self.assertEqual(answer.status_code, 302)
        self.assertIn("next=%2Fpractice%2F%3F", answer["Location"])
        self.assertFalse(Party.objects.exists())
        self.client.force_login(self.other)
        chosen = self.client.get(reverse("practice_home"), {"setup": str(official.pk), "nation": "country2", "level": "hard"})
        self.assertContains(chosen, 'value="country2" checked')
        self.assertContains(chosen, 'value="hard" checked')
        started = self.client.post(reverse("practice_home"), {"setup": str(official.pk), "nation": "country2", "level": "hard"})
        self.assertRedirects(started, reverse("practice_game", args=[Party.objects.get().pk]))
        from .catalog import setup_choices
        self.assertEqual([row.pk for row in setup_choices(AnonymousUser())], [official.pk])

    def test_english_pages(self):
        party = self.start()
        headers = {"HTTP_ACCEPT_LANGUAGE": "en-GB"}
        self.assertContains(self.client.get(reverse("practice_home"), **headers), "Practise against the computer")
        self.assertContains(self.client.get(reverse("practice_game", args=[party.pk]), **headers), "PRACTICE AGAINST THE COMPUTER")

    def test_idle_games_and_deleted_accounts_leave_nothing(self):
        old, new = self.start(), self.start()
        PracticeGame.objects.filter(party=old).update(played_at=timezone.now() - timedelta(days=31))
        # The worker's fresh connection would end this test's transaction on PostgreSQL.
        with patch("home.management.commands.run_game_worker.close_old_connections"):
            call_command("run_game_worker", "--once", stdout=StringIO())
        self.assertEqual(list(Party.objects.values_list("pk", flat=True)), [new.pk])
        self.assertEqual(purge_idle(), 0)
        from .account_deletion import delete_account, deletion_blockers
        self.assertEqual(deletion_blockers(self.user), [])
        delete_account(self.user)
        self.assertFalse(Party.objects.exists())
