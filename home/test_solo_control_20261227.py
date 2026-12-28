"""«Jeg styrer alle landene selv»: one player gives the orders for every country (practice.py)."""
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse

from .gameplay import phase_key, save_order
from .models import PartyOrder, PracticeGame
from .practice import computer_choices, continue_practice, play_round, restart_practice, start_practice
from .practice_models import SOLO
from .test_parties import fixture_setup
from .test_practice import EUROPE, europe
from .testing_helpers import NorwegianTestCase as TestCase, VerifiedAdminClient


class SoloGameTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model()
        self.user = users.objects.create_user("alene", password="testpassword")
        self.other = users.objects.create_user("annen", password="testpassword")
        self.source, self.setup = fixture_setup(self.user, region_count=6, nation_count=2)
        self.client.force_login(self.user)

    def start(self, nation="", setup=None, level=SOLO):
        return start_practice(self.user, setup or self.setup, nation, level)

    def act(self, party, nation, **fields):
        party.refresh_from_db()
        return self.client.post(reverse("practice_action", args=[party.pk]), json.dumps(
            {"nation": nation, "phase_key": phase_key(party), "format": "state", **fields}), content_type="application/json")

    def data(self, party, nation=""):
        return self.client.get(reverse("practice_data", args=[party.pk]), {"nation": nation, "format": "state"}).json()

    def test_one_player_gives_the_orders_for_every_country(self):
        party = self.start()
        self.assertTrue(party.practice.solo)
        with patch("home.practice.computer_choices") as computer:
            first = self.act(party, "country0", action="save", order={"kind": "hold", "from": "r0"})
            self.assertEqual(first.status_code, 200, first.content)
            second = self.act(party, "country1", action="save", order={"kind": "move", "from": "r1", "to": "r2"}).json()["data"]
            self.assertEqual(second["nation"]["id"], "country1")
            # Every country's orders are shown, whichever country is on the screen.
            self.assertEqual({(row["nation_id"], row["province"]) for row in second["orders"]}, {("country0", "r0"), ("country1", "r1")})
            self.assertEqual({row["province"] for row in self.data(party, "country0")["orders"]}, {"r0", "r1"})
            self.assertEqual(self.act(party, "country0", action="delete", province="r0").status_code, 200)
            self.assertEqual(self.act(party, "country0", action="save", order={"kind": "move", "from": "r0", "to": "r1"}).status_code, 200)
            key = phase_key(party)
            after = self.act(party, "country0", action="ready", ready=True)
        computer.assert_not_called()
        self.assertEqual(after.status_code, 200, after.content)
        record = party.phase_history.get(phase_key=key)
        self.assertEqual({order["from"]: order["kind"] for order in record.orders}, {"r0": "move", "r1": "move"})
        self.assertEqual({place: unit["nation"] for place, unit in record.after["units"].items()}, {"r1": "country0", "r2": "country1"})

    def test_the_screen_says_what_every_country_lacks_and_where_it_can_act(self):
        party = self.start()
        rows = {row["id"]: row for row in self.data(party)["countries"]}
        self.assertEqual({key: (row["name"], row["places"], row["missing"], row["out"]) for key, row in rows.items()},
                         {"country0": ("Land 0", ["r0"], 1, False), "country1": ("Land 1", ["r1"], 1, False)})
        self.act(party, "country1", action="save", order={"kind": "hold", "from": "r1"})
        rows = {row["id"]: row["missing"] for row in self.data(party)["countries"]}
        self.assertEqual(rows, {"country0": 1, "country1": 0})
        board = self.data(party, "country1")["leaderboard"]["rows"]
        self.assertFalse(any(row["is_own"] for row in board))
        # An unknown country in the address gives the first one, not an error.
        self.assertEqual(self.data(party, "atlantis")["nation"]["id"], "country0")

    def test_units_without_orders_hold(self):
        party = self.start()
        key = phase_key(party)
        play_round(party.pk, self.user, key)
        self.assertEqual(set(party.phase_history.get(phase_key=key).after["units"]), {"r0", "r1"})
        self.assertFalse(PartyOrder.objects.filter(party=party).exists())

    def test_a_computer_game_still_only_gives_the_player_one_country(self):
        party = self.start(nation="country0", level="easy")
        self.assertFalse(party.practice.solo)
        for order in ({"kind": "hold", "from": "r1"}, {"kind": "move", "from": "r1", "to": "r2"}):
            self.assertEqual(self.act(party, "country1", action="save", order=order).status_code, 403)
            with self.assertRaises(PermissionError):
                save_order(party.pk, self.user, "country1", order, phase_key(party))
        self.assertFalse(party.phase_orders.exists())
        self.assertEqual(self.data(party, "country1")["nation"]["id"], "country0")
        self.assertNotIn("countries", self.data(party))
        self.assertNotContains(self.client.get(reverse("practice_game", args=[party.pk])), 'id="play-nation-select"')
        with self.assertRaisesMessage(ValueError, "der du styrer alle landene"):
            continue_practice(party.pk, self.user)

    def test_only_the_owner_can_open_or_play_it(self):
        party = self.start()
        self.client.force_login(self.other)
        for name in ("practice_game", "practice_data", "practice_map"):
            self.assertEqual(self.client.get(reverse(name, args=[party.pk])).status_code, 404)
        self.assertEqual(self.act(party, "country1", action="save", order={"kind": "hold", "from": "r1"}).status_code, 404)
        for call in (lambda: save_order(party.pk, self.other, "country1", {"kind": "hold", "from": "r1"}, phase_key(party)),
                     lambda: play_round(party.pk, self.other, phase_key(party)), lambda: continue_practice(party.pk, self.other)):
            with self.assertRaises(PermissionError):
                call()
        self.assertFalse(party.phase_orders.exists())

    def finish(self, party):
        """Country 0 stands in every centre it needs when the autumn ends."""
        party.refresh_from_db()
        party.position_data = {**party.position_data, "phase": {"year": 1901, "season": "Fall", "type": "Movement"},
                               "units": {f"r{index}": {"nation": "country0", "type": "Army"} for index in (0, 2, 3, 4)} | {"r1": {"nation": "country1", "type": "Army"}},
                               "supply_centers": {"r0": "country0", "r1": "country1", "r2": "country0", "r3": "country0"}}
        party.save()
        return play_round(party.pk, self.user, phase_key(party))

    def test_the_player_may_play_on_after_the_end(self):
        party = self.finish(self.start())
        self.assertEqual((party.status, party.result["condition"]), ("finished", "sc"))
        url = reverse("practice_game", args=[party.pk])
        page = self.client.get(url)
        self.assertContains(page, "Spill videre")
        self.assertRedirects(self.client.post(url, {"action": "continue"}), url + "?nation=country0")
        party.refresh_from_db()
        self.assertEqual((party.status, set(party.result) - {"events"}), ("running", set()))
        self.assertIn("Ingen seierskrav", " ".join(self.data(party)["party"]["victory_rules"]))
        for _ in range(3):
            party = play_round(party.pk, self.user, phase_key(party))
        self.assertEqual(party.status, "running")
        with self.assertRaisesMessage(ValueError, "Bare et avsluttet parti"):
            continue_practice(party.pk, self.user)
        # Starting over gives the ordinary victory condition back.
        restart_practice(party.pk, self.user)
        party.refresh_from_db()
        self.assertEqual((party.rules["victory"]["sc"], party.rules["victory"]["surrender"]), (4, False))
        self.assertEqual(self.finish(party).status, "finished")

    def test_the_game_goes_on_without_the_first_country(self):
        party = self.start()
        party.position_data = {**party.position_data, "units": {"r1": {"nation": "country1", "type": "Army"}}, "supply_centers": {"r1": "country1"}}
        party.save()
        party = play_round(party.pk, self.user, phase_key(party))
        self.assertEqual(party.status, "running")
        rows = {row["id"]: (row["out"], row["places"]) for row in self.data(party)["countries"]}
        self.assertEqual(rows, {"country0": (True, []), "country1": (False, ["r1"])})

    def test_whole_years_with_orders_for_every_country(self):
        party = self.start(setup=europe())
        names = {row["id"] for row in EUROPE["setup_snapshot"]["nations"]}
        kinds = set()
        for _ in range(12):
            party.refresh_from_db()
            kind = party.position_data["phase"]["type"]
            kinds.add(kind)
            orders, _start = computer_choices(party, "")
            before = {row["id"]: row for row in self.data(party)["countries"]}
            self.assertEqual(set(before), names)
            # The game only stops where somebody has something to decide.
            self.assertTrue(any(row["places"] for row in before.values()), kind)
            for nation, rows in orders.items():
                self.assertTrue(before[nation]["places"], (kind, nation))
                for order in rows:
                    save_order(party.pk, self.user, nation, order, phase_key(party))
            left = {row["id"]: row["missing"] for row in self.data(party)["countries"] if row["missing"]}
            self.assertEqual(left, {}, kind)
            party = play_round(party.pk, self.user, phase_key(party))
        self.assertLessEqual({"Movement", "Adjustment"}, kinds)
        self.assertEqual(party.status, "running")
        self.assertFalse(party.events.filter(kind="phase_error").exists())

    def test_start_units_for_every_country(self):
        setup = europe()
        setup.setup_data = {**setup.setup_data, "units": []}
        party = self.start(setup=setup)
        first, second, *rest = [row["id"] for row in setup.setup_data["nations"]]
        self.assertEqual(self.data(party)["phase"]["type"], "StartUnits")
        for nation in (first, second):
            shown = self.data(party, nation)
            self.assertEqual(shown["nation"]["id"], nation)
            row = next(item for item in shown["countries"] if item["id"] == nation)
            self.assertEqual((row["missing"], row["out"]), (shown["start"]["count"], False))
            self.assertEqual(row["places"], [item["id"] for item in shown["start"]["rows"]])
            units = [{"nation": nation, "region": item["id"], "type": "Army"} for item in shown["start"]["rows"][:shown["start"]["count"]]]
            saved = self.act(party, nation, action="start_units", units=units)
            self.assertEqual(saved.status_code, 200, saved.content)
        missing = {row["id"] for row in self.data(party)["countries"] if row["missing"]}
        self.assertEqual(missing, set(rest))
        # The countries without a choice get armies, as in every other game.
        self.assertEqual(self.act(party, first, action="ready", ready=True).status_code, 200)
        party.refresh_from_db()
        self.assertEqual(party.position_data["phase"]["type"], "Movement")
        self.assertEqual({unit["nation"] for unit in party.position_data["units"].values()}, {first, second, *rest})

    def test_orders_without_the_map(self):
        party = self.start()
        url = reverse("practice_game", args=[party.pk])
        page = self.client.get(url, {"view": "orders", "nation": "country1"})
        self.assertContains(page, '<option value="country1" selected>Land 1</option>', html=True)
        self.assertContains(page, "Avgjør runden")
        here = url + "?view=orders&nation=country1"
        self.assertRedirects(self.client.post(here, {"action": "save", "kind": "hold", "from": "r1", "nation": "country1", "phase_key": phase_key(party)}), here)
        self.assertEqual(list(party.phase_orders.values_list("nation", "province")), [("country1", "r1")])
        # The other country's page shows the order, but only its own can be deleted there.
        other = self.client.get(url, {"view": "orders", "nation": "country0"})
        self.assertContains(other, "Lagrede ordre for alle landene")
        self.assertNotContains(other, 'value="delete"')
        self.assertContains(self.client.get(here), 'value="delete"')
        key = phase_key(party)
        self.assertRedirects(self.client.post(here, {"action": "round", "nation": "country1", "phase_key": key}), here)
        self.assertTrue(party.phase_history.filter(phase_key=key).exists())

    def test_the_practice_page_offers_it(self):
        url = reverse("practice_home")
        page = self.client.get(url, {"setup": self.setup.pk})
        self.assertContains(page, "Jeg styrer alle landene selv")
        self.assertContains(page, "Hvem styrer de andre landene?")
        self.assertContains(page, "Datamaskinen: Lett")
        started = self.client.post(url, {"setup": self.setup.pk, "nation": "country1", "level": SOLO})
        game = PracticeGame.objects.get()
        self.assertRedirects(started, reverse("practice_game", args=[game.party_id]))
        self.assertTrue(game.solo)
        # The country chosen on the page is the one shown first.
        self.assertEqual(self.data(game.party)["nation"]["id"], "country1")
        again = self.client.get(url, {"setup": self.setup.pk})
        self.assertContains(again, "Du styrer alle landene")
        self.assertContains(again, '<input type="radio" name="level" value="self" checked>', html=True)
        shown = self.client.get(reverse("practice_game", args=[game.party_id]))
        for text in ('id="play-nation-select"', "DU STYRER ALLE LANDENE", "Neste land", "datamaskinen er ikke med", "med det samme kartet"):
            self.assertContains(shown, text)
        self.assertNotContains(shown, "Datamaskinen velger")

    def test_english_texts(self):
        party = self.start()
        headers = {"HTTP_ACCEPT_LANGUAGE": "en-gb"}
        self.assertContains(self.client.get(reverse("practice_home"), **headers), "I control every country myself")
        page = self.client.get(reverse("practice_game", args=[party.pk]), **headers)
        for text in ("YOU CONTROL EVERY COUNTRY", "GIVING ORDERS FOR", "Next country", "the computer takes no part"):
            self.assertContains(page, text)
        self.assertContains(self.client.get(reverse("practice_game", args=[party.pk]), {"view": "orders"}, **headers), "Resolve the round")
