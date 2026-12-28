"""Geometry work is shared, while edits still appear on the next render."""
from copy import deepcopy
from unittest.mock import patch

from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from shapely.geometry import box

from . import map_symbols
from .image_import import build_topology, topology_to_svg_regions


class EditorGeometryReuseTests(SimpleTestCase):
	def setUp(self):
		map_symbols._cached_shapes.cache_clear()
		map_symbols._interior_coordinates.cache_clear()
		main = [[5, 5], [45, 5], [45, 65], [5, 65]]
		lake = [[15, 15], [35, 15], [35, 35], [15, 35]]
		island = [[65, 15], [85, 15], [85, 35], [65, 35]]
		self.topology = build_topology(100, 80, [{
			"id": "land", "polygons": [[main, lake], [island]],
			"center": [25, 25], "area_pixels": 2400,
		}])
		self.regions = [{"id": "land", "terrain": "land", "supply_center": True}]

	def test_symbols_borders_and_unassigned_share_one_decode_pass(self):
		with patch.object(map_symbols, "_cached_shapes", wraps=map_symbols._cached_shapes) as decoded_cache, patch.object(
			map_symbols, "_decode_ring", wraps=map_symbols._decode_ring,
		) as decode:
			analysis = map_symbols.geometry_analysis(self.topology)
			symbols = map_symbols.symbol_context(self.topology, self.regions, analysis=analysis)
			svg_regions = map_symbols.svg_region_context(self.topology, self.regions, analysis=analysis)
			borders = map_symbols.unique_border_path(self.topology, analysis=analysis)
			missing = map_symbols.unassigned_context(self.topology, analysis=analysis)
			self.assertEqual(decoded_cache.call_count, 1)
			self.assertEqual(decode.call_count, 3)  # Exterior, lake and separate island.
			self.assertTrue(borders)
			legacy = topology_to_svg_regions(self.topology, self.regions)
			for new, old in zip(svg_regions, legacy):
				self.assertEqual({key: new[key] for key in ("id", "name", "terrain", "supply_center", "path")},
					{key: old[key] for key in ("id", "name", "terrain", "supply_center", "path")})
			self.assertEqual(missing[0]["area"], 5600)
			self.assertTrue(map_symbols.valid_position(analysis.shapes["land"], {
				"x": symbols["land"]["sc_x"], "y": symbols["land"]["sc_y"],
			}))

	def test_manual_symbol_edits_reuse_geometry_but_read_fresh_properties(self):
		map_symbols.symbol_context(self.topology, self.regions)
		edited = deepcopy(self.topology)
		map_symbols.geometry_properties(edited, "land")["sc_position"] = {"x": 75, "y": 25}
		with patch.object(map_symbols, "_decode_ring", wraps=map_symbols._decode_ring) as decode:
			symbol = map_symbols.symbol_context(edited, self.regions)["land"]
			self.assertEqual(decode.call_count, 0)
			self.assertTrue(symbol["sc_manual"])
			self.assertEqual((symbol["sc_x"], symbol["sc_y"]), (75, 25))
			map_symbols.geometry_properties(edited, "land")["sc_position"] = {"x": 25, "y": 25}
			invalid = map_symbols.symbol_context(edited, self.regions)["land"]
			self.assertFalse(invalid["sc_manual"])  # The old label lies inside the lake.
			self.assertTrue(map_symbols.valid_position(map_symbols.topology_shapes(edited)["land"], {
				"x": invalid["sc_x"], "y": invalid["sc_y"],
			}))
			self.regions[0].update(name="Endret navn", terrain="coast", supply_center=False)
			map_symbols.geometry_properties(edited, "land")["label_position"] = [75, 25]
			rendered = map_symbols.svg_region_context(edited, self.regions)[0]
			self.assertEqual((rendered["name"], rendered["terrain"], rendered["supply_center"]), ("Endret navn", "coast", False))
			self.assertEqual((rendered["label_x"], rendered["label_y"]), (75, 25))

	def test_vector_change_invalidates_cache_and_does_not_leak_mutable_lookups(self):
		original = map_symbols.topology_shapes(self.topology)
		original_area = original["land"].area
		original["land"] = box(0, 0, 1, 1)
		self.assertEqual(map_symbols.topology_shapes(self.topology)["land"].area, original_area)
		edited = deepcopy(self.topology)
		edited["transform"] = {"scale": [2, 1], "translate": [0, 0]}
		with patch.object(map_symbols, "_decode_ring", wraps=map_symbols._decode_ring) as decode:
			changed = map_symbols.topology_shapes(edited)["land"]
			self.assertEqual(decode.call_count, 3)
			self.assertEqual(changed.area, original_area * 2)
			position = map_symbols.automatic_position(changed)
			position["x"] = -100
			self.assertTrue(map_symbols.valid_position(changed, map_symbols.automatic_position(changed)))

	def test_older_crossing_contour_is_displayed_without_rewriting_it(self):
		crossing = build_topology(100, 80, [{
			"id": "land", "polygons": [[[[10, 10], [60, 60], [10, 60], [60, 10]]]],
			"center": [20, 20], "area_pixels": 1000,
		}])
		before = deepcopy(crossing)
		analysis = map_symbols.geometry_analysis(crossing)
		self.assertTrue(analysis.shapes["land"].is_valid)
		self.assertEqual(
			map_symbols.svg_region_context(crossing, self.regions, analysis=analysis)[0]["path"],
			topology_to_svg_regions(crossing, self.regions)[0]["path"],
		)
		self.assertEqual(crossing, before)
