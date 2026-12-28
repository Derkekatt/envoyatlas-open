"""A region that becomes sea loses the fleet coasts it got while it was coastal.

Found on 14 December 2026: two seas in a map on the PC showed coast markers,
because step 4 had given them «kyst1» and «kyst2» before they became sea.
"""
from copy import deepcopy

from django.contrib.auth import get_user_model
from django.urls import reverse

from .connections import recompute_connections
from .map_validation import coast_preparation_signature
from .models import MapTemplate
from .terrain import recompute_terrain, stale_sea_coasts
from .test_connections import split_port
from .test_godip_export import topology_from_shapes
from .testing_helpers import NorwegianTestCase as TestCase


def by_id(data):
    return {region["id"]: region for region in data["regions"]}


def conflict_codes(data, region_id):
    return {item["code"] for item in data.get("connection_state", {}).get("conflicts", []) if item.get("region_id") == region_id}


class SeaCoastTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("sea-coast-author")
        self.client.force_login(self.owner)
        shapes, data, _ = split_port()
        self.geometry = topology_from_shapes(shapes, width=30, height=30)
        self.board = MapTemplate.objects.create(owner=self.owner, name="Sea coast fixture", map_data=data,
            geometry_data=self.geometry, editor_state={"step": 4, "import_accepted": True})

    def save(self, changes=(), step=4):
        self.board.refresh_from_db()
        return self.client.post(reverse("wizard_save", kwargs={"map_id": self.board.id}), {
            "revision": self.board.map_data["version"], "step": step, "selected_region_id": "port",
            "changes": list(changes), "ui": {}}, content_type="application/json")

    def port(self):
        self.board.refresh_from_db()
        return by_id(self.board.map_data)["port"]

    def prepare(self):
        # Step 4 gives the coastal port two fleet coasts by itself.
        self.assertEqual(self.save().status_code, 200)
        self.assertEqual(self.port()["coasts"], ["kyst1", "kyst2"])
        self.assertIn("port", self.board.map_data["connection_state"]["coast_assignments"])

    def assert_plain_sea(self, response=None):
        port = self.port()
        self.assertEqual(port["terrain"], "sea")
        self.assertNotIn("coasts", port)
        self.assertNotIn("coast_names", port)
        state = self.board.map_data["connection_state"]
        self.assertNotIn("port", state.get("coast_assignments", {}))
        self.assertNotIn("port", state.get("coast_groups", {}))
        self.assertEqual(conflict_codes(self.board.map_data, "port"), set())
        self.assertEqual(stale_sea_coasts(self.board.map_data), [])
        if response is not None:
            payload = response.json()
            self.assertEqual(next(item for item in payload["regions"] if item["id"] == "port")["coasts"], [])
            self.assertFalse(payload["coast_display"].get("port"))
            self.assertFalse(any(key.startswith("port/") for key in payload["unit_anchors"]))

    def test_changing_a_coastal_region_to_sea_removes_its_fleet_coasts(self):
        self.prepare()
        response = self.save([{"id": "port", "region_kind": "sea"}])
        self.assertEqual(response.status_code, 200, response.content)
        self.assert_plain_sea(response)

    def test_an_older_map_with_coasts_on_a_sea_is_repaired_by_the_next_save(self):
        self.prepare()
        # What the editor saved before this fix: the port became sea but kept
        # its coasts, which were drawn on the sea and blocked the map.
        data = deepcopy(self.board.map_data)
        by_id(data)["port"].update(terrain="sea", region_kind="sea", coast_names={"kyst1": "Nord", "kyst2": "Sør"})
        data = recompute_connections(data, self.geometry)
        self.assertIn("coasts_without_coastal_terrain", conflict_codes(data, "port"))
        self.assertEqual(stale_sea_coasts(data), ["port"])
        MapTemplate.objects.filter(pk=self.board.pk).update(map_data=data)
        version = data["version"]
        response = self.save()
        self.assertEqual(response.status_code, 200, response.content)
        self.assert_plain_sea(response)
        self.assertEqual(self.board.map_data["version"], version + 1)
        self.assertEqual(self.board.editor_state["coast_preparation"],
                         coast_preparation_signature(self.board.map_data, self.board.geometry_data))
        regions = by_id(self.board.map_data)
        self.assertEqual({regions["west"]["terrain"], regions["east"]["terrain"]}, {"coast"})

    def test_a_coastal_region_changed_back_from_sea_gets_coasts_proposed_again(self):
        self.prepare()
        self.assertEqual(self.save([{"id": "port", "region_kind": "sea"}]).status_code, 200)
        response = self.save([{"id": "port", "region_kind": "land"}])
        self.assertEqual(response.status_code, 200, response.content)
        port = self.port()
        self.assertEqual((port["terrain"], port["coasts"]), ("coast", ["kyst1", "kyst2"]))
        self.assertEqual(conflict_codes(self.board.map_data, "port"), set())

    def test_terrain_pass_keeps_coasts_on_land_and_leaves_its_input_alone(self):
        self.prepare()
        data = self.board.map_data
        kept = recompute_terrain(data, self.geometry)
        self.assertEqual(by_id(kept)["port"]["coasts"], ["kyst1", "kyst2"])
        self.assertEqual(kept["connection_state"]["coast_assignments"], data["connection_state"]["coast_assignments"])
        by_id(data)["port"].update(region_kind="sea", coast_override="inland")
        before = deepcopy(data)
        result = recompute_terrain(data, self.geometry)
        self.assertEqual(data, before)
        port = by_id(result)["port"]
        self.assertEqual((port["terrain"], port["coast_override"]), ("sea", "inland"))
        self.assertNotIn("coasts", port)
        self.assertNotIn("port", result["connection_state"]["coast_assignments"])
