"""The AI map workshop (scripts/aimap) end to end on an invented continent (15 December 2026).

Geometry → image import → names and terrain → canal → separate coasts → supply
centres → approval → starting setup started in GoDip → map package → a copy
in another workshop. No downloads: the datasets are written by aimap.testdata.
"""
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest import mock, skipUnless

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings

SCRIPTS = Path(settings.BASE_DIR) / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

from aimap import geo, sources, testdata  # noqa: E402
from aimap import spec as specs  # noqa: E402
from aimap.cli import _go_on_path  # noqa: E402
from aimap.site import Builder, SiteError, verify_setup  # noqa: E402

_go_on_path()
ENGINE = bool(os.environ.get("GODIP_BRIDGE_PATH") or shutil.which("go"))


@skipUnless(ENGINE, "GoDip (Go) is needed to start the setup.")
class AiMapPipelineTests(TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        for patcher in (mock.patch.dict(os.environ, {"AIMAP_HOME": temp.name}),
                        override_settings(MEDIA_ROOT=str(self.home / "media"))):
            patcher.start() if hasattr(patcher, "start") else patcher.enable()
            self.addCleanup(patcher.stop if hasattr(patcher, "stop") else patcher.disable)
        sources._LOADED.clear()
        self.addCleanup(sources._LOADED.clear)
        testdata.write(temp.name)
        self.project = self.home / "projects" / "testland"
        self.user = get_user_model().objects.create_user("aimap", password="not-used-0")

    def builder(self, data):
        spec = specs.parse(data)
        geo.build(spec, self.project / "build", log=lambda *args: None)
        builder = Builder(self.project, spec, self.user, log=lambda *args: None)
        builder.import_image()
        builder.terrain()
        builder.straits()
        builder.canals()
        builder.coast_names()
        builder.supply_centres()
        builder.complete()
        return builder

    def test_whole_map_and_setup(self):
        builder = self.builder(testdata.SPEC)
        regions = {builder.code_of[region_id]: region for region_id, region in builder.regions().items()}
        self.assertEqual({code for code, kind in builder.state["kinds"].items() if kind == "blocked"}, {"X_OFFLAND"})
        self.assertEqual(regions["WES"]["name"], "West")
        self.assertEqual(regions["X_OFFLAND"]["terrain"], "blocked")
        # Delta is a canal: one coast for both seas. East keeps two named coasts.
        self.assertLessEqual(len(regions["DDD"].get("coasts") or []), 1)
        self.assertEqual(len(regions["EAS"]["coasts"]), 2)
        self.assertEqual(sorted(regions["EAS"]["coast_names"].values()), ["North", "South"])
        self.assertEqual({code for code, region in regions.items() if region.get("supply_center")},
                         {"WES", "EAS", "CCN", "CCS", "DDD"})

        setup = builder.setup()
        units = {unit["region"]: unit["type"] for unit in setup.setup_data["units"]}
        south = next(coast for coast, seas in builder.coast_seas()[builder.id_of["EAS"]].items() if "SSEA" in seas)
        self.assertEqual(units[f"{builder.id_of['EAS']}/{south}"], "Fleet")
        self.assertEqual(units[builder.id_of["CCN"]], "Army")
        self.assertEqual(setup.setup_data["territories"][builder.id_of["WES"]], "westia")

        package = builder.write_outputs()
        self.assertTrue((self.project / "out" / "setup.json").exists())

        # A copy in another workshop keeps the region IDs, so the same setup fits it.
        from home.map_package import create_map, create_setups, read_package
        from home.map_snapshots import snapshot_map
        from home.models import StartSetup
        from home.setup_service import validate_setup
        other = get_user_model().objects.create_user("kartverksted-copy", password="not-used-0")
        with open(package, "rb") as handle:
            read = read_package(handle)
        self.assertEqual([item["name"] for item in read["setups"]], [setup.name])
        board, approved = create_map(other, read)
        self.assertTrue(approved)
        created, skipped = create_setups(other, board, read)
        self.assertEqual(([item.name for item in created], skipped), ([setup.name], []))
        snapshot = snapshot_map(board, version=board.approved_versions.first().version)
        data = validate_setup(setup.setup_data, snapshot["map_rules"], require_ready=True)
        copy = StartSetup.objects.create(owner=other, map_template=board, name=setup.name, setup_data=data, **snapshot)
        self.assertIn("started in Spring 1901", verify_setup(copy)["engine"])

    def test_a_strait_is_drawn_as_water_inside_the_land_region(self):
        from home.map_symbols import geometry_analysis
        from home.water_areas import land_part, region_water
        builder = self.builder({**testdata.SPEC, "straits": {"WES": "box:-2 11 2 25"}, "canals": ["DDD", "WES"]})
        west = builder.id_of["WES"]
        self.assertEqual(builder.regions()[west]["terrain"], "coast")
        builder.board.refresh_from_db()
        geometry = builder.board.geometry_data
        properties = {item["id"]: item.get("properties", {}) for item in geometry["objects"]["regions"]["geometries"]}
        self.assertEqual([region for region, values in properties.items() if values.get("water_areas")], [west])
        shape = geometry_analysis(geometry).shapes[west]
        water = region_water(shape, properties[west])
        self.assertGreater(water.area, 500)
        self.assertAlmostEqual(land_part(shape, properties[west]).area + water.area, shape.area, delta=shape.area * .01)
        # The seas no longer meet, and fleets reach both of them from the strait.
        graph = builder.connections()
        seas = {builder.id_of["NSEA"], builder.id_of["WSEA"]}
        self.assertFalse([link for link in graph["connections"] if {link["from"], link["to"]} == seas])
        reached = {link["to"] if link["from"].startswith(west) else link["from"] for link in graph["connections"]
                   if "fleet" in link["modes"] and west in (link["from"].split("/")[0], link["to"].split("/")[0])}
        self.assertTrue(seas <= reached)
        self.assertIn("started in Spring 1901", verify_setup(builder.setup())["engine"])

    def test_fleet_on_a_region_with_two_coasts_must_name_its_sea(self):
        data = specs.parse(testdata.SPEC)
        data["nations"][0]["homes"]["EAS"] = "F"
        builder = Builder(self.project, data, self.user, log=lambda *args: None)
        geo.build(data, self.project / "build", log=lambda *args: None)
        builder.import_image()
        builder.terrain()
        builder.supply_centres()
        builder.complete()
        with self.assertRaises(SiteError) as caught:
            builder.setup()
        self.assertIn("EAS has separate coasts; write one of", str(caught.exception))
