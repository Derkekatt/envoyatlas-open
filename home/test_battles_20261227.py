"""The game master decides the battles (home/battles.py): the rule, the waiting
round, the answers and who may give them. Real GoDip phases on a small board
where every region only touches the next one."""
from datetime import timedelta
from unittest.mock import patch
import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from . import battles, discord_jobs
from .battles import MAX_WAIT, battles_enabled, decide, pending, screen, stamp
from .chat_models import ChatConversation
from .discord_models import DiscordGame, DiscordGuild, DiscordJob
from .engine_runtime import decide_battles, resolve_position
from .game_master import end_phase_now, extend_deadline
from .gameplay import phase_key, process_due_parties, process_phase, save_order
from .models import Party, PracticeGame
from .notification_models import Notification
from .notifications import render as render_notification, still_relevant
from .party_forms import PartySettingsForm
from .party_rules import default_rules, validate_rules
from .party_service import join_party, open_registration, start_party, surrender_party, update_settings
from .party_settings_text import settings_text
from .practice import play_round, restart_practice, start_practice
from .practice_models import SOLO
from .system_messages import render_system_message
from .test_discord_20261208 import SETTINGS
from .test_game_service import create_test_game, fill_test_seats
from .test_parties import fixture_draft, fixture_setup, settings_data
from .testing_helpers import NorwegianTestCase as TestCase, VerifiedAdminClient

LABEL = "Spillederen avgjør slagene"


class BattlesBase(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        model = get_user_model()
        self.owner, self.alice, self.bob, self.carol = (
            model.objects.create_user(f"slag-{name}", password="testpassword") for name in ("leder", "alice", "bob", "carol"))
        self.board, self.setup = fixture_setup(self.owner, region_count=7, nation_count=3)

    def waiting_room(self, **changes):
        changes.setdefault("game_master", True)
        changes.setdefault("battles", True)
        return open_registration(fixture_draft(self.owner, self.board, self.setup, **changes).pk, self.owner)

    def running(self, *orders, units=None, **changes):
        """A game where alice, bob and carol have r0, r1 and r2, and these orders are saved."""
        party = self.waiting_room(**changes)
        for index, user in enumerate((self.alice, self.bob, self.carol)):
            join_party(party.pk, user, nation=f"country{index}")
        start_party(party.pk, self.owner, expected_revision=Party.objects.get(pk=party.pk).admission_revision)
        party.refresh_from_db()
        if units:
            party.position_data = {**party.position_data, "units": {
                place: {"type": "Army", "nation": f"country{nation}"} for place, nation in units.items()}}
            party.save()
        for order in orders:
            nation = party.position_data["units"][order["from"]]["nation"]
            save_order(party.pk, {"country0": self.alice, "country1": self.bob, "country2": self.carol}[nation], nation, order, phase_key(party))
        return party

    def lock(self, party):
        """The deadline passes."""
        party.refresh_from_db()
        self.assertEqual(process_due_parties(now=party.phase_deadline), {"processed": 1, "errors": 0})
        party.refresh_from_db()
        return party

    def answer(self, party, step="save", user=None, now=None, **changes):
        party.refresh_from_db()
        state = pending(party)
        choices = {key.replace("__", ":"): value for key, value in changes.items()}
        message = decide(party.pk, user or self.owner, choices, expected_phase=phase_key(party), expected_stamp=stamp(state["battles"]), step=step, now=now)
        party.refresh_from_db()
        return message

    def record(self, party):
        """The movement phase of the first round. Phases nobody can act in follow at once."""
        return party.phase_history.order_by("id").first()

    def winners(self, party):
        return {battle["id"]: battle["winner"] for battle in pending(party)["battles"]}

    def notices(self, party):
        common = ChatConversation.objects.filter(party=party, kind="common").first()
        return list(common.messages.filter(kind="system").values_list("text", flat=True)) if common else []

    def data(self, party, user, **query):
        self.client.force_login(user)
        response = self.client.get(reverse("play_data", args=[party.pk]), {"format": "state", **query})
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def post(self, party, **body):
        party.refresh_from_db()
        return self.client.post(reverse("play_action", args=[party.pk]), json.dumps(
            {"action": "battles", "phase_key": phase_key(party), "format": "state", **body}), content_type="application/json")


MOVE = {"kind": "move", "from": "r0", "to": "r1"}
# With r2 empty, the unit in r1 has somewhere to retreat to.
ROOM = {"r0": 0, "r1": 1, "r4": 2}


class RuleTests(BattlesBase):
    def form(self, **changes):
        return PartySettingsForm(settings_data(**changes), board=self.setup.map_rules, setup=self.setup.setup_data)

    def test_off_unless_the_organiser_asks_for_it(self):
        self.assertFalse(PartySettingsForm(board=self.setup.map_rules, setup=self.setup.setup_data)["battles"].value())
        self.assertFalse(default_rules(self.setup.map_rules, self.setup.setup_data)["battles"]["enabled"])
        form = self.form(game_master=True)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["rules"]["battles"], {"enabled": False})
        # Games from before the rule: the ordinary rules.
        self.assertFalse(battles_enabled({}))
        self.assertFalse(battles_enabled(Party(rules={"battles": "ja"})))

    def test_it_needs_a_game_master_and_no_fog(self):
        form = self.form(game_master=True, battles=True)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["rules"]["battles"], {"enabled": True})
        self.assertIn("Bare en spilleder kan avgjøre slagene", str(self.form(battles=True).errors["battles"]))
        self.assertIn("tåke i krigen", str(self.form(game_master=True, battles=True, fog_mode="units").errors["battles"]))
        rules = default_rules(self.setup.map_rules, self.setup.setup_data)
        for broken in ({"enabled": "ja"}, "ja"):
            with self.assertRaisesMessage(ValueError, "Velg om spillederen skal avgjøre slagene."):
                validate_rules({**rules, "battles": broken}, self.setup.map_rules, self.setup.setup_data)
        with self.assertRaisesMessage(ValueError, "tåke i krigen"):
            validate_rules({**rules, "battles": {"enabled": True}, "fog": {"mode": "units"}}, self.setup.map_rules, self.setup.setup_data)

    def test_everyone_reads_about_it_before_joining(self):
        party = self.waiting_room()
        self.assertIn(LABEL, settings_text(party))
        lobby = reverse("party_lobby", kwargs={"party_id": party.pk})
        for user in (self.owner, self.carol):
            self.client.force_login(user)
            page = self.client.get(lobby)
            for part in ("data-battles-notice", "data-battles-rule", LABEL, "Blir den ikke fullført innen 30 dager"):
                self.assertContains(page, part)
        self.assertContains(self.client.get(reverse("party_find")), "data-party-battles")
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        page = self.client.get(lobby)
        self.assertContains(page, "The game master decides the battles")
        self.assertNotContains(page, LABEL)

    def test_an_ordinary_game_says_nothing_about_it(self):
        party = self.waiting_room(battles=False)
        self.assertNotIn(LABEL, settings_text(party))
        self.client.force_login(self.carol)
        page = self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}))
        self.assertNotContains(page, "data-battles-notice")
        self.assertNotContains(page, "data-battles-rule")
        self.assertNotContains(self.client.get(reverse("party_find")), "data-party-battles")

    def test_players_who_have_joined_hear_about_a_change(self):
        party = self.waiting_room(battles=False)
        join_party(party.pk, self.alice, nation="country0")
        for enabled, start in ((True, "Arrangøren har bestemt at spillederen avgjør slagene"), (False, "Arrangøren har bestemt at de vanlige reglene")):
            update_settings(party.pk, self.owner, settings_data(
                game_master=True, battles=enabled, rules_version="1", victory_sc_enabled=True, victory_sc_target=4))
            self.assertEqual(battles_enabled(Party.objects.get(pk=party.pk)), enabled)
            self.assertTrue(self.notices(party)[-1].startswith(start), self.notices(party))
            with override("en-gb"):
                self.assertTrue(render_system_message(self.notices(party)[-1]).startswith("The organiser has decided that the "))


class WaitingTests(BattlesBase):
    def test_the_round_waits_at_the_deadline(self):
        party = self.running(MOVE)
        key, before = phase_key(party), party.position_data
        party = self.lock(party)
        state = pending(party)
        self.assertEqual((party.status, party.phase_deadline, party.movement_count), ("running", None, 0))
        self.assertEqual((phase_key(party), party.position_data), (key, before))
        self.assertFalse(party.phase_history.filter(phase_key=key).exists())
        self.assertEqual(state["orders"], [MOVE])
        self.assertEqual([(battle["id"], battle["winner"], battle["usual"]) for battle in state["battles"]], [("province:r1", None, "r1")])
        # Everyone is told where, and only once.
        notice = "Ordrene er låst. Nå avgjør spillederen slagene i denne runden: Region 1."
        self.assertEqual(self.notices(party).count(notice), 1)
        with override("en-gb"):
            self.assertEqual(render_system_message(notice), "The orders are locked. The game master now decides the battles of this round: Region 1.")
        note = Notification.objects.get(kind="battles")
        self.assertEqual(note.user, self.owner)
        title, body, link = render_notification(note)
        self.assertIn("venter på deg", title)
        self.assertIn("er låst", body)
        self.assertEqual(link, reverse("party_play", args=[party.pk]))
        self.assertTrue(still_relevant(note))
        # The next minutes change nothing.
        for minutes in (1, 60, 60 * 24 * 20):
            self.assertEqual(process_due_parties(now=timezone.now() + timedelta(minutes=minutes))["processed"], 0)
        party.refresh_from_db()
        self.assertEqual((pending(party), Notification.objects.filter(kind="battles").count()), (state, 1))

    def test_the_orders_are_locked(self):
        party = self.lock(self.running(MOVE))
        for change in (lambda: save_order(party.pk, self.alice, "country0", {"kind": "hold", "from": "r0"}, phase_key(party)),
                       lambda: extend_deadline(party.pk, self.owner, amount=1, unit="days", expected_phase=phase_key(party)),
                       lambda: end_phase_now(party.pk, self.owner, expected_phase=phase_key(party))):
            with self.assertRaises(ValueError):
                change()
        party.refresh_from_db()
        self.assertEqual((party.phase_deadline, party.movement_count, [row.order for row in party.phase_orders.all()]), (None, 0, [MOVE]))

    def test_a_round_without_battles_goes_on_at_once(self):
        party = self.lock(self.running({"kind": "move", "from": "r2", "to": "r3"}))
        self.assertIsNone(pending(party))
        self.assertEqual((party.movement_count, "r3" in party.position_data["units"]), (1, True))
        record = self.record(party)
        self.assertNotIn("battles", record.after)
        self.assertIsNone(screen(party, record=record))
        self.assertFalse(Notification.objects.filter(kind="battles").exists())

    def test_the_same_round_without_the_rule(self):
        party = self.lock(self.running(MOVE, battles=False))
        self.assertIsNone(pending(party))
        self.assertEqual((party.movement_count, "Bounce" in self.record(party).after["resolutions"]["r0"]), (1, True))

    def test_only_the_units_that_meet_are_shown(self):
        """The other orders of the round stay secret until it is completed."""
        party = self.running({"kind": "move", "from": "r0", "to": "r1"}, {"kind": "move", "from": "r5", "to": "r4"},
                             units={"r0": 0, "r1": 1, "r5": 2})
        party = self.lock(party)
        for user in (self.owner, self.alice, self.bob):
            data = self.data(party, user)
            self.assertEqual([row["order"] for row in data["battles"]["orders"]], [MOVE])
            self.assertEqual(data["battles"]["can_decide"], user == self.owner)
            self.assertNotIn("r4", json.dumps([data["battles"], data["orders"]]))
            self.assertEqual((data["phase"]["can_edit"], data["current_phase"]["battles"], data["phase"]["deadline"]), (False, True, None))
        self.assertIn('"r4"', json.dumps(self.data(party, self.carol)["orders"]))

    def test_supports_are_shown_but_do_not_decide(self):
        party = self.lock(self.running(MOVE, {"kind": "support_move", "from": "r2", "supported_from": "r0", "to": "r1"}))
        row = screen(party)["rows"][0]
        self.assertEqual([(side["value"], side["nation"]) for side in row["sides"]], [("r0", "Land 0"), ("r1", "Land 1")])
        self.assertEqual(row["sides"][0]["supports"], "Støtte: Hæren i Region 2 (Land 2)")
        self.assertEqual(row["usual"], "Etter de vanlige reglene vinner Land 0 med hæren i Region 0.")
        self.answer(party, "complete", province__r1="r1")
        self.assertEqual(party.position_data["units"]["r1"]["nation"], "country1")

    def test_all_ready_starts_the_battles_early(self):
        from .gameplay import set_ready
        party = self.running(MOVE, early_finish=True)
        for user, nation in ((self.alice, "country0"), (self.bob, "country1"), (self.carol, "country2")):
            set_ready(party.pk, user, nation, phase_key(party), ready=True)
        self.assertEqual(process_due_parties()["processed"], 1)
        party.refresh_from_db()
        self.assertEqual(len(pending(party)["battles"]), 1)
        self.assertNotIn("readiness", party.phase_meta)

    def test_the_game_master_may_lock_the_orders_early(self):
        party = self.running(MOVE)
        self.client.force_login(self.owner)
        url = reverse("party_game_master", kwargs={"party_id": party.pk, "action": "advance"})
        response = self.client.post(url, {"phase_key": phase_key(party), "confirm": "yes"})
        self.assertRedirects(response, reverse("party_play", args=[party.pk]))
        party.refresh_from_db()
        self.assertEqual(len(pending(party)["battles"]), 1)
        self.assertIn("Spillederen låste ordrene før fristen.", self.notices(party))
        lobby = self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}) + "?info=1")
        self.assertContains(lobby, "data-game-master-battles")
        self.assertContains(lobby, "data-battles-waiting")
        self.assertNotContains(lobby, "data-game-master-extend")
        self.client.force_login(self.alice)
        lobby = self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}) + "?info=1")
        self.assertContains(lobby, "Partiet venter på at spillederen avgjør slagene.")
        self.assertNotContains(lobby, "data-game-master-battles")

    def test_the_computers_orders_are_locked_too(self):
        party = self.waiting_room(computer_players=True, computer_level="easy")
        join_party(party.pk, self.alice, nation="country0")
        join_party(party.pk, self.bob, nation="country1")
        start_party(party.pk, self.owner, expected_revision=Party.objects.get(pk=party.pk).admission_revision, neutralize_unfilled=True)
        party.refresh_from_db()
        save_order(party.pk, self.alice, "country0", MOVE, phase_key(party))
        hold = [{"kind": "hold", "from": "r2"}]
        key = phase_key(party)
        with patch("home.computer_seats.phase_orders", return_value=hold) as asked:
            party = self.lock(party)
            self.assertEqual(pending(party)["orders"], [MOVE, *hold])
            self.answer(party, "complete", province__r1="r0")
        self.assertEqual([call.args[1] for call in asked.call_args_list].count(key), 1)
        self.assertEqual(self.record(party).orders, [MOVE, *hold])
        self.assertEqual(party.position_data["units"]["r1"]["nation"], "country0")


class DecidingTests(BattlesBase):
    def test_the_weaker_side_may_win(self):
        party = self.lock(self.running(MOVE, units=ROOM))
        key = phase_key(party)
        self.assertEqual(self.answer(party, province__r1="r0"), "Resultatene er lagret. Fullfør runden når du vil at kartet skal flyttes.")
        self.assertEqual((self.winners(party), party.movement_count), ({"province:r1": "r0"}, 0))
        now = timezone.now() + timedelta(hours=3)
        self.assertEqual(self.answer(party, "complete", now=now), "Runden er fullført.")
        self.assertIsNone(pending(party))
        self.assertNotIn("battles", party.phase_meta)
        self.assertEqual((party.position_data["phase"]["type"], party.position_data["units"]["r1"]["nation"]), ("Retreat", "country0"))
        self.assertEqual(party.position_data["dislodged"]["r1"]["nation"], "country1")
        # The next phase has its whole time from now, not from the old deadline.
        self.assertEqual(party.phase_deadline, now + timedelta(hours=48))
        record = party.phase_history.get(phase_key=key)
        self.assertEqual((record.orders, record.after["battles"][0]["winner"], record.after["resolutions"]["r0"]), ([MOVE], "r0", "OK"))
        shown = screen(party, record=record)
        self.assertEqual((shown["rows"][0]["outcome"], shown["can_decide"], shown["orders"]), ("Land 0 med hæren i Region 0 vant.", False, []))
        history = self.data(party, self.bob, record=record.pk, stage="orders")
        self.assertEqual(history["battles"]["rows"][0]["outcome"], "Land 0 med hæren i Region 0 vant.")
        self.assertFalse(history["current_phase"]["battles"])

    def test_the_loser_keeps_its_place(self):
        party = self.lock(self.running(MOVE, {"kind": "support_move", "from": "r2", "supported_from": "r0", "to": "r1"}))
        self.answer(party, "complete", province__r1="r1")
        record = self.record(party)
        self.assertEqual({place: unit["nation"] for place, unit in party.position_data["units"].items()}, {"r0": "country0", "r1": "country1", "r2": "country2"})
        self.assertEqual(record.after["resolutions"]["r0"], "BattleLost:r1")
        history = self.data(party, self.alice, record=record.pk, stage="orders")
        row = next(item for item in history["orders"] if item["order"]["from"] == "r0")
        self.assertEqual((row["succeeded"], row["explanation"]), (False, "Enheten tapte slaget og kom ikke fram."))

    def test_nobody_wins_an_empty_place(self):
        party = self.lock(self.running({"kind": "move", "from": "r1", "to": "r2"}, {"kind": "move", "from": "r3", "to": "r2"}, units={"r1": 0, "r3": 1}))
        row = screen(party, decides=True)["rows"][0]
        self.assertEqual((row["nobody"], row["choice"], row["usual"]), ("Ingen vinner, og alle blir stående", "", "Etter de vanlige reglene vinner ingen."))
        self.answer(party, province__r2="-")
        self.assertEqual((self.winners(party), screen(party)["rows"][0]["choice"]), ({"province:r2": ""}, "-"))
        self.assertEqual(screen(party)["rows"][0]["outcome"], "Ingen vant.")
        self.answer(party, "complete")
        self.assertEqual(set(party.position_data["units"]), {"r1", "r3"})
        self.assertEqual(self.record(party).after["resolutions"]["r1"], "BattleDrawn:r2")

    def test_two_units_that_cross_meet_on_the_way(self):
        party = self.lock(self.running(MOVE, {"kind": "move", "from": "r1", "to": "r0"}))
        row = screen(party, decides=True)["rows"][0]
        self.assertEqual((row["id"], row["title"]), ("border:r0:r1", "Slaget mellom Region 0 og Region 1"))
        self.assertEqual(row["nobody"], "Ingen kommer fram, og begge blir stående")
        self.assertIn("1 slag er ikke avgjort ennå.", self.answer(party, "complete"))
        self.assertEqual((party.movement_count, pending(party) is None), (0, False))
        # The winner takes the loser's place without another battle.
        self.answer(party, "complete", border__r0__r1="r0")
        self.assertEqual({place: unit["nation"] for place, unit in party.position_data["units"].items()}, {"r1": "country0", "r2": "country2"})

    def test_a_result_can_give_a_new_battle(self):
        """The unit in r1 loses on the way to r0. Then two others fight it for r1."""
        party = self.lock(self.running(MOVE, {"kind": "move", "from": "r1", "to": "r0"}, {"kind": "move", "from": "r2", "to": "r1"}))
        self.assertEqual(self.winners(party), {"border:r0:r1": None})
        self.assertEqual(self.answer(party, "complete", border__r0__r1="r0"), "Resultatene er lagret, men runden er ikke fullført. 1 slag er ikke avgjort ennå.")
        self.assertEqual(self.winners(party), {"border:r0:r1": "r0", "province:r1": None})
        self.assertEqual([side["value"] for side in screen(party)["rows"][1]["sides"]], ["r0", "r2", "r1"])
        self.answer(party, "complete", province__r1="r2")
        self.assertEqual({place: unit["nation"] for place, unit in party.position_data["units"].items()}, {"r0": "country0", "r1": "country2"})

    def test_an_answer_can_be_changed_and_taken_back(self):
        party = self.lock(self.running(MOVE, {"kind": "move", "from": "r1", "to": "r0"}, {"kind": "move", "from": "r2", "to": "r1"}))
        self.answer(party, border__r0__r1="r0")
        self.answer(party, province__r1="r0")
        self.assertEqual(self.winners(party), {"border:r0:r1": "r0", "province:r1": "r0"})
        # Now the unit in r1 gets away to r0: r2 moves in without a battle, and the answer about r1 is gone.
        self.answer(party, border__r0__r1="r1")
        self.assertEqual(self.winners(party), {"border:r0:r1": "r1"})
        # Nobody gets through: r1 is fought over again, by other units, so nobody has won it yet.
        self.answer(party, border__r0__r1="-")
        self.assertEqual(self.winners(party), {"border:r0:r1": "", "province:r1": None})
        self.assertEqual([side["value"] for side in screen(party)["rows"][1]["sides"]], ["r2", "r1"])
        message = self.answer(party, border__r0__r1="")
        self.assertEqual((self.winners(party), message), ({"border:r0:r1": None}, "Resultatene er lagret. 1 slag er ikke avgjort ennå."))

    def test_the_ordinary_rules_can_decide_the_rest(self):
        orders = [{"kind": "move", "from": "r0", "to": "r1"}, {"kind": "move", "from": "r4", "to": "r5"},
                  {"kind": "support_move", "from": "r6", "supported_from": "r4", "to": "r5"}]
        units = {"r0": 0, "r1": 1, "r4": 0, "r5": 1, "r6": 2}
        party = self.lock(self.running(*orders, units=units))
        self.assertEqual(set(self.winners(party)), {"province:r1", "province:r5"})
        self.answer(party, "rules", province__r1="r0")
        self.assertEqual(self.winners(party), {"province:r1": "r0", "province:r5": "r4"})
        self.assertEqual([row["outcome"] for row in screen(party)["rows"]], [
            "Land 0 med hæren i Region 0 vant.", "Land 0 med hæren i Region 4 vant. Avgjort av de vanlige reglene."])
        self.answer(party, "complete")
        self.assertEqual({place: unit["nation"] for place, unit in party.position_data["units"].items()}, {"r1": "country0", "r5": "country0", "r6": "country2"})

    def test_all_by_the_ordinary_rules_is_the_ordinary_result(self):
        orders = [MOVE, {"kind": "support_move", "from": "r2", "supported_from": "r0", "to": "r1"}]
        party = self.lock(self.running(*orders, units={"r0": 0, "r1": 1, "r2": 2}))
        before = party.position_data
        self.answer(party, "rules")
        self.answer(party, "complete")
        expected = resolve_position(party.map_snapshot, party.setup_rules, before, orders)
        for field in ("units", "dislodged", "supply_centers", "phase"):
            self.assertEqual(self.record(party).after.get(field), expected.get(field), field)

    def test_refused_answers_change_nothing(self):
        party = self.lock(self.running(MOVE))
        key, mark = phase_key(party), stamp(pending(party)["battles"])
        for user in (self.alice, self.bob):
            with self.assertRaisesMessage(PermissionError, "Bare spillederen"):
                decide(party.pk, user, {"province:r1": "r0"}, expected_phase=key, expected_stamp=mark)
        for choices, step, phase, seen, text in (
                ({"province:r1": "r2"}, "save", key, mark, "Velg en av enhetene"), ({"province:r1": "-"}, "save", key, mark, "Velg en av enhetene"),
                ({"province:r1": ["r0"]}, "save", key, mark, "Velg en av enhetene"), ({"province:r1": "r0"}, "slett", key, mark, "Ukjent"),
                (["r0"], "save", key, mark, "Ukjent"), ({"province:r1": "r0"}, "save", "x", mark, "Fasen er endret"),
                ({"province:r1": "r0"}, "save", key, "gammel", "endret i et annet vindu")):
            with self.assertRaisesMessage(ValueError, text):
                decide(party.pk, self.owner, choices, expected_phase=phase, expected_stamp=seen, step=step)
        party.refresh_from_db()
        self.assertEqual(self.winners(party), {"province:r1": None})
        # An answer to a battle that is not there is ignored.
        self.answer(party, province__r6="r0")
        self.assertEqual(self.winners(party), {"province:r1": None})
        self.answer(party, "complete", province__r1="r1")
        with self.assertRaisesMessage(ValueError, "Fasen er endret"):
            decide(party.pk, self.owner, {"province:r1": "r0"}, expected_phase=key, expected_stamp=mark)

    def test_several_rounds_and_other_phases(self):
        party = self.lock(self.running(MOVE, units=ROOM))
        self.answer(party, "complete", province__r1="r0")
        self.assertEqual(party.position_data["phase"]["type"], "Retreat")
        party = self.lock(party)  # the retreat has no battles to decide
        self.assertEqual((party.position_data["phase"]["season"], party.position_data["phase"]["type"], pending(party)), ("Fall", "Movement", None))
        # The unit that did not retreat is gone.
        self.assertEqual(set(party.position_data["units"]), {"r1", "r4"})
        save_order(party.pk, self.carol, "country2", {"kind": "move", "from": "r4", "to": "r3"}, phase_key(party))
        save_order(party.pk, self.alice, "country0", {"kind": "move", "from": "r1", "to": "r2"}, phase_key(party))
        party = self.lock(party)  # and nobody meets in the autumn
        party = self.lock(party) if party.position_data["phase"]["type"] == "Adjustment" else party
        self.assertEqual((party.position_data["phase"]["season"], party.position_data["phase"]["type"]), ("Spring", "Movement"))
        save_order(party.pk, self.carol, "country2", {"kind": "move", "from": "r3", "to": "r2"}, phase_key(party))
        party = self.lock(party)
        self.answer(party, "complete", province__r2="r3")
        self.assertEqual(sum("battles" in record.after for record in party.phase_history.all()), 2)
        self.assertEqual(Notification.objects.filter(kind="battles").count(), 2)

    def test_a_country_that_gives_up_leaves_the_battles_as_they_are(self):
        party = self.lock(self.running(MOVE))
        surrender_party(party.pk, self.carol)
        party.refresh_from_db()
        self.assertEqual((party.status, self.winners(party), party.phase_deadline), ("running", {"province:r1": None}, None))
        self.answer(party, "complete", province__r1="r0")
        self.assertEqual(party.position_data["units"]["r1"]["nation"], "country0")


class UnfinishedTests(BattlesBase):
    def test_the_ordinary_rules_take_over_after_thirty_days(self):
        party = self.lock(self.running(MOVE))
        locked = timezone.datetime.fromisoformat(pending(party)["since"])
        self.assertEqual(process_due_parties(now=locked + MAX_WAIT - timedelta(minutes=1))["processed"], 0)
        self.assertEqual(process_due_parties(now=locked + MAX_WAIT), {"processed": 1, "errors": 0})
        party.refresh_from_db()
        battle = self.record(party).after["battles"][0]
        self.assertEqual((party.movement_count, battle["winner"], battle["by_rules"]), (1, "r1", True))
        self.assertIn("Spillederen fullførte ikke runden i tide. De vanlige reglene avgjorde slagene som gjensto.", self.notices(party))

    def test_a_saved_answer_still_counts_then(self):
        party = self.lock(self.running(MOVE))
        self.answer(party, province__r1="r0")
        process_due_parties(now=timezone.now() + 2 * MAX_WAIT)
        party.refresh_from_db()
        self.assertEqual(self.record(party).after["battles"][0]["winner"], "r0")

    def test_a_closed_game_master_account_does_not_stop_the_game(self):
        party = self.lock(self.running(MOVE))
        self.owner.is_active = False
        self.owner.save()
        self.assertEqual(process_due_parties(), {"processed": 1, "errors": 0})
        party.refresh_from_db()
        self.assertEqual((party.movement_count, pending(party)), (1, None))

    def test_an_administrator_uses_the_ordinary_rules(self):
        admin = get_user_model().objects.create_superuser("slag-admin", "slag@example.invalid", "testpassword")
        party = self.running(MOVE)
        self.assertTrue(process_phase(party.pk, force=True, moderator=admin))
        party.refresh_from_db()
        self.assertEqual((party.movement_count, self.record(party).after["battles"][0]["winner"]), (1, "r1"))
        # Also when the round already waits.
        other = self.running(MOVE)
        process_phase(other.pk, now=other.phase_deadline)
        other.refresh_from_db()
        self.assertIsNotNone(pending(other))
        self.assertTrue(process_phase(other.pk, force=True, moderator=admin))
        other.refresh_from_db()
        self.assertEqual((other.movement_count, pending(other)), (1, None))

    def test_an_engine_error_leaves_the_game_as_it_was(self):
        party = self.running(MOVE)
        with patch("home.engine_runtime.run_engine", side_effect=OSError("borte")):
            self.assertEqual(process_due_parties(now=party.phase_deadline), {"processed": 0, "errors": 1})
        party.refresh_from_db()
        self.assertEqual((party.movement_count, pending(party), party.phase_deadline is None), (0, None, False))
        party = self.lock(party)
        with patch("home.engine_runtime.run_engine", side_effect=OSError("borte")), self.assertRaises(ValueError):
            self.answer(party, "complete", province__r1="r0")
        party.refresh_from_db()
        self.assertEqual((party.movement_count, self.winners(party)), (0, {"province:r1": None}))

    def test_test_games_are_not_stopped(self):
        """The administrator's test games have no game master."""
        admin = get_user_model().objects.create_superuser("slag-admin", "slag@example.invalid", "testpassword")
        party = create_test_game(admin, self.setup)
        party.rules["battles"] = {"enabled": True}
        party.save()
        fill_test_seats(party.pk, admin)
        start_party(party.pk, admin)
        party.refresh_from_db()
        self.assertTrue(process_phase(party.pk, force=True, test_admin=admin))
        party.refresh_from_db()
        self.assertEqual((party.movement_count, pending(party)), (1, None))


class ScreenTests(BattlesBase):
    def test_the_game_master_answers_on_the_play_screen(self):
        party = self.lock(self.running(MOVE, units=ROOM))
        shown = self.data(party, self.owner)["battles"]
        self.assertTrue(shown["can_decide"])
        self.assertEqual((shown["undecided"], shown["status"]), (1, "1 slag er ikke avgjort ennå."))
        self.client.force_login(self.alice)
        refused = self.post(party, stamp=shown["stamp"], choices={"province:r1": "r0"}, step="save")
        self.assertEqual((refused.status_code, refused.json()["ok"]), (403, False))
        self.client.force_login(self.owner)
        self.assertEqual(self.post(party, choices={}, step="save").status_code, 400)
        saved = self.post(party, stamp=shown["stamp"], choices={"province:r1": "r0"}, step="save").json()
        self.assertEqual(saved["message"], "Resultatene er lagret. Fullfør runden når du vil at kartet skal flyttes.")
        battle = saved["data"]["battles"]
        self.assertEqual((battle["can_decide"], battle["status"], battle["rows"][0]["choice"]), (True, "Alle slagene er avgjort.", "r0"))
        self.assertEqual(self.post(party, stamp=shown["stamp"], choices={}, step="complete").status_code, 400)
        done = self.post(party, stamp=battle["stamp"], choices={}, step="complete").json()
        self.assertEqual((done["message"], done["data"]["battles"], done["data"]["phase"]["type"]), ("Runden er fullført.", None, "Retreat"))

    def test_the_players_follow_the_answers(self):
        party = self.lock(self.running(MOVE))
        self.answer(party, province__r1="r1")
        shown = self.data(party, self.bob)["battles"]
        self.assertEqual((shown["can_decide"], shown["rows"][0]["outcome"]), (False, "Land 1 med hæren i Region 1 vant."))
        self.assertEqual(shown["orders"], [{"nation_id": "country0", "order": MOVE, "succeeded": False}])
        self.assertIn("Kartet flyttes når spillederen fullfører runden.", shown["text"])

    def test_the_play_page_and_the_page_without_a_map(self):
        party = self.lock(self.running(MOVE))
        url = reverse("party_play", args=[party.pk])
        self.client.force_login(self.owner)
        page = self.client.get(url)
        self.assertContains(page, 'id="play-battles"')
        self.assertLess(page.content.index(b"home/play-battles"), page.content.index(b"home/play-screen.js"))
        simple = self.client.get(url + "?view=orders")
        for part in ("Avgjør slagene", 'name="battle-province:r1"', 'value="battles-complete"', 'value="battles-rules"', "Hæren i Region 1 forsvarer seg"):
            self.assertContains(simple, part)
        self.assertNotContains(simple, 'id="phase-order-form"')
        form = {"phase_key": phase_key(party), "stamp": simple.context["battles"]["stamp"], "battle-province:r1": "r0"}
        after = self.client.post(url + "?view=orders", {**form, "action": "battles-save"}, follow=True)
        self.assertContains(after, "Resultatene er lagret. Fullfør runden når du vil at kartet skal flyttes.")
        self.assertContains(after, "Land 0 med hæren i Region 0 vant.")
        self.assertNotContains(after, 'value="battles-rules"')
        self.client.force_login(self.bob)
        simple = self.client.get(url + "?view=orders")
        self.assertContains(simple, "Slagene i denne runden")
        self.assertContains(simple, "De andre ser bare ordrene til enheter som er med i et slag.")
        for part in ('name="battle-province:r1"', 'value="delete"', "skjult for andre"):
            self.assertNotContains(simple, part)
        form["stamp"] = after.context["battles"]["stamp"]
        self.assertEqual(self.client.post(url, {**form, "action": "battles-complete"}).status_code, 403)
        self.client.force_login(self.owner)
        after = self.client.post(url + "?view=orders", {**form, "action": "battles-complete"}, follow=True)
        self.assertContains(after, "Runden er fullført.")
        self.assertContains(after, "Slaget om Region 1: Land 0 med hæren i Region 0 vant.")

    def test_everything_is_in_english_too(self):
        party = self.lock(self.running(MOVE, {"kind": "move", "from": "r1", "to": "r0"}))
        self.client.force_login(self.owner)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        page = self.client.get(reverse("party_play", args=[party.pk]) + "?view=orders").content.decode()
        for part in ("Decide the battles", "The battle between Region 0 and Region 1", "Complete the round", "The army in Region 0 moves to Region 1", "Not decided yet"):
            self.assertIn(part, page)
        for part in ("Slaget", "slagene", "Hæren", "avgjort"):
            self.assertNotIn(part, page)

    @override_settings(**SETTINGS)
    def test_the_battles_are_posted_in_the_games_discord_channel(self):
        party = self.running(MOVE)
        guild = DiscordGuild.objects.create(guild_id="55", name="Prøve", lobby_channel_id="7", language="en-gb")
        game = DiscordGame.objects.create(party=party, guild=guild, map_channel_id="99")
        party = self.lock(party)
        job = DiscordJob.objects.get(kind="battles")
        with patch("home.discord_jobs.api.send_message") as send:
            discord_jobs.HANDLERS["battles"](job)
            self.answer(party, "complete", province__r1="r0")
            discord_jobs.HANDLERS["battles"](job)  # too late: the round is over
        self.assertEqual(send.call_count, 1)
        self.assertEqual(send.call_args.args[0], "99")
        text = json.dumps(send.call_args.args[1])
        self.assertIn("The battle for Region 1", text)
        self.assertIn("Land 0", text)
        self.assertTrue(DiscordGame.objects.filter(pk=game.pk).exists())


class SoloTests(BattlesBase):
    """«Jeg velger også hvem som vinner slagene» in a practice game for one person."""

    def start(self, **options):
        options.setdefault("decide_battles", True)
        return start_practice(self.alice, self.setup, "", SOLO, **options)

    def test_the_player_decides_and_plays_on(self):
        party = self.start()
        party.position_data = {**party.position_data, "units": {place: {"type": "Army", "nation": f"country{nation}"} for place, nation in ROOM.items()}}
        party.save()
        save_order(party.pk, self.alice, "country0", MOVE, phase_key(party))
        key = phase_key(party)
        party = play_round(party.pk, self.alice, key)
        self.assertEqual((phase_key(party), [battle["id"] for battle in pending(party)["battles"]]), (key, ["province:r1"]))
        # A second click on «Avgjør runden» changes nothing.
        party = play_round(party.pk, self.alice, key)
        self.assertEqual((phase_key(party), len(pending(party)["battles"])), (key, 1))
        self.assertFalse(Notification.objects.exists())
        self.assertEqual(self.answer(party, "complete", user=self.alice, province__r1="r0"), "Runden er fullført.")
        self.assertEqual((party.position_data["phase"]["type"], party.phase_history.get(phase_key=key).after["battles"][0]["winner"]), ("Retreat", "r0"))
        party = play_round(party.pk, self.alice, phase_key(party))
        self.assertEqual((party.status, party.position_data["phase"]["type"]), ("running", "Movement"))

    def test_the_pages(self):
        self.client.force_login(self.owner)
        home = reverse("practice_home")
        chosen = {"setup": str(self.setup.pk), "nation": "country0", "level": SOLO, "battles": "yes"}
        page = self.client.get(home, chosen)
        self.assertContains(page, "Jeg velger også hvem som vinner slagene")
        self.assertTrue(page.context["chosen_battles"])
        self.client.post(home, chosen)
        party = PracticeGame.objects.get().party
        self.assertTrue(party.rules["battles"]["enabled"])
        url = reverse("practice_game", args=[party.pk])
        self.client.post(url, {"kind": "move", "from": "r0", "to": "r1", "phase_key": phase_key(party), "nation": "country0"})
        page = self.client.post(url + "?view=orders", {"action": "round", "phase_key": phase_key(party)}, follow=True)
        self.assertContains(page, "Ordrene er låst. Nå velger du hvem som vant slagene.")
        self.assertContains(page, 'name="battle-province:r1"')
        self.assertNotContains(page, "Alle i partiet ser svarene du lagrer.")
        for part in ('value="round"', 'value="delete"'):
            self.assertNotContains(page, part)
        data = self.client.get(reverse("practice_data", args=[party.pk]), {"format": "state"}).json()
        self.assertTrue(data["battles"]["can_decide"])
        party.refresh_from_db()
        answer = self.client.post(reverse("practice_action", args=[party.pk]), json.dumps({
            "action": "battles", "phase_key": phase_key(party), "stamp": data["battles"]["stamp"], "choices": {"province:r1": "r1"}, "step": "complete",
            "format": "state"}), content_type="application/json").json()
        self.assertEqual((answer["message"], answer["data"]["battles"], answer["data"]["phase"]["season"]), ("Runden er fullført.", None, "Fall"))

    def test_only_with_the_choice_and_only_alone(self):
        self.assertFalse(self.start(decide_battles=False).rules["battles"]["enabled"])
        party = start_practice(self.alice, self.setup, "country0", "easy", decide_battles=True)
        self.assertFalse(party.rules["battles"]["enabled"])
        party = self.start()
        save_order(party.pk, self.alice, "country0", MOVE, phase_key(party))
        party = play_round(party.pk, self.alice, phase_key(party))
        for user in (self.bob, self.owner):
            with self.assertRaises(PermissionError):
                self.answer(party, user=user, province__r1="r0")
        # Starting over also empties the battles and keeps the choice.
        party = restart_practice(party.pk, self.alice)
        party.refresh_from_db()
        self.assertEqual((pending(party), party.rules["battles"]["enabled"], party.phase_deadline is None), (None, True, False))


class EngineTests(SimpleTestCase):
    def test_a_wrong_answer_is_refused_by_the_engine(self):
        for answer in ({}, {"waiting": "ja", "battles": []}, {"waiting": False}):
            with patch("home.engine_runtime.run_engine", return_value=answer), patch("home.open_sea.engine_board"), self.assertRaises(ValueError):
                decide_battles({}, {}, {}, [], {})

    def test_the_marks_change_when_an_answer_changes(self):
        battle = {"id": "province:a", "sides": [{"from": "b", "to": "a"}, {"from": "a"}], "winner": None}
        marks = {stamp([battle]), stamp([{**battle, "winner": "a"}]), stamp([{**battle, "winner": ""}]), stamp([{**battle, "sides": battle["sides"][:1]}]), stamp([])}
        self.assertEqual(len(marks), 5)
        self.assertEqual(battles.undecided([battle, {**battle, "winner": ""}]), 1)
