"""Saved wizard coast settings and accepted geometry repairs use the same rules."""
from copy import deepcopy
from pathlib import Path
import tempfile
from unittest.mock import patch

import cv2
import numpy as np
from django.core.files.base import ContentFile
from django.test import override_settings
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely.geometry import MultiPolygon, box

from .testing_helpers import login_local_editor
from .image_import import analyze_image, build_topology
from .map_symbols import geometry_properties, topology_shapes
from .models import GeometryRepairDraft, MapTemplate


def topology_from_shapes(shapes, width=100, height=80):
    regions = []
    for region_id, shape in shapes.items():
        parts = list(shape.geoms) if shape.geom_type == "MultiPolygon" else [shape]
        polygons = [[list(part.exterior.coords)] + [list(ring.coords) for ring in part.interiors] for part in parts]
        center = shape.representative_point()
        regions.append({"id": region_id, "polygons": polygons, "center": [center.x, center.y], "area_pixels": shape.area})
    return build_topology(width, height, regions)


def regions_by_id(map_data):
    return {region["id"]: region for region in map_data["regions"]}


# This fixture deliberately exercises the DEBUG-only ownerless local workshop.
@override_settings(DEBUG=True)
class CoastWorkflowTests(TestCase):
    def setUp(self):
        login_local_editor(self)
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        media_settings = override_settings(MEDIA_ROOT=media.name)
        media_settings.enable()
        self.addCleanup(media_settings.disable)
        self.map = self.create_map({"main": box(0, 0, 50, 80), "neighbor": box(50, 0, 100, 80)})
        self.editor = reverse("map_editor", kwargs={"map_id": self.map.id})
        self.save_url = reverse("wizard_save", kwargs={"map_id": self.map.id})

    def create_map(self, shapes, regions=None, geometry=None):
        if regions is None:
            regions = [{"id": region_id, "name": f"Navn {region_id}", "terrain": "land", "supply_center": region_id == "main",
                        "region_kind": "land", "coast_override": "auto"} for region_id in shapes]
        return MapTemplate.objects.create(name="Isolert kysttest", map_data={
            "id": "stable-rules-id", "schema_version": 1, "version": 7,
            "regions": regions, "connections": [],
        }, geometry_data=geometry or topology_from_shapes(shapes), editor_state={"step": 3, "import_accepted": True})

    def save(self, changes=(), step=3):
        self.map.refresh_from_db()
        return self.client.post(self.save_url, {
            "revision": self.map.map_data["version"], "step": step,
            "selected_region_id": self.map.map_data["regions"][0]["id"],
            "changes": list(changes), "ui": {},
        }, content_type="application/json")

    def test_save_calculates_neighboring_coast_and_returns_all_derived_regions(self):
        response = self.save([{"id": "neighbor", "region_kind": "sea"}])
        self.assertEqual(response.status_code, 200, response.content)
        self.map.refresh_from_db()
        regions = regions_by_id(self.map.map_data)
        self.assertEqual((regions["main"]["terrain"], regions["neighbor"]["terrain"]), ("coast", "sea"))
        self.assertEqual(regions["main"]["coast_override"], "auto")
        self.assertTrue(regions["main"]["supply_center"])
        payload = response.json()
        self.assertEqual(payload["revision"], 8)
        self.assertEqual(payload["step"], 3)
        returned = {region["id"]: region for region in payload["regions"]}
        self.assertEqual(set(returned), set(regions))
        for region_id in regions:
            for key in ("terrain", "region_kind", "coast_override", "supply_center"):
                self.assertEqual(returned[region_id][key], regions[region_id][key])

    def test_saving_terrain_preserves_geometry_names_ids_sc_position_and_setup(self):
        self.map.map_data["start_setup"] = {"units": [{"region_id": "main", "power": "red", "type": "army"}]}
        self.map.map_data["connections"] = [{"from": "main", "to": "neighbor", "modes": ["army"]}]
        regions_by_id(self.map.map_data)["main"]["fleet_coasts"] = ["north", "south"]
        geometry_properties(self.map.geometry_data, "main")["sc_position"] = {"x": 25, "y": 40}
        self.map.save()
        geometry_before = deepcopy(self.map.geometry_data)
        rules_before = deepcopy(self.map.map_data)
        response = self.save([{"id": "neighbor", "region_kind": "sea"}])
        self.assertEqual(response.status_code, 200, response.content)
        self.map.refresh_from_db()
        self.assertEqual(self.map.geometry_data, geometry_before)
        self.assertEqual(self.map.map_data["id"], rules_before["id"])
        self.assertEqual(self.map.map_data["start_setup"], rules_before["start_setup"])
        # Terrain changes now prepare coasts and their derived movement graph
        # before step four. Preserve authored data, but do not suppress the
        # legitimate new sea-to-coast fleet edge. The old army edge has become
        # invalid and must remain a visible conflict, never silently vanish.
        authored = [edge for edge in self.map.map_data["connections"]
                    if not edge.get("geometry_generated") and not edge.get("manual_override")]
        self.assertEqual(authored, rules_before["connections"])
        state = self.map.map_data["connection_state"]
        self.assertEqual(state["authored_connections"], rules_before["connections"])
        generated = [edge for edge in self.map.map_data["connections"] if edge.get("geometry_generated")]
        self.assertEqual(generated, [{"from": "main", "to": "neighbor", "modes": ["fleet"], "geometry_generated": True}])
        manual_conflicts = [item for item in state["conflicts"] if item["code"] == "invalid_authored_connection"]
        self.assertEqual([(item["from"], item["to"], item["mode"]) for item in manual_conflicts],
                         [("main", "neighbor", "army")])
        self.assertFalse(response.json()["graph"]["export_ready"])
        for after, before in zip(self.map.map_data["regions"], rules_before["regions"]):
            for key in ("id", "name", "supply_center"):
                self.assertEqual(after[key], before[key])
        self.assertEqual(regions_by_id(self.map.map_data)["main"]["fleet_coasts"], ["north", "south"])
        reloaded = self.client.get(self.editor)
        self.assertEqual(reloaded.status_code, 200)
        self.assertEqual(regions_by_id(reloaded.context["map_data"])["main"]["sc_position"], {"x": 25, "y": 40})

    def test_forced_inland_and_forced_coast_survive_save_recompute_and_reload(self):
        response = self.save([{"id": "neighbor", "region_kind": "sea"}, {"id": "main", "coast_override": "inland"}])
        self.assertEqual(response.status_code, 200, response.content)
        reloaded = self.client.get(self.editor)
        main = regions_by_id(reloaded.context["map_data"])["main"]
        self.assertEqual((main["terrain"], main["coast_override"]), ("land", "inland"))
        response = self.save([{"id": "neighbor", "region_kind": "land"}, {"id": "main", "coast_override": "coast"}])
        self.assertEqual(response.status_code, 200, response.content)
        reloaded = self.client.get(self.editor)
        main = regions_by_id(reloaded.context["map_data"])["main"]
        self.assertEqual((main["terrain"], main["coast_override"]), ("coast", "coast"))
        response = self.save([{"id": "main", "coast_override": "auto"}])
        self.assertEqual(response.status_code, 200, response.content)
        self.map.refresh_from_db()
        self.assertEqual(regions_by_id(self.map.map_data)["main"]["terrain"], "land")

    def test_sea_roundtrip_preserves_dormant_coast_override(self):
        response = self.save([{"id": "neighbor", "coast_override": "coast"}])
        self.assertEqual(response.status_code, 200, response.content)
        response = self.save([{"id": "neighbor", "region_kind": "sea"}])
        self.assertEqual(response.status_code, 200, response.content)
        sea = regions_by_id(self.client.get(self.editor).context["map_data"])["neighbor"]
        self.assertEqual((sea["terrain"], sea["coast_override"]), ("sea", "coast"))
        response = self.save([{"id": "neighbor", "region_kind": "land"}])
        self.assertEqual(response.status_code, 200, response.content)
        reloaded = self.client.get(self.editor)
        neighbor = regions_by_id(reloaded.context["map_data"])["neighbor"]
        self.assertEqual((neighbor["terrain"], neighbor["coast_override"]), ("coast", "coast"))

    def test_corner_contact_does_not_create_coast_on_save(self):
        self.map.geometry_data = topology_from_shapes({"main": box(0, 0, 50, 40), "neighbor": box(50, 40, 100, 80)})
        self.map.save(update_fields=["geometry_data"])
        response = self.save([{"id": "neighbor", "region_kind": "sea"}])
        self.assertEqual(response.status_code, 200, response.content)
        self.map.refresh_from_db()
        self.assertEqual(regions_by_id(self.map.map_data)["main"]["terrain"], "land")

    def test_invalid_override_rejects_entire_save_without_partial_edits(self):
        before = deepcopy((self.map.map_data, self.map.geometry_data, self.map.editor_state))
        response = self.save([{"id": "main", "name": "Skal ikke lagres", "coast_override": "invalid"}])
        self.assertEqual(response.status_code, 400)
        self.map.refresh_from_db()
        self.assertEqual((self.map.map_data, self.map.geometry_data, self.map.editor_state), before)

    def test_navigation_and_name_save_do_not_recompute_coast_or_geometry(self):
        before_geometry = deepcopy(self.map.geometry_data)
        with patch("home.editor_workflow.recompute_terrain") as recompute:
            response = self.save(step=4)
            self.assertEqual(response.status_code, 200, response.content)
            response = self.save([{"id": "main", "name": "Kun nytt navn"}], step=4)
            self.assertEqual(response.status_code, 200, response.content)
            recompute.assert_not_called()
        self.map.refresh_from_db()
        self.assertEqual(self.map.geometry_data, before_geometry)
        self.assertEqual(regions_by_id(self.map.map_data)["main"]["terrain"], "land")
        self.assertEqual(self.map.editor_state["step"], 4)

    def test_first_visit_to_step_three_initializes_legacy_coast_only_once(self):
        main, neighbor = self.map.map_data["regions"]
        for region in (main, neighbor):
            region.pop("region_kind")
            region.pop("coast_override")
        neighbor["terrain"] = "sea"
        self.map.map_data["regions"].append({"id": "legacy-coast", "name": "Manuelt valgt kyst", "terrain": "coast", "supply_center": False})
        self.map.geometry_data = topology_from_shapes({
            "main": box(0, 0, 50, 80), "neighbor": box(50, 0, 100, 80), "legacy-coast": box(110, 0, 120, 20),
        }, width=130)
        self.map.save()
        before = deepcopy(self.map.geometry_data)
        first = self.save(step=3)
        self.assertEqual(first.status_code, 200, first.content)
        self.map.refresh_from_db()
        regions = regions_by_id(self.map.map_data)
        self.assertEqual((regions["main"]["terrain"], regions["main"]["coast_override"]), ("coast", "auto"))
        self.assertEqual((regions["legacy-coast"]["terrain"], regions["legacy-coast"]["coast_override"]), ("coast", "coast"))
        self.assertEqual(regions["neighbor"]["region_kind"], "sea")
        self.assertEqual(self.map.geometry_data, before)
        first_revision = first.json()["revision"]
        with patch("home.editor_workflow.recompute_terrain") as recompute:
            second = self.save(step=3)
            self.assertEqual(second.status_code, 200, second.content)
            recompute.assert_not_called()
            self.assertEqual(second.json()["revision"], first_revision)
        reloaded = self.client.get(self.editor)
        self.assertEqual(regions_by_id(reloaded.context["map_data"])["legacy-coast"]["coast_override"], "coast")

    def test_saved_coast_uses_holes_and_any_part_of_multipart_land(self):
        lake = box(10, 20, 20, 40)
        main = box(0, 0, 40, 80).difference(lake)
        island = box(70, 10, 80, 20)
        combined = MultiPolygon([main, island])
        sea = box(0, 0, 100, 80).difference(combined)
        self.map.geometry_data = topology_from_shapes({"main": combined, "neighbor": sea})
        geometry_properties(self.map.geometry_data, "main")["sc_position"] = {"x": 75, "y": 15}
        self.map.save(update_fields=["geometry_data"])
        before = deepcopy(self.map.geometry_data)
        response = self.save([{"id": "neighbor", "region_kind": "sea"}])
        self.assertEqual(response.status_code, 200, response.content)
        self.map.refresh_from_db()
        self.assertEqual(self.map.geometry_data, before)
        self.assertEqual(regions_by_id(self.map.map_data)["main"]["terrain"], "coast")
        shapes = topology_shapes(self.map.geometry_data)
        self.assertEqual(len(shapes["main"].geoms), 2)
        self.assertEqual(shapes["main"].intersection(lake).area, 0)
        self.assertEqual(geometry_properties(self.map.geometry_data, "main")["sc_position"], {"x": 75, "y": 15})
        reloaded = self.client.get(self.editor)
        self.assertEqual(regions_by_id(reloaded.context["map_data"])["main"]["coast_override"], "auto")

    def test_accepting_thick_line_repair_recalculates_coast_preserving_overrides(self):
        image = np.full((80, 100), 255, dtype=np.uint8)
        cv2.line(image, (50, 0), (50, 79), 0, 9)
        cv2.line(image, (50, 40), (99, 40), 0, 9)
        image_bytes = cv2.imencode(".png", image)[1].tobytes()
        imported = analyze_image(image_bytes, "thick-lines.png", 90, 100)
        regions = []
        main_id = sea_id = inland_id = None
        for item in imported["regions"]:
            x, y = item["center"]
            if x < 50:
                main_id = item["id"]
                name, kind, override, sc = "Mitt fastland", "land", "auto", True
            elif y < 40:
                sea_id = item["id"]
                name, kind, override, sc = "Mitt hav", "sea", "auto", False
            else:
                inland_id = item["id"]
                name, kind, override, sc = "Tvunget innland", "land", "inland", False
            regions.append({"id": item["id"], "name": name, "terrain": "sea" if kind == "sea" else "land",
                            "region_kind": kind, "coast_override": override, "supply_center": sc})
        self.assertTrue(main_id and sea_id and inland_id)
        self.map.map_data["regions"] = regions
        self.map.geometry_data = build_topology(imported["width"], imported["height"], imported["regions"])
        self.map.source_image.save("thick-lines.png", ContentFile(image_bytes))
        before = deepcopy((self.map.map_data, self.map.geometry_data))
        preview = self.client.post(reverse("geometry_preview", kwargs={"map_id": self.map.id}), {
            "line_threshold": "90", "smoothing": "0", "minimum_area": "100",
        })
        self.assertEqual(preview.status_code, 302)
        draft = GeometryRepairDraft.objects.get(map_template=self.map)
        self.map.refresh_from_db()
        self.assertEqual((self.map.map_data, self.map.geometry_data), before)
        self.assertGreater(draft.preview_data["current"]["diagnostics"]["black_line_pixels"], 0)
        accept = self.client.post(reverse("geometry_accept", kwargs={"map_id": self.map.id, "draft_id": draft.id}), {"confirm_changes": "on"})
        self.assertEqual(accept.status_code, 302, accept.content)
        self.map.refresh_from_db()
        accepted = regions_by_id(self.map.map_data)
        self.assertEqual(set(accepted), {main_id, sea_id, inland_id})
        self.assertEqual((accepted[main_id]["terrain"], accepted[main_id]["coast_override"]), ("coast", "auto"))
        self.assertEqual((accepted[inland_id]["terrain"], accepted[inland_id]["coast_override"]), ("land", "inland"))
        self.assertEqual(accepted[sea_id]["terrain"], "sea")
        for old_region in before[0]["regions"]:
            for key in ("id", "name", "supply_center", "coast_override", "region_kind"):
                self.assertEqual(accepted[old_region["id"]][key], old_region[key])
        self.assertEqual(Path(self.map.source_image.path).read_bytes(), image_bytes)
        self.assertFalse(GeometryRepairDraft.objects.filter(id=draft.id).exists())
        reloaded = self.client.get(self.editor)
        self.assertEqual(reloaded.status_code, 200)
        self.assertEqual(regions_by_id(reloaded.context["map_data"])[main_id]["terrain"], "coast")
