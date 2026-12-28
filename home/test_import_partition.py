import base64
from unittest.mock import patch

import cv2
import numpy as np
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from shapely import contains_xy, coverage_is_valid, union_all
from shapely.geometry import Point, box

from .geometry_repair import geometry_shapes, polygons_to_shape
from .image_import import ImageImportError, analyze_image


def png(image):
    return cv2.imencode(".png", image)[1].tobytes()


def coverage(result):
    shapes = geometry_shapes(result["geometry_data"])
    shapes.update({candidate["id"]: polygons_to_shape(candidate["polygons"]) for candidate in result["unassigned"]})
    return shapes


class ImportPartitionTests(SimpleTestCase):
    def assert_exact_coverage(self, result):
        boundary = result["playable_boundary"]
        chosen = box(boundary["x"], boundary["y"], boundary["x"] + boundary["width"], boundary["y"] + boundary["height"])
        shapes = list(coverage(result).values())
        combined = union_all(shapes)
        self.assertAlmostEqual(chosen.symmetric_difference(combined).area, 0, places=7)
        self.assertAlmostEqual(sum(shape.area for shape in shapes) - combined.area, 0, places=7)
        self.assertTrue(coverage_is_valid(np.asarray(shapes, dtype=object)))
        self.assertEqual(result["diagnostics"]["pixel_gap_area"], 0)
        self.assertEqual(result["diagnostics"]["pixel_overlapping_area"], 0)
        self.assertEqual(result["diagnostics"]["vector_gap_area"], 0)
        self.assertEqual(result["diagnostics"]["vector_overlapping_area"], 0)

    def test_thin_and_thick_lines_are_shared_coverage_not_white_strips(self):
        for thickness in (1, 3, 11, 25):
            with self.subTest(thickness=thickness):
                image = np.full((100, 160), 255, np.uint8)
                cv2.line(image, (80, 0), (80, 99), 0, thickness)
                result = analyze_image(png(image), "line.png", 90, 1)
                self.assertEqual(len(result["regions"]), 2)
                self.assertFalse(result["unassigned"])
                self.assert_exact_coverage(result)
                shapes = list(geometry_shapes(result["geometry_data"]).values())
                boundary = shapes[0].boundary.intersection(shapes[1].boundary)
                self.assertEqual(boundary.length, 100)
                self.assertLess(abs(boundary.centroid.x - 80.5), 1.1)
                self.assertEqual(result["diagnostics"]["border_pixels_assigned"], int(np.count_nonzero(image == 0)))
                geometries = result["geometry_data"]["objects"]["regions"]["geometries"]
                references = [{ref if ref >= 0 else ~ref for ring in geometry["arcs"] for ref in ring} for geometry in geometries]
                self.assertTrue(references[0] & references[1])

    def test_curved_diagonal_three_way_junction_remains_exact_after_smoothing(self):
        image = np.full((180, 240), 255, np.uint8)
        curve = np.array([[120, 0], [113, 25], [130, 45], [110, 70], [120, 90]], np.int32)
        cv2.polylines(image, [curve], False, 0, 7)
        cv2.line(image, (120, 90), (0, 179), 0, 7)
        cv2.line(image, (120, 90), (239, 179), 0, 7)
        results = [analyze_image(png(image), "junction.png", 90, 1, detail_tolerance=value) for value in (0, .35, 1.5)]
        for result in results:
            self.assertEqual(len(result["regions"]), 3)
            self.assertFalse(result["unassigned"])
            self.assert_exact_coverage(result)
            shapes = list(geometry_shapes(result["geometry_data"]).values())
            for index, shape in enumerate(shapes):
                for other in shapes[index + 1:]:
                    self.assertGreater(shape.boundary.intersection(other.boundary).length, 0)

    def test_four_way_junction_has_no_pixel_or_vector_hole(self):
        image = np.full((121, 121), 255, np.uint8)
        cv2.line(image, (60, 0), (60, 120), 0, 13)
        cv2.line(image, (0, 60), (120, 60), 0, 13)
        result = analyze_image(png(image), "cross.png", 90, 1, detail_tolerance=1)
        self.assertEqual(len(result["regions"]), 4)
        self.assert_exact_coverage(result)

    def test_filtered_bright_island_is_candidate_not_filled_with_neighbor(self):
        image = np.full((100, 140), 255, np.uint8)
        cv2.circle(image, (70, 50), 6, 0, 2)
        result = analyze_image(png(image), "island.png", 90, 100)
        self.assertEqual(len(result["regions"]), 1)
        self.assertEqual(len(result["unassigned"]), 1)
        candidate = result["unassigned"][0]
        self.assertEqual(candidate["kind"], "omitted_area")
        self.assertNotIn("terrain", candidate)
        self.assertTrue(polygons_to_shape(candidate["polygons"]).contains(Point(70, 50)))
        self.assertFalse(next(iter(geometry_shapes(result["geometry_data"]).values())).contains(Point(70, 50)))
        self.assertGreater(result["diagnostics"]["omitted_area_pixels"], 0)
        self.assert_exact_coverage(result)

    def test_small_retained_island_and_two_pixel_strait_do_not_disappear(self):
        image = np.full((100, 160), 255, np.uint8)
        # Two elongated enclosed shapes, with a narrow bright channel between
        # their black borders. All interiors survive because minimum_area=1.
        cv2.rectangle(image, (35, 10), (77, 89), 0, 1)
        cv2.rectangle(image, (80, 10), (125, 89), 0, 1)
        cv2.rectangle(image, (8, 8), (12, 12), 0, 1)
        result = analyze_image(png(image), "strait.png", 90, 1, detail_tolerance=1.5)
        self.assertEqual(len(result["regions"]), 4)
        self.assertFalse(result["unassigned"])
        shapes = list(geometry_shapes(result["geometry_data"]).values())
        channel_owner = next(shape for shape in shapes if shape.contains(Point(79, 50)))
        self.assertFalse(channel_owner.contains(Point(50, 50)))
        self.assertFalse(channel_owner.contains(Point(100, 50)))
        self.assertTrue(any(shape.contains(Point(10, 10)) for shape in shapes))
        self.assert_exact_coverage(result)

    def test_dark_only_island_or_text_remains_unclassified(self):
        image = np.full((70, 100), 255, np.uint8)
        cv2.circle(image, (50, 35), 3, 0, -1)
        result = analyze_image(png(image), "dark.png", 90, 1)
        self.assertEqual(len(result["unassigned"]), 1)
        self.assertEqual(result["unassigned"][0]["kind"], "dark_island")
        self.assertNotIn("terrain", result["unassigned"][0])
        self.assertEqual(result["diagnostics"]["border_pixels_assigned"], 0)
        self.assert_exact_coverage(result)

    def test_broad_black_shape_is_not_automatically_nearest_filled(self):
        image = np.full((100, 180), 255, np.uint8)
        image[:, 50:130] = 0
        result = analyze_image(png(image), "broad.png", 90, 1, border_limit=8)
        self.assertEqual(len(result["regions"]), 2)
        self.assertEqual(len(result["unassigned"]), 1)
        self.assertEqual(result["unassigned"][0]["kind"], "ambiguous_dark")
        self.assertTrue(polygons_to_shape(result["unassigned"][0]["polygons"]).contains(Point(90, 50)))
        self.assertLess(result["diagnostics"]["border_pixels_assigned"], 8000)
        self.assert_exact_coverage(result)

    def test_crop_keeps_original_coordinates_and_excludes_only_chosen_outside(self):
        image = np.full((150, 200), 255, np.uint8)
        cv2.line(image, (100, 0), (100, 149), 0, 7)
        boundary = {"x": 40, "y": 30, "width": 120, "height": 80}
        result = analyze_image(png(image), "crop.png", 90, 1, playable_boundary=boundary)
        self.assertEqual((result["width"], result["height"]), (200, 150))
        self.assertEqual(result["playable_boundary"], boundary)
        self.assertEqual(result["diagnostics"]["analysis_width"], 120)
        self.assertEqual(result["diagnostics"]["analysis_height"], 80)
        self.assertFalse(result["diagnostics"]["downscaled"])
        self.assert_exact_coverage(result)
        for shape in coverage(result).values():
            self.assertTrue(box(40, 30, 160, 110).covers(shape))

    def test_full_resolution_tiny_details_are_not_silently_resized(self):
        image = np.full((400, 1700), 255, np.uint8)
        cv2.rectangle(image, (1000, 195), (1004, 199), 0, 1)
        original = png(image)
        result = analyze_image(original, "large.png", 90, 1)
        self.assertEqual((result["width"], result["height"]), (1700, 400))
        self.assertEqual((result["diagnostics"]["analysis_width"], result["diagnostics"]["analysis_height"]), (1700, 400))
        self.assertEqual(len(result["regions"]), 2)
        self.assertTrue(any(shape.contains(Point(1002, 197)) for shape in coverage(result).values()))
        self.assertEqual(original, png(image))
        self.assert_exact_coverage(result)

    def test_diagnostic_rasters_keep_original_dimensions_and_area_counts(self):
        image = np.full((70, 100), 255, np.uint8)
        cv2.line(image, (50, 0), (50, 69), 0, 7)
        result = analyze_image(png(image), "mask.png", 90, 1)
        for key in ("boundary_mask_data_url", "partition_data_url"):
            data = base64.b64decode(result["diagnostic_layers"][key].split(",", 1)[1])
            decoded = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_UNCHANGED)
            self.assertEqual(decoded.shape[:2], image.shape)
        self.assertEqual(result["diagnostics"]["light_pixels"] + result["diagnostics"]["dark_pixels"], image.size)

    def test_oversized_header_is_rejected_before_decode_and_without_resize(self):
        fake_png = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + (9000).to_bytes(4, "big") + (5).to_bytes(4, "big")
        with patch("home.image_import.cv2.imdecode") as decoder:
            with self.assertRaisesMessage(ImageImportError, "Bildet er ikke nedskalert"):
                analyze_image(fake_png, "oversize.png", 90, 1)
            decoder.assert_not_called()

    def test_invalid_bounds_and_detail_are_rejected_not_clamped(self):
        image = png(np.full((40, 50), 255, np.uint8))
        invalid = ({"detail_tolerance": -1}, {"detail_tolerance": 2.1}, {"border_limit": 0},
                   {"border_limit": 129}, {"playable_boundary": {"x": 40, "y": 0, "width": 20, "height": 10}},
                   {"playable_boundary": {"x": .5, "y": 0, "width": 20, "height": 10}})
        for settings in invalid:
            with self.subTest(settings=settings):
                with self.assertRaises(ImageImportError):
                    analyze_image(image, "settings.png", 90, 1, **settings)

    def test_raster_complexity_is_rejected_with_choices_before_rectangle_allocation(self):
        image = np.full((40, 50), 255, np.uint8)
        cv2.line(image, (25, 0), (25, 39), 0, 3)
        with patch("home.import_partition.MAX_IMPORT_RASTER_RUNS", 2):
            with patch("home.geometry_repair._raster_shapes") as rectangle_builder:
                with self.assertRaisesMessage(ImageImportError, "Bildet er ikke nedskalert automatisk"):
                    analyze_image(png(image), "complex.png", 90, 1)
                rectangle_builder.assert_not_called()

    def test_adaptive_smoothing_keeps_all_small_faces_exact_and_neighbors_shared(self):
        image = np.full((200, 300), 255, np.uint8)
        curve = np.array([[150 + int(10 * np.sin(y / 12)), y] for y in range(200)], np.int32)
        cv2.polylines(image, [curve], False, 0, 5)
        cv2.circle(image, (75, 60), 4, 0, 2)
        cv2.circle(image, (220, 80), 3, 0, -1)
        before = analyze_image(png(image), "protected.png", 90, 1, detail_tolerance=0)
        after = analyze_image(png(image), "protected.png", 90, 1, detail_tolerance=.75)
        before_shapes = coverage(before)
        after_shapes = coverage(after)
        after_names = {region["name"]: region["id"] for region in after["regions"]}
        matched = {region["id"]: after_names[region["name"]] for region in before["regions"]}
        matched.update({candidate["id"]: candidate["id"] for candidate in before["unassigned"]})
        protected = [key for key, shape in before_shapes.items() if shape.area <= 256]
        self.assertGreaterEqual(len(protected), 2)
        for key in protected:
            self.assertTrue(before_shapes[key].equals(after_shapes[matched[key]]))
        for key, shape in before_shapes.items():
            before_parts = list(shape.geoms) if shape.geom_type == "MultiPolygon" else [shape]
            changed = after_shapes[matched[key]]
            after_parts = list(changed.geoms) if changed.geom_type == "MultiPolygon" else [changed]
            self.assertEqual((len(before_parts), sum(len(part.interiors) for part in before_parts)),
                             (len(after_parts), sum(len(part.interiors) for part in after_parts)))
            for other_key, other in before_shapes.items():
                if key == other_key:
                    continue
                self.assertEqual(shape.boundary.intersection(other.boundary).length > 0,
                                 changed.boundary.intersection(after_shapes[matched[other_key]].boundary).length > 0)
        self.assertEqual(after["diagnostics"]["detail_tolerance_applied"], .75)
        self.assertLess(after["diagnostics"]["points_after"], before["diagnostics"]["points_after"])
        self.assert_exact_coverage(after)

    def test_curved_two_pixel_strait_remains_connected_under_adaptive_smoothing(self):
        image = np.full((220, 150), 255, np.uint8)
        left = np.array([[65 + int(7 * np.sin(y / 20)), y] for y in range(220)], np.int32)
        right = left + np.array([3, 0])
        cv2.polylines(image, [left, right], False, 0, 1)
        raw = analyze_image(png(image), "curved-strait.png", 90, 1, detail_tolerance=0)
        smoothed = analyze_image(png(image), "curved-strait.png", 90, 1, detail_tolerance=.75)
        self.assertEqual(len(raw["regions"]), 3)
        self.assertEqual(len(smoothed["regions"]), 3)
        owner = next(shape for shape in geometry_shapes(smoothed["geometry_data"]).values()
                     if shape.contains(Point(float(left[100, 0]) + 1.5, 100.5)))
        self.assertEqual(owner.geom_type, "Polygon")
        self.assertTrue(owner.intersects(box(0, 0, 150, 1)))
        self.assertTrue(owner.intersects(box(0, 219, 150, 220)))
        self.assert_exact_coverage(smoothed)

    def test_curved_diagonal_channel_keeps_original_two_white_pixel_centres(self):
        image = np.full((141, 220), 255, np.uint8)
        left = np.array([[50 + int(50 * y / 140) + int(3 * np.sin(y / 20)), y] for y in range(141)], np.int32)
        right = left + np.array([3, 0])
        cv2.polylines(image, [left, right], False, 0, 1)
        _, components, _, _ = cv2.connectedComponentsWithStats((image > 90).astype(np.uint8), connectivity=4)
        channel_label = int(components[70, left[70, 0] + 1])
        rows, columns = np.nonzero(components == channel_label)
        raw = analyze_image(png(image), "diagonal-channel.png", 90, 1, detail_tolerance=0)
        smoothed = analyze_image(png(image), "diagonal-channel.png", 90, 1)
        source_region = raw["regions"][channel_label - 1]
        matching = next(region for region in smoothed["regions"] if region["name"] == source_region["name"])
        shapes = geometry_shapes(smoothed["geometry_data"])
        channel = shapes[matching["id"]]
        self.assertTrue(np.all(contains_xy(channel, columns + .5, rows + .5)))
        # Include any tiny bright pocket caused by the source's diagonal
        # one-pixel contour; it must keep its owner too, rather than disappear.
        self.assertEqual(len(smoothed["regions"]), len(raw["regions"]))
        for label, region in enumerate(smoothed["regions"], 1):
            seed_rows, seed_columns = np.nonzero(components == label)
            self.assertTrue(np.all(contains_xy(shapes[region["id"]], seed_columns + .5, seed_rows + .5)))
        self.assertEqual(channel.geom_type, "Polygon")
        self.assert_exact_coverage(smoothed)
