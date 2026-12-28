"""Test previews use frozen setups before start and actual positions afterwards."""
from copy import deepcopy

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse

from .testing_helpers import VerifiedAdminClient
from .party_views import TERRAIN_FILLS
from .test_game_service import create_test_game
from .test_parties import fixture_setup


class TestGameDisplayTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        self.admin = get_user_model().objects.create_user("display-admin", is_staff=True)
        self.source, self.setup = fixture_setup(self.admin, region_count=3, nation_count=2)
        self.setup.setup_data["nations"][0].update(name="Nordlandet", color="#bd3548")
        self.setup.setup_data["nations"][1].update(name="Sørlandet", color="#276db8")
        self.setup.map_rules["regions"][0]["name"] = "Nordhavn"
        self.setup.save(update_fields=["setup_data", "map_rules"])
        self.party = create_test_game(self.admin, self.setup)
        self.source_before = deepcopy((self.source.map_data, self.source.geometry_data,
                                       self.setup.map_rules, self.setup.map_geometry, self.setup.setup_data))
        self.client.force_login(self.admin)
        self.url = reverse("test_game", kwargs={"party_id": self.party.pk})

    def assert_sources_unchanged(self):
        self.source.refresh_from_db()
        self.setup.refresh_from_db()
        self.assertEqual((self.source.map_data, self.source.geometry_data,
                          self.setup.map_rules, self.setup.map_geometry, self.setup.setup_data), self.source_before)

    def test_waiting_preview_shows_frozen_names_owners_centers_and_units(self):
        before = deepcopy((self.party.setup_snapshot, self.party.map_snapshot, self.party.geometry_snapshot))
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        regions = {region["id"]: region for region in response.context["preview"]["regions"]}
        self.assertEqual(regions["r0"]["name"], "Nordhavn")
        self.assertEqual(response.context["nations"][0]["name"], "Nordlandet")
        for region_id, color in (("r0", "#bd3548"), ("r1", "#276db8")):
            with self.subTest(region=region_id):
                self.assertEqual(regions[region_id]["fill"], color)
                self.assertEqual(regions[region_id]["sc_color"], color)
                self.assertEqual(regions[region_id]["unit_label"], "H")
                self.assertEqual(regions[region_id]["unit_color"], color)
        self.assertEqual(regions["r2"]["unit_label"], "")
        self.assertEqual(regions["r2"]["sc_color"], "#fff")
        self.party.refresh_from_db()
        self.assertFalse(self.party.position_data)
        self.assertFalse(self.party.territories)
        self.assertEqual((self.party.setup_snapshot, self.party.map_snapshot, self.party.geometry_snapshot), before)
        self.assert_sources_unchanged()

    def test_started_empty_position_never_reintroduces_setup_units_or_owners(self):
        for status in ("running", "finished"):
            with self.subTest(status=status):
                self.party.status = status
                self.party.position_data = {"phase": {"year": 1901, "season": "Spring", "type": "Movement"},
                                            "units": {}, "supply_centers": {}}
                self.party.territories = {}
                self.party.save(update_fields=["status", "position_data", "territories"])
                response = self.client.get(self.url)
                self.assertEqual(response.status_code, 200)
                for region in response.context["preview"]["regions"]:
                    self.assertEqual(region["unit_label"], "")
                    self.assertEqual(region["sc_color"], "#fff")
                    self.assertEqual(region["fill"], TERRAIN_FILLS["land"])
        self.assertTrue(self.party.setup_snapshot["units"])
        self.assert_sources_unchanged()

    def test_started_preview_uses_current_ownership_and_unit_locations(self):
        self.party.status = "running"
        self.party.position_data = {"phase": {"year": 1901, "season": "Spring", "type": "Movement"},
                                    "units": {"r2": {"nation": "country1", "type": "Army"}},
                                    "supply_centers": {"r0": "country1"}}
        self.party.territories = {"r0": "country1", "r2": "country1"}
        self.party.save(update_fields=["status", "position_data", "territories"])
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        regions = {region["id"]: region for region in response.context["preview"]["regions"]}
        self.assertEqual(regions["r0"]["fill"], "#276db8")
        self.assertEqual(regions["r0"]["sc_color"], "#276db8")
        self.assertEqual(regions["r0"]["unit_label"], "")
        self.assertEqual(regions["r1"]["unit_label"], "")
        self.assertEqual(regions["r2"]["unit_label"], "H")
        self.assertEqual(regions["r2"]["unit_color"], "#276db8")
        self.assert_sources_unchanged()
