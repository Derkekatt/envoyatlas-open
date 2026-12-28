"""Real engine phase progression, private orders and admin test boundaries."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.db import OperationalError, close_old_connections
from .testing_helpers import NorwegianTestCase as TestCase, NorwegianTransactionTestCase as TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from .testing_helpers import VerifiedAdminClient
from .gameplay import delete_order, phase_key, process_due_parties, process_phase, save_order
from .models import Party, PartyOrder, PartyParticipant, PhaseRecord
from .party_service import join_party, open_registration, start_party
from .test_game_service import clone_test_game, create_test_game, expire_test_deadline, fill_test_seats, reset_test_game, surrender_test_nation
from .test_parties import fixture_draft, fixture_setup


class GameplayTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model()
        self.admin = users.objects.create_user("spilladmin", is_staff=True)
        self.alice = users.objects.create_user("spiller-a")
        self.bob = users.objects.create_user("spiller-b")
        self.outsider = users.objects.create_user("utenfor")
        self.source, self.setup = fixture_setup(self.admin, region_count=4, nation_count=2)
        self.party = create_test_game(self.admin, self.setup)
        fill_test_seats(self.party.id, self.admin)
        self.party = start_party(self.party.id, self.admin)

    def order(self, nation="country0", source="r0", target="r2", kind="move"):
        return save_order(self.party.id, self.admin, nation, {"kind": kind, "from": source, "to": target},
            phase_key(self.party), test_admin=True)

    def test_real_engine_orders_advance_then_worker_handles_expired_phase(self):
        # r0-r2 is not adjacent and is rejected before it can be saved.
        with self.assertRaisesMessage(ValueError, "GoDip"):
            self.order()
        self.order(nation="country1", source="r1", target="r2")
        self.assertEqual(PartyOrder.objects.count(), 1)
        before = deepcopy(self.party.map_snapshot)
        self.assertTrue(process_phase(self.party.id, force=True, test_admin=self.admin, expected_phase=phase_key(self.party)))
        self.party.refresh_from_db()
        self.assertEqual(self.party.position_data["units"]["r2"]["nation"], "country1")
        self.assertEqual(self.party.territories["r2"], "country1")
        self.assertEqual(self.party.movement_count, 1)
        self.assertEqual(self.party.position_data["phase"], {"year": 1901, "season": "Fall", "type": "Movement"})
        self.assertEqual(self.party.phase_history.count(), 2)
        self.assertTrue(self.party.phase_history.last().after["processing"]["skipped"])
        expire_test_deadline(self.party.id, self.admin)
        self.assertEqual(process_due_parties()["processed"], 1)
        self.party.refresh_from_db()
        self.assertEqual(self.party.position_data["phase"], {"year": 1901, "season": "Fall", "type": "Adjustment"})
        self.assertEqual(self.party.movement_count, 2)
        self.assertEqual(self.party.map_snapshot, before)
        self.assertEqual(PhaseRecord.objects.count(), 4)

    def test_orders_keep_one_per_province_and_stale_or_expired_requests_do_not_overwrite(self):
        self.order(source="r0", target="r1")
        self.order(source="r0", target="r0", kind="hold")
        self.assertEqual(PartyOrder.objects.count(), 1)
        self.assertEqual(PartyOrder.objects.get().order["kind"], "hold")
        with self.assertRaisesMessage(PermissionError, "egen"):
            self.order(nation="country0", source="r1", target="r2")
        key = phase_key(self.party)
        expire_test_deadline(self.party.id, self.admin)
        with self.assertRaisesMessage(ValueError, "fristen"):
            delete_order(self.party.id, self.admin, "country0", "r0", key, test_admin=True)
        with self.assertRaisesMessage(ValueError, "utløpt"):
            self.order(source="r0", target="r1")
        process_phase(self.party.id, force=True, test_admin=self.admin)
        with self.assertRaisesMessage(ValueError, "Fasen er endret"):
            self.order(source="r0", target="r1")
        self.assertEqual(PartyOrder.objects.count(), 1)

    def test_admin_test_operations_are_forbidden_on_ordinary_parties(self):
        ordinary = open_registration(fixture_draft(self.admin, self.source, self.setup).id, self.admin)
        self.client.force_login(self.alice)
        for url in [reverse("test_games"), reverse("test_game", kwargs={"party_id": self.party.id})]:
            self.assertEqual(self.client.get(url).status_code, 403)
            self.assertEqual(self.client.post(url, {"action": "fill"}).status_code, 403)
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("test_game", kwargs={"party_id": ordinary.id})).status_code, 404)
        self.assertEqual(self.client.get(reverse("party_play", kwargs={"party_id": self.party.id})).status_code, 404)
        with self.assertRaises(PermissionError):
            process_phase(ordinary.id, test_admin=self.admin, force=True)
        with self.assertRaises(PermissionError):
            reset_test_game(ordinary.id, self.admin, confirmed=True)

    def test_organizer_and_other_players_cannot_read_or_replace_secret_orders(self):
        ordinary = open_registration(fixture_draft(self.admin, self.source, self.setup).id, self.admin)
        join_party(ordinary.id, self.alice, nation="country0")
        join_party(ordinary.id, self.bob, nation="country1")
        ordinary = start_party(ordinary.id, self.admin)
        save_order(ordinary.id, self.alice, "country0", {"kind": "move", "from": "r0", "to": "r1"}, phase_key(ordinary))
        url = reverse("party_play", kwargs={"party_id": ordinary.id})
        for user in [self.admin, self.bob]:
            self.client.force_login(user)
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context["orders"], [])
        self.client.force_login(self.alice)
        self.assertEqual(len(self.client.get(url).context["orders"]), 1)
        with self.assertRaises(PermissionError):
            save_order(ordinary.id, self.bob, "country0", {"kind": "hold", "from": "r0"}, phase_key(ordinary))
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(url).status_code, 403)
        self.assertEqual(self.client.post(url, {"action": "save"}).status_code, 403)

    def test_reset_requires_confirmation_and_restores_frozen_start_data(self):
        original = deepcopy(self.party.test_initial_state.snapshot)
        self.order(nation="country1", source="r1", target="r2")
        process_phase(self.party.id, force=True, test_admin=self.admin)
        with self.assertRaisesMessage(ValueError, "Bekreft"):
            reset_test_game(self.party.id, self.admin)
        reset_test_game(self.party.id, self.admin, confirmed=True)
        self.party.refresh_from_db()
        self.assertEqual(self.party.status, "waiting")
        self.assertFalse(self.party.position_data)
        self.assertFalse(self.party.phase_orders.exists())
        self.assertFalse(self.party.phase_history.exists())
        self.assertFalse(self.party.test_seats.exists())
        for field, value in original.items():
            self.assertEqual(getattr(self.party, field), value)
        self.setup.refresh_from_db()
        self.assertEqual(self.setup.setup_data["units"][1]["region"], "r1")

    def test_finished_victory_stops_subsequent_deadline_processing(self):
        self.party.rules["victory"] = {"territories": 2}
        self.party.save(update_fields=["rules"])
        self.order(nation="country1", source="r1", target="r2")
        process_phase(self.party.id, force=True, test_admin=self.admin)
        self.party.refresh_from_db()
        # No unit was dislodged: the empty retreat is processed immediately,
        # then the territory victory is checked at its normal timing point.
        self.assertEqual(self.party.status, "finished")
        self.assertEqual(self.party.result["winners"], ["country1"])
        self.assertFalse(process_phase(self.party.id, force=True, test_admin=self.admin))
        self.assertEqual(process_due_parties()["processed"], 0)
        self.assertEqual(self.party.phase_history.count(), 2)

    def test_sc_victory_waits_for_autumn_and_territories_remain_owned_after_departure(self):
        self.party.rules["victory"] = {"sc": 2}
        self.party.save(update_fields=["rules"])
        self.order(nation="country1", source="r1", target="r2")
        process_phase(self.party.id, force=True, test_admin=self.admin)
        self.party.refresh_from_db()
        self.assertEqual(self.party.status, "running")
        self.assertEqual(self.party.position_data["supply_centers"]["r2"], "Neutral")
        self.order(nation="country1", source="r2", target="r3")
        process_phase(self.party.id, force=True, test_admin=self.admin)
        self.party.refresh_from_db()
        self.assertEqual(self.party.territories["r2"], "country1")
        self.assertEqual(self.party.status, "finished")
        self.assertEqual(self.party.result["winners"], ["country1"])
        self.assertEqual(self.party.position_data["supply_centers"]["r3"], "country1")
        self.assertEqual(self.party.position_data["supply_centers"]["r2"], "Neutral")
        self.assertEqual(self.party.movement_count, 2)

    def test_empty_position_never_restores_preplaced_starting_units(self):
        self.party.position_data["units"] = {}
        self.party.save(update_fields=["position_data"])
        self.assertTrue(self.party.setup_rules["units"])
        self.assertTrue(process_phase(self.party.id, force=True, test_admin=self.admin))
        self.party.refresh_from_db()
        self.assertEqual(self.party.position_data["units"], {})

    def test_explicit_test_surrender_clears_orders_and_uses_same_victory(self):
        self.order(nation="country1", source="r1", target="r2")
        self.party.rules["victory"] = {"surrender": True}
        self.party.save(update_fields=["rules"])
        with self.assertRaisesMessage(ValueError, "Bekreft"):
            surrender_test_nation(self.party.id, self.admin, "country1")
        surrender_test_nation(self.party.id, self.admin, "country1", confirmed=True)
        self.assertFalse(self.party.phase_orders.exists())
        self.party.refresh_from_db()
        self.assertEqual(self.party.status, "finished")
        self.assertEqual(self.party.result["winners"], ["country0"])

    def test_test_games_do_not_appear_in_normal_menus_or_lobby(self):
        self.client.force_login(self.admin)
        for name in ("party_find", "party_mine"):
            response = self.client.get(reverse(name), follow=True)
            self.assertNotContains(response, str(self.party.id))
        self.assertEqual(self.client.get(reverse("party_lobby", kwargs={"party_id": self.party.id})).status_code, 404)
        self.assertContains(self.client.get(reverse("test_game", kwargs={"party_id": self.party.id})), "TESTPARTI")

    def test_start_choice_in_cloned_test_game_preserves_source_and_initial_deadline(self):
        normal = open_registration(fixture_draft(self.admin, self.source, self.setup).id, self.admin)
        from .party_rules import default_rules
        normal.rules = default_rules(normal.map_snapshot, normal.setup_snapshot)
        normal.rules["start_units"]["mode"] = "players"
        normal.save(update_fields=["rules"])
        original = deepcopy((normal.map_snapshot, normal.setup_snapshot, normal.rules))
        test = clone_test_game(self.admin, normal)
        fill_test_seats(test.id, self.admin)
        test = start_party(test.id, self.admin)
        self.assertEqual(test.position_data["phase"]["type"], "StartUnits")
        self.assertFalse(test.position_data["units"])
        self.assertTrue(process_phase(test.id, test_admin=self.admin, force=True))
        test.refresh_from_db()
        self.assertEqual(test.position_data["phase"]["type"], "Movement")
        self.assertEqual(len(test.position_data["units"]), 2)
        self.assertEqual(test.movement_count, 0)
        normal.refresh_from_db()
        self.assertEqual((normal.map_snapshot, normal.setup_snapshot, normal.rules), original)


class PhaseRaceTests(TransactionTestCase):
    def test_two_workers_resolve_the_same_expired_phase_only_once(self):
        user = get_user_model().objects.create_user("race-admin", is_staff=True)
        _, setup = fixture_setup(user, region_count=4, nation_count=2)
        party = create_test_game(user, setup)
        fill_test_seats(party.id, user)
        party = start_party(party.id, user)
        expire_test_deadline(party.id, user)
        def worker():
            close_old_connections()
            try:
                return process_phase(party.id)
            except OperationalError:
                return False
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: worker(), range(2)))
        self.assertEqual(sum(outcomes), 1)
        self.assertEqual(PhaseRecord.objects.filter(party=party).count(), 2)
        party.refresh_from_db()
        self.assertEqual(party.movement_count, 1)

    def test_administrator_and_worker_share_same_phase_lock_and_history_guard(self):
        user = get_user_model().objects.create_user("race-mixed-admin", is_staff=True)
        _, setup = fixture_setup(user, region_count=4, nation_count=2)
        party = create_test_game(user, setup)
        fill_test_seats(party.id, user)
        party = start_party(party.id, user)
        key = phase_key(party)
        expire_test_deadline(party.id, user)
        def worker(force):
            close_old_connections()
            try:
                return process_phase(party.pk, force=force, test_admin=user if force else None, expected_phase=key)
            except OperationalError:
                return False
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(worker, (False, True)))
        self.assertEqual(sum(outcomes), 1)
        party.refresh_from_db()
        self.assertEqual(party.movement_count, 1)
        self.assertEqual(party.phase_history.count(), 2)
        self.assertEqual(party.phase_history.filter(phase_key=key).count(), 1)
