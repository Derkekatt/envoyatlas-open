"""Playing with the computer in empty seats (home/computer_seats.py): its
secret orders, phases only it has choices in, and how such a game ends."""
from datetime import timedelta
from unittest.mock import patch
import json
import random
import time

from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from . import computer_seats
from .computer_seats import computer_nations, phase_orders, prepare, turn
from .engine_runtime import resolve_position
from .gameplay import phase_key, process_due_parties, process_phase, readiness, save_order, set_ready
from .models import Party, PartyOrder
from .party_service import surrender_party
from .substitutes import open_nations
from .test_computer_seats import ComputerSeatsBase
from .test_game_service import new_private_party
from .test_practice import EUROPE, europe


class PlayTests(ComputerSeatsBase):
    def finish_phase(self, party):
        party.refresh_from_db()
        self.assertTrue(process_phase(party.pk, now=party.phase_deadline))
        party.refresh_from_db()
        return party

    def hold(self, party):
        """Let the computer's units hold in this phase, for tests about what follows."""
        party.phase_meta = {**party.phase_meta, "computer": {"phase_key": phase_key(party), "orders": []}}
        party.save()

    def test_the_orders_are_made_early_kept_secret_and_used(self):
        party = self.running(public_spectators=True)
        key = phase_key(party)
        self.assertEqual((prepare(), prepare()), (1, 0))
        party.refresh_from_db()
        stored = party.phase_meta["computer"]
        self.assertEqual(stored["phase_key"], key)
        self.assertEqual({order["from"] for order in stored["orders"]}, {"r2", "r3"})
        # Marked orders: any page or answer that carries them would show the mark.
        for order in stored["orders"]:
            order["secret-mark"] = "hemmelig-maskinordre"
        party.save(update_fields=["phase_meta"])
        for user in (self.alice, self.owner):
            self.client.force_login(user)
            for name in ("play_data", "party_play", "party_lobby", "spectator_detail"):
                response = self.client.get(reverse(name, args=[party.pk]))
                if response.status_code == 200:
                    self.assertNotIn("hemmelig-maskinordre", response.content.decode(), name)
        self.assertEqual(PartyOrder.objects.count(), 0)
        for order in stored["orders"]:
            order.pop("secret-mark")
        party.save(update_fields=["phase_meta"])
        with patch("home.computer_seats.turn") as again:
            self.assertEqual(process_due_parties(now=party.phase_deadline)["processed"], 1)
        again.assert_not_called()
        party.refresh_from_db()
        self.assertNotIn("computer", party.phase_meta)
        self.assertEqual(party.phase_history.get(phase_key=key).orders, stored["orders"])

    def test_the_computer_never_reads_the_players_orders(self):
        party = self.running(computer_level="normal")
        nations = computer_nations(party)
        first = turn(party, nations, "normal", rng=random.Random(5))
        save_order(party.pk, self.alice, "country0", {"kind": "hold", "from": "r0"}, phase_key(party))
        party.refresh_from_db()
        with self.assertNumQueries(0):
            self.assertEqual(turn(party, nations, "normal", rng=random.Random(5)), first)
        self.assertEqual(set(first), nations)

    def test_missing_and_outdated_orders_are_made_when_the_phase_is_processed(self):
        party = self.running()
        party.phase_meta = {"computer": {"phase_key": "en gammel fase", "orders": [{"kind": "hold", "from": "r2"}]}}
        party.save()
        key = phase_key(party)
        self.finish_phase(party)
        self.assertEqual({order["from"] for order in party.phase_history.get(phase_key=key).orders}, {"r2", "r3"})

    def test_a_failing_computer_never_stops_the_game(self):
        party = self.running()
        with patch("home.computer_seats.turn", side_effect=RuntimeError("nei")), self.assertLogs("home.computer_seats", "ERROR"):
            self.assertEqual(prepare(), 1)
            self.finish_phase(party)
        self.assertEqual((party.movement_count, party.events.filter(kind="phase_error").count()), (1, 0))
        self.assertTrue({"r2", "r3"} <= set(party.position_data["units"]))

    def test_illegal_orders_are_left_out(self):
        party = self.running()
        legal = {"kind": "hold", "from": "r3"}
        with patch("home.computer_seats.turn", return_value={"country2": [{"kind": "move", "from": "r2", "to": "r7"}], "country3": [legal]}):
            self.assertEqual(phase_orders(party, phase_key(party)), [legal])

    def test_nobody_waits_for_the_computer(self):
        party = self.running(early_finish=True, inactivity_enabled=True, inactivity_rounds=1, substitutes="open")
        self.assertEqual(readiness(party)["required_nations"], ["country0", "country1"])
        for user, nation in ((self.alice, "country0"), (self.bob, "country1")):
            set_ready(party.pk, user, nation, phase_key(party))
        self.assertEqual(process_due_parties()["processed"], 1)
        party.refresh_from_db()
        self.assertEqual((party.movement_count, party.status), (1, "running"))
        self.assertFalse(party.phase_meta.get("inactivity"))
        self.assertEqual(open_nations(party), [])

    def test_a_build_phase_only_for_the_computer_is_played_at_once(self):
        party = self.running()
        units = {f"r{i}": {"nation": f"country{i}", "type": "Army"} for i in (0, 1, 3)}
        party.position_data = {**party.position_data, "phase": {"year": 1901, "season": "Fall", "type": "Movement"},
                               "units": {**units, "r6": {"nation": "country2", "type": "Army"}},
                               "supply_centers": {**{f"r{i}": f"country{i}" for i in range(4)}, "r6": "country2"}}
        self.hold(party)
        self.finish_phase(party)
        self.assertEqual((party.position_data["phase"]["type"], party.position_data["phase"]["season"]), ("Movement", "Spring"))
        self.assertEqual(party.position_data["units"]["r2"]["nation"], "country2")
        build = next(row for row in party.phase_history.all() if row.before["phase"]["type"] == "Adjustment")
        self.assertEqual([order["kind"] for order in build.orders], ["build"])
        self.assertIn("Datamaskinen valgte", build.after["processing"]["reason"])

    def test_the_last_person_wins_when_the_others_surrender(self):
        party = self.running(rules_version="1", victory_surrender=True, victory_sc_enabled=True, victory_sc_target=6)
        surrender_party(party.pk, self.alice)
        party.refresh_from_db()
        self.assertEqual((party.status, party.result["winners"], party.result["condition"]), ("finished", ["country1"], "surrender"))

    def test_the_computer_does_not_play_on_alone(self):
        party = self.running(rules_version="1", victory_sc_enabled=True, victory_sc_target=6)
        surrender_party(party.pk, self.alice)
        party.refresh_from_db()
        self.assertEqual(party.status, "running")
        surrender_party(party.pk, self.bob)
        party.refresh_from_db()
        self.assertEqual((party.status, party.result["winners"], party.result["condition"]), ("finished", [], "computer"))
        self.assertEqual(party.result_condition_label, "Bare datamaskinen er igjen")
        self.assertEqual(prepare(), 0)

    def test_the_game_ends_when_no_person_is_left_on_the_map(self):
        party = self.running(rules_version="1", victory_surrender=True, victory_sc_enabled=True, victory_sc_target=7)
        party.position_data = {**party.position_data, "units": {f"r{i}": {"nation": f"country{i}", "type": "Army"} for i in (2, 3)},
                               "supply_centers": {f"r{i}": f"country{2 + i % 2}" for i in range(4)}}
        self.hold(party)
        self.finish_phase(party)
        self.assertEqual((party.status, party.result["winners"], party.result["condition"]), ("finished", [], "computer"))

    def test_the_computer_can_win_and_is_named_as_the_winner(self):
        party = self.running(rules_version="1", victory_sc_enabled=True, victory_sc_target=3)
        party.position_data = {**party.position_data, "phase": {"year": 1901, "season": "Fall", "type": "Movement"},
                               "units": {**party.position_data["units"], "r5": {"nation": "country2", "type": "Army"}, "r6": {"nation": "country2", "type": "Army"}}}
        self.hold(party)
        self.finish_phase(party)
        self.assertEqual((party.status, party.result["winners"], party.result["condition"]), ("finished", ["country2"], "sc"))
        self.client.force_login(self.alice)
        self.assertContains(self.client.get(self.lobby(party)), "Vinner: Land 2.")

    def test_the_worker_makes_the_orders_and_survives_a_failure(self):
        party = self.running()
        # The worker's fresh connection would end this test's transaction on PostgreSQL.
        fresh = patch("home.management.commands.run_game_worker.close_old_connections")
        fresh.start()
        self.addCleanup(fresh.stop)
        call_command("run_game_worker", once=True, verbosity=0)
        party.refresh_from_db()
        self.assertEqual(party.phase_meta["computer"]["phase_key"], phase_key(party))
        with patch("home.computer_seats.prepare", side_effect=RuntimeError("nei")), self.assertLogs("home.management.commands.run_game_worker", "ERROR"):
            call_command("run_game_worker", once=True, verbosity=0)

    def test_one_tick_stops_in_time_and_takes_the_nearest_deadline_first(self):
        late, soon = self.running(name="Senere"), self.running(name="Snart")
        Party.objects.filter(pk=soon.pk).update(phase_deadline=timezone.now() + timedelta(hours=1))
        slow = computer_seats._orders
        with patch("home.computer_seats._orders", side_effect=lambda party: (time.sleep(.6), slow(party))[1]):
            self.assertEqual(prepare(seconds=.5), 1)
        soon.refresh_from_db()
        late.refresh_from_db()
        self.assertEqual(("computer" in soon.phase_meta, "computer" in late.phase_meta), (True, False))
        self.assertEqual(prepare(), 1)


class EuropeTests(ComputerSeatsBase):
    def test_some_years_with_two_people_and_two_computers(self):
        party = new_private_party(self.owner, europe(), name="Europa", start_units_mode="setup")
        names = [row["id"] for row in EUROPE["setup_snapshot"]["nations"]]
        party.is_test, party.rules["computer"] = False, {"enabled": True, "level": "normal"}
        party.save()
        for user, nation in ((self.alice, names[0]), (self.bob, names[1])):
            party.participants.create(user=user, nation=nation)
        self.start(party)
        self.assertEqual(computer_nations(party), set(names[2:]))
        before = list(party.position_data["supply_centers"].values())
        for number in range(7):
            with patch("home.computer_seats._rng", return_value=random.Random(number)):
                self.assertEqual(prepare(), 1)
            party.refresh_from_db()
            json.dumps(party.phase_meta)
            orders = party.phase_meta["computer"]["orders"]
            if orders:
                checked = resolve_position(party.map_snapshot, party.setup_rules, party.position_data, orders, validate=True)
                self.assertEqual(set(checked["order_validations"]), {"OK"})
            self.assertTrue(process_phase(party.pk, now=party.phase_deadline))
            party.refresh_from_db()
            if party.status != "running":
                break
        centres = list(party.position_data["supply_centers"].values())
        self.assertGreater(sum(centres.count(nation) for nation in names[2:]), sum(before.count(nation) for nation in names[2:]))
        self.assertFalse(party.events.filter(kind="phase_error").exists())
