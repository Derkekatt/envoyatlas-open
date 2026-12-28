"""Step-four coast labels edit names, never fleet locations or frozen maps."""
from copy import deepcopy
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import translation

from .connections import _physical_graph, _resolved_connections, map_connection_context, recompute_connections, set_connection_override
from .godip_export import export_map
from .map_completion import complete_map
from .map_snapshots import snapshot_map
from .map_symbols import geometry_properties
from .map_validation import coast_preparation_signature
from .models import MapTemplate, MapVersion, StartSetup
from .setup_service import empty_setup
from .test_coast_names import coast_board


class InlineCoastNameTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("inline-coast-author")
        self.other = get_user_model().objects.create_user("inline-coast-reader")
        self.client.force_login(self.owner)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "nb"
        data, geometry, _ = coast_board()
        data = set_connection_override(data, geometry, "port/north", "north_sea", "fleet", "remove")
        data["regions"][0]["supply_center"] = True
        self.manual = {
            "sc_position": {"x": 13, "y": 13},
            "unit_position": {"x": 12, "y": 15},
            "label_position": [14, 16],
            "label_font_size": 12,
            "label_rotation": 15,
            "coast_positions": {"north": {"x": 15, "y": 18}, "south": {"x": 15, "y": 12}},
            "coast_label_styles": {"north": {"position": {"x": 16, "y": 19}, "font_size": 8, "rotation": -10}},
        }
        geometry_properties(geometry, "port").update(deepcopy(self.manual))
        self.board = MapTemplate.objects.create(
            owner=self.owner, name="Coast-name fixture", map_data=data, geometry_data=geometry,
            editor_state={"step": 4, "import_accepted": True, "selected_region_id": "port", "ui": {},
                          "coast_preparation": coast_preparation_signature(data, geometry)},
        )
        self.url = reverse("wizard_save", kwargs={"map_id": self.board.pk})

    def save(self, names=None, *, changes=None, **overrides):
        self.board.refresh_from_db()
        if changes is None:
            changes = [{"id": "port", "coast_names": names if names is not None else
                        {"north": "Nordre strand", "south": "Søndre strand"}}]
        return self.client.post(self.url, {
            "revision": self.board.map_data["version"], "step": 4,
            "selected_region_id": "port", "changes": changes, "ui": {}, **overrides,
        }, content_type="application/json")

    def state(self):
        self.board.refresh_from_db()
        return deepcopy((self.board.map_data, self.board.geometry_data, self.board.editor_state))

    def test_rename_preserves_ids_sc_positions_connections_and_manual_corrections(self):
        before_data, before_geometry, before_state = self.state()
        response = self.save({"north": "  Nordre strand  ", "south": "Søndre strand"})
        self.assertEqual(response.status_code, 200, response.content)
        after_data, after_geometry, after_state = self.state()
        expected = deepcopy(before_data)
        expected["version"] += 1
        expected["regions"][0]["coast_names"] = {"north": "Nordre strand", "south": "Søndre strand"}
        self.assertEqual(after_data, expected)
        self.assertEqual(after_geometry, before_geometry)
        self.assertEqual(after_state, before_state)
        self.assertEqual(geometry_properties(after_geometry, "port")["sc_position"], self.manual["sc_position"])
        self.assertEqual(after_data["connection_state"], before_data["connection_state"])
        before_rules = export_map(before_data, before_geometry)
        before_rules["version"] = after_data["version"]
        self.assertEqual(export_map(after_data, after_geometry), before_rules)

    def test_rename_returns_fresh_labels_and_manual_anchors_without_rebuilding_physical_coasts(self):
        # Refreshing existing graph controls reads derived connections on a copy;
        # the expensive physical-shore analysis must remain cached.
        map_connection_context(self.board.map_data, self.board.geometry_data)
        misses = _physical_graph.cache_info().misses
        with patch("home.map_validation.prepare_coasts") as prepare, \
                patch("home.connections._resolved_connections", wraps=_resolved_connections) as recompute:
            response = self.save()
        self.assertEqual(response.status_code, 200, response.content)
        prepare.assert_not_called()
        recompute.assert_called_once()
        self.assertEqual(_physical_graph.cache_info().misses, misses)
        payload = response.json()
        self.assertEqual(payload["regions"][0]["coast_names"], {"north": "Nordre strand", "south": "Søndre strand"})
        self.assertEqual(payload["coast_display"]["port"]["north"]["name"], "Nordre strand")
        self.assertEqual(payload["unit_anchors"]["port/north"]["x"], 15)
        self.assertEqual(payload["unit_anchors"]["port/north"]["y"], 18)
        self.assertIn("visual_layout", payload)
        north = next(item for item in payload["graph"]["locations"] if item["id"] == "port/north")
        self.assertEqual(north["name"], "port / Nordre strand")
        self.assertTrue(payload["graph"]["saved"])

    def test_saving_unchanged_names_does_not_increment_revision(self):
        before = self.state()
        names = deepcopy(self.board.map_data["regions"][0]["coast_names"])
        response = self.save(names)
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.state(), before)
        self.assertEqual(response.json()["revision"], before[0]["version"])

    def test_both_languages_keep_user_coast_names_after_reload(self):
        for language in ("nb", "en-gb"):
            with self.subTest(language=language), translation.override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                names = {"north": "Ålesund & nord", "south": "South of Øya"}
                response = self.save(names)
                self.assertEqual(response.status_code, 200, response.content)
                self.assertEqual(response.json()["coast_display"]["port"]["north"]["name"], names["north"])
                page = self.client.get(reverse("map_editor", kwargs={"map_id": self.board.pk}), HTTP_ACCEPT_LANGUAGE=language)
                self.assertEqual(page.status_code, 200)
                self.assertContains(page, 'id="layout-coast-name"')
                self.assertContains(page, "Ålesund &amp; nord")
                self.assertContains(page, "South of Øya")
                self.assertContains(page, f'lang="{language}"')
                self.assertEqual(self.state()[0]["regions"][0]["coast_names"], names)

    def test_invalid_name_maps_rejected_without_partial_saves(self):
        invalid = (
            {}, {"north": "Nord"}, {"north": "Nord", "south": "Sør", "extra": "Ukjent"},
            {"north": "Nord", "wrong": "Sør"}, {"north": "", "south": "Sør"},
            {"north": " \t ", "south": "Sør"}, {"north": "x" * 101, "south": "Sør"},
            {"north": 12, "south": "Sør"}, {"north": None, "south": "Sør"},
            ["Nord", "Sør"], "Nord", None,
        )
        before = self.state()
        for names in invalid:
            with self.subTest(names=names):
                # Explicit changes keeps a JSON null from becoming the helper's default.
                response = self.save(changes=[{"id": "port", "name": "Must not save", "coast_names": names}])
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(self.state(), before)

    def test_duplicate_names_are_casefolded_and_trimmed_per_region(self):
        before = self.state()
        for first, second in ((" Nord ", "nORD"), ("STRASSE", "Straße"), ("ÅRE", "åre")):
            with self.subTest(first=first, second=second):
                response = self.save({"north": first, "south": second})
                self.assertEqual(response.status_code, 400, response.content)
                self.assertEqual(self.state(), before)

    def test_length_limit_applies_to_trimmed_names(self):
        names = {"north": "n" * 100, "south": "s"}
        response = self.save({"north": "  " + names["north"] + "  ", "south": " s "})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(self.state()[0]["regions"][0]["coast_names"], names)

    def test_validation_errors_use_selected_language(self):
        messages = {
            "nb": ("Gi hver flåtekyst et visningsnavn mellom 1 og 100 tegn.",
                   "Separate flåtekyster i samme region trenger ulike visningsnavn."),
            "en-gb": ("Give each fleet coast a display name between 1 and 100 characters long.",
                      "Separate fleet coasts in the same region need distinct display names."),
        }
        before = self.state()
        for language, expected in messages.items():
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            with self.subTest(language=language), translation.override(language):
                self.assertEqual(self.save({"north": "", "south": "South"}).json()["error"], expected[0])
                self.assertEqual(self.save({"north": "North", "south": " north "}).json()["error"], expected[1])
        self.assertEqual(self.state(), before)

    def test_invalid_visual_change_rolls_back_names_and_other_region_edits(self):
        before = self.state()
        response = self.save(changes=[
            {"id": "port", "coast_names": {"north": "Changed", "south": "Other"}},
            {"id": "west", "name": "Must not save either"},
            {"id": "port", "coast_positions": {"north": {"x": 500, "y": 500}}},
        ])
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(self.state(), before)

    def test_invalid_names_roll_back_valid_visual_change(self):
        before = self.state()
        response = self.save(changes=[
            {"id": "port", "unit_position": {"x": 17, "y": 15},
             "coast_names": {"north": "Same", "south": "same"}},
        ])
        self.assertEqual(response.status_code, 400, response.content)
        self.assertEqual(self.state(), before)

    def test_successful_combined_name_and_visual_edit_persists_both(self):
        response = self.save(changes=[{
            "id": "port", "coast_names": {"north": "Northern coast", "south": "Southern coast"},
            "coast_positions": {"north": {"x": 17, "y": 18}},
            "coast_label_styles": {"north": {"position": {"x": 15, "y": 19}, "font_size": 10, "rotation": 5}},
        }])
        self.assertEqual(response.status_code, 200, response.content)
        data, geometry, _ = self.state()
        self.assertEqual(data["regions"][0]["coast_names"]["north"], "Northern coast")
        props = geometry_properties(geometry, "port")
        self.assertEqual(props["coast_positions"]["north"], {"x": 17, "y": 18})
        self.assertEqual(props["sc_position"], self.manual["sc_position"])
        self.assertEqual(response.json()["coast_display"]["port"]["north"]["name"], "Northern coast")

    def test_stale_revision_other_user_anonymous_and_get_cannot_save(self):
        before = self.state()
        self.assertEqual(self.save(revision=0).status_code, 409)
        self.assertEqual(self.state(), before)
        self.client.force_login(self.other)
        self.assertEqual(self.save().status_code, 403)
        self.assertEqual(self.state(), before)
        self.client.logout()
        self.assertIn(self.save().status_code, (302, 403))
        self.assertEqual(self.state(), before)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.url).status_code, 405)

    def test_csrf_is_still_required_for_names_only_save(self):
        browser = Client(enforce_csrf_checks=True)
        browser.force_login(self.owner)
        before = self.state()
        response = browser.post(self.url, {
            "revision": self.board.map_data["version"], "step": 4,
            "changes": [{"id": "port", "coast_names": {"north": "North", "south": "South"}}],
        }, content_type="application/json")
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.state(), before)

    def test_approved_publication_and_setup_keep_old_names_and_geometry(self):
        approved_board, _, _, _ = complete_map(self.board.pk, self.board.map_data["version"])
        approved = MapVersion.objects.get(map_template=self.board)
        frozen = deepcopy((approved.map_data, approved.map_rules, approved.geometry_data, approved.fingerprint))
        setup = StartSetup.objects.create(owner=self.owner, map_template=self.board,
            name="Frozen coast setup", setup_data=empty_setup(), **snapshot_map(approved_board))
        setup_before = deepcopy((setup.map_rules, setup.map_geometry, setup.setup_data))
        response = self.client.post(reverse("map_share", kwargs={"map_id": self.board.pk}), {"shared": "yes"})
        self.assertEqual(response.status_code, 302, response.content)
        self.board.refresh_from_db()
        publication = deepcopy(self.board.published_data)
        self.assertTrue(publication)
        response = self.save()
        self.assertEqual(response.status_code, 200, response.content)
        self.board.refresh_from_db()
        approved.refresh_from_db()
        setup.refresh_from_db()
        self.assertEqual((approved.map_data, approved.map_rules, approved.geometry_data, approved.fingerprint), frozen)
        self.assertEqual((setup.map_rules, setup.map_geometry, setup.setup_data), setup_before)
        self.assertEqual(self.board.published_data, publication)
        self.assertEqual(self.board.approved_versions.count(), 1)
        self.assertNotEqual(self.board.map_data["regions"][0]["coast_names"], frozen[0]["regions"][0]["coast_names"])
