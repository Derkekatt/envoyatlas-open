"""A sole legacy fleet coast keeps its ID without a redundant visual name."""
from copy import deepcopy

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone, translation

from .coast_names import coast_display_context, location_label, snapshot_coast_metadata
from .connections import set_region_coasts
from .godip_export import export_map
from .map_completion import complete_map
from .map_layout import unit_anchor_context
from .map_snapshots import snapshot_map
from .models import MapTemplate, Party, StartSetup
from .party_views import map_preview
from .setup_service import empty_setup
from .setup_views import setup_map_context
from .stored_layout import compute_layout
from .test_coast_names import coast_board
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase


def single_coast_board():
    data, geometry, assignments = coast_board()
    data = set_region_coasts(data, geometry, "port", ["shared"],
        {component: "shared" for component in assignments},
        names={"shared": "Mitt gamle kystnavn"}, allow_disconnected=True)
    return data, geometry


class SingleCoastDisplayTests(SimpleTestCase):
    def test_sole_technical_coast_keeps_its_name_path_and_id_but_hides_its_label(self):
        data, geometry = single_coast_board()
        original = deepcopy((data, geometry))
        visual = snapshot_coast_metadata(data, geometry)
        rules = export_map(data, geometry)
        before = deepcopy((rules, visual))
        for language in ("nb", "en-gb"):
            with self.subTest(language=language), translation.override(language):
                display = coast_display_context(rules, visual)
                self.assertFalse(display["port"]["shared"]["show_label"])
                self.assertEqual(display["port"]["shared"]["name"], "Mitt gamle kystnavn")
                self.assertTrue(display["port"]["shared"]["path"])
                self.assertEqual(location_label(rules, visual, "port/shared"), "port")
                anchor = unit_anchor_context(rules, visual, coast_display=display)["port/shared"]
                self.assertEqual((anchor["id"], anchor["name"]), ("port/shared", "port"))
                # Without a database: the layout is computed here, not stored.
                region = next(item for item in map_preview(rules, visual, layout=compute_layout(rules, visual))["regions"]
                              if item["id"] == "port")
                html = render_to_string("home/map_region_label.html", {"region": region})
                self.assertNotIn("data-coast-label", html)
                self.assertNotIn("Mitt gamle kystnavn", html)
        self.assertEqual((rules, visual), before)
        self.assertEqual((data, geometry), original)
        self.assertEqual(rules["regions"][0]["coasts"], ["shared"])

    def test_two_genuine_coasts_keep_their_labels_and_distinct_human_names(self):
        data, geometry, _ = coast_board()
        visual = snapshot_coast_metadata(data, geometry)
        display = coast_display_context(data, visual)
        self.assertTrue(all(item["show_label"] for item in display["port"].values()))
        region = next(item for item in map_preview(data, visual, layout=compute_layout(data, visual))["regions"]
                      if item["id"] == "port")
        html = render_to_string("home/map_region_label.html", {"region": region})
        self.assertIn('data-coast-label="port/north"', html)
        self.assertIn('data-coast-label="port/south"', html)
        self.assertEqual(location_label(data, visual, "port/north"), "port / Nordkysten")


class SingleCoastWorkflowTests(TestCase):
    def setUp(self):
        owner = get_user_model().objects.create_user("single-coast-author")
        self.client.force_login(owner)
        data, geometry = single_coast_board()
        self.board = MapTemplate.objects.create(owner=owner, name="Single coast test",
            map_data=data, geometry_data=geometry, editor_state={"step": 4, "import_accepted": True})
        complete_map(self.board.pk, data["version"])
        self.board.refresh_from_db()
        self.setup = StartSetup.objects.create(owner=owner, map_template=self.board,
            name="Frozen single coast", setup_data=empty_setup(), **snapshot_map(self.board))

    def test_editor_and_frozen_setup_hide_only_the_redundant_label_in_both_languages(self):
        before = deepcopy((self.board.map_data, self.board.geometry_data,
                           self.setup.map_rules, self.setup.map_geometry))
        for language in ("nb", "en-gb"):
            with self.subTest(language=language):
                self.client.cookies["django_language"] = language
                editor = self.client.get(reverse("map_editor", args=[self.board.pk]))
                setup = self.client.get(reverse("setup_editor", args=[self.setup.pk]))
                self.assertEqual(editor.status_code, 200)
                self.assertEqual(setup.status_code, 200)
                self.assertNotContains(editor, 'data-coast-label="port/shared"')
                self.assertNotContains(setup, 'data-coast-label="port/shared"')
                self.assertFalse(editor.context["coast_display"]["port"]["shared"]["show_label"])
                self.assertFalse(setup.context["coast_display"]["port"]["shared"]["show_label"])
                self.assertEqual(setup_map_context(self.setup)["unit_anchors"]["port/shared"]["name"], "port")
        self.board.refresh_from_db()
        self.setup.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data,
                          self.setup.map_rules, self.setup.map_geometry), before)

    def test_clearing_the_only_coast_name_saves_without_changing_its_rules_or_geometry(self):
        before_data = deepcopy(self.board.map_data)
        before_geometry = deepcopy(self.board.geometry_data)
        frozen = deepcopy((self.setup.map_rules, self.setup.map_geometry))
        response = self.client.post(reverse("wizard_save", args=[self.board.pk]), {
            "revision": before_data["version"], "step": 4, "selected_region_id": "port",
            "changes": [{"id": "port", "coast_names": {"shared": "  "}}], "ui": {},
        }, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data["regions"][0]["coasts"], ["shared"])
        self.assertEqual(self.board.map_data["regions"][0]["coast_names"], {"shared": ""})
        self.assertEqual(self.board.map_data["connections"], before_data["connections"])
        self.assertEqual(self.board.geometry_data, before_geometry)
        page = self.client.get(reverse("map_editor", args=[self.board.pk]))
        self.assertNotContains(page, 'data-coast-label="port/shared"')
        self.setup.refresh_from_db()
        self.assertEqual((self.setup.map_rules, self.setup.map_geometry), frozen)

    def test_spectator_payload_omits_the_label_without_losing_the_fleet_location(self):
        party = Party.objects.create(owner=self.board.owner, name="Legacy-coast public game",
            map_name=self.board.name, setup_name=self.setup.name,
            map_snapshot=self.setup.map_rules, geometry_snapshot=self.setup.map_geometry,
            setup_snapshot=self.setup.setup_data, registration_deadline=timezone.now(),
            victory_sc=1, status="running", public_spectators=True,
            position_data={"phase": {"year": 1901, "season": "Spring", "type": "Movement"},
                           "units": {"port/shared": {"nation": "red", "type": "Fleet"}}})
        before = deepcopy((party.map_snapshot, party.geometry_snapshot, party.position_data))
        for language in ("nb", "en-gb"):
            with self.subTest(language=language):
                self.client.cookies["django_language"] = language
                response = self.client.get(reverse("spectator_data", args=[party.pk]))
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.json()["map"]["coasts"])
                self.assertEqual(response.json()["units"][0]["location"], "port/shared")
        party.refresh_from_db()
        self.assertEqual((party.map_snapshot, party.geometry_snapshot, party.position_data), before)
