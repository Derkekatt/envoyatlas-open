"""Rankings from owned centres and a cosmetic calendar over real engine phases."""
from copy import deepcopy
from datetime import timedelta

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone

from .display_time import display_phase
from .gameplay import phase_key, process_phase, save_order
from .leaderboard import leaderboard_data
from .models import Party, PartyParticipant, PhaseRecord
from .party_rules import evaluate_victory
from .party_service import join_party, open_registration, start_party, update_settings
from .play_screen import screen_data
from .test_game_service import clone_test_game, fill_test_seats, reset_test_game
from .test_parties import fixture_draft, fixture_setup, settings_data


class LeaderboardCalendarTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_user("calendar-owner", is_staff=True)
        self.players = [self.owner] + [users.objects.create_user(f"calendar-player-{i}") for i in range(1, 4)]
        self.source, self.setup = fixture_setup(self.owner, region_count=6, nation_count=4)
        for nation, name, color in zip(self.setup.setup_data["nations"],
                                       ("Norge", "England", "Portugal", "Tyskland"),
                                       ("#aa2222", "#2222aa", "#22aa22", "#aaaa22")):
            nation.update(name=name, color=color)
        self.setup.save(update_fields=["setup_data"])

    def waiting(self, **changes):
        draft = fixture_draft(self.owner, self.source, self.setup, **changes)
        return open_registration(draft.pk, self.owner)

    def running(self, **changes):
        party = self.waiting(**changes)
        for i, user in enumerate(self.players):
            join_party(party.pk, user, nation=f"country{i}")
        return start_party(party.pk, self.owner)

    @staticmethod
    def rows(value):
        return {row["nation"]: row for row in value["rows"]}

    def test_rankings_use_actual_sc_ownership_not_occupation_and_keep_all_nations(self):
        party = self.running()
        party.position_data["supply_centers"] = {
            "r0": "country0", "r1": "country0", "r2": "country1", "r3": "country1",
            "not-a-real-center": "country2", "r5": "country3",
        }
        # Occupiers deliberately disagree with ownership. A blocked region
        # cannot count even if an old snapshot contains an invalid SC flag.
        party.position_data["units"] = {
            "r0": {"nation": "country1", "type": "Army"},
            "r2": {"nation": "country0", "type": "Army"},
            "r4": {"nation": "country2", "type": "Army"},
        }
        party.map_snapshot["regions"][5]["terrain"] = "blocked"
        seat = party.participants.get(nation="country1")
        seat.surrendered_at = timezone.now()
        seat.save(update_fields=["surrendered_at"])
        value = leaderboard_data(party, "country0")
        rows = self.rows(value)
        self.assertEqual(len(rows), 4)
        self.assertEqual({key: row["sc"] for key, row in rows.items()}, {
            "country0": 2, "country1": 2, "country2": 0, "country3": 0,
        })
        self.assertEqual([row["rank"] for row in value["rows"]], [1, 1, 3, 3])
        self.assertTrue(rows["country0"]["is_own"])
        self.assertFalse(rows["country1"]["is_own"])
        self.assertEqual(rows["country0"]["name"], "Norge")
        self.assertEqual(rows["country1"]["color"], "#2222aa")
        self.assertEqual(rows["country1"]["status"], "Overgitt")
        self.assertEqual(rows["country2"]["status"], "Aktiv")
        self.assertEqual(rows["country3"]["status"], "Eliminert")

    def test_waiting_rankings_use_setup_ownership_without_eliminating_unoccupied_countries(self):
        party = self.waiting()
        party.position_data = {"supply_centers": {"r0": "country3"}, "units": {}}
        value = leaderboard_data(party)
        self.assertEqual([row["sc"] for row in value["rows"]], [1, 1, 1, 1])
        self.assertTrue(all(row["status"] == "Aktiv" and not row["is_own"] for row in value["rows"]))

    def test_country_with_only_a_dislodged_unit_is_not_eliminated_before_retreat(self):
        party = self.running()
        party.position_data.update(phase={"year": 1901, "season": "Fall", "type": "Retreat"},
                                   units={}, supply_centers={"r0": "country0"},
                                   dislodged={"r2": {"nation": "country2", "type": "Army"}})
        rows = self.rows(leaderboard_data(party))
        self.assertEqual(rows["country2"]["status"], "Aktiv")
        self.assertEqual(rows["country3"]["status"], "Eliminert")

    def history_record(self, party):
        before = deepcopy(party.position_data)
        before.update(phase={"year": 1901, "season": "Fall", "type": "Movement"},
                      supply_centers={"r0": "country0", "r1": "country1"})
        after = deepcopy(before)
        after.update(phase={"year": 1901, "season": "Fall", "type": "Retreat"},
                     supply_centers={"r0": "country0", "r1": "country0"})
        return PhaseRecord.objects.create(party=party, phase_key="1901-Fall-Movement", before=before, after=after)

    def test_history_rankings_use_selected_before_after_snapshot_not_current_position_or_future_surrender(self):
        party = self.running(start_year=1815)
        record = self.history_record(party)
        party.position_data["supply_centers"] = {"r0": "country3", "r1": "country3", "r2": "country3"}
        party.position_data["phase"] = {"year": 1902, "season": "Spring", "type": "Movement"}
        party.save(update_fields=["position_data"])
        PartyParticipant.objects.filter(party=party, nation="country1").update(
            surrendered_at=record.processed_at + timedelta(minutes=1))
        original = deepcopy((party.position_data, party.phase_deadline, party.movement_count))
        for stage, expected in (("before", (1, 1)), ("orders", (1, 1)), ("after", (2, 0))):
            with self.subTest(stage=stage):
                data = screen_data(party, "country0", record=record, stage=stage)
                ranking = data["leaderboard"]
                rows = self.rows(ranking)
                self.assertEqual((rows["country0"]["sc"], rows["country1"]["sc"]), expected)
                self.assertEqual(rows["country1"]["status"], "Aktiv")
                self.assertTrue(ranking["historical"])
                self.assertIn("Historikk:", ranking["label"])
                self.assertIn("1815", ranking["label"])
                self.assertEqual(data["history"][0]["processed_at"], record.processed_at.isoformat())
                self.assertIn("1815", data["history"][0]["label"])
                self.assertEqual(data["current_phase"]["year"], 1816)
                self.assertEqual(data["current_phase"]["deadline"], party.phase_deadline.isoformat())
        current = self.rows(leaderboard_data(party))
        self.assertEqual(current["country3"]["sc"], 3)
        self.assertEqual(current["country1"]["status"], "Overgitt")
        party.refresh_from_db()
        self.assertEqual((party.position_data, party.phase_deadline, party.movement_count), original)

    def test_history_reflects_surrender_that_precedes_the_record_and_test_seats(self):
        party = self.running()
        record = self.history_record(party)
        PartyParticipant.objects.filter(party=party, nation="country1").update(
            surrendered_at=record.processed_at - timedelta(seconds=1))
        self.assertEqual(self.rows(leaderboard_data(party, record=record))["country1"]["status"], "Overgitt")
        clone = clone_test_game(self.owner, party)
        fill_test_seats(clone.pk, self.owner)
        clone.test_seats.filter(nation="country2").update(surrendered_at=timezone.now())
        self.assertEqual(self.rows(leaderboard_data(clone))["country2"]["status"], "Overgitt")

    def test_victory_display_uses_all_actual_rules_and_omits_sc_goal_when_disabled(self):
        party = self.running()
        party.rules["victory"] = {"sc": 3, "territories": 5, "full": True, "movement_limit": 4, "surrender": True}
        value = leaderboard_data(party)
        self.assertEqual(value["sc_target"], 3)
        self.assertEqual(len(value["victory_rules"]), 5)
        text = " ".join(value["victory_rules"])
        for fragment in ("3 SC", "5 land-/kystterritorier", "Alle land-/kystterritorier", "4 bevegelsesfaser", "overgitt"):
            self.assertIn(fragment, text)
        party.rules["victory"] = {"sc": None, "territories": None, "full": False, "movement_limit": 7, "surrender": False}
        value = leaderboard_data(party)
        self.assertIsNone(value["sc_target"])
        self.assertEqual(len(value["victory_rules"]), 1)
        self.assertIn("7 bevegelsesfaser", value["victory_rules"][0])

    def test_player_data_endpoint_uses_own_country_and_selected_historical_calendar(self):
        party = self.running(start_year=1815)
        self.client.force_login(self.players[1])
        url = reverse("play_data", kwargs={"party_id": party.pk})
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["phase"]["year"], 1815)
        self.assertTrue(self.rows(data["leaderboard"])["country1"]["is_own"])
        self.assertFalse(self.rows(data["leaderboard"])["country0"]["is_own"])
        record = self.history_record(party)
        response = self.client.get(url, {"record": record.pk, "stage": "after"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["leaderboard"]["historical"])
        self.assertEqual(self.rows(data["leaderboard"])["country0"]["sc"], 2)
        self.assertIn("1815", data["history_view"]["label"])

    def test_rankings_update_on_real_fall_ownership_transfer_not_spring_occupation(self):
        party = self.running()
        save_order(party.pk, self.players[3], "country3", {"kind": "move", "from": "r3", "to": "r4"}, phase_key(party))
        self.assertTrue(process_phase(party.pk, now=party.phase_deadline))
        party.refresh_from_db()
        self.assertEqual(party.position_data["units"]["r4"]["nation"], "country3")
        self.assertEqual(self.rows(leaderboard_data(party))["country3"]["sc"], 1)
        self.assertTrue(process_phase(party.pk, now=party.phase_deadline))
        party.refresh_from_db()
        value = leaderboard_data(party)
        self.assertEqual(self.rows(value)["country3"]["sc"], 2)
        self.assertEqual(self.rows(value)["country3"]["rank"], 1)
        self.assertEqual(self.rows(value)["country0"]["rank"], 2)
        self.client.force_login(self.players[3])
        data = self.client.get(reverse("play_data", kwargs={"party_id": party.pk})).json()
        self.assertEqual(self.rows(data["leaderboard"])["country3"]["sc"], 2)
        spring = party.phase_history.filter(before__phase__season="Spring", before__phase__type="Movement").first()
        fall = party.phase_history.filter(before__phase__season="Fall", before__phase__type="Movement").first()
        fall_retreat = party.phase_history.filter(before__phase__season="Fall", before__phase__type="Retreat").first()
        self.assertEqual(self.rows(leaderboard_data(party, record=spring))["country3"]["sc"], 1)
        # GoDip transfers ownership after the autumn retreat, including an
        # empty retreat which the worker records and skips automatically.
        self.assertEqual(self.rows(leaderboard_data(party, record=fall))["country3"]["sc"], 1)
        self.assertEqual(self.rows(leaderboard_data(party, record=fall_retreat))["country3"]["sc"], 2)

    def test_calendar_is_a_copy_and_old_parties_keep_their_original_years(self):
        party = self.waiting(start_year=1815)
        phase = {"year": 1901, "season": "Spring", "type": "Movement", "nested": {"unchanged": True}}
        result = display_phase(party, phase)
        self.assertEqual(result["year"], 1815)
        result["nested"]["unchanged"] = False
        self.assertEqual(phase["year"], 1901)
        self.assertTrue(phase["nested"]["unchanged"])
        self.assertEqual(display_phase(party, {"year": 1902})["year"], 1816)
        old = Party(start_year=1901)
        self.assertEqual(display_phase(old, {"year": 1907})["year"], 1907)
        self.assertEqual(display_phase(party, {}), {})

    def test_start_year_saves_reloads_updates_before_start_and_locks_after_start(self):
        party = self.waiting(start_year=1815)
        party.refresh_from_db()
        self.assertEqual(party.start_year, 1815)
        party, errors = update_settings(party.pk, self.owner, settings_data(start_year=1820))
        self.assertIsNone(errors)
        party.refresh_from_db()
        self.assertEqual(party.start_year, 1820)
        for i, user in enumerate(self.players):
            join_party(party.pk, user, nation=f"country{i}")
        party = start_party(party.pk, self.owner)
        with self.assertRaisesMessage(ValueError, "før partiet starter"):
            update_settings(party.pk, self.owner, settings_data(start_year=1901))
        party.refresh_from_db()
        self.assertEqual(party.start_year, 1820)
        self.assertEqual(party.position_data["phase"]["year"], 1901)
        self.assertEqual(screen_data(party, "country0")["phase"]["year"], 1820)

    def test_real_engine_year_rollover_counts_and_deadlines_match_the_default_calendar(self):
        standard, custom = self.running(), self.running(start_year=1815)
        custom.phase_deadline = standard.phase_deadline
        custom.save(update_fields=["phase_deadline"])
        for expected_count in (1, 2):
            now = standard.phase_deadline
            for party in (standard, custom):
                self.assertTrue(process_phase(party.pk, now=now))
                party.refresh_from_db()
                self.assertEqual(party.movement_count, expected_count)
            self.assertEqual(standard.position_data, custom.position_data)
            self.assertEqual(standard.phase_deadline, custom.phase_deadline)
            self.assertEqual(standard.phase_deadline, now + timedelta(days=7))
        self.assertEqual(custom.position_data["phase"], {"year": 1902, "season": "Spring", "type": "Movement"})
        data = screen_data(custom, "country0")
        self.assertEqual(data["phase"]["year"], 1816)
        self.assertIn("1816", data["phase"]["label"])
        self.assertTrue(all("1901" not in row["label"] for row in data["history"]))
        self.assertTrue(any("1815" in row["label"] for row in data["history"]))
        self.assertEqual(list(custom.phase_history.values("before", "after", "orders")),
                         list(standard.phase_history.values("before", "after", "orders")))

    def test_round_limit_uses_processed_movement_count_not_displayed_year(self):
        party = self.running(start_year=1815)
        party.rules["victory"] = {"sc": None, "territories": None, "full": False, "movement_limit": 2, "surrender": False}
        party.position_data["phase"]["year"] = 1950
        party.movement_count = 1
        self.assertFalse(evaluate_victory(party, check_limit=True))
        party.movement_count = 2
        self.assertTrue(evaluate_victory(party, check_limit=True))
        self.assertEqual(party.result["condition"], "movement_limit")
        self.assertEqual(party.result["movement_count"], 2)

    def test_clone_and_reset_preserve_cosmetic_year_without_touching_the_source(self):
        source = self.running(start_year=1815)
        frozen = deepcopy((source.position_data, source.phase_deadline, source.start_year))
        clone = clone_test_game(self.owner, source)
        self.assertEqual(clone.start_year, 1815)
        fill_test_seats(clone.pk, self.owner)
        clone = start_party(clone.pk, self.owner)
        self.assertEqual(clone.position_data["phase"]["year"], 1901)
        self.assertEqual(screen_data(clone, "country0", is_test=True)["phase"]["year"], 1815)
        self.assertTrue(process_phase(clone.pk, now=clone.phase_deadline))
        reset = reset_test_game(clone.pk, self.owner, confirmed=True)
        self.assertEqual(reset.start_year, 1815)
        self.assertEqual(reset.movement_count, 0)
        self.assertEqual(reset.status, "waiting")
        self.assertFalse(reset.phase_history.exists())
        source.refresh_from_db()
        self.assertEqual((source.position_data, source.phase_deadline, source.start_year), frozen)
