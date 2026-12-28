"""The editor refreshes draft defaults, while frozen/manual coordinates stay put."""
from copy import deepcopy

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from shapely.geometry import box

from .map_layout import unit_anchor_context
from .map_layout_payload import visual_layout_payload
from .map_symbols import geometry_properties
from .models import MapTemplate
from .test_connections import split_port
from .test_godip_export import topology_from_shapes
from .testing_helpers import NorwegianTestCase


class LayoutEditorReadinessTests(NorwegianTestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("layout-ready-author")
        self.client.force_login(self.owner)

    def test_opening_old_step_four_only_announces_required_preparation(self):
        shapes, rules, _ = split_port()
        geometry = topology_from_shapes(shapes, width=30, height=30)
        board = MapTemplate.objects.create(owner=self.owner, name="My original name", map_data=rules,
            geometry_data=geometry, editor_state={"step": 4, "import_accepted": True})
        frozen = deepcopy((board.map_data, board.geometry_data, board.editor_state))
        url = reverse("map_editor", kwargs={"map_id": board.pk})
        for language, label in (("nb", "Kontroller kyster og navn"), ("en-gb", "Review coasts and names")):
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            page = self.client.get(url)
            self.assertEqual(page.status_code, 200)
            self.assertFalse(page.context["coast_preparation_ready"])
            self.assertContains(page, 'data-coasts-ready="false"')
            self.assertContains(page, 'id="layout-edit-coasts"')
            self.assertContains(page, 'data-wizard-steps="3,4,6"')
            self.assertContains(page, label)
        board.refresh_from_db()
        self.assertEqual((board.map_data, board.geometry_data, board.editor_state), frozen)
        response = self.client.post(reverse("wizard_save", kwargs={"map_id": board.pk}), {
            "revision": board.map_data["version"], "step": 4, "changes": [], "ui": {},
        }, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        page = self.client.get(url)
        self.assertTrue(page.context["coast_preparation_ready"])
        self.assertContains(page, 'data-coasts-ready="true"')
        self.assertEqual(len(page.context["coast_display"]["port"]), 2)

    def simple_board(self):
        geometry = topology_from_shapes({"land": box(0, 0, 100, 100)}, 100, 100)
        props = geometry_properties(geometry, "land")
        props["unit_position_auto"] = {"x": 2, "y": 2}
        rules = {"schema_version": 1, "id": "draft-anchor", "version": 1, "connections": [],
                 "regions": [{"id": "land", "name": "My land", "terrain": "land", "supply_center": False}]}
        return MapTemplate.objects.create(owner=self.owner, name="Existing map", map_data=rules,
            geometry_data=geometry, editor_state={"step": 4, "import_accepted": True})

    def test_draft_view_and_save_payload_refresh_old_auto_without_rewriting_frozen_points(self):
        board = self.simple_board()
        before = deepcopy(board.geometry_data)
        self.assertEqual(unit_anchor_context(board.map_data, board.geometry_data)["land"]["x"], 2)
        page = self.client.get(reverse("map_editor", kwargs={"map_id": board.pk}))
        anchor = page.context["unit_anchors"]["land"]
        # A small label-avoidance offset is allowed, while the old near-edge
        # automatic point must not survive in the editable preview.
        self.assertGreaterEqual(min(anchor["x"], anchor["y"], 100 - anchor["x"], 100 - anchor["y"]), 42.5)
        payload = visual_layout_payload(board.map_data, board.geometry_data)
        self.assertEqual(payload["unit_anchors"]["land"], anchor)
        board.refresh_from_db()
        self.assertEqual(board.geometry_data, before)
        self.assertEqual(unit_anchor_context(board.map_data, before)["land"]["x"], 2)

    def test_valid_manual_anchor_wins_over_both_old_and_fresh_defaults(self):
        board = self.simple_board()
        geometry_properties(board.geometry_data, "land")["unit_position"] = {"x": 10, "y": 15}
        board.save(update_fields=["geometry_data"])
        before = deepcopy(board.geometry_data)
        page = self.client.get(reverse("map_editor", kwargs={"map_id": board.pk}))
        for anchor in (page.context["unit_anchors"]["land"],
                       visual_layout_payload(board.map_data, board.geometry_data)["unit_anchors"]["land"]):
            self.assertEqual((anchor["x"], anchor["y"]), (10, 15))
        board.refresh_from_db()
        self.assertEqual(board.geometry_data, before)
