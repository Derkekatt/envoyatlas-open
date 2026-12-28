"""Shape-aware display labels and SC stars must not change saved map data."""
from copy import deepcopy
import json
from unittest.mock import patch

from django.template.loader import render_to_string
from django.utils import translation
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from shapely.geometry import MultiPolygon, Point, Polygon, box

from . import map_symbols
from .party_views import map_preview
from .test_godip_export import topology_from_shapes


class RegionLabelTests(SimpleTestCase):
    def assert_inside(self, shape, layout):
        self.assertTrue(shape.contains(Point(layout["label_x"], layout["label_y"])))
        for x, y, width, height in json.loads(layout["label_areas"]):
            self.assertTrue(shape.covers(box(x - width / 2, y - height / 2, x + width / 2, y + height / 2)))

    def test_name_length_and_actual_shape_control_layout(self):
        wide, narrow = box(0, 0, 180, 120), box(0, 0, 10, 2160)
        # Identical areas, radically different usable text rectangles.
        self.assertEqual(wide.area, narrow.area)
        normal = map_symbols.region_label_layout(wide, "Nordmark")
        long = map_symbols.region_label_layout(wide, "Det svært lange nordlige kystterritoriet")
        thin = map_symbols.region_label_layout(narrow, "Nordmark")
        self.assertGreater(len(long["label_lines"]), 1)
        self.assertTrue(thin["label_abbreviated"])
        self.assertGreaterEqual(thin["label_font_size"], 10)
        self.assert_inside(wide, normal)
        self.assert_inside(wide, long)
        self.assert_inside(narrow, thin)

    def test_hole_and_concavity_are_excluded_from_text_rectangles(self):
        donut = Polygon(box(0, 0, 200, 200).exterior.coords, [box(50, 50, 150, 150).exterior.coords])
        notch = Polygon([(0, 0), (180, 0), (180, 30), (30, 30), (30, 150), (0, 150)])
        for shape in (donut, notch):
            layout = map_symbols.region_label_layout(shape, "Langt navn rundt ekte sjøhull", {"label_position": [100, 100]})
            self.assert_inside(shape, layout)

    def test_separate_islands_never_put_label_in_intervening_sea(self):
        islands = MultiPolygon([box(0, 0, 100, 70), box(150, 0, 170, 20)])
        layout = map_symbols.region_label_layout(islands, "Øygruppen", {"label_position": [125, 35]})
        self.assert_inside(islands, layout)

    def test_explicit_manual_anchor_on_small_island_is_retained(self):
        islands = MultiPolygon([box(0, 0, 100, 100), box(150, 0, 180, 30)])
        layout = map_symbols.region_label_layout(islands, "Min øydel", {
            "label_position": [165, 15], "label_position_manual": True,
        })
        self.assertEqual((layout["label_x"], layout["label_y"]), (165, 15))
        self.assert_inside(islands, layout)

    def test_label_fit_avoids_sc_without_moving_marker_or_saved_label_anchor(self):
        shape = box(0, 0, 240, 150)
        props = {"label_position": [120, 75], "sc_position": {"x": 120, "y": 75}}
        before = deepcopy(props)
        layout = map_symbols.region_label_layout(shape, "Nordmark", props, supply_center=True)
        self.assertEqual(props, before)
        self.assert_inside(shape, layout)
        for x, y, width, height in json.loads(layout["label_areas"]):
            self.assertFalse(box(x - width / 2, y - height / 2, x + width / 2, y + height / 2).intersects(box(105, 60, 135, 90)))

    def test_repeated_labels_reuse_shape_rectangles_and_do_not_change_source(self):
        geometry = topology_from_shapes({"a": box(0, 0, 160, 100)})
        map_symbols.geometry_properties(geometry, "a")["sc_position"] = {"x": 20, "y": 20}
        rules = [{"id": "a", "name": "Nordmark", "terrain": "coast", "supply_center": True}]
        before = deepcopy((geometry, rules))
        map_symbols._label_rectangles.cache_clear()
        first = map_symbols.svg_region_context(geometry, rules)
        with patch.object(map_symbols, "_decode_ring", wraps=map_symbols._decode_ring) as decode:
            second = map_symbols.svg_region_context(geometry, rules)
            self.assertEqual(decode.call_count, 0)
        self.assertEqual(first, second)
        self.assertGreater(map_symbols._label_rectangles.cache_info().hits, 0)
        self.assertEqual((geometry, rules), before)
        symbol = map_symbols.symbol_context(geometry, rules)["a"]
        self.assertEqual((symbol["sc_x"], symbol["sc_y"]), (20, 20))

    def test_party_preview_uses_same_adaptive_names_and_contrasting_mark(self):
        geometry = topology_from_shapes({"a": box(0, 0, 160, 100)})
        rules = {"regions": [{"id": "a", "name": "Nordlig kystområde", "terrain": "coast", "supply_center": True}]}
        # Without a database: the layout is computed here, not stored (stored_layout.py).
        from .stored_layout import compute_layout
        preview = map_preview(rules, geometry, layout=compute_layout(rules, geometry))
        html = render_to_string("home/party_map_preview.html", {"preview": preview})
        self.assertIn("data-region-label=\"a\"", html)
        self.assertIn("Nordlig kystområde", html)
        # Since 19 Nov 2026 the supply centre is a white ring with a dot in the
        # owner's colour (two circles), no longer a star; since 22 Nov the
        # ring is thinner (the dot is 9.2 of 12).
        self.assertIn('<circle class="sc-star-halo" r="12"/><circle class="sc-star" r="9.2"/>', html)
        self.assertNotIn("<path class=\"sc-star", html)
        self.assertIn('data-symbol-sc="', html)

    def test_name_script_loaded_once_in_each_editor_base(self):
        from pathlib import Path
        templates = Path(__file__).parent / "templates/home"
        for name in ("map_editor.html", "party_base.html"):
            self.assertEqual((templates / name).read_text(encoding="utf-8").count("home/map-labels.js"), 1)

    def test_small_coordinate_system_keeps_candidates_around_sc(self):
        layout = map_symbols.region_label_layout(box(0, 0, 10, 10), "Region 0", supply_center=True)
        self.assertTrue(json.loads(layout["label_areas"]))
        self.assert_inside(box(0, 0, 10, 10), layout)

    def test_tiny_region_keeps_three_letters_for_multiword_and_unicode_names(self):
        shape = box(0, 0, 5, 100)
        for name, expected in (
            ("Nordlige fjell", "Nor…"),
            ("Øy gruppen", "Øyg…"),
            ("Det store riket", "Dsr…"),
            ("42 Sør-øst", "Sør…"),
            ("123 North Sea", "Nor…"),
        ):
            with self.subTest(name=name):
                layout = map_symbols.region_label_layout(shape, name)
                shown = "".join(line["text"] for line in layout["label_lines"])
                self.assertEqual(shown, expected)
                self.assertGreaterEqual(sum(character.isalpha() for character in shown), 3)
                self.assertTrue(layout["label_abbreviated"])
                self.assert_inside(shape, layout)

    def test_short_names_are_kept_whole_even_when_the_region_is_tiny(self):
        for name in ("EU", "A B", "ABC", "Ø", "123"):
            with self.subTest(name=name):
                layout = map_symbols.region_label_layout(box(0, 0, 1, 20), name)
                self.assertEqual([line["text"] for line in layout["label_lines"]], [name])
                self.assertFalse(layout["label_abbreviated"])

    def test_manual_name_anchor_size_and_rotation_are_not_rewritten(self):
        properties = {"label_position": [12, 30], "label_position_manual": True,
            "label_font_size": 16, "label_rotation": 23}
        before = deepcopy(properties)
        layout = map_symbols.region_label_layout(box(0, 0, 30, 100), "Nordlige fjell", properties)
        self.assertEqual((layout["label_x"], layout["label_y"]), (12, 30))
        self.assertEqual((layout["label_font_size"], layout["label_rotation"]), (16, 23))
        self.assertEqual(properties, before)

    def test_full_user_names_remain_accessible_and_escaped_in_both_languages(self):
        name = 'Nord & Sør <øy> "A"'
        region = {"id": "stable-id", "name": name,
            **map_symbols.region_label_layout(box(0, 0, 5, 100), name),
            "coast_labels": [{"code": "north", "name": "Min kyst", "label_x": 2, "label_y": 10}]}
        before = deepcopy(region)
        for language in ("nb", "en-gb"):
            with self.subTest(language=language), translation.override(language):
                html = render_to_string("home/map_region_label.html", {"region": region})
                self.assertIn('data-region-label="stable-id"', html)
                self.assertIn('tabindex="0"', html)
                self.assertIn('data-label-name="Nord &amp; Sør &lt;øy&gt; &quot;A&quot;"', html)
                self.assertIn('<title>Nord &amp; Sør &lt;øy&gt; &quot;A&quot;</title>', html)
                self.assertIn('data-label-full-name="Nord &amp; Sør &lt;øy&gt; &quot;A&quot; / Min kyst"', html)
                self.assertNotIn("<øy>", html)
        self.assertEqual(region, before)

