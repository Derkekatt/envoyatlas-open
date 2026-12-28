"""Tests for the AI map workshop (scripts/aimap) that need no Django and no downloads.

python -m unittest discover -s scripts -p "test_*.py"
"""
import json
import os
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest import mock

import cv2
import numpy as np

from aimap import balance, geo, sources, testdata
from aimap import spec as specs
from aimap.cli import main, region_codes


class TempHome(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)
        patcher = mock.patch.dict(os.environ, {"AIMAP_HOME": temp.name})
        patcher.start()
        self.addCleanup(patcher.stop)
        sources._LOADED.clear()
        self.addCleanup(sources._LOADED.clear)
        testdata.write(temp.name)

    def build(self, data):
        return geo.build(specs.parse(data), self.home / "build", log=lambda *args: None)

    def labels(self):
        final = np.load(self.home / "build" / "labels.npy")
        meta = json.loads((self.home / "build" / "labels.json").read_text(encoding="utf-8"))
        return final, meta

    def code_at(self, lon, lat):
        final, meta = self.labels()
        projection = geo.Projection(meta["lon0"], meta["lat0"])
        x, y = projection.forward(lon, lat)
        px, py = int((x - meta["x0"]) / meta["km_per_px"]), int((meta["y0"] - y) / meta["km_per_px"])
        return meta["table"][str(int(final[py, px]))]["code"]


class SpecTests(unittest.TestCase):
    def test_short_and_long_forms(self):
        spec = specs.parse(testdata.SPEC)
        self.assertEqual(spec["land"]["DDD"]["area"], ["c:DDD"])
        self.assertEqual(spec["land"]["WES"]["within"], "h:Old Empire")
        self.assertEqual(spec["seas"]["NSEA"]["seeds"], [(20, 16.5), (5, 15)])
        self.assertEqual([nation["id"] for nation in spec["nations"]], ["westia", "eastia"])
        self.assertEqual(spec["nations"][0]["homes"], {"WES": "F", "EAS": "F@SSEA"})

    def test_straits_name_a_land_region_and_its_water(self):
        self.assertEqual(specs.parse(testdata.SPEC)["straits"], {})
        data = {**deepcopy(testdata.SPEC), "straits": {"WES": "box:-2 11 2 25"}}
        self.assertEqual(specs.parse(data)["straits"], {"WES": ["box:-2 11 2 25"]})
        for wrong in ({"NSEA": "box:0 0 1 1"}, {"WES": []}, {"WES": 3}):
            with self.assertRaises(specs.SpecError) as caught:
                specs.parse({**deepcopy(testdata.SPEC), "straits": wrong})
            self.assertIn("straits." + next(iter(wrong)), str(caught.exception))

    def test_all_problems_are_listed_at_once(self):
        data = deepcopy(testdata.SPEC)
        data["land"]["bad"] = ["Lower case", "c:AAA"]
        data["seas"]["XSEA"] = {"name": "No seeds"}
        data["nations"]["Westia"]["homes"]["NOPE"] = "A"
        data["nations"]["Eastia"]["color"] = "blue"
        data["nations"]["Eastia"]["homes"]["CCS"] = "F@ssea"
        data["supply_centres"].append("WES")
        with self.assertRaises(specs.SpecError) as caught:
            specs.parse(data)
        text = str(caught.exception)
        for expected in ("land.bad", "seas.XSEA", "homes.NOPE", "color is #rrggbb", "homes.CCS", "supply_centres.WES"):
            self.assertIn(expected, text)

    def test_dumps_is_one_line_per_region_and_reads_back(self):
        text = specs.dumps(testdata.SPEC)
        self.assertEqual(json.loads(text), json.loads(json.dumps(testdata.SPEC)))
        self.assertIn('  "DDD": ["Delta", "c:DDD"],', text.splitlines())

    def test_file_sources_are_relative_to_the_project(self):
        with tempfile.TemporaryDirectory() as folder:
            data = deepcopy(testdata.SPEC)
            data["sources"]["history"] = "file:borders/old.geojson"
            (Path(folder) / "spec.json").write_text(json.dumps(data), encoding="utf-8")
            spec = specs.load(folder)
        self.assertEqual(spec["sources"]["history"], "file:" + str((Path(folder) / "borders/old.geojson").resolve()))


class GeoTests(TempHome):
    def test_the_test_continent(self):
        report = self.build(testdata.SPEC)
        self.assertEqual(report["regions"], {"land": 5, "sea": 4, "blocked": 1})
        self.assertEqual(report["problems"], [])
        # Provinces: the real name wins over another province's alternative name.
        self.assertEqual(self.code_at(35, 9), "CCN")
        self.assertEqual(self.code_at(35, 3), "CCS")
        # Seeds share the historical shape; the islet is too small and became sea.
        self.assertEqual(self.code_at(5, 6), "WES")
        self.assertEqual(self.code_at(15, 6), "EAS")
        self.assertEqual(self.code_at(20.15, 15.15), "NSEA")
        self.assertEqual(self.code_at(45.5, 6), "X_OFFLAND")
        final, meta = self.labels()
        for value in meta["table"]:
            count, _ = cv2.connectedComponents((final == int(value)).astype(np.uint8), connectivity=4)
            self.assertEqual(count, 2, meta["table"][value]["code"])
        # The line picture has exactly one white area per region (no pockets).
        lines = cv2.imread(str(self.home / "build" / "borders.png"), cv2.IMREAD_GRAYSCALE)
        count, _ = cv2.connectedComponents((lines > 128).astype(np.uint8), connectivity=4)
        self.assertEqual(count - 1, len(meta["table"]))
        self.assertTrue((self.home / "build" / "preview.png").exists())

    def test_unknown_names_come_with_suggestions(self):
        data = deepcopy(testdata.SPEC)
        data["land"]["DDD"] = ["Delta", "c:Delt"]
        data["land"]["CCN"] = ["Gamma North", "p:CCC/Nort"]
        with self.assertRaises(geo.GeoError) as caught:
            self.build(data)
        text = str(caught.exception)
        self.assertIn("c:Delt: no such country", text)
        self.assertIn("near: Delta", text)
        self.assertIn("p:CCC/Nort: no such province; near: North", text)

    def test_seed_outside_its_shape_is_reported(self):
        data = deepcopy(testdata.SPEC)
        data["land"]["EAS"]["seeds"] = [[25, 6]]
        with self.assertRaises(geo.GeoError) as caught:
            self.build(data)
        self.assertIn("land.EAS: seed 25, 6 is not on land inside its 'within' shape", str(caught.exception))

    def test_carving_with_an_earlier_region(self):
        data = deepcopy(testdata.SPEC)
        data["land"]["DDS"] = ["Delta South", "box:20 0 30 4 & @DDD"]
        data["seas"]["SSEA"] = ["South Sea", [20, -5]]
        self.build(data)
        self.assertEqual(self.code_at(25, 2), "DDS")
        self.assertEqual(self.code_at(25, 8), "DDD")

    def test_a_strait_belongs_to_the_land_and_parts_the_seas(self):
        def touching():
            return {tuple(sorted(pair[:2])) for pair in self.labels()[1]["adjacency"]}
        self.build(testdata.SPEC)
        self.assertIn(("NSEA", "WSEA"), touching())
        self.assertFalse(cv2.imread(str(self.home / "build" / "straits.png"), cv2.IMREAD_GRAYSCALE).any())
        data = deepcopy(testdata.SPEC)
        data["straits"] = {"WES": "box:-2 11 2 25"}
        self.build(data)
        self.assertNotIn(("NSEA", "WSEA"), touching())
        self.assertEqual(self.code_at(0, 14), "WES")
        water = cv2.imread(str(self.home / "build" / "straits.png"), cv2.IMREAD_GRAYSCALE) > 0
        final, meta = self.labels()
        west = final == next(int(key) for key, info in meta["table"].items() if info["code"] == "WES")
        self.assertTrue(0 < (water & west).sum() < west.sum())
        data["straits"] = {"WES": "box:3 5 5 7"}
        with self.assertRaises(geo.GeoError) as caught:
            self.build(data)
        self.assertIn("straits.WES: there is no water in that area", str(caught.exception))

    def test_lakes_are_filled_unless_they_have_a_sea_seed(self):
        self.build(testdata.SPEC)
        self.assertEqual(self.code_at(2.75, 2.75), "WES")
        data = deepcopy(testdata.SPEC)
        data["seas"]["LAKE"] = ["Test Lake", [2.75, 2.75]]
        report = self.build(data)
        self.assertEqual(self.code_at(2.75, 2.75), "LAKE")
        self.assertEqual(report["regions"]["sea"], 5)
        self.assertIn("LAKE", [b for a, b, _ in self.labels()[1]["adjacency"] if a == "WES"]
                      + [a for a, b, _ in self.labels()[1]["adjacency"] if b == "WES"])

    def test_a_province_split_by_seeds_keeps_its_land(self):
        # CCN is shared out by country CCC; CS1/CS2 split province South. The province goes first.
        data = deepcopy(testdata.SPEC)
        del data["land"]["CCS"]
        data["land"]["CS1"] = {"name": "South West", "within": "p:CCC/South", "seeds": [[32, 3]]}
        data["land"]["CS2"] = {"name": "South East", "within": "p:CCC/South", "seeds": [[38, 3]]}
        data["nations"]["Eastia"]["homes"] = {"CCN": "A", "CS1": "F"}
        self.build(data)
        self.assertEqual(self.code_at(31, 1), "CS1")
        self.assertEqual(self.code_at(39, 1), "CS2")
        self.assertEqual(self.code_at(35, 9), "CCN")

    def test_off_map_water_is_an_area_of_its_own(self):
        data = deepcopy(testdata.SPEC)
        data["offmap"] = {"names": [["Offland", 45.5, 6], ["Far Sea", 43, 14]], "water": [[43, 14]]}
        self.build(data)
        self.assertEqual(self.code_at(45.5, 6), "X_OFFLAND")
        self.assertEqual(self.code_at(43, 14), "X_FAR_SEA")

    def test_a_crumb_of_open_water_at_the_edge_joins_its_neighbours(self):
        # A bay between two capes of a played region opens only onto the frame's west edge (lon -2).
        # A few pixels of it would be lost in the import: they join the land beside them. A big bay
        # stays an off-map «Open Sea».
        def build_with_bay(gap):
            land_path = sources.dataset_path("ne/land")
            land = json.loads(land_path.read_text(encoding="utf-8"))
            land["features"] = land["features"][:3] + [
                {"type": "Feature", "properties": {}, "geometry": testdata._box(-3, 4, 0, 6 - gap)},
                {"type": "Feature", "properties": {}, "geometry": testdata._box(-3, 6 + gap, 0, 8)}]
            land_path.write_text(json.dumps(land), encoding="utf-8")
            sources._LOADED.clear()
            data = deepcopy(testdata.SPEC)
            data["frame"] = {"bbox": [-2, -6, 43, 18]}
            del data["seas"]["WSEA"]
            data["land"]["WCN"] = ["North Cape", "box:-3 6 0 9"]
            data["land"]["WCS"] = ["South Cape", "box:-3 3 0 6"]
            return self.build(data)

        report = build_with_bay(0.2)
        self.assertIn(self.code_at(-1, 6), {"WCN", "WCS", "WES"})
        self.assertNotIn("X_OPEN_SEA", [item["code"] for item in self.labels()[1]["table"].values()])
        self.assertFalse(any("Open Sea" in line for line in report["warnings"]), report["warnings"])
        report = build_with_bay(0.8)
        self.assertEqual(self.code_at(-1, 6), "X_OPEN_SEA")
        self.assertTrue(any("Open Sea" in line for line in report["warnings"]), report["warnings"])

    def test_off_map_name_taken_by_a_region_is_reported(self):
        data = deepcopy(testdata.SPEC)
        data["land"]["DDD"] = ["Offland", "c:DDD"]
        report = self.build(data)
        self.assertEqual(self.code_at(45.5, 6), "X_OFFLAND_2")
        self.assertTrue(any("'Offland 2'" in line for line in report["warnings"]), report["warnings"])


class SourceTests(TempHome):
    def test_find_lists_largest_first_with_filters(self):
        rows, total = sources.find("ne/countries", "gam")
        self.assertEqual([row.key for row in rows], ["CCC"])
        rows, total = sources.find("ne/countries", limit=2)
        self.assertEqual((len(rows), total), (2, 6))
        self.assertGreater(rows[0].area_km2(), sources.find("ne/countries")[0][-1].area_km2())
        rows, total = sources.find("ne/provinces", country="CCC")
        self.assertEqual({row.name for row in rows}, {"North", "South"})
        rows, total = sources.find("ne/countries", bbox=(43, 3, 48, 9))
        self.assertEqual([row.key for row in rows], ["OFF"])

    def test_towns_are_listed_biggest_first(self):
        rows, total = sources.find("ne/places", "alpha")
        self.assertEqual([row.name for row in rows], ["Alphaport", "Alphaville"])
        self.assertEqual(rows[1].centre(), (5.0, 6.0))
        rows, total = sources.find("ne/places", country="CCC")
        self.assertEqual([row.name for row in rows], ["Gammaburg"])

    def test_region_command_after_geo(self):
        project = self.home / "projects" / "test"
        project.mkdir(parents=True)
        (project / "spec.json").write_text(specs.dumps(testdata.SPEC), encoding="utf-8")
        with mock.patch("builtins.print") as printed:
            main(["geo", "test"])
            printed.reset_mock()
            main(["region", "test", "WES"])
        text = "\n".join(str(call.args[0]) for call in printed.call_args_list)
        self.assertIn("WES", text)
        self.assertIn("EAS", text)
        self.assertNotIn("CCN", text)

    def test_unnamed_historical_shapes_and_unknown_years(self):
        features = sources.load("hist/1914")
        self.assertTrue(any(feature.matches("#1") for feature in features))
        with self.assertRaises(sources.SourceError) as caught:
            sources.dataset_info("hist/1913")
        self.assertIn("1914", str(caught.exception))


class BalanceTests(unittest.TestCase):
    GRAPH = {"regions": {code: {"terrain": terrain} for code, terrain in
                         (("A1", "coast"), ("A2", "land"), ("B1", "coast"), ("B2", "land"), ("N1", "land"),
                          ("N2", "coast"), ("S1", "sea"))},
             "army": {"A1": ["A2", "N1"], "A2": ["A1", "B2"], "B1": ["B2", "N2"], "B2": ["A2", "B1"], "N1": ["A1"], "N2": ["B1"]},
             "fleet": {"A1": ["S1"], "B1": ["S1"], "S1": ["A1", "B1"]}}

    def spec(self, colours=("#d1495b", "#3a5fa8")):
        return {"supply_centres": ["N1", "N2"], "nations": [
            {"name": "Ay", "color": colours[0], "homes": {"A1": "F", "A2": "A"}, "units": {}},
            {"name": "Bee", "color": colours[1], "homes": {"B1": "F", "B2": "A"}, "units": {}}]}

    def test_report(self):
        lines, warnings = balance.report(self.spec(), self.GRAPH)
        self.assertIn("supply centres 6 (homes 4, neutral 2), win at 4", lines[0])
        self.assertTrue(any("Ay and Bee have neighbouring home centres (A2)" in warning for warning in warnings))

    def test_colours(self):
        _, warnings = balance.colour_report(self.spec(("#d1495b", "#d1495c")))
        self.assertTrue(any("look alike" in warning for warning in warnings))
        _, warnings = balance.colour_report(self.spec(("#ece0bd", "#3a5fa8")))
        self.assertTrue(any("close to the neutral land (light)" in warning for warning in warnings))

    def test_colours_of_many_nations_are_compared_with_those_nearby(self):
        alike = self.spec(("#d1495b", "#d1495c"))
        with mock.patch.object(balance, "MANY_NATIONS", 1):
            _, warnings = balance.colour_report(alike, self.GRAPH)
            self.assertTrue(any("look alike" in warning for warning in warnings))
            with mock.patch.object(balance, "MEET_MOVES", 0):
                lines, warnings = balance.colour_report(alike, self.GRAPH)
        self.assertFalse(any("look alike" in warning for warning in warnings))
        self.assertIn("nearest nearby nation - 0", lines[1])


class CodeTests(unittest.TestCase):
    def test_codes_from_names_are_unique_and_valid(self):
        regions = [{"id": str(i), "name": name} for i, name in enumerate(
            ["North Sea", "North Sea", "Norway", "1st Province", "", "Île-de-France"])]
        codes = region_codes(regions)
        self.assertEqual(len(codes), len(regions))
        self.assertTrue(all(specs.CODE.fullmatch(code) for code in codes))


if __name__ == "__main__":
    unittest.main()
