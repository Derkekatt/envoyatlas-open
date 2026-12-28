"""Canonical export and real editor-to-GoDip movement checks.

The integration test builds its map through import approval, terrain editing,
island attachment and named-coast endpoints. It uses only the isolated test
database and temporary media, then runs the local Go adapter without downloads.
"""
from copy import deepcopy
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest import skipUnless
from unittest.mock import patch
import uuid

import cv2
import numpy as np
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely.geometry import Polygon, box

from .testing_helpers import login_local_editor
from .godip_export import export_map
from .image_import import build_topology
from .models import GeometryRepairDraft, MapImportDraft, MapTemplate


ROOT = Path(__file__).resolve().parent.parent
PORTABLE_GO = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/go-portable-1.27.2/go/bin/go.exe"
GO = shutil.which("go") or (str(PORTABLE_GO) if PORTABLE_GO.is_file() else None)


def topology_from_shapes(shapes, width=100, height=100):
    regions = []
    for region_id, shape in shapes.items():
        parts = list(shape.geoms) if shape.geom_type == "MultiPolygon" else [shape]
        polygons = [[list(part.exterior.coords)] + [list(ring.coords) for ring in part.interiors] for part in parts]
        point = shape.representative_point()
        regions.append({"id": region_id, "polygons": polygons, "center": [point.x, point.y], "area_pixels": shape.area})
    return build_topology(width, height, regions)


def canonical_test_map():
    return {"schema_version": 1, "id": "38c5ef91-00fb-4e7f-88ec-ff41b4d92655", "version": 7,
            "regions": [{"id": "main", "name": "Mitt land", "terrain": "land", "supply_center": True},
                        {"id": "neighbor", "name": "Nabo", "terrain": "land", "supply_center": True}],
            "connections": [{"from": "main", "to": "neighbor", "modes": ["army"]}]}


class CanonicalExportTests(SimpleTestCase):
    def test_editor_metadata_is_filtered_without_changing_ids_version_or_source(self):
        data = canonical_test_map()
        data.update(start_setup={"not": "exported"}, editor_note="behold", connection_state={"conflicts": [], "overrides": []})
        data["regions"][0].update(region_kind="land", coast_override="inland", owner="mine", sc_position={"x": 5, "y": 5})
        data["connections"][0]["geometry_generated"] = True
        before = deepcopy(data)
        exported = export_map(data)
        self.assertEqual(data, before)
        self.assertEqual(exported, canonical_test_map())
        exported["regions"][0]["name"] = "Endret kopi"
        self.assertEqual(data["regions"][0]["name"], "Mitt land")

    def test_explicit_coasts_keep_original_ids_and_location_references(self):
        data = canonical_test_map()
        data["regions"][0].update(terrain="coast", coasts=["west", "east"])
        data["regions"][1]["terrain"] = "sea"
        data["regions"][1]["supply_center"] = False
        data["connections"] = [{"from": "main/west", "to": "neighbor", "modes": ["fleet"]}]
        self.assertEqual(export_map(data), data)

    def test_unresolved_coasts_block_export(self):
        data = canonical_test_map()
        data["connection_state"] = {"conflicts": [{"code": "split_coast", "message": "Velg riktig kyst."}]}
        with self.assertRaisesMessage(ValueError, "Velg riktig kyst"):
            export_map(data)

    def test_full_coverage_uses_existing_shared_analysis(self):
        from .map_symbols import geometry_analysis
        shapes = {"main": box(0, 0, 50, 100), "neighbor": box(50, 0, 100, 100)}
        geometry = topology_from_shapes(shapes)
        analysis = geometry_analysis(geometry)
        with patch("home.map_symbols.geometry_analysis", side_effect=AssertionError("Must reuse supplied analysis")):
            exported = export_map(canonical_test_map(), geometry, analysis=analysis)
        self.assertEqual(exported["connections"], canonical_test_map()["connections"])

    def test_unassigned_faces_and_real_gaps_block_export(self):
        data = canonical_test_map()
        geometry = topology_from_shapes({"main": box(0, 0, 49, 100), "neighbor": box(51, 0, 100, 100)})
        with self.assertRaisesMessage(ValueError, "glipper"):
            export_map(data, geometry)
        geometry["unassigned"] = [{"id": "missing"}]
        with self.assertRaisesMessage(ValueError, "ufordelte"):
            export_map(data, geometry)

    def test_overlaps_block_export(self):
        geometry = topology_from_shapes({"main": box(0, 0, 60, 100), "neighbor": box(50, 0, 100, 100)})
        with self.assertRaisesMessage(ValueError, "overlapper"):
            export_map(canonical_test_map(), geometry)

    def test_missing_region_geometry_blocks_export(self):
        geometry = topology_from_shapes({"main": box(0, 0, 100, 100)})
        with self.assertRaisesMessage(ValueError, "Alle regioner må ha en gyldig form"):
            export_map(canonical_test_map(), geometry)

    def test_raw_invalid_polygon_is_rejected_even_when_display_analysis_repairs_it(self):
        geometry = topology_from_shapes({
            "main": Polygon([(0, 0), (50, 100), (0, 100), (50, 0), (0, 0)]),
            "neighbor": box(50, 0, 100, 100),
        })
        from .map_symbols import geometry_analysis
        analysis = geometry_analysis(geometry)
        self.assertTrue(analysis.shapes["main"].is_valid)
        self.assertIn("main", analysis.invalid_ids)
        with self.assertRaisesMessage(ValueError, "Rett ugyldige regionformer"):
            export_map(canonical_test_map(), geometry, analysis=analysis)

    def test_invalid_export_fields_are_rejected_without_mutating_original(self):
        cases = [("id", "../map"), ("version", True), ("schema_version", 2)]
        for field, value in cases:
            data = canonical_test_map()
            data[field] = value
            before = deepcopy(data)
            with self.subTest(field=field), self.assertRaises(ValueError):
                export_map(data)
            self.assertEqual(data, before)

    def test_illegal_army_sea_and_unspecified_fleet_coast_are_rejected(self):
        data = canonical_test_map()
        data["regions"][1].update(terrain="sea", supply_center=False)
        with self.assertRaisesMessage(ValueError, "Hærforbindelser"):
            export_map(data)
        data["regions"][0].update(terrain="coast", coasts=["west"])
        data["connections"][0]["modes"] = ["fleet"]
        with self.assertRaisesMessage(ValueError, "navngitt kyst"):
            export_map(data)


@skipUnless(GO, "Go is needed for the editor-to-GoDip integration test.")
# This fixture deliberately exercises the DEBUG-only ownerless local workshop.
@override_settings(DEBUG=True)
class EditorGoDipIntegrationTests(TestCase):
    @classmethod
    def setUpClass(cls):
        # Build before TestCase opens its class-wide transaction: a failed
        # build must not leave that transaction open for later test classes.
        cls.build_directory = tempfile.TemporaryDirectory(prefix="diplomacy-editor-godip-")
        cls.addClassCleanup(cls.build_directory.cleanup)
        cls.executable = Path(cls.build_directory.name) / ("godip-json.exe" if os.name == "nt" else "godip-json")
        env = os.environ.copy()
        env.update(GOCACHE=str(Path(tempfile.gettempdir()) / "diplomacy-godip-connection-cache"),
                   GOPROXY="off", GOTOOLCHAIN="local")
        build = subprocess.run([GO, "build", "-o", str(cls.executable), "./cmd/godip-json"],
                               cwd=ROOT / "engine/godipbridge", env=env, capture_output=True, text=True, timeout=120)
        if build.returncode:
            cls.doClassCleanups()
            raise RuntimeError("Could not build the cached GoDip adapter: " + build.stderr)
        super().setUpClass()

    def setUp(self):
        login_local_editor(self)
        media = tempfile.TemporaryDirectory(prefix="diplomacy-editor-test-media-")
        self.addCleanup(media.cleanup)
        settings = override_settings(MEDIA_ROOT=media.name)
        settings.enable()
        self.addCleanup(settings.disable)
        # Exercise the real creation route with a digit-leading map UUID.
        with patch("home.views.uuid.uuid4", return_value=uuid.UUID("30c99265-9375-4292-a3e0-df89aa0f1496")):
            created = self.client.post(reverse("map_create"), {"name": "Editor-til-GoDip test"})
        self.assertEqual(created.status_code, 302)
        self.map = MapTemplate.objects.get(id="30c99265-9375-4292-a3e0-df89aa0f1496")
        self.import_editor_board()

    def import_editor_board(self):
        # The playable image is completely partitioned: a peninsula, two
        # disconnected islands, two connected western seas and an eastern sea.
        image = np.full((200, 200), 255, dtype=np.uint8)
        for x in (80, 120):
            cv2.line(image, (x, 0), (x, 199), 0, 2)
        for y in (40, 160):
            cv2.line(image, (80, y), (120, y), 0, 2)
        cv2.line(image, (0, 100), (80, 100), 0, 2)
        cv2.rectangle(image, (20, 20), (40, 40), 0, 2)
        cv2.rectangle(image, (20, 120), (40, 140), 0, 2)
        self.source = cv2.imencode(".png", image)[1].tobytes()
        response = self.client.post(reverse("image_import_preview", kwargs={"map_id": self.map.id}), {
            "image": SimpleUploadedFile("connection-test.png", self.source, content_type="image/png"),
            "line_threshold": "90", "minimum_area": "15", "detail_tolerance": "0", "border_limit": "16",
        })
        self.assertEqual(response.status_code, 302, response.content)
        draft = MapImportDraft.objects.get(map_template=self.map)
        self.ids = {}
        for region in draft.preview_data["regions"]:
            x, y = region["center"]
            if x < 80:
                key = ("island_top" if y < 100 else "island_bottom") if region["area_pixels"] < 1000 else ("west_top" if y < 100 else "west_bottom")
            elif x > 120:
                key = "east"
            else:
                key = "north" if y < 40 else "port" if y < 160 else "shore"
            self.assertNotIn(key, self.ids)
            self.ids[key] = region["id"]
        self.assertEqual(set(self.ids), {"north", "port", "shore", "west_top", "west_bottom", "east", "island_top", "island_bottom"})
        accepted = self.client.post(reverse("accept_image_import", kwargs={"map_id": self.map.id, "draft_id": draft.id}), {"confirm_replace": "on"})
        self.assertEqual(accepted.status_code, 302, accepted.content[:500])
        self.map.refresh_from_db()
        changes = [{"id": region_id, "name": key, "region_kind": "sea" if key in {"west_top", "west_bottom", "east"} else "land",
                    "coast_override": "inland" if key == "north" else "auto", "supply_center": key in {"north", "shore"}}
                   for key, region_id in self.ids.items()]
        saved = self.client.post(reverse("wizard_save", kwargs={"map_id": self.map.id}), {
            "revision": self.map.map_data["version"], "step": 3, "selected_region_id": self.ids["port"], "changes": changes, "ui": {},
        }, content_type="application/json")
        self.assertEqual(saved.status_code, 200, saved.content)
        # Attach, preview and accept the second island; one stable region ID
        # remains while both polygons and all intervening sea are preserved.
        preview = self.client.post(reverse("geometry_preview", kwargs={"map_id": self.map.id}), {
            "line_threshold": "90", "minimum_area": "15", "smoothing": "0",
        })
        self.assertEqual(preview.status_code, 302, preview.content)
        geometry_draft = GeometryRepairDraft.objects.get(map_template=self.map)
        update = self.client.post(reverse("geometry_update", kwargs={"map_id": self.map.id, "draft_id": geometry_draft.id}), {
            "action": "attach", "source_id": self.ids["island_bottom"], "target_id": self.ids["island_top"],
            "confirm_metadata": "on", "name_resolution": "target", "sc_resolution": "target", "coast_resolution": "target",
        })
        self.assertEqual(update.status_code, 302, update.content)
        geometry_draft.refresh_from_db()
        self.assertFalse(geometry_draft.preview_data["current"]["conflicts"])
        self.assertNotIn(self.ids["island_bottom"], {region["id"] for region in geometry_draft.preview_data["current"]["map_data"]["regions"]})
        accepted = self.client.post(reverse("geometry_accept", kwargs={"map_id": self.map.id, "draft_id": geometry_draft.id}), {"confirm_changes": "on"})
        self.assertEqual(accepted.status_code, 302, accepted.content)
        self.map.refresh_from_db()

    def connection_post(self, **payload):
        self.map.refresh_from_db()
        response = self.client.post(reverse("map_connections", kwargs={"map_id": self.map.id}), {
            "revision": self.map.map_data["version"], **payload,
        }, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        return response.json()["graph"]

    def run_move(self, board, unit_type, source, target):
        setup = {"id": "integration-test-only", "map_id": board["id"], "map_version": board["version"],
                 "nations": ["Red", "Blue"], "homes": {"Red": [self.ids["north"]], "Blue": [self.ids["shore"]]}}
        request = {"map": board, "setup": setup, "position": {"phase": {"year": 1901, "season": "Spring", "type": "Movement"},
                   "units": {source: {"nation": "Red", "type": unit_type}}}, "orders": [{"kind": "move", "from": source, "to": target}]}
        result = subprocess.run([str(self.executable)], input=json.dumps(request, ensure_ascii=False),
                                capture_output=True, text=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_editor_created_graph_named_coasts_and_island_parts_are_adjudicated(self):
        graph = self.connection_post(action="recompute")
        # The unsolved peninsula and combined islands must block export.
        blocked = self.client.get(reverse("godip_export", kwargs={"map_id": self.map.id}))
        self.assertEqual(blocked.status_code, 409, blocked.content)
        # Populated below from the public report; no fixed hash IDs assumed.
        for key, coast_names in (("port", ["west", "east"]), ("shore", ["west", "east"]), ("island_top", ["top", "bottom"])):
            region = next(region for region in graph["regions"] if region["id"] == self.ids[key])
            components = region["coast_components"]
            self.assertEqual(len(components), 2, components)
            assignments = {}
            for component in components:
                if key == "island_top":
                    coast_name = "top" if self.ids["west_top"] in component["sea_ids"] else "bottom"
                else:
                    coast_name = "east" if self.ids["east"] in component["sea_ids"] else "west"
                assignments[component["id"]] = coast_name
            graph = self.connection_post(action="define_coasts", region_id=self.ids[key], coasts=coast_names, assignments=assignments)
        self.assertFalse(graph["conflicts"], graph["conflicts"])
        exported = self.client.get(reverse("godip_export", kwargs={"map_id": self.map.id}))
        self.assertEqual(exported.status_code, 200, exported.content)
        board = exported.json()
        self.map.refresh_from_db()
        self.assertEqual((board["id"], board["version"]), (str(self.map.id), self.map.map_data["version"]))
        self.assertEqual(set(board), {"schema_version", "id", "version", "regions", "connections"})
        self.assertEqual(len(board["regions"]), 7)
        from .map_symbols import geometry_analysis
        combined_islands = geometry_analysis(self.map.geometry_data).shapes[self.ids["island_top"]]
        self.assertEqual(combined_islands.geom_type, "MultiPolygon")
        self.assertEqual(len(combined_islands.geoms), 2)
        with self.map.source_image.open("rb") as source:
            self.assertEqual(source.read(), self.source)
        ids = self.ids
        moves = [
            ("Army", ids["north"], ids["port"], True),
            ("Army", ids["north"], ids["shore"], False),
            ("Army", ids["north"], ids["west_top"], False),
            ("Army", ids["island_top"], ids["port"], False),
            ("Fleet", ids["west_top"], ids["west_bottom"], True),
            ("Fleet", ids["west_top"], ids["east"], False),
            ("Fleet", ids["west_top"], ids["port"] + "/west", True),
            ("Fleet", ids["west_top"], ids["port"] + "/east", False),
            ("Fleet", ids["port"] + "/west", ids["east"], False),
            ("Fleet", ids["port"] + "/west", ids["port"] + "/east", False),
            ("Fleet", ids["east"], ids["port"] + "/east", True),
            ("Fleet", ids["port"] + "/west", ids["shore"] + "/west", True),
            ("Fleet", ids["port"] + "/west", ids["shore"] + "/east", False),
            ("Fleet", ids["island_top"] + "/top", ids["west_top"], True),
            ("Fleet", ids["island_top"] + "/top", ids["west_bottom"], False),
            ("Fleet", ids["island_top"] + "/bottom", ids["west_bottom"], True),
            ("Fleet", ids["island_top"] + "/bottom", ids["west_top"], False),
            ("Fleet", ids["island_top"] + "/top", ids["island_top"] + "/bottom", False),
        ]
        for unit_type, source, target, legal in moves:
            with self.subTest(unit_type=unit_type, source=source, target=target, legal=legal):
                result = self.run_move(board, unit_type, source, target)
                if legal:
                    self.assertEqual(result["units"][target], {"nation": "Red", "type": unit_type})
                    self.assertEqual(result["resolutions"][source], "OK")
                else:
                    self.assertEqual(result["units"][source], {"nation": "Red", "type": unit_type})
                    expected = "ErrIllegalMove"
                    if unit_type == "Army":
                        expected = "ErrIllegalDestination" if target == ids["west_top"] else "ErrMissingConvoyPath"
                    self.assertIn(expected, result["resolutions"][source])
        # Stored manual removals survive recomputation, export and GoDip load.
        self.connection_post(action="override", operation="remove", mode="army", **{"from": ids["north"], "to": ids["port"]})
        self.connection_post(action="recompute")
        reloaded = self.client.get(reverse("godip_export", kwargs={"map_id": self.map.id})).json()
        rejected = self.run_move(reloaded, "Army", ids["north"], ids["port"])
        self.assertEqual(rejected["units"][ids["north"]], {"nation": "Red", "type": "Army"})
        self.assertIn("ErrMissingConvoyPath", rejected["resolutions"][ids["north"]])
