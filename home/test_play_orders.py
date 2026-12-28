"""Guided JSON orders reach the real engine, including foreign support/coasts."""
from copy import deepcopy
from datetime import timedelta
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone
from shapely.geometry import box

from .testing_helpers import VerifiedAdminClient
from .coast_names import snapshot_coast_metadata
from .connections import map_connection_context, set_region_coasts
from .gameplay import phase_key, process_phase
from .godip_export import export_map
from .models import PartyOrder
from .party_service import join_party, start_party
from .test_game_service import create_test_game, fill_test_seats
from .test_godip_export import topology_from_shapes


def split_coast_fixture():
    """Two coasts, plus a real supported sea attack with one legal retreat."""
    shapes = {"port": box(10, 10, 20, 20), "west": box(0, 10, 10, 20), "east": box(20, 10, 30, 20),
              "north_sea": box(0, 20, 20, 30), "attacker_sea": box(20, 20, 30, 30),
              "support_sea": box(0, 30, 30, 40), "south_sea": box(0, 0, 30, 10)}
    geometry = topology_from_shapes(shapes, 30, 40)
    board = {"schema_version": 1, "id": "3play-coasts", "version": 1, "connections": [],
             "regions": [{"id": place, "name": place, "terrain": "sea" if place.endswith("sea") else "coast" if place == "port" else "land",
                          "supply_center": place in {"port", "east", "west"}} for place in shapes]}
    port = next(row for row in map_connection_context(board, geometry)["regions"] if row["id"] == "port")
    assignments = {part["id"]: "north" if "north_sea" in part["sea_ids"] else "south" for part in port["coast_components"]}
    board = set_region_coasts(board, geometry, "port", ["north", "south"], assignments,
                              names={"north": "Nordkysten", "south": "Sørkysten"})
    return export_map(board, geometry), snapshot_coast_metadata(board, geometry)


class GuidedOrderIntegrationTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model()
        self.admin = users.objects.create_user("guided-admin", is_staff=True)
        self.alice = users.objects.create_user("guided-red")
        self.bob = users.objects.create_user("guided-blue")
        self.other = users.objects.create_user("guided-outsider")

    def game(self, board, geometry, units, *, homes=None, centers=None, players=False, ordinary=False):
        homes = homes or {"a": "red", "c": "blue"}
        centers = centers or homes
        data = {"schema_version": 1, "nations": [{"id": "red", "name": "Rød", "color": "#bb2222"},
                  {"id": "blue", "name": "Blå", "color": "#2244bb"}],
                "territories": deepcopy(centers), "homes": deepcopy(homes), "supply_centers": deepcopy(centers),
                "units": deepcopy(units)}
        setup = SimpleNamespace(id="play-integration-setup", setup_data=data, map_rules=board,
                                map_geometry=geometry, map_name="Prøvekart", name="Prøveoppsett")
        party = create_test_game(self.admin, setup)
        party.rules["victory"] = {"movement_limit": 100}
        party.rules["start_units"]["mode"] = "players" if players else "setup"
        party.save(update_fields=["rules"])
        if ordinary:
            party.is_test = False
            party.save(update_fields=["is_test"])
            join_party(party.pk, self.alice, nation="red")
            join_party(party.pk, self.bob, nation="blue")
        else:
            fill_test_seats(party.pk, self.admin)
        party = start_party(party.pk, self.admin)
        self.client.force_login(self.alice if ordinary else self.admin)
        return party

    def urls(self, party):
        return (reverse("test_play_data" if party.is_test else "play_data", kwargs={"party_id": party.pk}),
                reverse("test_play_action" if party.is_test else "play_action", kwargs={"party_id": party.pk}))

    def get(self, party, nation="red", **query):
        return self.client.get(self.urls(party)[0], {"nation": nation, **query})

    def options(self, party, nation="red", **query):
        response = self.get(party, nation, options=1, **query)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()

    def post(self, party, nation="red", action="save", **body):
        return self.client.post(self.urls(party)[1], {"action": action, "nation": nation, "phase_key": phase_key(party), **body},
                                content_type="application/json")

    def save(self, party, nation="red", **order):
        response = self.post(party, nation, order=order)
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["data"]

    def advance(self, party):
        self.assertTrue(process_phase(party.pk, now=party.phase_deadline))
        party.refresh_from_db()

    def convoy_game(self, *, ordinary=False):
        shapes = {"a": box(0, 0, 10, 10), "c": box(20, 0, 30, 10), "s": box(10, 0, 20, 10)}
        geometry = topology_from_shapes(shapes, 30, 10)
        board = {"schema_version": 1, "id": "play-convoy", "version": 1,
                 "regions": [{"id": place, "name": place, "terrain": "sea" if place == "s" else "coast", "supply_center": place != "s"}
                             for place in shapes],
                 "connections": [{"from": "a", "to": "s", "modes": ["fleet"]}, {"from": "c", "to": "s", "modes": ["fleet"]}]}
        units = [{"region": "a", "nation": "red", "type": "Army"}, {"region": "s", "nation": "blue", "type": "Fleet"}]
        return self.game(board, geometry, units, ordinary=ordinary)

    def coast_game(self, *, players=False, retreat_attack=False):
        board, geometry = split_coast_fixture()
        units = [{"region": "port/north" if players else "north_sea", "nation": "red", "type": "Fleet"},
                 {"region": "east", "nation": "blue", "type": "Army"}]
        if retreat_attack:
            units.extend([{"region": "attacker_sea", "nation": "blue", "type": "Fleet"},
                          {"region": "support_sea", "nation": "blue", "type": "Fleet"}])
        return self.game(board, geometry, units, homes={"port": "red", "east": "blue"}, players=players)

    def test_convoy_guidance_with_foreign_fleet_and_real_simultaneous_resolution(self):
        party = self.convoy_game(ordinary=True)
        # No permanent army edge crosses the sea. An available convoy path is
        # a possible order, not a promise about another country's hidden order.
        self.assertEqual(self.options(party, **{"from": "a", "kind": "move"})["targets"], [])
        self.assertEqual(self.options(party, **{"from": "a", "kind": "move_via_convoy"})["targets"], ["c"])
        self.save(party, kind="move_via_convoy", **{"from": "a", "to": "c"})
        self.client.force_login(self.bob)
        select = self.options(party, "blue", **{"from": "s", "kind": "convoy"})
        self.assertEqual(select["stage"], "unit")
        self.assertEqual(select["units"], ["a"])
        target = self.options(party, "blue", **{"from": "s", "kind": "convoy", "supported_from": "a"})
        self.assertEqual(target["targets"], ["c"])
        self.assertEqual(self.get(party, "blue").json()["orders"], [])
        result = self.save(party, "blue", kind="convoy", **{"from": "s", "supported_from": "a", "to": "c"})
        self.assertEqual(len(result["orders"]), 1)
        self.assertIn("konvoierer hæren fra a til c", result["orders"][0]["text"])
        key = phase_key(party)
        self.advance(party)
        self.assertEqual(party.position_data["units"]["c"]["nation"], "red")
        record = party.phase_history.get(phase_key=key)
        self.assertEqual(record.after["resolutions"]["a"], "OK")
        self.assertEqual(record.after["resolutions"]["s"], "OK")
        before = self.get(party, "blue", record=record.pk, stage="before").json()
        after = self.get(party, "blue", record=record.pk, stage="after").json()
        self.assertEqual(len(before["orders"]), 2)  # Public only after processing.
        self.assertTrue(any(unit["location"] == "a" for unit in before["units"]))
        self.assertTrue(any(unit["location"] == "c" for unit in after["units"]))
        self.assertFalse(after["phase"]["can_edit"])

    def test_convoy_order_may_be_saved_but_missing_fleet_order_prevents_crossing(self):
        party = self.convoy_game()
        self.save(party, kind="move_via_convoy", **{"from": "a", "to": "c"})
        key = phase_key(party)
        self.advance(party)
        self.assertIn("a", party.position_data["units"])
        outcome = party.phase_history.get(phase_key=key).after["resolutions"]["a"]
        self.assertNotEqual(outcome, "OK")
        viewed = self.get(party, record=party.phase_history.get(phase_key=key).pk).json()
        self.assertTrue(any("konvoi" in item["text"].lower() for item in viewed["history_view"]["outcomes"]))

    def test_foreign_support_move_guides_both_choices_without_exposing_secret_order(self):
        shapes = {"a": box(0, 0, 10, 10), "b": box(10, 0, 20, 10), "d": box(10, 10, 20, 20)}
        geometry = topology_from_shapes(shapes, 20, 20)
        board = {"schema_version": 1, "id": "foreign-support", "version": 1,
                 "regions": [{"id": place, "name": place, "terrain": "land", "supply_center": place in {"a", "d"}} for place in shapes],
                 "connections": [{"from": "a", "to": "b", "modes": ["army"]}, {"from": "d", "to": "b", "modes": ["army"]}]}
        party = self.game(board, geometry, [{"region": "d", "nation": "red", "type": "Army"},
                          {"region": "a", "nation": "blue", "type": "Army"}], homes={"d": "red", "a": "blue"}, ordinary=True)
        self.client.force_login(self.bob)
        self.save(party, "blue", kind="hold", **{"from": "a"})
        self.client.force_login(self.alice)
        first = self.options(party, **{"from": "d", "kind": "support_move"})
        self.assertEqual(first["units"], ["a"])
        second = self.options(party, **{"from": "d", "kind": "support_move", "supported_from": "a"})
        self.assertEqual(second["targets"], ["b"])
        self.assertFalse(self.get(party).json()["orders"])
        result = self.save(party, kind="support_move", **{"from": "d", "supported_from": "a", "to": "b"})
        self.assertIn("støtter flytting fra a til b", result["orders"][0]["text"])
        self.client.force_login(self.bob)
        self.save(party, "blue", kind="move", **{"from": "a", "to": "b"})
        self.advance(party)
        self.assertEqual(party.position_data["units"]["b"]["nation"], "blue")

    def test_fleet_movement_options_and_api_preserve_exact_named_coast(self):
        party = self.coast_game()
        before = deepcopy((party.map_snapshot, party.geometry_snapshot))
        targets = self.options(party, **{"from": "north_sea", "kind": "move"})["targets"]
        self.assertIn("port/north", targets)
        self.assertNotIn("port/south", targets)
        self.assertNotIn("port", targets)
        self.assertEqual(self.post(party, order={"kind": "move", "from": "north_sea", "to": "port/south"}).status_code, 400)
        self.assertEqual(self.post(party, order={"kind": "move", "from": "north_sea", "to": "port"}).status_code, 400)
        self.save(party, kind="move", **{"from": "north_sea", "to": "port/north"})
        self.assertEqual(self.get(party).json()["orders"][0]["order"]["to"], "port/north")
        self.advance(party)
        viewed = self.get(party).json()
        unit = next(unit for unit in viewed["units"] if unit["nation"] == "red")
        anchor = next(place for place in viewed["locations"] if place["id"] == "port/north")
        self.assertEqual(unit["location"], "port/north")
        self.assertEqual((unit["x"], unit["y"]), (anchor["x"], anchor["y"]))
        self.assertNotIn("south_sea", self.options(party, **{"from": "port/north", "kind": "move"})["targets"])
        self.assertEqual((party.map_snapshot, party.geometry_snapshot), before)

    def test_supported_sea_attack_requires_retreat_to_correct_coast(self):
        party = self.coast_game(retreat_attack=True)
        self.save(party, "blue", kind="move", **{"from": "attacker_sea", "to": "north_sea"})
        self.save(party, "blue", kind="support_move", **{"from": "support_sea", "supported_from": "attacker_sea", "to": "north_sea"})
        self.advance(party)
        self.assertEqual(party.position_data["phase"]["type"], "Retreat")
        targets = self.options(party, **{"from": "north_sea", "kind": "retreat"})["targets"]
        self.assertIn("port/north", targets)
        self.assertNotIn("port/south", targets)
        self.assertNotIn("attacker_sea", targets)
        self.assertEqual(self.post(party, order={"kind": "retreat", "from": "north_sea", "to": "port/south"}).status_code, 400)
        self.save(party, kind="retreat", **{"from": "north_sea", "to": "port/north"})
        self.advance(party)
        self.assertEqual(party.position_data["units"]["port/north"]["type"], "Fleet")
        self.assertFalse(party.position_data.get("dislodged"))

    def test_build_options_select_coast_and_same_province_replaces_existing_build(self):
        party = self.coast_game()
        party.position_data["phase"] = {"year": 1901, "season": "Fall", "type": "Adjustment"}
        party.position_data["units"].pop("north_sea")
        party.phase_meta = {}
        party.save(update_fields=["position_data", "phase_meta"])
        fleet = self.options(party, **{"from": "port", "kind": "build", "unit_type": "Fleet"})
        self.assertEqual(set(fleet["targets"]), {"port/north", "port/south"})
        army = self.options(party, **{"from": "port", "kind": "build", "unit_type": "Army"})
        self.assertEqual(army["targets"], ["port"])
        self.assertEqual(self.post(party, order={"kind": "build", "from": "port", "unit_type": "Fleet"}).status_code, 400)
        self.save(party, kind="build", **{"from": "port/north", "unit_type": "Fleet"})
        self.save(party, kind="build", **{"from": "port/south", "unit_type": "Fleet"})
        self.assertEqual(party.phase_orders.count(), 1)
        self.assertEqual(party.phase_orders.get().province, "port")
        self.advance(party)
        self.assertIn("port/south", party.position_data["units"])
        self.assertNotIn("port/north", party.position_data["units"])

    def test_start_units_api_named_coast_confirm_reload_readiness_and_history(self):
        party = self.coast_game(players=True)
        viewed = self.get(party).json()
        choices = viewed["start"]["rows"][0]["choices"]
        self.assertEqual({item["value"] for item in choices}, {"Army|port", "Fleet|port/north", "Fleet|port/south"})
        self.assertEqual(self.post(party, action="start_units", units=[{"region": "port", "type": "Fleet"}]).status_code, 400)
        units = [{"region": "port/south", "type": "Fleet"}]
        response = self.post(party, action="start_units", units=units)
        self.assertEqual(response.status_code, 200, response.content)
        selection = self.get(party).json()["start"]["selection"]
        self.assertEqual(selection[0]["region"], "port/south")
        self.assertEqual(self.post(party, action="ready", ready=True).status_code, 200)
        self.advance(party)  # Blue's missing start choice defaults to Army.
        self.assertEqual(party.movement_count, 0)
        self.assertIn("port/south", party.position_data["units"])
        record = party.phase_history.get()
        data = self.get(party, record=record.pk, stage="after")
        self.assertEqual(data.status_code, 200, data.content)
        orders = data.json()["orders"]
        self.assertTrue(any(row["order"].get("from") == "port/south" and row["order"].get("unit_type") == "Fleet" for row in orders))
        self.assertTrue(any("Sørkysten" in row["text"] for row in orders))
        self.assertFalse(data.json()["phase"]["can_edit"])
        legacy_page = self.client.get(reverse("test_game", kwargs={"party_id": party.pk}))
        self.assertEqual(legacy_page.status_code, 200)

    def test_options_and_actions_never_allow_test_rights_to_leak_to_regular_users(self):
        party = self.coast_game()
        self.client.force_login(self.alice)
        self.assertEqual(self.get(party).status_code, 403)
        self.assertEqual(self.get(party, options=1, **{"from": "north_sea", "kind": "move"}).status_code, 403)
        self.assertEqual(self.post(party, order={"kind": "hold", "from": "north_sea"}).status_code, 403)
        self.assertFalse(PartyOrder.objects.filter(party=party).exists())
        self.client.force_login(self.admin)
        self.assertEqual(self.get(party, "unknown").status_code, 403)
        self.assertEqual(self.get(party, record="not-an-id").status_code, 400)
        self.assertEqual(self.get(party, stage="something").status_code, 400)
