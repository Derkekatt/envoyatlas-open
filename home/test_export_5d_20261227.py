"""«Bruk i 5D Diplomacy» (home/export_5d.py): a map in the format of another game.

``load_problems`` repeats what that game checks when it starts, on the files of
the download themselves. ``moves`` compares where armies and fleets can go with
the map here, so a map is never changed in silence.
"""
from functools import partial, reduce
from io import BytesIO
from itertools import combinations
from unittest.mock import patch
from xml.etree import ElementTree
from zipfile import ZipFile
import json
import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override
from shapely import union_all
from shapely.geometry import Point

from .coast_names import snapshot_coast_metadata
from .export_5d import (GAME_PICTURES, GAME_UNIT, GAME_URL, RESERVED_CODES, SIDE, game_board, game_files, game_pictures, game_zip,
                        nation_codes, region_codes, steps, zip_name)
from .godip_export import export_map
from .models import StartSetup
from .stored_layout import LayoutPending, compute_layout
from .test_connections import define_port, split_port
from .test_export_diplomacygm_20261228 import SPECIAL, scattered
from .test_parties import fixture_setup
from .test_practice import EUROPE
from .test_round_20261115 import plain_board
from .test_workshop_20261112 import ocean_board, path_polygons
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase, VerifiedAdminClient

DATA = ("regions", "connections", "centres", "units")
SVG = "{http://www.w3.org/2000/svg}"
OLD_NAMES = {name.casefold(): name for name in GAME_PICTURES}


def table(files, name):
    return json.loads(files[f"server/Data/{name}.json"])


def load_problems(files):
    """Everything 5D Diplomacy would refuse in these files, as short sentences."""
    rows, connections, centres, units = (table(files, name) for name in DATA)
    regions = {row["id"]: row for row in rows}
    found, kinds, seen = [], {code: set() for code in regions}, set()
    if not len(rows) == len(regions) == len({row["name"] for row in rows}):
        found.append("a region or a name is there twice")
    for row in connections:
        ends = row["id"].split("-")
        if len(ends) != 2 or len(set(ends)) != 2 or frozenset(ends) in seen or not set(ends) <= set(regions):
            found.append(f"connection {row['id']}")
            continue
        seen.add(frozenset(ends))
        for end in ends:
            kinds[end].add(row["type"])
        if row["type"] == "Sea" and not any(regions[end]["type"] == "Sea" or "parentId" in regions[end] for end in ends):
            found.append(f"fleet connection {row['id']} without a sea or a separate coast")
    for code, row in regions.items():
        allowed = {"Land": {"Land"}, "Sea": {"Sea"}, "Coast": {"Land", "Sea", "Coast"}}[row["type"]]
        if not kinds[code] or kinds[code] - allowed or (row["type"] == "Coast" and "Sea" not in kinds[code]):
            found.append(f"{row['type']} region {code} has {sorted(kinds[code])}")
        if "parentId" in row and "parentId" in regions.get(row["parentId"], {"parentId": 1}):
            found.append(f"parent of {code}")
        if len(code) > 5:
            found.append(f"{code} is too long for the database")
        if code.casefold() in OLD_NAMES and code not in GAME_PICTURES:
            found.append(f"the picture of {code} ends up in {OLD_NAMES[code.casefold()]}.svg")
    places = {row["location"]["regionId"] for row in centres}
    if not places <= set(regions):
        found.append("centre in an unknown region")
    found += [f"unit in {row['location']['regionId']}" for row in units
              if row["location"]["regionId"] not in regions or row["location"]["regionId"].split("_")[0] not in places]
    nations = set(re.findall(r"^    (\S+),$", files["server/Enums/Nation.cs"], re.M))
    found += [f"unknown owner {row['owner']}" for row in centres + units if row.get("owner", next(iter(nations), None)) not in nations]
    return found


def moves(board):
    """{("army" | "fleet", {region, region})} in the finished files, with the ids from the map here."""
    ids = {row["code"]: row["id"] for row in board.regions}
    return {(mode, frozenset((ids[first], ids[second]))) for first, second, kind in board.connections
            for mode in {"Land": ("army",), "Sea": ("fleet",), "Coast": ("army", "fleet")}[kind]}


def original(rules):
    return {(mode, frozenset((link["from"].split("/")[0], link["to"].split("/")[0])))
            for link in rules["connections"] for mode in link["modes"]}


def coloured(picture):
    """``(area, slit)``: what gets the colour of the owner, and how much longer its line is than the outline of that area."""
    rings = path_polygons(re.search(r'fill="currentColor"[^>]* d="([^"]+)"', picture["svg"]).group(1))
    # A ring inside another one is a hole.
    area = reduce(lambda area, ring: area.symmetric_difference(ring), [ring.buffer(0) for ring in rings])
    return area, sum(ring.length for ring in rings) - area.length


def share_problems(board, pictures):
    """Where the parts of a province do not share it between them, one part for each coast."""
    found = []
    for province in sorted({row["parent"] for row in board.regions if row["parent"]}):
        whole, _ = coloured(pictures[province])
        parts, slits = zip(*(coloured(pictures[row["code"]]) for row in board.regions if row["parent"] == province))
        if whole.symmetric_difference(union_all(parts)).area > whole.area * .02:
            found.append(f"{province}: the parts are not the whole province")
        if sum(first.intersection(second).area for first, second in combinations(parts, 2)) > whole.area * .02:
            found.append(f"{province}: two parts lie over each other")
        if max(slits) > 1:
            found.append(f"{province}: a line of {max(slits) / 2:.0f} pixels goes into a part")
    return found


def stub(board):
    """Files without pictures, for the tests of the rules."""
    return game_files(board, {row["code"]: {"x": 0, "y": 0, "svg": ""} for row in board.regions}, "")


def made_up(places, links, *, names=None, coasts=None, nations=None, **setup):
    """``(rules, board)`` for places like ``{"a": "coast*"}`` (the star is a supply centre) and
    links like ``"a-b"`` (armies), ``"a~b"`` (fleets) and ``"a=b"`` (both)."""
    names, coasts = names or {}, coasts or {}
    rules = {"schema_version": 1, "id": "made-up", "version": 1, "connections": [], "regions": [
        {"id": place, "name": names.get(place, place.title()), "terrain": kind.strip("*"), "supply_center": "*" in kind,
         **({"coasts": list(coasts[place])} if place in coasts else {})} for place, kind in places.items()]}
    for link in links:
        first, sign, second = re.fullmatch(r"([\w/]+)([-~=])([\w/]+)", link).groups()
        rules["connections"].append({"from": first, "to": second, "modes": {"-": ["army"], "~": ["fleet"], "=": ["army", "fleet"]}[sign]})
    layout = {"width": 100, "height": 50, "symbol_sizes": {"unit": 3},
              "anchors": {place: {"x": index * 10, "y": 5} for index, place in enumerate(places)},
              "coasts": {place: {code: {"name": name, "path": ""} for code, name in rows.items()} for place, rows in coasts.items()}}
    setup = {"nations": nations or [{"id": "red", "name": "Red", "color": "#b84a48"}, {"id": "blue", "name": "Blue", "color": "#4675ab"}],
             "supply_centers": {}, "homes": {}, "units": [], **setup}
    return rules, game_board("Made up", rules, setup, layout)


def ready(data, geometry):
    """The board and the finished files of a small drawn map with two countries."""
    rules = export_map(data)
    centres = [region["id"] for region in rules["regions"] if region.get("supply_center")]
    owned = dict(zip(centres, ("red", "blue")))
    setup = {"nations": [{"id": "red", "name": "Red", "color": "#b84a48"}, {"id": "blue", "name": "Blue", "color": "#4675ab"}],
             "supply_centers": owned, "homes": dict(owned), "units": []}
    layout = compute_layout(rules, geometry)
    board = game_board("Small", rules, setup, layout)
    pictures, overview = game_pictures(board, layout, geometry)
    return rules, board, pictures, game_files(board, pictures, overview)


class CodeTests(SimpleTestCase):
    def test_codes_are_the_ones_players_expect(self):
        self.assertEqual(region_codes([("1", "North Atlantic Ocean", True), ("2", "Paris", False), ("3", "Black Sea", True),
                                       ("4", "North Germany", False), ("5", "Ionian Sea 2", True), ("6", "Île de France", False)]),
                         {"1": "NAO", "2": "Par", "3": "BLA", "4": "NGe", "5": "IO2", "6": "IFr"})

    def test_the_classic_board_keeps_the_codes_players_know(self):
        regions = [(region["id"], region["name"], region["terrain"] == "sea") for region in EUROPE["map_snapshot"]["regions"] if region["terrain"] != "blocked"]
        codes = region_codes(regions)
        self.assertEqual([codes[region_id] for region_id, name, _ in regions if name in ("Norway", "North Sea", "Norwegian Sea")], ["NWG", "Nwy", "NTH"])
        # All the others too, except the four that the game draws in a special way.
        self.assertEqual(sorted(set(codes.values()) - set(GAME_PICTURES)), ["Bug", "Cos", "SPe", "Spn"])

    def test_every_code_is_different_whatever_the_names_are(self):
        names = ["Region"] * 60 + ["", "東京", "}\n{", "Aux", "Spain", "Con", "Nul", "St. Petersburg", "ß", "42", "1", "A", "a b"] * 6
        regions = [(str(index), name, index % 3 == 0) for index, name in enumerate(names)]
        codes = region_codes(regions)
        self.assertEqual(len({code.casefold() for code in codes.values()}), len(names))
        for code in codes.values():
            self.assertRegex(code, r"\A[A-Z][A-Za-z0-9]{2}\Z")
            self.assertNotIn(code.casefold(), RESERVED_CODES)
        self.assertEqual(region_codes(regions), codes)

    def test_a_picture_never_ends_up_in_an_old_file_with_other_capitals(self):
        # On Windows «Wes.svg» would be written into the game's own «WES.svg», and the page would look for «Wes».
        self.assertEqual(region_codes([("1", "North Africa", False), ("2", "Wessex", False), ("3", "Western Sea", True), ("4", "Denmark Strait", True),
                                       ("5", "Denmark", False)]), {"1": "Naf", "2": "Wex", "3": "WES", "4": "DEM", "5": "Den"})
        names = [f"{name} {kind}".strip() for name in GAME_PICTURES for kind in ("", "Sea", "Land")]
        codes = region_codes([(str(index), name, index % 2 == 0) for index, name in enumerate(names)]).values()
        self.assertEqual([code for code in codes if code.casefold() in OLD_NAMES and code not in GAME_PICTURES], [])

    def test_countries_become_names_the_code_accepts(self):
        names = ["Österreich", "The Ottoman Empire", "Rød", "Rod", "日本", "1st Legion", "Nation", "!?", "England", "england", "Polish People's Army",
                 "Côte d’Ivoire"]
        codes = nation_codes([{"id": str(index), "name": name} for index, name in enumerate(names)])
        self.assertEqual(list(codes.values()), ["Osterreich", "TheOttomanEmpire", "Rod", "Rod2", "日本", "N1stLegion", "Nation2",
                                                "Country", "England", "England2", "PolishPeoplesArmy", "CoteDIvoire"])

    def test_the_file_name(self):
        self.assertEqual(zip_name("Traditional Europe"), "traditional-europe-5d-diplomacy.zip")
        self.assertEqual(zip_name("東京"), "map-5d-diplomacy.zip")


class RuleTests(SimpleTestCase):
    """What the other game does not accept is changed without changing the moves, or it is told."""

    def test_a_fleet_connection_between_two_coasts_gives_one_a_separate_coast(self):
        # An old map can call the other end inland, although fleets go there.
        for terrain in ("coast", "land"):
            rules, board = made_up({"a": "coast*", "b": terrain, "c": "land", "s": "sea"}, ["a~b", "a~s", "b~s", "a-c", "b-c"])
            self.assertEqual(load_problems(stub(board)), [])
            self.assertEqual(moves(board), original(rules))
            parts = [row for row in board.regions if row["parent"]]
            self.assertEqual([(row["type"], row["name"]) for row in parts], [("Coast", "A (kyst)")])
            self.assertEqual(next(row["type"] for row in board.regions if row["code"] == parts[0]["parent"]), "Land")

    def test_coasts_without_a_sea_get_separate_coasts(self):
        rules, board = made_up({"a": "coast*", "b": "coast", "c": "coast"}, ["a=b", "b=c"])
        self.assertEqual(load_problems(stub(board)), [])
        self.assertEqual(moves(board), original(rules))

    def test_several_coasts_stay_separate_where_armies_can_enter(self):
        rules, board = made_up({"a": "coast*", "b": "land", "n": "sea", "s": "sea"}, ["a-b", "a/x~n", "a/y~s", "n~s"],
                               coasts={"a": {"x": "South coast", "y": ""}}, supply_centers={"a": "red"}, homes={"a": "red"},
                               units=[{"region": "a/x", "nation": "red", "type": "Fleet"}])
        files = stub(board)
        self.assertEqual(load_problems(files), [])
        self.assertEqual(moves(board), original(rules))
        code = board.regions[0]["code"]
        self.assertEqual([row["code"][3:] for row in board.regions if row["parent"]][0], "_S")
        self.assertEqual(table(files, "units"), [{"location": {"regionId": code + "_S"}, "owner": "Red", "type": "Fleet"}])
        self.assertIn(["Coast", code], [[row["type"], row.get("parentId")] for row in table(files, "regions")])

    def test_an_island_with_several_coasts_gets_one_and_the_author_is_told(self):
        rules, board = made_up({"island": "coast*", "n": "sea", "s": "sea"}, ["island/x~n", "island/y~s"],
                               coasts={"island": {"x": "North", "y": "South"}}, supply_centers={"island": "red"}, homes={"island": "red"},
                               units=[{"region": "island/x", "nation": "red", "type": "Fleet"}])
        self.assertEqual(load_problems(stub(board)), [])
        self.assertEqual(moves(board), original(rules))
        self.assertEqual(len(board.regions), 3)
        self.assertEqual([note for note in board.notes if "slått sammen" in note], [
            "Kystene er slått sammen i disse områdene, fordi 5D Diplomacy bare godtar flere kyster der hærer kan komme inn over land: Island."])

    def test_two_islands_without_a_sea_between_them_lose_the_connection(self):
        rules, board = made_up({"a": "coast*", "b": "coast", "s": "sea"}, ["a~b", "a~s", "b~s"])
        self.assertEqual(load_problems(stub(board)), [])
        self.assertEqual(original(rules) - moves(board), {("fleet", frozenset("ab"))})
        self.assertTrue(any(note.endswith("mellom to øyer: A – B.") for note in board.notes))

    def test_regions_without_connections_are_left_out(self):
        _, board = made_up({"a": "land*", "b": "land", "x": "land*", "y": "blocked"}, ["a-b"], names={"x": "Lonely"},
                           supply_centers={"a": "red", "x": "blue"}, homes={"a": "red", "x": "blue"},
                           units=[{"region": "a", "nation": "red", "type": "Army"}, {"region": "x", "nation": "blue", "type": "Army"}])
        files = stub(board)
        self.assertEqual(load_problems(files), [])
        self.assertEqual({row["name"] for row in table(files, "regions")}, {"A", "B"})
        self.assertTrue(any(note.startswith("Disse områdene har ingen forbindelser") and note.endswith(": Lonely.") for note in board.notes))
        self.assertTrue(any("Startenheter må stå på et forsyningssenter" in note and note.endswith(": Lonely.") for note in board.notes))

    def test_units_outside_the_centres_and_homes_with_another_owner_are_told(self):
        _, board = made_up({"a": "land*", "b": "land*", "c": "land", "d": "land*"}, ["a-b", "b-c", "c-d"],
                           supply_centers={"a": "red", "b": "red"}, homes={"a": "red", "d": "blue"},
                           units=[{"region": "a", "nation": "red", "type": "Army"}, {"region": "c", "nation": "blue", "type": "Army"}])
        files = stub(board)
        self.assertEqual(load_problems(files), [])
        self.assertEqual([row["owner"] for row in table(files, "units")], ["Red"])
        self.assertEqual([row.get("owner") for row in table(files, "centres")], ["Red", "Red", None])
        self.assertTrue(board.notes[0].endswith("Enhetene i disse områdene er ikke med: C."), board.notes[0])
        # The setup decides who can build, not who has the centre at the start.
        self.assertIn(": B (ingen land), D (Blue). ", board.notes[1])
        self.assertEqual(len(board.notes), 2)

    def test_a_setup_without_units_gives_armies_in_the_owned_homes(self):
        _, board = made_up({"a": "coast*", "b": "land*", "s": "sea"}, ["a-b", "a~s"], supply_centers={"a": "red", "b": "blue"},
                           homes={"a": "red", "b": "blue"})
        files = stub(board)
        self.assertEqual(load_problems(files), [])
        self.assertEqual({(row["owner"], row["type"]) for row in table(files, "units")}, {("Red", "Army"), ("Blue", "Army")})
        self.assertIn("Derfor får hvert land en hær i hvert hjemmesenter det eier.", board.notes[0])

    def test_the_names_people_choose_cannot_break_the_files(self):
        names = {"a": "Paris", "b": "Paris", "c": "", "d": "東\x02京", "e": "Evil */ }\r\n{ `x` 'y' \"z\" ${1}", "f": "Aux"}
        _, board = made_up({**dict.fromkeys(names, "land"), "a": "land*"}, ["a-b", "b-c", "c-d", "d-e", "e-f"], names=names,
                           supply_centers={"a": "red"}, homes={"a": "red"}, units=[{"region": "a", "nation": "red", "type": "Army"}],
                           nations=[{"id": "red", "name": "Evil */ }\n{ 'x'", "color": "#000000"}])
        board.name = "Evil"
        files = stub(board)
        self.assertEqual(load_problems(files), [])
        self.assertEqual([row["name"] for row in table(files, "regions")][:2], ["Paris", "Paris (2)"])
        self.assertIn("東京", [row["name"] for row in table(files, "regions")])
        self.assertIn("enum Nation {\n  EvilX = 'EvilX',\n}", files["client/src/types/enums/nation.ts"])
        self.assertIn("[Nation.EvilX]: ['#000000', '#4c4c4c'],", files["client/src/types/enums/nation.ts"])
        self.assertNotIn("Evil */", files["client/src/data/regions.ts"] + files["client/src/types/enums/nation.ts"] + files["server/Enums/Nation.cs"])

    def test_a_long_list_of_names_is_cut(self):
        lonely = {f"x{index}": "land" for index in range(20)}
        _, board = made_up({"a": "land*", "b": "land", **lonely}, ["a-b"])
        note = next(note for note in board.notes if "ingen forbindelser" in note)
        self.assertTrue(note.endswith("X11 og 8 til."), note)

    def test_the_steps_only_ask_for_what_this_map_needs(self):
        _, board = made_up({"a": "land*", "b": "land"}, ["a-b"])
        self.assertEqual(board.victory, 1)
        self.assertIn("Bytt 18 med 1 ved VictoryRequiredCentreCount", " ".join(steps(board)))
        board.victory, board.unit_width = 18, GAME_UNIT
        self.assertNotIn("Bytt", " ".join(steps(board)))


class EuropeTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.rules, cls.setup = EUROPE["map_snapshot"], EUROPE["setup_snapshot"]
        cls.layout = compute_layout(cls.rules, EUROPE["geometry_snapshot"])
        cls.board = game_board("Traditional Europe", cls.rules, cls.setup, cls.layout)
        cls.pictures, cls.overview = game_pictures(cls.board, cls.layout, EUROPE["geometry_snapshot"])
        cls.files = game_files(cls.board, cls.pictures, cls.overview)

    def test_the_game_would_start_with_it(self):
        self.assertEqual(load_problems(self.files), [])
        self.assertEqual(moves(self.board), original(self.rules))
        self.assertEqual([len(table(self.files, name)) for name in ("centres", "units")], [34, 13])
        self.assertEqual(len(self.board.provinces()), 75)
        # The guide's setup has four countries.
        self.assertEqual((self.board.victory, len(self.board.nations)), (18, 4))
        self.assertEqual(self.board.notes, [])

    def test_the_coasts_of_the_three_provinces(self):
        rows = {row["name"]: row for row in table(self.files, "regions")}
        self.assertEqual({row["type"] for name, row in rows.items() if name in {"Spain", "Bulgaria", "St. Petersburg"}}, {"Land"})
        parts = {row["id"]: row["parentId"] for row in rows.values() if "parentId" in row}
        self.assertEqual(sorted(code[-1] for code, parent in parts.items() if parent == rows["Spain"]["id"]), ["N", "S"])
        self.assertEqual(sorted(code[-1] for code, parent in parts.items() if parent == rows["Bulgaria"]["id"]), ["N", "S"])
        self.assertEqual(sorted(code[-1] for code, parent in parts.items() if parent == rows["St. Petersburg"]["id"]), ["N", "S"])
        self.assertIn(rows["St. Petersburg"]["id"] + "_S", [row["location"]["regionId"] for row in table(self.files, "units")])
        # The same coast has the same neighbours as here.
        places = {row["code"]: f'{row["id"]}/{row["coast"]}' for row in self.board.regions if row["coast"] and row["coast"] != "*"}
        bases = {row["code"]: row["id"] for row in self.board.regions}
        for code, place in places.items():
            there = {bases[end] for first, second, _ in self.board.connections if code in (first, second) for end in (first, second) if end != code}
            here = {end.split("/")[0] for link in self.rules["connections"] if place in (link["from"], link["to"])
                    for end in (link["from"], link["to"]) if end != place}
            self.assertEqual(there, here, place)

    def test_every_region_has_one_picture_the_game_can_colour_and_click(self):
        prefix = "client/src/assets/map/"
        codes = {row["id"] for row in table(self.files, "regions")}
        self.assertEqual({path[len(prefix):-4] for path in self.files if path.startswith(prefix)}, codes)
        shapes, titles = {}, set()
        for code in codes:
            text = self.files[f"{prefix}{code}.svg"]
            root = ElementTree.fromstring(text)
            self.assertEqual((root.get("viewBox"), root.get("pointer-events")), (f"0 0 {SIDE} {SIDE}", "none"))
            self.assertEqual(text.count("currentColor"), 1)
            group = root.find(f'{SVG}g[@pointer-events="auto"]')
            self.assertEqual([path.get("fill") for path in group.findall(f"{SVG}path")][:1], ["currentColor"])
            titles.add(group.find(f"{SVG}title").text)
            shapes[code] = union_all([part.buffer(0) for part in path_polygons(group.find(f"{SVG}path").get("d"))])
            self.assertTrue(all(-2 <= value <= SIDE + 2 for value in shapes[code].bounds), code)
        self.assertIn("St. Petersburg (SPe)", titles)
        for row in self.board.regions:
            place = self.pictures[row["code"]]
            if row["parent"] is None:
                # A unit stands inside its own region; the game counts y from the bottom.
                self.assertLess(shapes[row["code"]].distance(Point(place["x"], SIDE - place["y"])), 2, row["name"])
        self.assertEqual(share_problems(self.board, self.pictures), [])

    def test_the_typescript_names_the_same_regions_and_countries(self):
        text = self.files["client/src/data/regions.ts"]
        rows = dict(re.findall(r"^  (\w+): \{ (.*) \},$", text, re.M))
        self.assertEqual(set(rows), {row["id"] for row in table(self.files, "regions")})
        self.assertEqual(sum("isSupplyCentre: true" in row for row in rows.values()), 34)
        nations = set(re.findall(r"^  (\w+) = '\1',$", self.files["client/src/types/enums/nation.ts"], re.M))
        self.assertEqual(nations, {"Germany", "Italy", "Russia", "Turkey"})
        self.assertEqual(set(re.findall(r"Nation\.(\w+)", text)), nations)
        # The provinces with separate coasts are coast here, but land for the server.
        self.assertIn("RegionType.Coast", rows[next(row["parent"] for row in self.board.regions if row["parent"])])

    def test_the_read_me_and_the_overview(self):
        text = self.files["LES MEG.txt"]
        for part in ("Traditional Europe\n==================\n", "SLIK GJØR DU", "1. Hent spillet", GAME_URL, "SPe   St. Petersburg", "5dDiplomacy.db", "AGPL", "Hasbro"):
            self.assertIn(part, text)
        ElementTree.fromstring(self.overview)
        self.assertIn(">SPe</text>", self.overview)
        with override("en-gb"):
            board = game_board("Traditional Europe", self.rules, self.setup, self.layout)
            english = game_files(board, self.pictures, self.overview)
        self.assertIn("map-with-codes.svg", english)
        self.assertNotRegex(english["READ ME.txt"], "[æøåÆØÅ«»]")


class DrawnMapTests(SimpleTestCase):
    def test_an_open_sea_becomes_its_numbered_circles(self):
        rules, board, pictures, files = ready(*ocean_board())
        self.assertEqual(load_problems(files), [])
        self.assertEqual(moves(board), original(rules))
        circles = [row for row in board.regions if row["name"].startswith("Ocean")]
        self.assertEqual([row["type"] for row in circles], ["Sea"] * 3)
        self.assertEqual([row["code"] for row in circles], ["OC1", "OC2", "OC3"])
        # The water around the circles is drawn once, outside what can be clicked.
        scenery = [row["code"] for row in circles if ElementTree.fromstring(pictures[row["code"]]["svg"]).find(f"{SVG}path") is not None]
        self.assertEqual(len(scenery), 1)
        self.assertFalse(any("ingen forbindelser" in note for note in board.notes))

    def test_an_open_land_area_is_not_drawn_as_water(self):
        rules, board, pictures, files = ready(*plain_board(coastal=True))
        self.assertEqual(load_problems(files), [])
        self.assertEqual(moves(board), original(rules))
        drawn = [ElementTree.fromstring(picture["svg"]).find(f"{SVG}path") for picture in pictures.values()]
        self.assertEqual([path.get("class") for path in drawn if path is not None], [None])

    def test_a_port_with_two_coasts_is_shared_between_them(self):
        _, data, geometry = split_port()
        data = define_port(data, geometry)
        next(region for region in data["regions"] if region["id"] == "port")["supply_center"] = True
        # With the shorelines a setup stores, and without them.
        for drawn in (snapshot_coast_metadata(data, geometry), geometry):
            rules, board, pictures, files = ready(data, drawn)
            self.assertEqual(load_problems(files), [])
            self.assertEqual(moves(board), original(rules))
            port = next(row["code"] for row in board.regions if row["id"] == "port")
            self.assertEqual([row["code"] for row in board.regions if row["parent"]], [f"{port}_N", f"{port}_S"])
            shapes = {code: union_all(path_polygons(re.search(r' d="([^"]+)"', pictures[code]["svg"]).group(1)))
                      for code in (port, f"{port}_N", f"{port}_S", "NTH", "SOU")}
            north, south = shapes[f"{port}_N"], shapes[f"{port}_S"]
            self.assertAlmostEqual(north.area, south.area, delta=north.area * .05)
            self.assertLess(north.intersection(south).area, 1)
            # Each coast lies at its own sea.
            self.assertLess(north.distance(shapes["NTH"]), 1)
            self.assertGreater(north.distance(shapes["SOU"]), 20)
            # The supply centre is drawn on the province and on the coast it stands on.
            self.assertIn("supply-center-dot", pictures[port]["svg"])
            self.assertEqual(sum("supply-center-dot" in pictures[f"{port}_{side}"]["svg"] for side in "NS"), 1)


class UnusualMapTests(SimpleTestCase):
    """The maps made for the export to DiplomacyGM, where nearly everything is unusual, and more random ones."""

    # With coasts on straight lines. The parts of such provinces used to be wrong, or to stop the page and the download.
    MAPS = {**SPECIAL, **{f"straight {seed}": partial(scattered, seed, count) for seed, count in ((211, 39), (222, 22), (244, 35), (357, 27))}}

    def test_the_game_would_start_with_them(self):
        for name, make in self.MAPS.items():
            with self.subTest(name):
                rules, setup, layout, geometry = make()
                board = game_board(name, rules, setup, layout)
                pictures, overview = game_pictures(board, layout, geometry)
                self.assertEqual(load_problems(game_files(board, pictures, overview)), [])
                self.assertEqual(moves(board), original(rules))
                self.assertEqual(share_problems(board, pictures), [])

    def test_lost_connections_are_the_ones_the_author_is_told_about(self):
        rules, setup, layout, _ = scattered(172, 48)
        board = game_board("Islands", rules, setup, layout)
        self.assertEqual(load_problems(stub(board)), [])
        names = {region["id"]: region["name"] for region in rules["regions"]}
        lost = sorted(" – ".join(sorted(names[end] for end in ends)) for _, ends in original(rules) - moves(board))
        self.assertTrue(lost)
        self.assertEqual([note.split(": ")[1] for note in board.notes if "mellom to øyer" in note], [f"{', '.join(lost)}."])


class PageTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_user("eier", password="testpassword")
        self.other = users.objects.create_user("annen", password="testpassword")
        self.source, self.setup = fixture_setup(self.owner, region_count=6, nation_count=2)
        self.client.force_login(self.owner)
        self.page_url = reverse("setup_5d", args=[self.setup.pk])
        self.download_url = reverse("setup_5d_download", args=[self.setup.pk])

    def page(self, **headers):
        response = self.client.get(self.page_url, **headers)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def archive(self, **headers):
        response = self.client.get(self.download_url, **headers)
        self.assertEqual((response.status_code, response["Content-Type"]), (200, "application/zip"))
        with ZipFile(BytesIO(response.content)) as archive:
            self.assertIsNone(archive.testzip())
            return response, {name: archive.read(name).decode() for name in archive.namelist()}

    def test_from_the_setup_to_the_download(self):
        editor = self.client.get(reverse("setup_editor", args=[self.setup.pk])).content.decode()
        self.assertIn(f'href="{self.page_url}" data-setup-save-follow>Bruk i 5D Diplomacy</a>', editor)
        page = self.page()
        self.assertIn(f'href="{self.download_url}"', page)
        self.assertIn(f'href="{GAME_URL}" target="_blank" rel="noopener noreferrer"', page)
        self.assertIn('src="data:image/svg+xml;base64,', page)
        self.assertIn("Spillbare land: 2 · Områder: 6 · Forsyningssentre: 6 · For å vinne: 4 · Startenheter: 2", page)
        self.assertIn("Bytt 18 med 4 ved VictoryRequiredCentreCount", page)
        self.assertIn("Årstallene begynner alltid på 1901.", page)
        response, files = self.archive()
        self.assertEqual(response["Content-Disposition"], 'attachment; filename="oppsett-2-5d-diplomacy.zip"')
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(load_problems(files), [])
        self.assertIn("LES MEG.txt", files)
        self.assertNotIn("opprinnelig laget av", files["LES MEG.txt"])

    def test_the_first_creator_of_a_copied_map_is_named(self):
        StartSetup.objects.filter(pk=self.setup.pk).update(attribution={"creator": "Kart-Kari"})
        self.assertIn("Kartet er opprinnelig laget av Kart-Kari.", self.archive()[1]["LES MEG.txt"])

    def test_in_english(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        page = self.page()
        content = re.search(r'<section class="page-intro">.*', page, re.S).group(0).split("<footer")[0]
        self.assertIn("Use the map in 5D Diplomacy", content)
        self.assertIn("Replace 18 with 4 at VictoryRequiredCentreCount", content)
        self.assertNotRegex(content, "[æøåÆØÅ«»]")
        self.assertIn("Use in 5D Diplomacy</a>", self.client.get(reverse("setup_editor", args=[self.setup.pk])).content.decode())
        files = self.archive()[1]
        self.assertIn("HOW TO DO IT", files["READ ME.txt"])
        self.assertNotRegex(files["READ ME.txt"], "[æøåÆØÅ«»]")

    def test_only_the_owner_can_use_it(self):
        for url in (self.page_url, self.download_url):
            self.assertEqual(self.client.post(url).status_code, 405)
        self.client.force_login(self.other)
        for url in (self.page_url, self.download_url):
            self.assertEqual(self.client.get(url).status_code, 404)
        self.client.logout()
        for url in (self.page_url, self.download_url):
            self.assertRedirects(self.client.get(url), f"{reverse('login')}?next={url}", fetch_redirect_response=False)
        self.client.force_login(self.owner)
        StartSetup.objects.filter(pk=self.setup.pk).update(archived_at=timezone.now())
        for url in (self.page_url, self.download_url):
            self.assertEqual(self.client.get(url).status_code, 404)

    def test_a_setup_that_is_not_ready_shows_what_is_missing(self):
        data = self.setup.setup_data
        data["homes"] = {}
        StartSetup.objects.filter(pk=self.setup.pk).update(setup_data=data)
        page = self.page()
        self.assertIn("Gjør startoppsettet ferdig først", page)
        self.assertIn("Dette mangler:", page)
        self.assertNotIn(self.download_url, page)
        self.assertRedirects(self.client.get(self.download_url), self.page_url)

    def test_a_huge_map_that_is_still_being_drawn_waits(self):
        pending = LayoutPending("a" * 32, "nb", "pending")
        with patch("home.stored_layout.static_layout", side_effect=pending):
            page = self.page()
            self.assertIn("Kartet tegnes …", page)
            self.assertIn("data-map-layout-reload", page)
            self.assertNotIn(self.download_url, page)
            self.assertRedirects(self.client.get(self.download_url), self.page_url)

    def test_the_zip_can_be_read_by_every_user_on_linux(self):
        layout = compute_layout(self.setup.map_rules, self.setup.map_geometry)
        data = game_zip(self.setup.name, self.setup.map_rules, self.setup.setup_data, layout, self.setup.map_geometry)
        with ZipFile(BytesIO(data)) as archive:
            self.assertEqual({member.external_attr >> 16 for member in archive.infolist()}, {0o644})
