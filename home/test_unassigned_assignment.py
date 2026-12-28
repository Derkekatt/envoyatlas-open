"""Assignment changes the draft partition, never the source or saved map early."""
from copy import deepcopy
import tempfile
from unittest.mock import patch

import cv2
import numpy as np
from django.core.files.base import ContentFile
from django.test import override_settings
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely import union_all
from shapely.geometry import Point, box

from .testing_helpers import login_local_editor
from .geometry_repair import (
    GeometryRepairError, apply_operations, diagnose_and_repair, geometry_shapes,
    interior_position, shape_to_polygons,
)
from .geometry_views import fingerprint
from .image_import import build_topology
from .models import GeometryRepairDraft, MapTemplate


def topology(shapes):
    return build_topology(100, 80, [{"id": key, "polygons": shape_to_polygons(shape),
        "center": interior_position(shape), "area_pixels": shape.area} for key, shape in shapes.items()])


def rules(shapes):
    return {"id": "assignment-test", "version": 3, "regions": [
        {"id": key, "name": "Havet" if key == "sea" else "Mitt land", "terrain": "sea" if key == "sea" else "land",
         "region_kind": "sea" if key == "sea" else "land", "coast_override": "auto", "supply_center": key == "land"}
        for key in shapes], "connections": [], "setup": {"home_centers": {"red": ["land"]}}}


def gap_preview():
    shapes = {"land": box(0, 0, 40, 80), "sea": box(50, 0, 100, 80)}
    geometry = topology(shapes)
    geometry["objects"]["regions"]["geometries"][0]["properties"]["sc_position"] = {"x": 20, "y": 30}
    return diagnose_and_repair(rules(shapes), geometry, smoothing=0)


def assign(preview, target="land", terrain="land", **extra):
    return apply_operations(preview, [{"action": "assign", "candidate_id": preview["unassigned"][0]["id"],
        "target_id": target, "terrain": terrain, **extra}])


class AssignmentGeometryTests(SimpleTestCase):
    def test_assignment_has_exact_coverage_no_inner_line_and_preserves_metadata(self):
        preview = gap_preview()
        before = deepcopy(preview)
        result = assign(preview)
        shapes = geometry_shapes(result["geometry_data"])
        self.assertTrue(shapes["land"].equals(box(0, 0, 50, 80)))
        self.assertEqual(union_all(list(shapes.values())).area, 8000)
        self.assertEqual(shapes["land"].intersection(shapes["sea"]).area, 0)
        self.assertFalse(shapes["land"].boundary.covers(Point(40, 40)))
        self.assertEqual(result["unassigned"], [])
        self.assertEqual(result["removed_ids"], [])
        land = result["map_data"]["regions"][0]
        self.assertEqual((land["id"], land["name"], land["supply_center"], land["terrain"]), ("land", "Mitt land", True, "coast"))
        self.assertEqual(result["map_data"]["setup"], before["map_data"]["setup"])
        self.assertTrue(any(connection["from"] == "land" and connection["to"] == "sea" for connection in result["map_data"]["connections"]))
        self.assertEqual(result["geometry_data"]["objects"]["regions"]["geometries"][0]["properties"]["sc_position"], {"x": 20, "y": 30})
        self.assertEqual(result["diagnostics"]["unassigned_area"], 0)
        self.assertEqual(result["diagnostics"]["gap_area_after"], 0)
        self.assertEqual(result["diagnostics"]["overlapping_area_after"], 0)
        self.assertEqual(preview, before)

    def test_classification_is_explicit_and_must_match_target_kind(self):
        preview = gap_preview()
        for target, terrain in (("land", ""), ("land", "coast"), ("land", "sea"), ("sea", "land"), ("missing", "land")):
            with self.subTest(target=target, terrain=terrain), self.assertRaises(GeometryRepairError):
                assign(preview, target, terrain)

    def test_sea_assignment_closes_gap_without_adding_a_new_region(self):
        result = assign(gap_preview(), "sea", "sea")
        shapes = geometry_shapes(result["geometry_data"])
        self.assertTrue(shapes["sea"].equals(box(40, 0, 100, 80)))
        self.assertEqual(len(result["map_data"]["regions"]), 2)
        self.assertFalse(shapes["sea"].boundary.covers(Point(50, 40)))

    def test_separate_island_can_join_land_without_filling_sea_or_hole(self):
        main = box(0, 0, 30, 80).difference(box(10, 10, 20, 20))
        island = box(70, 20, 80, 30)
        sea = box(0, 0, 100, 80).difference(main.union(island))
        shapes = {"land": main, "sea": sea}
        preview = diagnose_and_repair(rules(shapes), topology(shapes), smoothing=0)
        self.assertEqual(len(preview["unassigned"]), 1)
        result = assign(preview)
        after = geometry_shapes(result["geometry_data"])
        self.assertEqual(after["land"].geom_type, "MultiPolygon")
        self.assertTrue(after["land"].contains(Point(75, 25)))
        self.assertFalse(after["land"].covers(Point(50, 25)))
        self.assertFalse(after["land"].covers(Point(15, 15)))
        self.assertTrue(after["sea"].equals(sea))

    def test_candidate_overlapping_existing_geometry_is_rejected(self):
        preview = gap_preview()
        preview["unassigned"][0]["polygons"] = shape_to_polygons(box(30, 0, 60, 80))
        before = deepcopy(preview)
        with self.assertRaisesMessage(GeometryRepairError, "overlapper"):
            assign(preview)
        self.assertEqual(preview, before)

    def test_unresolved_reference_collision_keeps_candidate_and_shapes(self):
        preview = gap_preview()
        candidate = preview["unassigned"][0]["id"]
        preview["map_data"]["setup"]["home_centers"]["red"].append(candidate)
        result = assign(preview)
        self.assertTrue(result["conflicts"])
        self.assertEqual(result["map_data"], preview["map_data"])
        self.assertEqual(result["unassigned"], preview["unassigned"])
        self.assertTrue(geometry_shapes(result["geometry_data"])["land"].equals(box(0, 0, 40, 80)))

    def test_draft_reanalysis_preserves_explicit_candidate_identity(self):
        preview = gap_preview()
        candidate = deepcopy(preview["unassigned"][0])
        candidate.update(id="excluded-original-id", kind="excluded_area")
        preview["geometry_data"]["unassigned"] = [candidate]
        result = diagnose_and_repair(preview["map_data"], preview["geometry_data"], smoothing=0)
        self.assertEqual(result["unassigned"][0]["id"], candidate["id"])
        self.assertEqual(result["unassigned"][0]["kind"], "excluded_area")
        self.assertEqual(len(result["unassigned"]), 1)

    def test_playable_boundary_excludes_image_margin_from_missing_area(self):
        shapes = {"land": box(10, 10, 40, 70), "sea": box(50, 10, 90, 70)}
        geometry = topology(shapes)
        geometry["playable_boundary"] = {"x": 10, "y": 10, "width": 80, "height": 60}
        preview = diagnose_and_repair(rules(shapes), geometry, smoothing=0)
        self.assertEqual(preview["diagnostics"]["unassigned_area"], 600)
        self.assertEqual(len(preview["unassigned"]), 1)
        self.assertTrue(box(10, 10, 90, 70).covers(geometry_shapes(assign(preview)["geometry_data"])["land"]))

    def test_new_import_reuses_partition_and_keeps_excluded_candidate(self):
        preview = gap_preview()
        geometry = preview["geometry_data"]
        geometry["import_partition_version"] = 1
        geometry["unassigned"][0]["kind"] = "excluded_area"
        with patch("home.geometry_repair._decode_source", side_effect=AssertionError("Source must not be reanalyzed")):
            result = diagnose_and_repair(preview["map_data"], geometry, b"unchanged original", smoothing=0)
        self.assertEqual(result["unassigned"][0]["kind"], "excluded_area")
        self.assertTrue(result["diagnostics"]["source_available"])

    def test_assigned_dark_contour_does_not_reappear_on_source_reanalysis(self):
        image = np.full((80, 100), 255, dtype=np.uint8)
        cv2.circle(image, (50, 40), 2, 0, 3)
        source = cv2.imencode(".png", image)[1].tobytes()
        shapes = {"sea": box(0, 0, 100, 80)}
        preview = diagnose_and_repair(rules(shapes), topology(shapes), source, smoothing=0)
        self.assertEqual(len(preview["unassigned"]), 1)
        assigned = assign(preview, "sea", "sea")
        repeated = diagnose_and_repair(assigned["map_data"], assigned["geometry_data"], source, smoothing=0)
        self.assertEqual(repeated["unassigned"], [])
        self.assertEqual(geometry_shapes(repeated["geometry_data"])["sea"].area, 8000)


# This fixture deliberately exercises the DEBUG-only ownerless local workshop.
@override_settings(DEBUG=True)
class AssignmentWorkflowTests(TestCase):
    def setUp(self):
        login_local_editor(self)
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        settings = override_settings(MEDIA_ROOT=directory.name)
        settings.enable()
        self.addCleanup(settings.disable)
        preview = gap_preview()
        self.map = MapTemplate.objects.create(name="Isolert tildelingstest", map_data=preview["map_data"], geometry_data=preview["geometry_data"])
        image = np.full((80, 100), 255, dtype=np.uint8)
        self.source = cv2.imencode(".png", image)[1].tobytes()
        self.map.source_image.save("assignment-source.png", ContentFile(self.source))
        self.before = deepcopy((self.map.map_data, self.map.geometry_data))
        self.draft = GeometryRepairDraft.objects.create(map_template=self.map, base_fingerprint=fingerprint(self.map),
            preview_data={"initial": preview, "current": deepcopy(preview), "operations": []})
        self.update = reverse("geometry_update", kwargs={"map_id": self.map.id, "draft_id": self.draft.id})
        self.review = reverse("geometry_review", kwargs={"map_id": self.map.id, "draft_id": self.draft.id})
        self.fields = {"action": "assign", "candidate_id": preview["unassigned"][0]["id"], "target_id": "land", "terrain": "land"}

    def test_confirmation_is_required_before_changing_preview(self):
        self.assertEqual(self.client.post(self.update, self.fields).status_code, 302)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data["current"], self.draft.preview_data["initial"])

    def test_preview_marks_added_area_and_cancel_leaves_saved_map_untouched(self):
        self.assertEqual(self.client.post(self.update, {**self.fields, "confirm_metadata": "on"}).status_code, 302)
        self.map.refresh_from_db()
        self.assertEqual((self.map.map_data, self.map.geometry_data), self.before)
        page = self.client.get(self.review)
        self.assertContains(page, "Tilføyd i dette utkastet")
        self.assertContains(page, 'data-layer="assignment-preview"')
        self.assertEqual(page.context["assigned_areas"][0]["target_id"], "land")
        self.assertEqual(page.context["unassigned_regions"], [])
        self.client.post(reverse("geometry_cancel", kwargs={"map_id": self.map.id, "draft_id": self.draft.id}))
        self.map.refresh_from_db()
        self.assertEqual((self.map.map_data, self.map.geometry_data), self.before)
        with self.map.source_image.open("rb") as source:
            self.assertEqual(source.read(), self.source)

    def test_accept_persists_assignment_markers_sc_and_reloads_geometry(self):
        self.client.post(self.update, {**self.fields, "confirm_metadata": "on"})
        accept = reverse("geometry_accept", kwargs={"map_id": self.map.id, "draft_id": self.draft.id})
        self.assertEqual(self.client.post(accept, {"confirm_changes": "on"}).status_code, 302)
        self.map.refresh_from_db()
        self.assertEqual(geometry_shapes(self.map.geometry_data)["land"].area, 4000)
        self.assertEqual(self.map.geometry_data["unassigned"], [])
        self.assertEqual(self.map.geometry_data["resolved_candidates"][self.fields["candidate_id"]]["target_id"], "land")
        self.assertEqual(self.map.map_data["version"], 4)
        page = self.client.get(reverse("map_editor", kwargs={"map_id": self.map.id}))
        self.assertEqual(page.status_code, 200)
        land = next(region for region in page.context["svg_regions"] if region["id"] == "land")
        self.assertEqual((land["sc_x"], land["sc_y"]), (20, 30))
        self.assertTrue(land["supply_center"])
        with self.map.source_image.open("rb") as source:
            self.assertEqual(source.read(), self.source)

    def test_reset_restores_unassigned_area_before_acceptance(self):
        self.client.post(self.update, {**self.fields, "confirm_metadata": "on"})
        self.client.post(self.update, {"action": "reset"})
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data["current"], self.draft.preview_data["initial"])
        self.assertEqual(self.draft.preview_data["operations"], [])
