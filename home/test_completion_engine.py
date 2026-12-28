"""A real imported editor map is approved before a temporary GoDip move test.

The test position is sent only to the subprocess. No nations or units are
stored in the map or used as a requirement for completing the base map.
"""
from copy import deepcopy
import os
from pathlib import Path
import subprocess
import tempfile
from unittest import skipUnless
from unittest.mock import patch
import uuid

import cv2
import numpy as np
from django.core.files.uploadedfile import SimpleUploadedFile
from django.contrib.auth import get_user_model
from django.test import override_settings
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely.geometry import box

from . import test_godip_export as editor_fixture
from .map_symbols import geometry_analysis, geometry_properties
from .models import MapImportDraft, MapTemplate, MapVersion, StartSetup


@skipUnless(editor_fixture.GO, "Go is needed for map-completion integration.")
# This fixture deliberately exercises the DEBUG-only ownerless local workshop.
@override_settings(DEBUG=True)
class CompletedEditorEngineTests(TestCase):
    import_editor_board = editor_fixture.EditorGoDipIntegrationTests.import_editor_board
    run_move = editor_fixture.EditorGoDipIntegrationTests.run_move

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        directory = tempfile.TemporaryDirectory(prefix="diplomacy-complete-engine-")
        cls.addClassCleanup(directory.cleanup)
        cls.executable = Path(directory.name) / ("godip-json.exe" if os.name == "nt" else "godip-json")
        env = os.environ.copy()
        env.update(GOCACHE=str(Path(tempfile.gettempdir()) / "diplomacy-godip-connection-cache"),
                   GOPROXY="off", GOTOOLCHAIN="local")
        build = subprocess.run([editor_fixture.GO, "build", "-o", str(cls.executable), "./cmd/godip-json"],
                               cwd=editor_fixture.ROOT / "engine/godipbridge", env=env,
                               capture_output=True, text=True, timeout=120)
        if build.returncode:
            raise RuntimeError("Could not build cached GoDip: " + build.stderr)

    def setUp(self):
        editor_fixture.EditorGoDipIntegrationTests.setUp(self)
        # These two disconnected islands have different direct sea targets.
        # An author must choose their game coasts explicitly; polygon count
        # alone must never create new selectable coasts during completion.
        url = reverse("map_connections", kwargs={"map_id": self.map.id})
        graph = self.client.get(url).json()["graph"]
        islands = next(region for region in graph["regions"] if region["id"] == self.ids["island_top"])
        self.assertTrue(islands["ambiguous_island_coasts"])
        mapping = {item["id"]: "top" if self.ids["west_top"] in item["sea_ids"] else "bottom"
                   for item in islands["coast_components"]}
        response = self.client.post(url, {"revision": self.map.map_data["version"], "action": "define_coasts",
            "region_id": self.ids["island_top"], "coasts": ["top", "bottom"], "assignments": mapping,
            "coast_names": {"top": "Nordøya", "bottom": "Sørøya"}}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.map.refresh_from_db()

    def complete(self):
        self.map.refresh_from_db()
        response = self.client.post(reverse("map_complete", kwargs={"map_id": self.map.id}),
                                    {"revision": self.map.map_data["version"]},
                                    content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        self.map.refresh_from_db()
        return response.json()

    def test_setup_entry_completes_imported_map_and_exports_correct_movement(self):
        # The legacy map remains unapproved until setup creation is confirmed.
        user = get_user_model().objects.get(username="local-workshop-editor")
        self.client.force_login(user)
        before = deepcopy(self.map.geometry_data)
        source_bytes = Path(self.map.source_image.path).read_bytes()
        url = reverse("setup_create")
        preview = self.client.get(url + f"?map={self.map.id}")
        preflight = preview.context["map_preflight"]
        self.assertTrue(preflight["report"]["valid"])
        # The editor now prepares safe coast definitions before step 4.
        # Setup creation reuses them rather than proposing the same work again.
        self.assertEqual(preflight["coast_proposals"], [])
        port = next(region for region in self.map.map_data["regions"] if region["id"] == self.ids["port"])
        self.assertEqual(len(port["coasts"]), 2)
        created = self.client.post(url, {"map_id": str(self.map.id), "name": "Fra import til oppsett",
            "action": "complete", "preview_map": str(self.map.id),
            "map_revision": preflight["revision"], "map_fingerprint": preflight["fingerprint"]})
        self.assertEqual(created.status_code, 302, created.content)
        setup, approved = StartSetup.objects.get(), MapVersion.objects.get()
        self.assertEqual(setup.map_rules, approved.map_rules)
        # Visual snapshots now add frozen human coast labels/shore paths;
        # their actual polygons and every original geometry property stay put.
        self.assertEqual(geometry_analysis(setup.map_geometry).shapes, geometry_analysis(before).shapes)
        for region in self.map.map_data["regions"]:
            original_properties = geometry_properties(before, region["id"])
            for key, value in original_properties.items():
                self.assertEqual(geometry_properties(setup.map_geometry, region["id"])[key], value)
        self.assertEqual(setup.setup_data["units"], [])
        self.map.refresh_from_db()
        self.assertEqual(Path(self.map.source_image.path).read_bytes(), source_bytes)
        self.assertNotIn("units", self.map.map_data)
        graph = self.client.get(reverse("map_connections", kwargs={"map_id": self.map.id})).json()["graph"]
        port = next(region for region in graph["regions"] if region["id"] == self.ids["port"])
        west = next(part["coast"] for part in port["coast_components"] if self.ids["west_top"] in part["sea_ids"])
        east = next(part["coast"] for part in port["coast_components"] if self.ids["east"] in part["sea_ids"])
        for unit_type, origin, destination, allowed in [
            ("Army", self.ids["north"], self.ids["port"], True),
            ("Army", self.ids["north"], self.ids["west_top"], False),
            ("Fleet", self.ids["west_top"], self.ids["port"] + "/" + west, True),
            ("Fleet", self.ids["west_top"], self.ids["port"] + "/" + east, False),
        ]:
            with self.subTest(unit_type=unit_type, origin=origin, destination=destination):
                result = self.run_move(setup.map_rules, unit_type, origin, destination)
                if allowed:
                    self.assertEqual(result["units"][destination], {"nation": "Red", "type": unit_type})
                    self.assertEqual(result["resolutions"][origin], "OK")
                else:
                    self.assertEqual(result["units"][origin], {"nation": "Red", "type": unit_type})
                    self.assertNotEqual(result["resolutions"][origin], "OK")

    def test_full_completion_autocoasts_preserves_map_and_loads_into_godip(self):
        # Add a genuine editor SC coordinate. Finishing must preserve it exactly.
        point = geometry_analysis(self.map.geometry_data).shapes[self.ids["north"]].representative_point()
        geometry_properties(self.map.geometry_data, self.ids["north"])["sc_position"] = {"x": point.x, "y": point.y}
        self.map.save(update_fields=["geometry_data"])
        preserved = deepcopy(self.map.geometry_data)
        metadata = {item["id"]: {field: item[field] for field in
                    ("name", "terrain", "supply_center", "region_kind", "coast_override")}
                    for item in self.map.map_data["regions"]}
        source_bytes = Path(self.map.source_image.path).read_bytes()
        self.complete()
        self.assertEqual(self.map.geometry_data, preserved)
        self.assertEqual(Path(self.map.source_image.path).read_bytes(), source_bytes)
        for region in self.map.map_data["regions"]:
            self.assertEqual({field: region[field] for field in metadata[region["id"]]}, metadata[region["id"]])
        self.assertNotIn("nations", self.map.map_data)
        self.assertNotIn("units", self.map.map_data)
        graph_response = self.client.get(reverse("map_connections", kwargs={"map_id": self.map.id}))
        self.assertEqual(graph_response.status_code, 200)
        graph = graph_response.json()["graph"]
        self.assertFalse(graph["conflicts"], graph["conflicts"])
        self.assertTrue(graph["saved"])
        exported = self.client.get(reverse("godip_export", kwargs={"map_id": self.map.id}))
        self.assertEqual(exported.status_code, 200, exported.content)
        board = exported.json()
        self.assertEqual(board["id"], str(self.map.id))
        self.assertTrue(board["id"][0].isdigit())
        self.assertEqual(len(board["regions"]), 7)
        islands = geometry_analysis(self.map.geometry_data).shapes[self.ids["island_top"]]
        self.assertEqual((islands.geom_type, len(islands.geoms)), ("MultiPolygon", 2))

        def coast(key, sea_key):
            region = next(item for item in graph["regions"] if item["id"] == self.ids[key])
            matching = [component["coast"] for component in region["coast_components"]
                        if self.ids[sea_key] in component["sea_ids"]]
            self.assertEqual(len(matching), 1, (key, sea_key, region))
            self.assertTrue(matching[0])
            return self.ids[key] + "/" + matching[0]

        port_west, port_east = coast("port", "west_top"), coast("port", "east")
        shore_west, shore_east = coast("shore", "west_bottom"), coast("shore", "east")
        top, bottom = coast("island_top", "west_top"), coast("island_top", "west_bottom")
        ids = self.ids
        moves = [
            ("Army", ids["north"], ids["port"], True),
            ("Army", ids["north"], ids["shore"], False),
            ("Army", ids["north"], ids["west_top"], False),
            ("Army", ids["island_top"], ids["port"], False),
            ("Fleet", ids["west_top"], ids["west_bottom"], True),
            ("Fleet", ids["west_top"], ids["east"], False),
            ("Fleet", ids["west_top"], port_west, True),
            ("Fleet", ids["west_top"], port_east, False),
            ("Fleet", port_west, ids["east"], False),
            ("Fleet", port_west, port_east, False),
            ("Fleet", ids["east"], port_east, True),
            ("Fleet", port_west, shore_west, True),
            ("Fleet", port_west, shore_east, False),
            ("Fleet", top, ids["west_top"], True),
            ("Fleet", top, ids["west_bottom"], False),
            ("Fleet", bottom, ids["west_bottom"], True),
            ("Fleet", bottom, ids["west_top"], False),
            ("Fleet", top, bottom, False),
        ]
        for unit_type, origin, destination, allowed in moves:
            with self.subTest(unit_type=unit_type, origin=origin, destination=destination, allowed=allowed):
                result = self.run_move(board, unit_type, origin, destination)
                if allowed:
                    self.assertEqual(result["units"][destination], {"nation": "Red", "type": unit_type})
                    self.assertEqual(result["resolutions"][origin], "OK")
                else:
                    self.assertEqual(result["units"][origin], {"nation": "Red", "type": unit_type})
                    self.assertNotEqual(result["resolutions"][origin], "OK")

        # A manual exclusion remains after a second completion and engine load.
        self.map.refresh_from_db()
        removed = self.client.post(reverse("map_connections", kwargs={"map_id": self.map.id}),
                                   {"revision": self.map.map_data["version"], "action": "override",
                                    "operation": "remove", "mode": "army",
                                    "from": ids["north"], "to": ids["port"]},
                                   content_type="application/json")
        self.assertEqual(removed.status_code, 200, removed.content)
        self.complete()
        board = self.client.get(reverse("godip_export", kwargs={"map_id": self.map.id})).json()
        rejected = self.run_move(board, "Army", ids["north"], ids["port"])
        self.assertEqual(rejected["units"][ids["north"]], {"nation": "Red", "type": "Army"})
        self.assertNotEqual(rejected["resolutions"][ids["north"]], "OK")
        reloaded = self.client.get(reverse("map_editor", kwargs={"map_id": self.map.id}))
        self.assertEqual(reloaded.status_code, 200)
        self.assertEqual(self.map.geometry_data, preserved)

    def test_vector_corner_and_coastal_land_border_are_not_fleet_connections(self):
        # Import four equal regions. Both northern regions are explicitly
        # forced to coast, but there is no sea coast transition along their
        # shared land border. A diagonal contact remains only a corner.
        with patch("home.views.uuid.uuid4", return_value=uuid.UUID("31c99265-9375-4292-a3e0-df89aa0f1496")):
            created = self.client.post(reverse("map_create"), {"name": "Felles grense og hjørne"})
        self.assertEqual(created.status_code, 302)
        self.map = MapTemplate.objects.get(id="31c99265-9375-4292-a3e0-df89aa0f1496")
        image = np.full((100, 100), 255, dtype=np.uint8)
        cv2.line(image, (50, 0), (50, 99), 0, 2)
        cv2.line(image, (0, 50), (99, 50), 0, 2)
        encoded = cv2.imencode(".png", image)[1].tobytes()
        imported = self.client.post(reverse("image_import_preview", kwargs={"map_id": self.map.id}), {
            "image": SimpleUploadedFile("corners.png", encoded, content_type="image/png"),
            "line_threshold": "90", "minimum_area": "15", "detail_tolerance": "0", "border_limit": "16",
        })
        self.assertEqual(imported.status_code, 302)
        draft = MapImportDraft.objects.get(map_template=self.map)
        corners = {}
        for region in draft.preview_data["regions"]:
            x, y = region["center"]
            corners[("top" if y < 50 else "bottom") + ("-left" if x < 50 else "-right")] = region["id"]
        self.assertEqual(len(corners), 4)
        accepted = self.client.post(reverse("accept_image_import", kwargs={"map_id": self.map.id, "draft_id": draft.id}),
                                    {"confirm_replace": "on"})
        self.assertEqual(accepted.status_code, 302)
        self.map.refresh_from_db()
        # The bitmap importer assigns thick-line pixels with a tie-breaker;
        # one diagonal may get a short real edge and the other a gap. This
        # separate authored vector fixture makes the point-contact condition
        # exact while retaining the real editor-created region identifiers.
        self.map.geometry_data = editor_fixture.topology_from_shapes({
            corners["top-left"]: box(0, 0, 50, 50),
            corners["top-right"]: box(50, 0, 100, 50),
            corners["bottom-left"]: box(0, 50, 50, 100),
            corners["bottom-right"]: box(50, 50, 100, 100),
        }, width=100, height=100)
        self.map.save(update_fields=["geometry_data"])
        saved = self.client.post(reverse("wizard_save", kwargs={"map_id": self.map.id}), {
            "revision": self.map.map_data["version"], "step": 3, "ui": {},
            "selected_region_id": corners["top-left"],
            "changes": [{"id": region_id, "name": key, "region_kind": "land",
                         "coast_override": "coast" if key.startswith("top-") else "inland",
                         "supply_center": True}
                        for key, region_id in corners.items()],
        }, content_type="application/json")
        self.assertEqual(saved.status_code, 200, saved.content)
        self.complete()
        board = self.client.get(reverse("godip_export", kwargs={"map_id": self.map.id})).json()
        graph = self.client.get(reverse("map_connections", kwargs={"map_id": self.map.id})).json()["graph"]
        analysis = geometry_analysis(self.map.geometry_data)
        origin, diagonal, neighbor = corners["top-left"], corners["bottom-right"], corners["top-right"]
        self.assertEqual(analysis.shapes[origin].boundary.intersection(analysis.shapes[diagonal].boundary).geom_type, "Point")
        selected = next(item for item in graph["regions"] if item["id"] == origin)
        self.assertIn(neighbor, selected["geographic_neighbors"])
        self.assertNotIn(diagonal, selected["geographic_neighbors"])
        self.assertEqual(selected["fleet_connections"], [])
        self.ids = {"north": origin, "shore": diagonal}
        for unit_type, target, allowed in [
            ("Army", neighbor, True),
            ("Army", diagonal, False),
            ("Fleet", neighbor, False),
            ("Fleet", diagonal, False),
        ]:
            with self.subTest(unit_type=unit_type, target=target, allowed=allowed):
                result = self.run_move(board, unit_type, origin, target)
                if allowed:
                    self.assertEqual(result["units"][target], {"nation": "Red", "type": unit_type})
                    self.assertEqual(result["resolutions"][origin], "OK")
                else:
                    self.assertEqual(result["units"][origin], {"nation": "Red", "type": unit_type})
                    self.assertNotEqual(result["resolutions"][origin], "OK")
