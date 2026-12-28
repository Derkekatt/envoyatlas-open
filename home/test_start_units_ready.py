"""Empty reusable unit lists remain usable by the player-choice start flow."""
from copy import deepcopy

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse

from .testing_helpers import VerifiedAdminClient
from .gameplay import phase_key, process_phase
from .models import Party
from .party_service import start_party, submit_start_units
from .setup_service import export_setup, setup_issues
from .test_game_service import create_test_game, fill_test_seats, reset_test_game
from .test_parties import fixture_draft, fixture_setup


class DeferredStartUnitTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        self.admin = get_user_model().objects.create_user("deferred-start-admin", is_staff=True)
        self.board, self.setup = fixture_setup(self.admin, region_count=16, nation_count=8)
        for i, nation in enumerate(self.setup.setup_data["nations"]):
            nation["name"] = ["Norge", "England", "Rusland", "tyrkia", "Spania", "italia", "Frkankriket", "tyskalnd"][i]
            for field in ("territories", "homes", "supply_centers"):
                self.setup.setup_data[field][f"r{i + 8}"] = nation["id"]
        self.setup.setup_data["units"] = []
        self.setup.save()
        self.client.force_login(self.admin)

    def test_actual_test_page_accepts_eight_countries_without_preplaced_units_and_resolves_choices(self):
        original = deepcopy((self.board.map_data, self.board.geometry_data, self.setup.setup_data, self.setup.map_rules))
        response = self.client.post(reverse("test_games"), {"setup": self.setup.pk, "name": "Eight deferred countries"})
        self.assertEqual(response.status_code, 302, response.content)
        party = Party.objects.get(is_test=True)
        self.assertEqual(party.rules["start_units"]["mode"], "players")
        self.assertEqual(party.setup_snapshot["units"], [])
        self.assertEqual(party.setup_rules["units"], [])
        self.assertEqual(party.test_initial_state.snapshot["rules"]["start_units"]["mode"], "players")
        self.assertEqual({config["count"] for config in party.rules["start_units"]["nations"].values()}, {2})
        fill_test_seats(party.pk, self.admin)
        party = start_party(party.pk, self.admin)
        self.assertEqual(party.position_data["phase"]["type"], "StartUnits")
        self.assertEqual(party.position_data["units"], {})
        config = party.rules["start_units"]["nations"]["country0"]
        units = [{"region": place, "type": "Army"} for place in config["allowed"]]
        submit_start_units(party.pk, self.admin, "country0", units, allow_test_admin=True)
        party.refresh_from_db()
        self.assertEqual(party.start_selections["country0"][0]["type"], "Army")
        self.assertTrue(process_phase(party.pk, now=party.phase_deadline, expected_phase=phase_key(party)))
        party.refresh_from_db()
        self.assertEqual(party.position_data["phase"], {"year": 1901, "season": "Spring", "type": "Movement"})
        self.assertEqual(len(party.position_data["units"]), 16)
        self.assertEqual(party.movement_count, 0)
        self.board.refresh_from_db(); self.setup.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data, self.setup.setup_data, self.setup.map_rules), original)
        reset_test_game(party.pk, self.admin, confirmed=True)
        party.refresh_from_db()
        self.assertEqual(party.rules["start_units"]["mode"], "players")
        self.assertEqual(party.setup_snapshot["units"], [])

    def test_invalid_start_places_are_rejected_before_any_test_copy_is_created(self):
        for field in ("homes", "supply_centers"):
            data = deepcopy(self.setup.setup_data)
            data[field] = {place: owner for place, owner in data[field].items() if owner != "country0"}
            self.setup.setup_data = data
            with self.subTest(field=field), self.assertRaisesMessage(ValueError, "Norge"):
                create_test_game(self.admin, self.setup)
            self.assertFalse(Party.objects.exists())
            self.setup.refresh_from_db()
        # Homes and centers both exist, but neither home is owned at start.
        for place in ("r0", "r8"):
            self.setup.setup_data["supply_centers"][place] = "country1"
        self.setup.setup_data["supply_centers"]["r15"] = "country0"
        with self.assertRaisesMessage(ValueError, "Norge mangler startsteder"):
            create_test_game(self.admin, self.setup)
        self.assertFalse(Party.objects.exists())

    def test_finished_units_are_preserved_and_partial_units_are_not_silently_replaced(self):
        units = [{"region": f"r{i}", "nation": f"country{i}", "type": "Army"} for i in range(8)]
        self.setup.setup_data["units"] = deepcopy(units)
        party = create_test_game(self.admin, self.setup)
        self.assertEqual(party.rules["start_units"]["mode"], "setup")
        self.assertEqual(party.setup_snapshot["units"], units)
        self.setup.setup_data["units"] = units[:1]
        with self.assertRaisesMessage(ValueError, "England mangler startenhet"):
            create_test_game(self.admin, self.setup)
        self.assertEqual(Party.objects.count(), 1)

    def test_explicit_finished_unit_mode_and_raw_export_still_require_real_units(self):
        with self.assertRaisesMessage(ValueError, "Norge mangler startenhet"):
            create_test_game(self.admin, self.setup, start_units_mode="setup")
        with self.assertRaisesMessage(ValueError, "Norge mangler startenhet"):
            export_setup(self.setup)
        self.assertFalse(Party.objects.exists())
        self.assertEqual(setup_issues(self.setup.setup_data, self.setup.map_rules, require_units=False), [])
        self.assertTrue(setup_issues(self.setup.setup_data, self.setup.map_rules))

    def test_editor_save_and_reload_distinguish_player_readiness_from_finished_unit_export(self):
        editor = reverse("setup_editor", kwargs={"setup_id": self.setup.pk})
        page = self.client.get(editor)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["issues"], [])
        self.assertTrue(page.context["export_issues"])
        self.assertEqual(page.context["start_units_mode"], "players")
        self.assertNotContains(page, "Norge mangler startenhet")
        response = self.client.post(reverse("setup_save", kwargs={"setup_id": self.setup.pk}),
            {"revision": self.setup.revision, "name": "Saved deferred setup", "setup_data": self.setup.setup_data},
            content_type="application/json")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["issues"], [])
        self.assertTrue(response.json()["export_issues"])
        self.assertEqual(self.client.get(editor).context["issues"], [])

    def test_wizard_setup_list_explains_deferred_units_without_false_missing_errors(self):
        draft = fixture_draft(self.admin, self.board, self.setup, start_units_mode="players")
        response = self.client.get(reverse("party_wizard", kwargs={"draft_id": draft.pk}), {"step": 2})
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Norge mangler startenhet")
        self.assertContains(response, "Uten forhåndsplasserte enheter")
        self.assertTrue(response.context["setups"][0].catalog_ready)
