"""Approval works without setup data and never mutates approved snapshots."""
from copy import deepcopy
import uuid

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely.geometry import box

from .models import MapTemplate, MapVersion, StartSetup
from .map_completion import completion_state
from .map_snapshots import snapshot_map
from .test_godip_export import topology_from_shapes


class MapCompletionTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("kartgodkjenner")
        self.other = get_user_model().objects.create_user("annen-konto")
        self.client.force_login(self.owner)
        self.board = MapTemplate.objects.create(id=uuid.UUID("3f030bd3-65f2-47b4-beba-67410e761284"), owner=self.owner,
            name="Mitt ferdige grunnkart", map_data={"schema_version": 1, "id": "3f030bd3-65f2-47b4-beba-67410e761284", "version": 1,
            "regions": [{"id": "a", "name": "Nord", "terrain": "land", "supply_center": False},
                        {"id": "b", "name": "Sør", "terrain": "land", "supply_center": False}], "connections": []},
            geometry_data=topology_from_shapes({"a": box(0, 0, 50, 100), "b": box(50, 0, 100, 100)}))
        self.url = reverse("map_complete", kwargs={"map_id": self.board.id})
        self.check = reverse("map_validation", kwargs={"map_id": self.board.id})

    def complete(self):
        self.board.refresh_from_db()
        return self.client.post(self.url, {"revision": self.board.map_data["version"]}, content_type="application/json")

    def test_readonly_validation_and_approval_require_no_countries_sc_or_units(self):
        before = deepcopy((self.board.map_data, self.board.geometry_data))
        checked = self.client.get(self.check)
        self.assertEqual(checked.status_code, 200, checked.content)
        self.assertTrue(checked.json()["report"]["valid"])
        self.board.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data), before)
        self.assertEqual(MapVersion.objects.count(), 0)
        response = self.complete()
        self.assertEqual(response.status_code, 200, response.content)
        self.assertTrue(response.json()["completed"])
        self.assertTrue(response.json()["completion"]["current"])
        self.assertEqual(StartSetup.objects.count(), 0)
        self.board.refresh_from_db()
        self.assertEqual(self.board.geometry_data, before[1])
        self.assertEqual(self.board.map_data["regions"], before[0]["regions"])
        self.assertEqual(self.board.map_data["geographic_neighbors"], {"a": ["b"], "b": ["a"]})
        self.assertEqual(len(MapVersion.objects.get().map_rules["connections"]), 1)
        page = self.client.get(reverse("map_editor", kwargs={"map_id": self.board.id}))
        self.assertTrue(page.context["completion_state"]["current"])
        self.assertContains(page, "Lag startoppsett")

    def test_same_revision_finish_is_idempotent_and_snapshot_is_immutable(self):
        self.assertEqual(self.complete().status_code, 200)
        approved = MapVersion.objects.get()
        self.assertEqual(self.complete().status_code, 200)
        self.assertEqual(MapVersion.objects.count(), 1)
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data["version"], approved.version)
        approved.name = "Prøver å overskrive"
        with self.assertRaisesMessage(ValueError, "kan ikke overskrives"):
            approved.save()

    def test_new_edit_is_draft_and_old_approval_remains_usable_for_setup(self):
        self.complete()
        approved = MapVersion.objects.get()
        rules = deepcopy(approved.map_rules)
        self.board.refresh_from_db()
        saved = self.client.post(reverse("wizard_save", kwargs={"map_id": self.board.id}),
            {"revision": self.board.map_data["version"], "step": 6, "selected_region_id": "a", "changes": [{"id": "a", "name": "Nytt utkastnavn"}], "ui": {}}, content_type="application/json")
        self.assertEqual(saved.status_code, 200, saved.content)
        self.board.refresh_from_db()
        self.assertFalse(completion_state(self.board)["current"])
        self.assertEqual(snapshot_map(self.board)["map_rules"], rules)
        selected = self.client.get(reverse("setup_create") + f"?map={self.board.id}&version={approved.version}")
        self.assertContains(selected, "ferdig versjon")
        created = self.client.post(reverse("setup_create"), {"map_id": f"{self.board.id}:{approved.version}", "name": "Oppsett på ferdig versjon"})
        self.assertEqual(created.status_code, 302, created.content)
        setup = StartSetup.objects.get()
        self.assertEqual(setup.map_rules, rules)
        self.assertEqual(self.complete().status_code, 200)
        self.assertEqual(MapVersion.objects.count(), 2)
        approved.refresh_from_db()
        setup.refresh_from_db()
        self.assertEqual((approved.map_rules, setup.map_rules), (rules, rules))

    def test_invalid_geometry_or_stale_revision_changes_nothing(self):
        self.board.geometry_data = topology_from_shapes({"a": box(0, 0, 45, 100), "b": box(50, 0, 100, 100)})
        self.board.save(update_fields=["geometry_data"])
        before = deepcopy((self.board.map_data, self.board.geometry_data))
        response = self.complete()
        self.assertEqual(response.status_code, 400, response.content)
        gap = next(issue for issue in response.json()["report"]["errors"] if issue["code"] == "coverage_gap")
        self.assertTrue(gap["path"])
        self.board.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data), before)
        stale = self.client.post(self.url, {"revision": 0}, content_type="application/json")
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(MapVersion.objects.count(), 0)

    def test_manual_removed_army_connection_survives_finish_and_reload(self):
        self.complete()
        self.board.refresh_from_db()
        response = self.client.post(reverse("map_connections", kwargs={"map_id": self.board.id}),
            {"revision": self.board.map_data["version"], "action": "override", "from": "a", "to": "b", "mode": "army", "operation": "remove"}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.complete().status_code, 200)
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data["connections"], [])
        self.assertTrue(self.board.map_data["connection_state"]["overrides"])
        self.assertTrue(self.client.get(self.check).json()["completion"]["current"])

    def test_private_completion_validation_and_snapshot_selection_respect_owner(self):
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.check).status_code, 403)
        self.assertEqual(self.complete().status_code, 403)
        self.assertEqual(self.client.post(reverse("setup_create"), {"map_id": str(self.board.id), "name": "Ikke mitt kart"}).status_code, 404)

    def test_broken_topology_returns_problem_report_instead_of_server_error(self):
        geometry = deepcopy(self.board.geometry_data)
        geometry["objects"]["regions"]["geometries"][0]["arcs"] = [[999999]]
        self.board.geometry_data = geometry
        self.board.save(update_fields=["geometry_data"])
        response = self.client.get(self.check)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertFalse(response.json()["report"]["valid"])
        self.assertEqual(self.complete().status_code, 400)
