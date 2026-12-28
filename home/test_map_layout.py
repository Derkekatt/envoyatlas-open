"""Editable visual anchors share a coordinate contract across frozen map users."""
from copy import deepcopy

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely.geometry import MultiPolygon, Point, Polygon, box

from .coast_names import coast_display_context, snapshot_coast_metadata
from .godip_export import export_map
from .map_completion import complete_map
from .map_layout import apply_visual_change, unit_anchor_context
from .map_snapshots import snapshot_map
from .map_symbols import geometry_analysis, geometry_properties, region_label_layout, symbol_context
from .models import MapTemplate, StartSetup
from .party_views import map_preview
from .setup_service import empty_setup
from .setup_views import setup_map_context
from .test_coast_names import coast_board
from .test_godip_export import topology_from_shapes


class AnchorLayoutTests(SimpleTestCase):
    def test_manual_unit_and_fleet_anchors_on_later_region_do_not_depend_on_first_region(self):
        data, geometry, _ = coast_board()
        data["regions"] = sorted(data["regions"], key=lambda region: region["id"] == "port")
        points = {"unit_position": {"x": 12, "y": 15}, "fleet_position": {"x": 17, "y": 15},
                  "coast_positions": {"north": {"x": 14, "y": 19}, "south": {"x": 16, "y": 11}}}
        geometry_properties(geometry, "port").update(deepcopy(points))
        visual = snapshot_coast_metadata(data, geometry)
        # Existing frozen maps predate persisted automatic anchor metadata.
        for item in visual["objects"]["regions"]["geometries"]:
            for key in ("unit_position_auto", "fleet_position_auto", "coast_positions_auto"):
                item["properties"].pop(key, None)
        before = deepcopy(visual)
        manual_anchors = unit_anchor_context(data, visual)
        port = manual_anchors["port"]
        self.assertEqual((port["x"], port["y"]), (12, 15))
        self.assertEqual((port["fleet_x"], port["fleet_y"]), (17, 15))
        self.assertEqual((manual_anchors["port/north"]["x"], manual_anchors["port/north"]["y"]), (14, 19))
        self.assertEqual((manual_anchors["port/south"]["x"], manual_anchors["port/south"]["y"]), (16, 11))
        automatic_anchors = unit_anchor_context(data, visual, manual=False)
        self.assertNotEqual((automatic_anchors["port"]["x"], automatic_anchors["port"]["y"]), (12, 15))
        self.assertNotEqual((automatic_anchors["port"]["fleet_x"], automatic_anchors["port"]["fleet_y"]), (17, 15))
        self.assertNotEqual((automatic_anchors["port/north"]["x"], automatic_anchors["port/north"]["y"]), (14, 19))
        self.assertNotEqual((automatic_anchors["port/south"]["x"], automatic_anchors["port/south"]["y"]), (16, 11))
        self.assertEqual(visual, before)

    def test_army_and_coast_fleets_keep_separate_points_inside_their_geometry(self):
        data, geometry, _ = coast_board()
        visual = snapshot_coast_metadata(data, geometry)
        before = deepcopy((data, geometry))
        coasts = coast_display_context(data, visual)
        anchors = unit_anchor_context(data, visual, coast_display=coasts)
        shape = geometry_analysis(geometry).shapes["port"]
        for location in ("port", "port/north", "port/south"):
            self.assertTrue(shape.contains(Point(anchors[location]["x"], anchors[location]["y"])))
        self.assertNotEqual(anchors["port/north"]["y"], anchors["port/south"]["y"])
        self.assertEqual((data, geometry), before)
        props = geometry_properties(visual, "port")
        self.assertIn("unit_position_auto", props)
        self.assertIn("coast_positions_auto", props)

    def test_default_and_manual_anchors_never_fall_in_hole_or_between_islands(self):
        land = MultiPolygon([Polygon(box(0, 0, 80, 80).exterior.coords, [box(20, 20, 60, 60).exterior.coords]), box(100, 0, 130, 30)])
        geometry = topology_from_shapes({"a": land}, 150, 100)
        rules = {"regions": [{"id": "a", "name": "Øyer", "terrain": "land"}]}
        auto = unit_anchor_context(rules, geometry)["a"]
        self.assertTrue(land.contains(Point(auto["x"], auto["y"])))
        geometry_properties(geometry, "a")["unit_position"] = {"x": 115, "y": 15}
        self.assertEqual(unit_anchor_context(rules, geometry)["a"]["x"], 115)
        geometry_properties(geometry, "a")["unit_position"] = {"x": 40, "y": 40}
        recovered = unit_anchor_context(rules, geometry)["a"]
        self.assertTrue(land.contains(Point(recovered["x"], recovered["y"])))

    def test_manual_label_style_preserves_position_and_wraps_long_full_name(self):
        props = {"label_position": [60, 40], "label_position_manual": True, "label_font_size": 17, "label_rotation": -25}
        layout = region_label_layout(box(0, 0, 120, 80), "Det svært lange regionnavnet", props)
        self.assertEqual((layout["label_x"], layout["label_y"]), (60, 40))
        self.assertEqual(layout["label_font_size"], 17)
        self.assertEqual(layout["label_rotation"], -25)
        self.assertFalse(layout["label_abbreviated"])
        self.assertEqual(" ".join(item["text"] for item in layout["label_lines"]), "Det svært lange regionnavnet")
        from .geometry_repair import _shared_topology
        original = topology_from_shapes({"a": box(0, 0, 120, 80)}, 120, 80)
        geometry_properties(original, "a").update(props)
        rebuilt = _shared_topology(120, 80, {"a": box(0, 0, 120, 80)}, original)
        self.assertEqual(geometry_properties(rebuilt, "a")["label_position"], [60, 40])
        self.assertTrue(geometry_properties(rebuilt, "a")["label_position_manual"])

    def test_named_coast_anchor_cannot_jump_to_wrong_island(self):
        shape = MultiPolygon([box(0, 0, 20, 20), box(40, 0, 60, 20)])
        region = {"id": "islands", "terrain": "coast", "coasts": ["west", "east"]}
        display = {"west": {"path": "M 0,0 L 20,0"}, "east": {"path": "M 40,0 L 60,0"}}
        props = {}
        with self.assertRaisesMessage(ValueError, "riktig region eller kystdel"):
            apply_visual_change(props, {"coast_positions": {"west": {"x": 50, "y": 10}}}, shape, region, display)
        self.assertEqual(props, {})


class MapLayoutWorkflowTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("layout-owner")
        self.client.force_login(self.owner)
        data, geometry, _ = coast_board()
        self.board = MapTemplate.objects.create(owner=self.owner, name="Synlige kyster", map_data=data, geometry_data=geometry,
            editor_state={"step": 4, "import_accepted": True})
        self.url = reverse("wizard_save", kwargs={"map_id": self.board.id})

    def save(self, change):
        self.board.refresh_from_db()
        return self.client.post(self.url, {"revision": self.board.map_data["version"], "step": 4,
            "selected_region_id": "port", "changes": [{"id": "port", **change}], "ui": {}}, content_type="application/json")

    def test_save_reload_preserves_unit_coast_and_name_styles_without_rule_changes(self):
        before_data, before_geometry = deepcopy(self.board.map_data), deepcopy(self.board.geometry_data)
        sc = {"x": 12, "y": 12}
        geometry_properties(self.board.geometry_data, "port")["sc_position"] = sc
        self.board.save(update_fields=["geometry_data"])
        patch = {"unit_position": {"x": 12, "y": 15}, "coast_positions": {"north": {"x": 16, "y": 18}, "south": {"x": 16, "y": 12}},
                 "label_position": [14, 16], "label_font_size": 14, "label_rotation": 20,
                 "coast_label_styles": {"north": {"position": {"x": 13, "y": 18}, "font_size": 9, "rotation": -15}}}
        response = self.save(patch)
        self.assertEqual(response.status_code, 200, response.content)
        self.board.refresh_from_db()
        props = geometry_properties(self.board.geometry_data, "port")
        for key, value in patch.items():
            self.assertEqual(props[key], value)
        self.assertEqual(props["sc_position"], sc)
        self.assertEqual(self.board.geometry_data["arcs"], before_geometry["arcs"])
        expected = export_map(before_data)
        expected["version"] = self.board.map_data["version"]
        self.assertEqual(export_map(self.board.map_data), expected)
        view = self.client.get(reverse("map_editor", kwargs={"map_id": self.board.id}))
        self.assertContains(view, "map-layout-tools")
        self.assertContains(view, 'data-coast-label="port/north"')
        self.assertContains(view, 'rotate(20.0 14.0 16.0)')

    def test_invalid_position_unknown_coast_rotation_and_size_are_atomic(self):
        before = deepcopy(self.board.geometry_data)
        for patch in ({"unit_position": {"x": 5, "y": 5}}, {"coast_positions": {"missing": {"x": 15, "y": 15}}},
                      {"label_font_size": 0}, {"label_rotation": 90}, {"coast_label_styles": {"north": {"rotation": -46}}}):
            with self.subTest(patch=patch):
                response = self.save(patch)
                self.assertEqual(response.status_code, 400, response.content)
                self.board.refresh_from_db()
                self.assertEqual(self.board.geometry_data, before)

    def test_reset_only_changes_requested_visual_data(self):
        original_sc = symbol_context(self.board.geometry_data, self.board.map_data["regions"])["port"]
        response = self.save({"unit_position": {"x": 15, "y": 15}, "label_position": [13, 15], "label_font_size": 13, "label_rotation": 10})
        self.assertEqual(response.status_code, 200)
        response = self.save({"label_position": None, "label_font_size": None, "label_rotation": None})
        self.assertEqual(response.status_code, 200)
        self.board.refresh_from_db()
        props = geometry_properties(self.board.geometry_data, "port")
        self.assertEqual(props["unit_position"], {"x": 15, "y": 15})
        self.assertNotIn("label_position_manual", props)
        self.assertNotIn("label_font_size", props)
        current_sc = symbol_context(self.board.geometry_data, self.board.map_data["regions"])["port"]
        self.assertEqual((current_sc["sc_x"], current_sc["sc_y"]), (original_sc["sc_x"], original_sc["sc_y"]))
        self.assertIn("visual_layout", response.json())

    def test_frozen_setup_and_shared_preview_keep_same_manual_coordinates(self):
        patch = {"unit_position": {"x": 12, "y": 15}, "coast_positions": {"north": {"x": 14, "y": 19}},
                 "label_position": [13, 15], "label_font_size": 14, "label_rotation": -20,
                 "coast_label_styles": {"north": {"position": {"x": 17, "y": 18}, "font_size": 9, "rotation": 15}}}
        self.assertEqual(self.save(patch).status_code, 200)
        self.board.refresh_from_db()
        approved, _, _, _ = complete_map(self.board.id, self.board.map_data["version"])
        snapshot = snapshot_map(approved)
        setup = StartSetup.objects.create(owner=self.owner, map_template=self.board, name="Låst visuelt", setup_data=empty_setup(), **snapshot)
        frozen = deepcopy(setup.map_geometry)
        context = setup_map_context(setup)
        preview = map_preview(setup.map_rules, setup.map_geometry)
        region = next(item for item in context["svg_regions"] if item["id"] == "port")
        preview_region = next(item for item in preview["regions"] if item["id"] == "port")
        self.assertEqual((region["label_x"], region["label_y"], region["label_rotation"]), (13, 15, -20))
        self.assertEqual(preview_region["coast_labels"], region["coast_labels"])
        self.assertEqual(context["unit_anchors"]["port/north"]["x"], 14)
        self.assertEqual(self.save({"unit_position": {"x": 18, "y": 15}, "label_rotation": 30}).status_code, 200)
        setup.refresh_from_db()
        self.assertEqual(setup.map_geometry, frozen)
