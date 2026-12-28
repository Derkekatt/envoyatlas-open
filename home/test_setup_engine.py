"""Actual editor import + saved setup -> initial GoDip phase, without orders."""
from unittest import skipUnless

from django.contrib.auth import get_user_model
from django.test import override_settings
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse

from .engine_runtime import initialize_position
from .models import StartSetup
from .setup_service import export_setup
from . import test_godip_export as editor_fixture


@skipUnless(editor_fixture.GO, "Go is required for real setup initialisation.")
# This fixture deliberately exercises the DEBUG-only ownerless local workshop.
@override_settings(DEBUG=True)
class SavedEditorSetupEngineTests(TestCase):
    # Reuse the real import/accept/wizard/attach fixture, not a handcrafted graph.
    import_editor_board = editor_fixture.EditorGoDipIntegrationTests.import_editor_board

    def setUp(self):
        editor_fixture.EditorGoDipIntegrationTests.setUp(self)
        self.user = get_user_model().objects.get(username="local-workshop-editor")
        self.client.force_login(self.user)
        url = reverse("map_connections", kwargs={"map_id": self.map.id})
        graph = self.client.get(url).json()["graph"]
        for key in ("port", "shore", "island_top"):
            region = next(item for item in graph["regions"] if item["id"] == self.ids[key])
            assignments = {component["id"]: "kyst" + str(index + 1)
                           for index, component in enumerate(region["coast_components"])}
            self.map.refresh_from_db()
            result = self.client.post(url, {"revision": self.map.map_data["version"], "action": "define_coasts",
                "region_id": self.ids[key], "coasts": list(assignments.values()), "assignments": assignments}, content_type="application/json")
            self.assertEqual(result.status_code, 200, result.content)
            graph = result.json()["graph"]

    def test_saved_setup_initializes_correct_phase_with_independent_ownership(self):
        result = self.client.post(reverse("setup_create"), {"map_id": str(self.map.id), "name": "To land fra import"})
        self.assertEqual(result.status_code, 302, result.content)
        setup = StartSetup.objects.get(owner=self.user)
        data = {"schema_version": 1, "nations": [
            {"id": "red", "name": "Rød", "color": "#cc3333"},
            {"id": "blue", "name": "Blå", "color": "#3333cc"}],
            "territories": {self.ids["north"]: "red", self.ids["shore"]: "blue"},
            "homes": {self.ids["north"]: "red", self.ids["shore"]: "blue"},
            "supply_centers": {self.ids["north"]: "blue", self.ids["shore"]: "red"},
            "units": [{"region": self.ids["north"], "nation": "red", "type": "Army"},
                      {"region": self.ids["shore"], "nation": "blue", "type": "Army"}]}
        saved = self.client.post(reverse("setup_save", kwargs={"setup_id": setup.id}),
            {"revision": setup.revision, "name": setup.name, "setup_data": data}, content_type="application/json")
        self.assertEqual(saved.status_code, 200, saved.content)
        setup.refresh_from_db()
        initial = initialize_position(setup.map_rules, export_setup(setup))
        self.assertEqual(initial["phase"], {"year": 1901, "season": "Spring", "type": "Movement"})
        self.assertEqual(initial["units"][self.ids["north"]], {"nation": "red", "type": "Army"})
        self.assertEqual(initial["supply_centers"][self.ids["north"]], "blue")
        self.assertEqual(initial["supply_centers"][self.ids["shore"]], "red")
        self.assertEqual(setup.map_rules["id"], str(self.map.id))
        self.assertFalse(initial.get("resolutions"))
