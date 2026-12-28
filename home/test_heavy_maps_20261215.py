"""Huge maps (15 December 2026): exact local coast placement and the heavy-map lock."""
import math
import random
import threading
import time

from django.test import SimpleTestCase
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points

from home import heavy_maps
from home.heavy_maps import HEAVY_ARC_POINTS, arc_points, heavy_map, is_heavy
from home.map_layout import _inner_candidates, _shore_coordinates


def jagged_region(points=4000, seed=7):
    """A large, ragged province with a lake, like a traced historical border."""
    generator = random.Random(seed)
    outline = []
    for index in range(points):
        angle = 2 * math.pi * index / points
        radius = 400 + 40 * math.sin(angle * 23) + generator.uniform(-6, 6)
        outline.append((1000 + radius * math.cos(angle), 800 + radius * math.sin(angle)))
    lake = [(1050 + 60 * math.cos(a / 40 * 2 * math.pi), 820 + 30 * math.sin(a / 40 * 2 * math.pi)) for a in range(40)]
    return Polygon(outline, [lake])


def full_candidates(part, samples, inset):
    inner = part.buffer(-inset)
    if inner.is_empty:
        return []
    return [(nearest_points(inner, point)[0], index) for index, point in enumerate(samples)]


class LocalErosionTests(SimpleTestCase):
    def assert_same(self, part, samples, inset):
        expected = full_candidates(part, samples, inset)
        found = _inner_candidates(part, samples, inset)
        self.assertEqual([index for _, index in found], [index for _, index in expected])
        for (point, _), (other, _) in zip(found, expected):
            self.assertLess(point.distance(other), 1e-6)

    def test_the_window_gives_exactly_the_point_from_eroding_the_whole_region(self):
        part = jagged_region()
        boundary = part.exterior
        for inset in (14.0, 6.0, 1.5):
            samples = [boundary.interpolate(fraction, normalized=True) for fraction in (.5, .35, .65, .2, .8, .03, .91)]
            self.assert_same(part, samples, inset)

    def test_a_thin_peninsula_falls_back_to_the_whole_region_and_still_agrees(self):
        # The sample sits on a strip narrower than twice the inset: no interior
        # point is near it, so the window cannot answer and the region is used.
        body = Polygon([(0, 0), (200, 0), (200, 200), (0, 200)])
        strip = Polygon([(200, 95), (420, 95), (420, 105), (200, 105)])
        part = body.union(strip)
        samples = [Point(410, 105), Point(300, 95), Point(100, 0)]
        with self.subTest("fallback"):
            self.assert_same(part, samples, 8.0)
        # Nothing left at all: both return no candidates.
        self.assertEqual(_inner_candidates(strip, [Point(300, 95)], 8.0), [])

    def test_fleet_positions_on_a_large_ragged_coast_match_the_old_calculation(self):
        part = jagged_region(seed=11)
        coords = list(part.exterior.coords)
        shore = LineString(coords[100:900])

        def old(shape, shore):
            # The calculation before 15 December 2026, with the whole region eroded.
            import home.map_layout as layout
            original = layout._inner_candidates
            layout._inner_candidates = full_candidates
            try:
                return _shore_coordinates.__wrapped__(shape, shore)
            finally:
                layout._inner_candidates = original

        new = _shore_coordinates.__wrapped__(part, shore)
        self.assertLess(math.dist(new, old(part, shore)), 1e-6)
        self.assertTrue(part.contains(Point(new)))


class HeavyMapLockTests(SimpleTestCase):
    def geometry(self, points):
        return {"arcs": [[[0, 0]] * points]}

    def test_only_maps_with_many_outline_points_count_as_heavy(self):
        self.assertEqual(arc_points(self.geometry(1200)), 1200)
        self.assertEqual(arc_points({}), 0)
        self.assertEqual(arc_points(None), 0)
        self.assertEqual(arc_points({"arcs": "bad"}), 0)
        self.assertFalse(is_heavy(self.geometry(HEAVY_ARC_POINTS - 1)))
        self.assertTrue(is_heavy(self.geometry(HEAVY_ARC_POINTS)))

    def overlap(self, geometry):
        """Run two threads through heavy_map; report whether they overlapped."""
        inside, overlapped = [], []
        guard = threading.Lock()
        ready = threading.Barrier(2)

        def work():
            ready.wait(5)
            with heavy_map(geometry):
                with guard:
                    inside.append(1)
                    overlapped.append(len(inside) > 1)
                time.sleep(.05)
                with guard:
                    inside.pop()

        threads = [threading.Thread(target=work) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(5)
        return any(overlapped)

    def test_two_threads_never_build_a_huge_map_at_the_same_time(self):
        self.assertFalse(self.overlap(self.geometry(HEAVY_ARC_POINTS)))

    def test_ordinary_maps_never_wait_for_each_other(self):
        self.assertTrue(self.overlap(self.geometry(100)))

    def test_the_lock_is_reentrant_for_nested_layout_calls(self):
        heavy = self.geometry(HEAVY_ARC_POINTS)
        with heavy_map(heavy):
            with heavy_map(heavy):
                self.assertTrue(heavy_maps._lock._is_owned())
        self.assertFalse(heavy_maps._lock._is_owned())
