"""Reuse the stored map layout without changing map or private orders.

Before 15 December 2026 a play response passed its request-local anchors and
coasts to map_preview. Now every picture of a map is built from one stored
layout (stored_layout.py); these tests use a computed layout without a database.
"""
from copy import deepcopy
from unittest.mock import patch

from .party_views import map_preview
from .stored_layout import compute_layout
from .test_coast_names import coast_board
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase


class PlayMapReuseTests(SimpleTestCase):
    def test_a_given_layout_preserves_exact_preview_and_inputs(self):
        board, geometry, _ = coast_board()
        data = {"nations": [{"id": "red", "name": "Red", "color": "#ab342d"}],
                "territories": {"port": "red"}, "supply_centers": {"port": "red"},
                "units": [{"region": "port/south", "type": "Fleet", "nation": "red"}]}
        before = deepcopy((board, geometry, data))
        layout = compute_layout(board, geometry)
        expected = map_preview(board, geometry, data, layout=layout)
        untouched_layout = deepcopy(layout)
        with patch("home.coast_names.coast_display_context", side_effect=AssertionError("coasts recalculated")), \
                patch("home.map_layout.unit_anchor_context", side_effect=AssertionError("anchors recalculated")):
            actual = map_preview(board, geometry, data, layout=layout)
        self.assertEqual(actual, expected)
        self.assertEqual((board, geometry, data), before)
        self.assertEqual(layout, untouched_layout)
        actual["regions"][0]["fill"] = "changed response only"
        self.assertEqual(map_preview(board, geometry, data, layout=layout), expected)

    def test_ownership_and_units_remain_fresh_with_shared_layout(self):
        board, geometry, _ = coast_board()
        layout = compute_layout(board, geometry)
        first = map_preview(board, geometry, {"units": [{"region": "port/north", "type": "Fleet", "nation": "red"}]}, layout=layout)
        second = map_preview(board, geometry, {}, layout=layout)
        by_id = lambda preview: {item["id"]: item for item in preview["regions"]}
        self.assertEqual(by_id(first)["port"]["unit_type"], "Fleet")
        self.assertEqual(by_id(second)["port"]["unit_type"], "")
        self.assertEqual(by_id(first)["port"]["path"], by_id(second)["port"]["path"])
