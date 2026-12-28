"""Optional coring is exercised through saved orders and the actual Go judge."""
from copy import deepcopy
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from django.test import TestCase
from shapely.geometry import box

from .coring import (can_core, core_progress, coring_snapshot, effective_cored_homes,
                     public_core_context, validate_core)
from .gameplay import order_sources, phase_action_nations, phase_key, process_phase, save_order
from .models import PartyOrder
from .party_service import start_party
from .test_game_service import create_test_game, fill_test_seats, reset_test_game
from .test_godip_export import topology_from_shapes


class CoringIntegrationTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user("core-admin", is_staff=True)
        self.other = get_user_model().objects.create_user("core-other")

    def game(self, *, enabled=True, foreign_home=False, units=None, convoy=False, named_coast=False):
        terrains = {"a": "land", "b": "land", "c": "land", "d": "land", "e": "land", "far": "land"}
        connections = [{"from": source, "to": target, "modes": ["army"]}
                       for source, target in [("a", "b"), ("b", "c"), ("b", "d"), ("b", "e"), ("c", "d")]]
        if convoy:
            terrains.update(a="coast", b="coast", c="coast", s="sea")
            connections = [{"from": source, "to": "s", "modes": ["fleet"]} for source in ("a", "b", "c")]
        if named_coast:
            terrains.update(b="coast", s="sea", t="sea")
            connections += [{"from": "b/north", "to": "s", "modes": ["fleet"]},
                            {"from": "b/south", "to": "t", "modes": ["fleet"]}]
        regions = [{"id": key, "name": {"b": "Senter med ÆØÅ"}.get(key, key), "terrain": value,
                    "supply_center": key in {"a", "b", "c"}} for key, value in terrains.items()]
        if named_coast:
            next(region for region in regions if region["id"] == "b")["coasts"] = ["north", "south"]
        board = {"schema_version": 1, "id": "3core-editor", "version": 1, "regions": regions, "connections": connections}
        geometry = topology_from_shapes({key: box(index * 10, 0, index * 10 + 10, 10)
                                         for index, key in enumerate(terrains)}, len(terrains) * 10, 10)
        homes = {"a": "red", "c": "blue"}
        if foreign_home:
            homes["b"] = "blue"
        data = {"schema_version": 1, "nations": [{"id": "red", "name": "Rød", "color": "#cc1111"},
                                                     {"id": "blue", "name": "Blå", "color": "#1111cc"}],
                "territories": {"a": "red", "b": "red", "c": "blue"}, "homes": homes,
                "supply_centers": {"a": "red", "b": "red", "c": "blue"},
                "units": units or [{"region": "b/north" if named_coast else "b", "nation": "red", "type": "Fleet" if named_coast else "Army"},
                                   {"region": "c", "nation": "blue", "type": "Army"}]}
        setup = SimpleNamespace(id="core-setup", setup_data=data, map_rules=board, map_geometry=geometry,
                                map_name="Coringprøve", name="Låst coringoppsett")
        party = create_test_game(self.admin, setup)
        party.rules["variants"] = {"coring": enabled}
        party.rules["victory"] = {"sc": None, "territories": None, "full": False,
                                  "movement_limit": 100, "surrender": False}
        party.save(update_fields=["rules"])
        # Reset must still restore the unstarted state and clear dynamic rights.
        initial = party.test_initial_state
        initial.snapshot["rules"] = deepcopy(party.rules)
        initial.save(update_fields=["snapshot"])
        fill_test_seats(party.pk, self.admin)
        return start_party(party.pk, self.admin)

    def order(self, party, nation="red", kind="core", source="b", **fields):
        return save_order(party.pk, self.admin, nation, {"kind": kind, "from": source, **fields},
                          phase_key(party), test_admin=True)

    def advance(self, party):
        self.assertTrue(process_phase(party.pk, now=party.phase_deadline))
        party.refresh_from_db()

    def test_opt_in_eligibility_and_authorisation_do_not_modify_position(self):
        party = self.game(enabled=False)
        before = deepcopy(party.position_data)
        self.assertFalse(can_core(party, "red", "b"))
        with self.assertRaises(ValueError):
            self.order(party)
        self.assertEqual(party.phase_orders.count(), 0)
        party.refresh_from_db()
        self.assertEqual(party.position_data, before)
        party.rules["variants"]["coring"] = True
        party.save(update_fields=["rules"])
        self.assertTrue(can_core(party, "red", "b"))
        self.assertFalse(can_core(party, "blue", "b"))
        self.assertFalse(can_core(party, "blue", "c"))  # Already an original home.
        with self.assertRaises(PermissionError):
            save_order(party.pk, self.other, "red", {"kind": "core", "from": "b"}, phase_key(party), test_admin=True)
        self.assertFalse(can_core(party, "red", "far"))
        party.position_data["supply_centers"]["b"] = "blue"
        with self.assertRaises(ValueError):
            validate_core(party, "red", "b")

    def test_two_saved_orders_create_permanent_right_with_immutable_history_and_snapshots(self):
        party = self.game(foreign_home=True)
        locked = {field: deepcopy(getattr(party, field)) for field in ("map_snapshot", "geometry_snapshot", "setup_snapshot", "setup_rules")}
        original_id = party.id
        key = phase_key(party)
        self.order(party)
        self.assertEqual(party.phase_orders.get().order, {"kind": "core", "from": "b"})
        self.advance(party)
        self.assertEqual(core_progress(party, "red", "b"), 1)
        first = party.phase_history.get(phase_key=key)
        self.assertEqual(first.before["coring"]["progress"], {})
        self.assertEqual(first.after["coring"]["progress"]["b"]["count"], 1)
        self.assertEqual(first.after["resolutions"]["b"], "CoreProgress:1/2")
        self.order(party)
        self.advance(party)
        self.assertEqual(party.id, original_id)
        self.assertEqual(core_progress(party, "red", "b"), 2)
        self.assertFalse(can_core(party, "red", "b"))
        self.assertEqual(effective_cored_homes(party), {"red": ["b"]})
        self.assertEqual(public_core_context(party)["completed"], {"red": ["b"]})
        first.refresh_from_db()
        self.assertEqual(first.after["coring"]["completed"], {})
        for field, value in locked.items():
            self.assertEqual(getattr(party, field), value, field)
        self.assertTrue(party.phase_history.filter(after__resolutions__b="CoreCompleted").exists())
        # Losing ownership does not transfer or erase the personal earned right.
        party.position_data["supply_centers"]["b"] = "blue"
        party.position_data["units"]["far"] = party.position_data["units"].pop("b")
        self.assertEqual(effective_cored_homes(party), {"red": ["b"]})
        self.assertNotIn("b", order_sources(party, "red"))
        self.assertIn("b", order_sources(party, "blue"))  # Original home survives.

    def test_fall_to_spring_is_consecutive_across_adjustment_but_not_a_third_order(self):
        party = self.game()
        self.advance(party)  # Spring hold, no progress.
        self.order(party)
        self.advance(party)  # Fall core 1, then real Adjustment.
        self.assertEqual(core_progress(party, "red", "b"), 1)
        self.assertEqual(party.position_data["phase"]["type"], "Adjustment")
        self.advance(party)
        self.assertEqual(party.position_data["phase"], {"year": 1902, "season": "Spring", "type": "Movement"})
        self.assertEqual(core_progress(party, "red", "b"), 1)
        self.order(party)
        self.advance(party)
        self.assertEqual(core_progress(party, "red", "b"), 2)

    def test_missing_or_different_order_resets_instead_of_accumulating(self):
        for alternate in (None, "hold"):
            with self.subTest(alternate=alternate):
                party = self.game()
                self.order(party)
                self.advance(party)
                if alternate:
                    self.order(party, kind=alternate)
                self.advance(party)
                self.assertEqual(core_progress(party, "red", "b"), 0)
                self.assertEqual(coring_snapshot(party)["last_results"][0]["status"], "CoreInterrupted:not_ordered")
                if party.position_data["phase"]["type"] == "Adjustment":
                    self.advance(party)
                self.order(party)
                self.advance(party)
                self.assertEqual(core_progress(party, "red", "b"), 1)

    def test_enemy_bounced_attack_breaks_core_but_own_attack_does_not(self):
        for nation in ("blue", "red"):
            with self.subTest(nation=nation):
                units = [{"region": "b", "nation": "red", "type": "Army"},
                         {"region": "c", "nation": "blue", "type": "Army"}]
                if nation == "red":
                    units.append({"region": "e", "nation": "red", "type": "Army"})
                party = self.game(units=units)
                self.order(party)
                self.order(party, nation=nation, kind="move", source="c" if nation == "blue" else "e", to="b")
                key = phase_key(party)
                self.advance(party)
                result = party.phase_history.get(phase_key=key).after
                self.assertEqual(result["units"]["b"]["nation"], "red")
                self.assertEqual(core_progress(party, "red", "b"), 0 if nation == "blue" else 1)
                self.assertIn("Bounce", result["resolutions"]["c" if nation == "blue" else "e"])

    def test_illegal_move_does_not_interrupt_a_core(self):
        party = self.game()
        self.order(party)
        # Emulate a stale/imported invalid order: source cannot reach b.
        party.position_data["units"]["far"] = party.position_data["units"].pop("c")
        party.save(update_fields=["position_data"])
        PartyOrder.objects.create(party=party, phase_key=phase_key(party), nation="blue", province="far",
                                  order={"kind": "move", "from": "far", "to": "b"}, submitted_by=self.admin)
        self.advance(party)
        self.assertEqual(core_progress(party, "red", "b"), 1)

    def test_support_to_coring_unit_is_not_defence_and_is_only_resolved_at_deadline(self):
        units = [{"region": source, "nation": nation, "type": "Army"}
                 for source, nation in [("b", "red"), ("e", "red"), ("c", "blue"), ("d", "blue")]]
        party = self.game(units=units)
        self.order(party)
        # Saving support is legal even though a secret core has been submitted.
        self.order(party, source="e", kind="support_hold", target="b")
        self.order(party, nation="blue", source="c", kind="move", to="b")
        self.order(party, nation="blue", source="d", kind="support_move", supported_from="c", to="b")
        key = phase_key(party)
        self.advance(party)
        record = party.phase_history.get(phase_key=key)
        self.assertEqual(record.after["units"]["b"]["nation"], "blue")
        self.assertEqual(record.after["resolutions"]["e"], "CoreSupportNotAllowed")
        self.assertEqual(core_progress(party, "red", "b"), 0)

    def test_missing_convoy_does_not_interrupt_but_a_convoyed_bounce_does(self):
        units = [{"region": "b", "nation": "red", "type": "Army"},
                 {"region": "c", "nation": "blue", "type": "Army"},
                 {"region": "s", "nation": "blue", "type": "Fleet"}]
        party = self.game(convoy=True, units=units)
        self.order(party)
        self.order(party, nation="blue", source="c", kind="move_via_convoy", to="b")
        key = phase_key(party)
        self.advance(party)
        self.assertIn("MissingConvoyPath", party.phase_history.get(phase_key=key).after["resolutions"]["c"])
        self.assertEqual(core_progress(party, "red", "b"), 1)
        self.order(party)
        self.order(party, nation="blue", source="c", kind="move_via_convoy", to="b")
        self.order(party, nation="blue", source="s", kind="convoy", supported_from="c", to="b")
        self.advance(party)
        self.assertEqual(core_progress(party, "red", "b"), 0)
        self.assertEqual(coring_snapshot(party)["last_results"][0]["status"], "CoreInterrupted:attack")

    def test_named_coast_core_unlocks_empty_base_for_later_fleet_build_with_surplus(self):
        party = self.game(named_coast=True, foreign_home=True)
        self.order(party, source="b/north")
        self.advance(party)
        self.order(party, source="b/north")
        self.advance(party)
        self.assertEqual(core_progress(party, "red", "b/north"), 2)
        self.assertNotIn("b", order_sources(party, "red"))  # Occupied, even on another coast.
        self.advance(party)  # Decline the free original-home build.
        self.order(party, source="b/north", kind="move", to="s")
        self.advance(party)
        self.advance(party)  # Fall holds, empty retreats, then adjustment.
        self.assertEqual(party.position_data["phase"]["type"], "Adjustment")
        self.assertIn("red", phase_action_nations(party))
        self.assertIn("b/south", order_sources(party, "red"))
        with self.assertRaises(ValueError):
            self.order(party, source="b", kind="build", unit_type="Fleet")
        with self.assertRaises(ValueError):
            self.order(party, source="b/south", kind="build", unit_type="Army")
        self.order(party, source="b/south", kind="build", unit_type="Fleet")
        self.advance(party)
        self.assertEqual(party.position_data["units"]["b/south"], {"nation": "red", "type": "Fleet"})
        self.assertIn("s", party.position_data["units"])

    def test_reset_clears_progress_and_completed_rights_without_editing_templates(self):
        party = self.game()
        self.order(party)
        self.advance(party)
        self.order(party)
        self.advance(party)
        self.assertTrue(effective_cored_homes(party))
        reset_test_game(party.pk, self.admin, confirmed=True)
        party.refresh_from_db()
        self.assertEqual(party.phase_meta, {})
        self.assertEqual(effective_cored_homes(party), {})
        self.assertEqual(party.phase_history.count(), 0)

    def test_legal_attack_on_other_named_coast_interrupts_same_sc_region(self):
        party = self.game(named_coast=True, units=[
            {"region": "b/north", "nation": "red", "type": "Fleet"},
            {"region": "c", "nation": "blue", "type": "Army"},
            {"region": "t", "nation": "blue", "type": "Fleet"}])
        self.order(party, source="b/north")
        self.order(party, nation="blue", source="t", kind="move", to="b/south")
        self.advance(party)
        self.assertEqual(core_progress(party, "red", "b/north"), 0)
        self.assertEqual(coring_snapshot(party)["last_results"][0]["status"], "CoreInterrupted:attack")
        self.assertEqual(party.position_data["units"]["b/north"], {"nation": "red", "type": "Fleet"})

    def test_disband_during_adjustment_removes_pending_core_progress(self):
        party = self.game()
        self.advance(party)
        self.order(party)
        self.advance(party)
        self.assertEqual(party.position_data["phase"]["type"], "Adjustment")
        self.assertEqual(core_progress(party, "red", "b"), 1)
        # A lost SC elsewhere can leave a pending core's unit needing removal.
        party.position_data["supply_centers"] = {"a": "blue", "b": "red", "c": "blue"}
        party.position_data["units"]["e"] = {"nation": "red", "type": "Army"}
        party.save(update_fields=["position_data"])
        self.order(party, kind="disband")
        self.advance(party)
        self.assertNotIn("b", party.position_data["units"])
        self.assertEqual(core_progress(party, "red", "b"), 0)
        self.assertEqual(coring_snapshot(party)["last_results"][0]["status"], "CoreInterrupted:unit_changed")

    def test_failed_core_attack_check_rolls_back_entire_phase_and_can_retry(self):
        from unittest.mock import patch
        from .gameplay import PhaseEngineError
        party = self.game()
        self.order(party)
        self.order(party, nation="blue", source="c", kind="move", to="b")
        before = deepcopy(party.position_data)
        history_count = party.phase_history.count()
        from .engine_runtime import resolve_position as actual_resolve

        def fail_validation(*args, **kwargs):
            if kwargs.get("validate"):
                raise ValueError("local test engine interruption")
            return actual_resolve(*args, **kwargs)

        with patch("home.gameplay.resolve_position", side_effect=fail_validation):
            with self.assertLogs("home.gameplay", level="ERROR"), self.assertRaises(PhaseEngineError):
                process_phase(party.pk, now=party.phase_deadline)
        party.refresh_from_db()
        self.assertEqual(party.position_data, before)
        self.assertEqual(party.phase_history.count(), history_count)
        self.assertEqual(coring_snapshot(party)["progress"], {})
        self.advance(party)
        self.assertEqual(core_progress(party, "red", "b"), 0)  # The real attack cuts on retry.
