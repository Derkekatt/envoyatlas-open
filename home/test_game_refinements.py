"""Public guided choices, result review, and phase transitions against GoDip."""
from copy import deepcopy

from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely.geometry import box

from . import test_play_orders as fixtures
from .gameplay import phase_key, process_phase
from .test_godip_export import topology_from_shapes


class GameRefinementTests(TestCase):
    # Reuse existing real-party fixtures without inheriting unrelated tests.
    client_class = fixtures.GuidedOrderIntegrationTests.client_class
    setUp = fixtures.GuidedOrderIntegrationTests.setUp
    game = fixtures.GuidedOrderIntegrationTests.game
    urls = fixtures.GuidedOrderIntegrationTests.urls
    get = fixtures.GuidedOrderIntegrationTests.get
    options = fixtures.GuidedOrderIntegrationTests.options
    post = fixtures.GuidedOrderIntegrationTests.post
    save = fixtures.GuidedOrderIntegrationTests.save
    advance = fixtures.GuidedOrderIntegrationTests.advance
    convoy_game = fixtures.GuidedOrderIntegrationTests.convoy_game
    coast_game = fixtures.GuidedOrderIntegrationTests.coast_game

    def support_game(self, *, convoy=False):
        ids = ["a", "b", "d", "remote"] + (["sea"] if convoy else [])
        geometry = topology_from_shapes({name: box(i * 10, 0, i * 10 + 10, 10)
                                         for i, name in enumerate(ids)}, len(ids) * 10, 10)
        edges = [{"from": "d", "to": "b", "modes": ["army"]}]
        if convoy:
            edges.extend({"from": name, "to": "sea", "modes": ["fleet"]} for name in ("a", "b"))
        else:
            edges.extend({"from": "a", "to": name, "modes": ["army"]} for name in ("b", "d"))
        board = {"schema_version": 1, "id": "support-refinement", "version": 1,
                 "regions": [{"id": name, "name": name,
                              "terrain": "sea" if name == "sea" else "coast" if convoy and name in {"a", "b"} else "land",
                              "supply_center": name in {"a", "d"}} for name in ids], "connections": edges}
        units = [{"region": "d", "nation": "red", "type": "Army"},
                 {"region": "a", "nation": "blue", "type": "Army"},
                 {"region": "remote", "nation": "blue", "type": "Army"}]
        if convoy:
            units.append({"region": "sea", "nation": "blue", "type": "Fleet"})
        return self.game(board, geometry, units, homes={"d": "red", "a": "blue"}, ordinary=True)

    def test_unified_support_offers_only_relevant_units_and_ignores_hidden_orders(self):
        party = self.support_game()
        query = {"from": "d", "kind": "support"}
        self.assertEqual(self.options(party, **query)["units"], ["a"])
        choices = self.options(party, **query, supported_from="a")
        self.assertTrue(choices["can_hold"])
        self.assertEqual(choices["targets"], ["b"])
        for order in ({"kind": "hold", "from": "a"}, {"kind": "move", "from": "a", "to": "b"}):
            self.client.force_login(self.bob)
            self.save(party, "blue", **order)
            self.client.force_login(self.alice)
            self.assertEqual(self.options(party, **query, supported_from="a"), choices)
            self.assertEqual(self.get(party).json()["orders"], [])
        self.assertEqual(self.post(party, order={"kind": "support_move", "from": "d", "supported_from": "remote", "to": "b"}).status_code, 400)
        self.assertEqual(self.get(party, options=1, **query, supported_from="remote").status_code, 400)
        self.save(party, kind="support_hold", **{"from": "d", "target": "a"})
        self.assertEqual(self.get(party).json()["orders"][0]["order"]["kind"], "support_hold")
        self.save(party, kind="support_move", **{"from": "d", "supported_from": "a", "to": "b"})
        self.assertEqual(party.phase_orders.filter(nation="red").count(), 1)

    def test_support_for_potential_convoy_does_not_require_foreign_secret_convoy_order(self):
        party = self.support_game(convoy=True)
        query = {"from": "d", "kind": "support", "supported_from": "a"}
        self.assertEqual(self.options(party, **query)["targets"], ["b"])
        self.assertFalse(self.options(party, **query)["can_hold"])
        self.client.force_login(self.bob)
        self.save(party, "blue", kind="hold", **{"from": "sea"})
        self.client.force_login(self.alice)
        self.assertEqual(self.options(party, **query)["targets"], ["b"])
        self.save(party, kind="support_move", **{"from": "d", "supported_from": "a", "to": "b"})
        self.client.force_login(self.bob)
        self.save(party, "blue", kind="move_via_convoy", **{"from": "a", "to": "b"})
        self.save(party, "blue", kind="convoy", **{"from": "sea", "supported_from": "a", "to": "b"})
        self.advance(party)
        self.assertEqual(party.position_data["units"]["b"]["nation"], "blue")
        movement = party.phase_history.filter(before__phase__type="Movement").first()
        self.assertEqual(movement.after["resolutions"]["d"], "OK")

    def test_sole_convoy_fleet_cannot_support_the_same_crossing_in_guidance_or_save(self):
        party = self.support_game(convoy=True)
        party.position_data["units"]["sea"]["nation"] = "red"
        party.save(update_fields=["position_data"])
        choices = self.options(party, **{"from": "sea", "kind": "support", "supported_from": "a"})
        self.assertTrue(choices["can_hold"])
        self.assertNotIn("b", choices["targets"])
        response = self.post(party, order={"kind": "support_move", "from": "sea", "supported_from": "a", "to": "b"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(party.phase_orders.exists())

    def test_build_counts_distinguish_rights_sites_and_choices_and_survive_reload(self):
        party = self.coast_game()
        party.position_data["phase"] = {"year": 1901, "season": "Fall", "type": "Adjustment"}
        party.position_data["units"].pop("north_sea")
        party.position_data["supply_centers"]["west"] = "red"  # Owned, but not a red home.
        party.phase_meta = {}
        party.save(update_fields=["position_data", "phase_meta"])
        summary = self.get(party).json()["adjustment"]
        self.assertEqual((summary["allowed_builds"], summary["available_sites"], summary["unusable_builds"]), (2, 1, 1))
        self.assertEqual((summary["chosen"], summary["remaining"]), (0, 1))
        self.save(party, kind="build", **{"from": "port/north", "unit_type": "Fleet"})
        summary = self.get(party).json()["adjustment"]
        self.assertEqual((summary["allowed_builds"], summary["available_sites"], summary["chosen"], summary["remaining"]), (2, 1, 1, 0))
        self.assertEqual(self.post(party, action="delete", province="port").status_code, 200)
        self.assertEqual(self.get(party).json()["adjustment"]["remaining"], 1)

    def test_required_removal_counts_selected_orders_and_can_be_undone(self):
        party = self.coast_game()
        party.position_data["phase"] = {"year": 1901, "season": "Fall", "type": "Adjustment"}
        party.position_data["units"]["port"] = {"nation": "red", "type": "Army"}
        party.phase_meta = {}
        party.save(update_fields=["position_data", "phase_meta"])
        summary = self.get(party).json()["adjustment"]
        self.assertEqual((summary["allowed_builds"], summary["required_disbands"], summary["remaining"]), (0, 1, 1))
        self.save(party, kind="disband", **{"from": "port"})
        self.assertEqual(self.get(party).json()["adjustment"]["remaining"], 0)
        self.assertEqual(self.post(party, action="delete", province="port").status_code, 200)
        self.assertEqual(self.get(party).json()["adjustment"]["chosen"], 0)

    def test_retreat_only_selects_dislodged_owner_even_with_attacker_on_same_location(self):
        party = self.coast_game(retreat_attack=True)
        self.save(party, "blue", kind="move", **{"from": "attacker_sea", "to": "north_sea"})
        self.save(party, "blue", kind="support_move", **{"from": "support_sea", "supported_from": "attacker_sea", "to": "north_sea"})
        self.advance(party)
        data = self.get(party).json()
        self.assertIn("bare fordrevne enheter", data["phase"]["label"])
        self.assertEqual([(u["location"], u["nation"], u["dislodged"]) for u in data["units"] if u["selectable"]], [("north_sea", "red", True)])
        self.assertEqual(self.post(party, "blue", order={"kind": "retreat", "from": "north_sea", "to": "port/north"}).status_code, 403)
        self.assertEqual(self.post(party, order={"kind": "move", "from": "north_sea", "to": "port/north"}).status_code, 400)
        record = party.phase_history.filter(before__phase__type="Movement").first()
        result = self.get(party, record=record.pk, stage="after").json()
        defender = next(row for row in result["orders"] if row["order"]["from"] == "north_sea")
        self.assertTrue(defender["dislodged"])
        self.assertIn("fordrevet", defender["explanation"])
        self.assertIn("attacker_sea", defender["explanation"])
        self.save(party, kind="retreat", **{"from": "north_sea", "to": "port/north"})
        self.advance(party)
        retreat = party.phase_history.filter(before__phase__type="Retreat").first()
        description = self.get(party, record=retreat.pk).json()["orders"][0]["text"]
        self.assertTrue(description.startswith("Flåten"), description)

    def test_result_review_has_all_stages_origins_and_actual_clock_without_changing_phase(self):
        party = self.convoy_game()
        self.save(party, kind="move_via_convoy", **{"from": "a", "to": "c"})
        self.save(party, "blue", kind="convoy", **{"from": "s", "supported_from": "a", "to": "c"})
        self.advance(party)
        record = party.phase_history.filter(before__phase__type="Movement").first()
        before = deepcopy((party.position_data, party.phase_deadline, party.movement_count, party.phase_history.count()))
        for stage in ("before", "orders", "after"):
            with self.subTest(stage=stage):
                data = self.get(party, record=record.pk, stage=stage).json()
                self.assertFalse(data["phase"]["can_edit"])
                self.assertEqual(data["current_phase"]["key"], phase_key(party))
                self.assertEqual(data["current_phase"]["deadline"], party.phase_deadline.isoformat())
                self.assertEqual(data["current_phase"]["season"], "Fall")
                self.assertEqual(data["newest_movement_record"]["id"], record.pk)
                self.assertTrue(any(u["location"] == "a" for u in data["history_view"]["before_units"]))
                self.assertTrue(any(u["location"] == ("c" if stage == "after" else "a") for u in data["units"]))
                self.assertTrue(all(row["succeeded"] and row["explanation"] for row in data["orders"]))
        party.refresh_from_db()
        self.assertEqual((party.position_data, party.phase_deadline, party.movement_count, party.phase_history.count()), before)

    def test_failed_convoy_review_includes_attempt_and_automatic_hold_with_explanations(self):
        party = self.convoy_game()
        self.save(party, kind="move_via_convoy", **{"from": "a", "to": "c"})
        self.advance(party)
        record = party.phase_history.filter(before__phase__type="Movement").first()
        data = self.get(party, record=record.pk, stage="orders").json()
        rows = {row["order"]["from"]: row for row in data["orders"]}
        self.assertFalse(rows["a"]["succeeded"])
        self.assertIn("konvoi", rows["a"]["explanation"].lower())
        self.assertTrue(rows["s"]["automatic"])
        self.assertEqual(rows["s"]["order"]["kind"], "hold")

    def test_full_year_without_choices_is_identical_in_ordinary_and_test_party(self):
        ordinary = self.convoy_game(ordinary=True)
        test = self.convoy_game()
        for party in (ordinary, test):
            spring = phase_key(party)
            self.advance(party)
            self.assertEqual(party.position_data["phase"], {"year": 1901, "season": "Fall", "type": "Movement"})
            self.assertFalse(process_phase(party.pk, force=True, test_admin=self.admin, expected_phase=spring) if party.is_test else process_phase(party.pk, now=party.phase_deadline, expected_phase=spring))
            self.advance(party)
            self.assertEqual(party.position_data["phase"], {"year": 1902, "season": "Spring", "type": "Movement"})
            self.assertEqual(party.movement_count, 2)
            self.assertEqual(party.phase_history.count(), 5)
            self.assertEqual(len(set(party.phase_history.values_list("phase_key", flat=True))), 5)
        self.assertEqual(ordinary.position_data, test.position_data)

    def test_repeated_test_advance_reports_stale_phase_without_calculating_another_move(self):
        party = self.convoy_game()
        url = reverse("test_game", kwargs={"party_id": party.pk})
        request = {"action": "advance", "nation": "red", "phase_key": phase_key(party)}
        first = self.client.post(url, request, follow=True)
        self.assertContains(first, "Gjeldende fase:")
        party.refresh_from_db()
        before = deepcopy((party.position_data, party.movement_count, party.phase_history.count()))
        second = self.client.post(url, request, follow=True)
        self.assertContains(second, "ingen ekstra runde ble beregnet")
        party.refresh_from_db()
        self.assertEqual((party.position_data, party.movement_count, party.phase_history.count()), before)
