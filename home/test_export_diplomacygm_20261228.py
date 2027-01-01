"""«Bruk i DiplomacyGM» (home/export_diplomacygm.py): a map in the format of a Discord bot.

``Reading`` does what the bot does with the finished files, in a few lines of
our own: it measures the outlines, calls close ones neighbours, and applies the
corrections in the config file. When the bot has to guess whether two land
regions share a coast, the tests let it say both yes and no. The moves must be
the same as on the map here every time, so a map is never changed in silence.
"""
from io import BytesIO
from itertools import combinations
from random import Random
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
from shapely import affinity
from shapely.geometry import MultiPolygon, Point, Polygon, box

from .coast_names import snapshot_coast_metadata
from .connections import recompute_connections, set_region_coasts
from .export_diplomacygm import (BOT_URL, NEUTRAL, NEUTRAL_CENTRE, _coast_codes, bot_files, bot_map, bot_zip, folder_name, nation_key,
                                 preview, region_key, steps, typed_name, zip_name)
from .godip_export import export_map
from .models import StartSetup
from .stored_layout import LayoutPending, compute_layout
from .test_coast_workflow import topology_from_shapes
from .test_connections import board as map_of, report_by_id
from .test_parties import fixture_setup
from .test_practice import EUROPE
from .test_round_20261115 import plain_board
from .test_workshop_20261112 import ocean_board
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase, VerifiedAdminClient

SVG = "{http://www.w3.org/2000/svg}"
LABEL = "{http://www.inkscape.org/namespaces/inkscape}label"
SIDES = "{http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd}sides"
RED_AND_BLUE = [{"id": "red", "name": "Red", "color": "#b84a48"}, {"id": "blue", "name": "Blue", "color": "#4675ab"}]
# What a player can write in an order: at most six words, and never an A or an F alone, because that is a unit.
TYPED = re.compile(r"(?!.*(^| )[AF]( |$))[A-Za-z0-9._'-]+( [A-Za-z0-9._'-]+){0,5}", re.IGNORECASE)


# Small maps ------------------------------------------------------------------

def separate_coasts(data, geometry, region_ids):
    """Every shore of these regions becomes a coast of its own, named after the seas there."""
    for region_id in region_ids:
        shores = report_by_id(data, geometry)[region_id]["coast_components"]
        names = ["-".join(sorted(shore["sea_ids"])) for shore in shores]
        codes = [name if names.count(name) == 1 else f"{name}-{index}" for index, name in enumerate(names)]
        data = set_region_coasts(data, geometry, region_id, codes, dict(zip((shore["id"] for shore in shores), codes)))
    return data


def finished(data, geometry, *, nations=None, changes=(), **setup):
    """``(rules, setup, layout, geometry)`` for a map from the workshop, frozen the way a setup does it.

    ``changes`` are connections that do not follow the drawing, as an author or an older map can have them:
    «+army a b» or «-fleet a/north b»."""
    rules, geometry = export_map(data, geometry), snapshot_coast_metadata(data, geometry)
    for change in changes:
        action, first, second = change.split()
        link = next((link for link in rules["connections"] if {link["from"], link["to"]} == {first, second}), None)
        if action[0] == "-":
            link["modes"].remove(action[1:])
        elif link:
            link["modes"].append(action[1:])
        else:
            rules["connections"].append({"from": first, "to": second, "modes": [action[1:]]})
    rules["connections"] = [link for link in rules["connections"] if link["modes"]]
    nations = nations or RED_AND_BLUE
    centres = [region["id"] for region in rules["regions"] if region.get("supply_center")]
    owned = {centre: nation["id"] for centre, nation in zip(centres, nations)}
    setup = {"nations": nations, "supply_centers": owned, "homes": dict(owned), "territories": dict(owned), "units": [], **setup}
    return rules, setup, compute_layout(rules, geometry), geometry


def drawn(shapes, *, seas="", inland="", centres="", names=None, coasts=(), size=(100, 80), **setup):
    """A small map from shapes. ``coasts`` are the regions with separate coasts."""
    geometry, names = topology_from_shapes(shapes, *size), names or {}
    data = map_of(shapes, seas.split(), inland.split())
    for region in data["regions"]:
        region.update(name=names.get(region["id"], region["name"]), supply_center=region["id"] in centres.split())
    return finished(separate_coasts(recompute_connections(data, geometry), geometry, coasts), geometry, **setup)


def corrected():
    """Mountains, a strait and coasts on both sides: what the outlines do not show."""
    return drawn({"west": box(0, 20, 20, 60), "middle": box(20, 20, 40, 60), "east": box(40, 20, 60, 60), "sound": box(60, 20, 80, 60),
                  "far": box(80, 20, 100, 60), "north": box(0, 60, 100, 80), "south": box(0, 0, 100, 20)},
                 seas="sound north south", centres="west far", coasts=("west", "middle"),
                 changes=("-army west middle", "+army east far", "+fleet east far", "-fleet north sound", "-fleet middle/north east"))


def surrounded():
    """An enclave, a lake with an islet in it, and an island: to the bot, the land around them has no holes."""
    lake, islet, enclave, island = box(8, 8, 32, 32), box(16, 16, 24, 24), box(38, 38, 54, 54), box(72, 30, 90, 48)
    return drawn({"mainland": box(0, 0, 62, 80).difference(lake).difference(enclave), "lake": lake.difference(islet), "islet": islet,
                  "enclave": enclave, "ocean": box(62, 0, 100, 80).difference(island), "island": island},
                 seas="lake ocean", inland="enclave", centres="mainland island", coasts=("mainland",))


ODD_NAMES = ["Par", "Paris", "Paris", "", "東京", "A", "F", "Fort SEC", "St. John's", "Åland & Øsel", "<b>\"Evil\" {x}</b>", "Hold",
             "Region A", "Trinidad/Tobago", "A Coruña", "42", "paris", "Sector C", "Ivory Coast", "To", "Army Land", "Nice (nc)"]


def oddly_named():
    """A row of land regions with names a player cannot write, and two countries with difficult names."""
    shapes = {f"r{index}": box(index * 12, 0, index * 12 + 12, 60) for index in range(len(ODD_NAMES))}
    wide = 12 * len(ODD_NAMES)
    return drawn({**shapes, "sea": box(0, 60, wide, 80)}, seas="sea", centres="r1 r5 r9", names={**dict(zip(shapes, ODD_NAMES)), "sea": "Mer d’Île"},
                 size=(wide, 80), nations=[{"id": "x", "name": "Côte d’Ivoire", "color": "#ffffff"}, {"id": "y", "name": "None", "color": "#ffffff"},
                                           {"id": "z", "name": "none", "color": "#" + NEUTRAL}])


def waiting():
    """Units where the bot cannot have them from the start, and a neutral centre in the middle of a country."""
    return drawn({"port": box(0, 20, 30, 60), "town": box(30, 20, 60, 60), "field": box(60, 20, 80, 60), "hill": box(80, 20, 100, 60),
                  "north": box(0, 60, 100, 80), "south": box(0, 0, 100, 20)},
                 seas="north south", centres="port town hill", names={"north": "North Sea"}, coasts=("port", "town", "field", "hill"),
                 supply_centers={"port": "red"}, homes={"port": "red", "hill": "blue"}, territories={"port": "red", "town": "red", "field": "red"},
                 units=[{"region": "port/north", "nation": "red", "type": "Fleet"}, {"region": "north", "nation": "red", "type": "Fleet"},
                        {"region": "field", "nation": "blue", "type": "Army"}, {"region": "town/south", "nation": "blue", "type": "Fleet"},
                        {"region": "hill", "nation": "blue", "type": "Army"}])


def scattered(seed, count=26):
    """A map nobody has drawn: regions that grow over the squares of a grid, random terrain and random corrections.
    Many of them only touch at a corner, or lie inside another."""
    rng = Random(seed)
    squares = {(x, y): None for x in range(20) for y in range(16)}
    grown = [(place, f"r{index}") for index, place in enumerate(rng.sample(sorted(squares), count))]
    squares.update(grown)
    while grown:
        (x, y), region_id = grown[rng.randrange(len(grown))]
        free = [place for place in ((x + 1, y), (x - 1, y), (x, y + 1), (x, y - 1)) if squares.get(place, "outside") is None]
        if free:
            squares[rng.choice(free)] = region_id
            grown = [(place, owner) for place, owner in squares.items() if owner]
        else:
            grown.remove(((x, y), region_id))
    shapes = {f"r{index}": union_all([box(x * 10, y * 10, x * 10 + 10, y * 10 + 10) for (x, y), region_id in squares.items() if region_id == f"r{index}"])
              for index in range(count)}
    seas = {region_id for region_id in shapes if rng.random() < .35}
    geometry = topology_from_shapes(shapes, 200, 160)
    data = recompute_connections(map_of(shapes, seas), geometry)
    shores = {region_id: len(report["coast_components"]) for region_id, report in report_by_id(data, geometry).items()}
    for region in data["regions"]:
        region["supply_center"] = region["id"] not in seas and rng.random() < .5
        if region["id"] not in seas and not shores[region["id"]]:
            region["terrain"] = "land"
    data = separate_coasts(recompute_connections(data, geometry), geometry, [region_id for region_id in shapes if shores[region_id] > 1 and region_id not in seas])
    links, linked = rng.sample(data["connections"], len(data["connections"])), {
        frozenset(end.split("/")[0] for end in (link["from"], link["to"])) for link in data["connections"]}
    # A fleet can only be added between coasts, and where no separate coast has to be named.
    plain = {region_id for region_id in shapes if region_id not in seas and shores[region_id] == 1}
    far = [pair for pair in combinations(sorted(set(shapes) - seas), 2) if frozenset(pair) not in linked]
    return finished(data, geometry, changes=[f"-{rng.choice(link['modes'])} {link['from']} {link['to']}" for link in links[:10]]
                    + [f"+fleet {link['from']} {link['to']}" for link in links[10:] if link["modes"] == ["army"] and {link["from"], link["to"]} <= plain][:3]
                    + [f"+army {first} {second}" for first, second in rng.sample(far, 3)])


def shared_homes():
    """Three home centres for both countries. At the start Suez is red's, Cairo is blue's and Jaffa is nobody's."""
    return drawn({"west": box(0, 0, 30, 80), "suez": box(30, 0, 70, 30), "cairo": box(30, 30, 70, 55), "jaffa": box(30, 55, 70, 80), "east": box(70, 0, 100, 80)},
                 centres="west suez cairo jaffa east", names={"suez": "Suez", "cairo": "Cairo", "jaffa": "Jaffa"},
                 supply_centers={"west": "red", "suez": "red", "cairo": "blue", "east": "blue"},
                 homes={"west": "red", "suez": "red", "cairo": "red", "jaffa": "blue", "east": "blue"},
                 shared_homes={"suez": ["blue"], "cairo": ["blue"], "jaffa": ["red"]})


def shared_canal():
    """Everybody can take the canal, which nobody has at the start. It is a home centre for red and blue, and not for green.
    Every region has two coasts. The fort is green's, and nobody's home centre."""
    return drawn({"west": box(0, 20, 20, 60), "fort": box(20, 20, 40, 60), "canal": box(40, 20, 60, 60), "delta": box(60, 20, 80, 60),
                  "east": box(80, 20, 100, 60), "north": box(0, 60, 100, 80), "south": box(0, 0, 100, 20)},
                 seas="north south", centres="west fort canal delta east", names={"canal": "The Canal", "north": "North Sea"},
                 coasts=("west", "fort", "canal", "delta", "east"), nations=[*RED_AND_BLUE, {"id": "green", "name": "Green Isles", "color": "#3f8f5a"}],
                 supply_centers={"west": "red", "fort": "green", "delta": "green", "east": "blue"},
                 homes={"west": "red", "canal": "red", "delta": "green", "east": "blue"}, shared_homes={"canal": ["blue"]})


SPECIAL = {"corrected": corrected, "surrounded": surrounded, "names": oddly_named, "waiting": waiting,
           "shared homes": shared_homes, "shared canal": shared_canal,
           "open sea": lambda: finished(*ocean_board()), "open land": lambda: finished(*plain_board(coastal=True)),
           **{f"scattered {seed}": lambda seed=seed: scattered(seed) for seed in range(1, 4)}}


# What the bot does with the files ----------------------------------------------

def outline(path):
    rings = [[tuple(map(float, point.split(","))) for point in ring.split()] for ring in re.findall(r"M ([^MZ]+)Z", path)]
    areas = [Polygon(ring) for ring in rings]
    return areas[0] if len(areas) == 1 else MultiPolygon(areas).buffer(.1)


class Reading:
    """The files the way the bot reads them."""

    def __init__(self, files, folder):
        self.config = json.loads(files[f"{folder}/config.json"])
        self.root = ElementTree.fromstring(files[f"{folder}/{self.config['file']}"])
        self.layers = {layer.get(LABEL): layer for layer in self.root.findall(f"{SVG}g")}
        self.sea = {item.get(LABEL) for item in self.layers["Sea Adjacencies"]}
        self.areas = {item.get(LABEL): outline(item.get("d")) for name in ("Region Colors", "Sea Adjacencies") for item in self.layers[name]}
        self.rules = self.config["overrides"]["provinces"]
        self.owners = {row["color"]: name for name, row in self.config["players"].items()}

    def place(self, title):
        """«Spain nc» → («Spain», «nc»)."""
        found = re.fullmatch(r"(.*) ([nesw]+c)", title)
        return found.groups() if found and title not in self.areas else (title, None)

    def listed(self, command):
        return {(name, other) for name, row in self.rules.items() for other in row.get(command, [])}

    def moves(self, common_coast):
        """Where armies and fleets can go. ``common_coast`` is the answer when the bot has to guess."""
        near = {pair for first, second in combinations(self.areas, 2)
                if self.areas[first].distance(self.areas[second]) < self.config["svg config"]["border_margin_hint"]
                for pair in ((first, second), (second, first))}
        shores = {}
        for name, row in self.rules.items():
            for coast, places in row.get("coasts", {}).items():
                for other, theirs in map(self.place, places):
                    shores.setdefault((name, other), set()).add((coast, theirs))
                    shores.setdefault((other, name), set())
        for (name, other), pairs in list(shores.items()):
            if not pairs:
                shores[name, other] = {(mine, theirs) for theirs, mine in shores[other, name]}
        links = (near - self.listed("remove_adjacencies")) | self.listed("adjacencies") | self.listed("coastal_adjacencies") | set(shores)
        waters = {name: {other for other in self.sea if (name, other) in links} for name in self.areas}
        army, fleet = set(), set()
        for first, second in links:
            land = not {first, second} & self.sea
            if land and (first, second) not in self.listed("remove_adjacent_land"):
                army.add((first, second))
            found = shores.get((first, second)) or {(None, None)}
            sailing = not land or (first, second) in shores or (first, second) in self.listed("coastal_adjacencies") or (
                common_coast and waters[first] & waters[second])
            if sailing and (first, second) not in self.listed("remove_adjacent_coasts"):
                fleet |= {(" ".join(filter(None, (first, mine))), " ".join(filter(None, (second, theirs)))) for mine, theirs in found}
        return army, fleet


def original(rules, board):
    """The moves on the map here, with the names in the files."""
    rows, found = {row["id"]: row for row in board.regions}, {"army": set(), "fleet": set()}

    def title(place):
        region_id, _, coast = place.partition("/")
        return " ".join(filter(None, (rows[region_id]["name"], rows[region_id]["coasts"].get(coast))))

    for link in rules["connections"]:
        for mode in link["modes"]:
            found[mode] |= {(title(link["from"]), title(link["to"])), (title(link["to"]), title(link["from"]))}
    return found["army"], found["fleet"]


def exported(rules, setup, layout, geometry, name="Small"):
    board = bot_map(name, rules, setup, layout)
    files = bot_files(board, layout, geometry)
    return board, files, Reading(files, board.folder)


def written(reading):
    """[(text, its area)] for the names and codes on the map. The areas are a little smaller than the letters."""
    found = []
    for text in reading.layers["Titles"]:
        size, lines = float(re.search(r"font-size:([\d.]+)", text.get("style")).group(1)), [span.text for span in text.iter(f"{SVG}tspan")]
        x, y = float(text.get("x")), float(text.get("y")) - size * .35 + (len(lines) - 1) * size * .575
        wide, high = max(map(len, lines)) * size * .28, len(lines) * size * .45
        turn = re.search(r"rotate\(([-\d.]+)", text.get("transform") or "")
        found.append((" ".join(lines), affinity.rotate(box(x - wide, y - high, x + wide, y + high), float(turn.group(1)) if turn else 0, origin=(x, y))))
    return found


def standing(reading):
    """[(region or coast, the area of a unit there)]."""
    size = reading.config["svg config"]["unit_radius"] / .65
    return [(item.get(LABEL), Point(*(float(item.find(f"{SVG}path").get(f"{SIDES[:-5]}{key}")) for key in ("cx", "cy"))).buffer(size * .4))
            for name in ("Army Locations", "Fleet Locations") for item in reading.layers[name]]


class NameTests(SimpleTestCase):
    def test_names_in_the_characters_a_player_can_write(self):
        for before, after in {"Åland & Øsel": "Aland and Osel", "St. John’s": "St. John's", "Trinidad/Tobago": "Trinidad-Tobago", "Fort SEC": "Fort-SEC",
                              "Nice (nc)": "Nice-nc", "Region A": "Region-A", "A Coruña": "A-Coruna", "A": "Region-A", "f": "Region-f",
                              "  North   Sea ": "North Sea", "東京": "", "St. Petersburg": "St. Petersburg", "Mid-Atlantic Ocean": "Mid-Atlantic Ocean"}.items():
            self.assertEqual(typed_name(before), after, before)

    def test_the_folder_is_never_one_the_bot_has_already(self):
        self.assertEqual(folder_name("Traditional Europe"), "traditional_europe")
        self.assertEqual([folder_name(name) for name in ("Classic", "Aux", "東京", "Åland!")], ["classic_map", "aux_map", "envoyatlas", "aland"])
        self.assertEqual(zip_name("Traditional Europe"), "traditional_europe-diplomacygm.zip")

    def test_every_name_code_and_country_can_be_written_and_is_different(self):
        for title, make in SPECIAL.items():
            with self.subTest(title):
                board, _, reading = exported(*make())
                names = [row["name"] for row in board.regions]
                keys, codes = {region_key(name) for name in names}, {row["code"].lower() for row in board.regions}
                self.assertEqual((len(keys), len(codes)), (len(names), len(names)))
                for text in [*names, *(row["code"] for row in board.regions)]:
                    self.assertTrue(TYPED.fullmatch(text), text)
                # A code is looked up before the names, so it may only be the name of its own region.
                self.assertEqual([row["name"] for row in board.regions if row["code"].lower() in keys - {region_key(row["name"])}], [])
                self.assertEqual({key: region_key(value) for key, value in reading.config["abbreviations"].items() if " " not in key},
                                 {row["code"].lower(): region_key(row["name"]) for row in board.regions})
                countries = [nation_key(nation["name"]) for nation in board.nations]
                self.assertEqual(len({*countries, "none", "neutral"}), len(countries) + 2)

    def test_the_classic_board_has_the_codes_players_know(self):
        board = bot_map("Europe", EUROPE["map_snapshot"], EUROPE["setup_snapshot"], compute_layout(EUROPE["map_snapshot"], EUROPE["geometry_snapshot"]))
        codes = {row["name"]: row["code"] for row in board.regions}
        self.assertEqual([codes[name] for name in ("Norway", "Norwegian Sea", "North Sea", "Liverpool", "Livonia", "St. Petersburg", "Spain", "Constantinople",
                                                   "Helgoland Bight", "Western Mediterranean Sea", "Eastern Mediterranean", "Tyrrhenian Sea")],
                         ["Nwy", "NWG", "NTH", "Lvp", "Lvn", "Stp", "Spa", "Con", "HEL", "WES", "EAS", "TYS"])

    def test_no_country_gives_its_player_the_rights_of_a_game_master(self):
        """The players get a role with the name of their country, and a role called GM may do everything in the bot."""
        nations = [{"id": name, "name": name, "color": "#aa0000"} for name in ("GM", "Heavenly Angel", "Player", "Admin.", "Gemma")]
        board, *_ = exported(*drawn({"land": box(0, 0, 60, 80), "ocean": box(60, 0, 100, 80)}, seas="ocean", centres="land", nations=nations))
        self.assertEqual([nation["name"] for nation in board.nations], ["GM 2", "Heavenly Angel 2", "Player 2", "Admin. 2", "Gemma"])

    def test_more_countries_than_discord_has_room_for(self):
        def board(count):
            nations = [{"id": f"n{index}", "name": f"Country {index}", "color": "#aa0000"} for index in range(count)]
            return exported(*drawn({"land": box(0, 0, 60, 80), "ocean": box(60, 0, 100, 80)}, seas="ocean", centres="land", nations=nations))[0]
        self.assertFalse(any("kategori" in note for note in board(50).notes))
        many = board(51)
        self.assertTrue(any("Med 51 land" in note for note in many.notes))
        self.assertEqual(len({nation["color"] for nation in many.nations}), 51)

    def test_the_author_is_told_which_names_are_different(self):
        board, files, _ = exported(*oddly_named())
        note = next(note for note in board.notes if "godtar ikke alle tegn" in note)
        for part in ("Paris → Paris 2", "東京 → Region 2", "A → Region-A", "Fort SEC → Fort-SEC"):
            self.assertIn(part, note)
        self.assertEqual([nation["name"] for nation in board.nations], ["Cote d'Ivoire", "None 2", "none 3"])
        self.assertIn(note, files["LES MEG.txt"])


class MoveTests(SimpleTestCase):
    def test_the_same_moves_whatever_the_bot_guesses(self):
        for title, make in SPECIAL.items():
            with self.subTest(title):
                rules, *rest = make()
                board, _, reading = exported(rules, *rest)
                for guess in (True, False):
                    for there, here in zip(reading.moves(guess), original(rules, board)):
                        self.assertEqual((there - here, here - there), (set(), set()))
                # The bot reads these lists in any order, so they cannot contradict each other.
                self.assertFalse(reading.listed("remove_adjacencies") & (reading.listed("adjacencies") | reading.listed("coastal_adjacencies")))

    def test_what_is_written_about_mountains_and_straits(self):
        board, _, reading = exported(*corrected())
        self.assertIn(("West", "Middle"), reading.listed("remove_adjacent_land"))
        self.assertIn(("Far", "East"), reading.listed("adjacencies"))
        self.assertIn(("East", "Far"), reading.listed("coastal_adjacencies"))
        self.assertIn(("Sound", "North"), reading.listed("remove_adjacencies"))
        self.assertEqual({row["name"]: sorted(row["coasts"].values()) for row in board.regions if row["coasts"]},
                         {"West": ["nc", "sc"], "Middle": ["nc", "sc"]})
        self.assertEqual(reading.rules["West"]["coasts"], {"nc": ["Middle nc", "North"], "sc": ["Middle sc", "South"]})

    def test_a_region_inside_another_is_only_a_neighbour_when_it_is_one_here(self):
        _, _, reading = exported(*surrounded())
        # Without holes, the mainland covers the islet too.
        self.assertTrue(reading.areas["Mainland"].covers(reading.areas["Islet"]))
        self.assertIn(("Mainland", "Islet"), reading.listed("remove_adjacencies"))
        self.assertIn(("Mainland", "Enclave"), reading.moves(False)[0])

    def test_more_than_four_coasts(self):
        places = {"a": (0, -9), "b": (0, 9), "c": (9, 0), "d": (-9, 0), "e": (7, -7), "f": (8, -8), "g": (-7, 7)}
        self.assertEqual(_coast_codes(list(places), {}, places, (0, 0)),
                         {"a": "nc", "b": "sc", "c": "ec", "d": "wc", "e": "nec", "f": "sec", "g": "swc"})


class SetupTests(SimpleTestCase):
    def test_units_the_bot_cannot_have_from_the_start_become_commands(self):
        board, files, reading = exported(*waiting())
        self.assertEqual([(unit["region"], unit["coast"], unit["nation"], unit["type"]) for unit in board.units],
                         [("port", "nc", "red", "Fleet"), ("field", None, "blue", "Army")])
        self.assertEqual(board.commands, ["create_unit F Red North_Sea", "create_unit F Blue Town sc", "create_unit A Blue Hill"])
        self.assertIn(".edit\n" + "\n".join(board.commands) + "\n", files["LES MEG.txt"])
        self.assertIn("ENHETER SOM MÅ SETTES UT", files["LES MEG.txt"])
        self.assertEqual([note.split(": ")[-1] for note in board.notes], ["North Sea, Town, Hill.", "Town."])
        self.assertTrue(any(".edit" in step for step in steps(board)))
        # A region without a centre takes the colour of the unit there. A neutral centre stays neutral.
        colours = {item.get(LABEL): re.search(r"fill:#(\w+)", item.get("style")).group(1) for item in reading.layers["Region Colors"]}
        self.assertEqual({name: reading.owners.get(colour) for name, colour in colours.items()},
                         {"Port": "Red", "Town": None, "Field": "Blue", "Hill": None})
        self.assertEqual({colours["Town"], colours["Hill"]}, {NEUTRAL})
        homes = {item.get(LABEL): re.search(r"fill:#(\w+)", item.findall(f"{SVG}circle")[1].get("style")).group(1) for item in reading.layers["SC Markers"]}
        self.assertEqual({name: reading.owners.get(colour) for name, colour in homes.items()}, {"Port": "Red", "Town": None, "Hill": "Blue"})
        self.assertEqual(homes["Town"], NEUTRAL_CENTRE)
        self.assertEqual({name: row["iscc"] for name, row in reading.config["players"].items()}, {"Red": 1, "Blue": 0})

    def test_the_units_in_the_drawing(self):
        _, _, reading = exported(*waiting())
        units = {item.get(LABEL): item.find(f"{SVG}path").get(SIDES) for item in reading.layers["Units"]}
        self.assertEqual(units, {"Port nc": "3", "Field": "6"})

    def test_a_setup_without_units_gives_armies_in_the_owned_homes(self):
        board, files, _ = exported(*corrected())
        self.assertEqual({(unit["region"], unit["nation"], unit["type"]) for unit in board.units}, {("west", "red", "Army"), ("far", "blue", "Army")})
        self.assertIn("Derfor får hvert land en hær i hvert hjemmesenter det eier.", board.notes[0])
        self.assertEqual(board.commands, [])
        self.assertFalse(any(".edit" in step for step in steps(board)))
        self.assertNotIn("create_unit", files["LES MEG.txt"])

    def test_every_country_has_its_own_colour(self):
        board, _, reading = exported(*oddly_named())
        colours = [nation["color"] for nation in board.nations]
        self.assertEqual(len({*colours, NEUTRAL, NEUTRAL_CENTRE}), 5)
        self.assertEqual(len(reading.owners), 3)
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{6}", colour) for colour in colours))


class DrawingTests(SimpleTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.rules, cls.setup = EUROPE["map_snapshot"], EUROPE["setup_snapshot"]
        cls.layout = compute_layout(cls.rules, EUROPE["geometry_snapshot"])
        cls.board, cls.files, cls.reading = exported(cls.rules, cls.setup, cls.layout, EUROPE["geometry_snapshot"], "Traditional Europe")

    def test_the_whole_board(self):
        self.assertEqual(sorted(self.files), ["LES MEG.txt", "traditional_europe/config.json", "traditional_europe/traditional_europe.svg"])
        for guess in (True, False):
            self.assertEqual(self.reading.moves(guess), original(self.rules, self.board))
        self.assertEqual((len(self.board.regions), len(self.board.units), self.board.victory), (75, 13, 18))
        self.assertEqual((self.board.notes, self.board.commands), ([], []))
        self.assertEqual(len(self.reading.layers["SC Markers"]), 34)
        self.assertEqual({row["name"]: sorted(row["coasts"].values()) for row in self.board.regions if row["coasts"]},
                         {"Spain": ["nc", "sc"], "Bulgaria": ["nc", "sc"], "St. Petersburg": ["nc", "sc"]})
        self.assertEqual({name: row["iscc"] for name, row in self.reading.config["players"].items()},
                         {"Germany": 3, "Italy": 3, "Russia": 4, "Turkey": 3})

    def test_the_layers_the_bot_looks_for(self):
        self.assertEqual(set(self.reading.layers), {
            "Background", "Region Colors", "Water", "Impassables", "Sea Adjacencies", "SC Markers", "Titles", "Units", "Army Locations",
            "Army Locations (Retreats)", "Fleet Locations", "Fleet Locations (Retreats)", "Unit Output Layer", "Orders Output Layer",
            "Sidebar", "Season Title", "Power Banners"})
        for name in ("Region Colors", "Sea Adjacencies", "SC Markers", "Units", "Army Locations", "Army Locations (Retreats)",
                     "Fleet Locations", "Fleet Locations (Retreats)"):
            labels = [item.get(LABEL) for item in self.reading.layers[name]]
            self.assertEqual(len(set(labels)), len(labels), name)
            self.assertTrue(labels and all(self.reading.place(label)[0] in self.reading.areas for label in labels), name)
        self.assertEqual(len(self.reading.layers["Power Banners"]), 4)

    def test_every_unit_has_a_place_inside_its_region(self):
        ports = {end for ends in original(self.rules, self.board)[1] for end in ends}
        army = {row["name"] for row in self.board.regions if not row["sea"]}
        for name, wanted in (("Army Locations", army), ("Army Locations (Retreats)", army), ("Fleet Locations", ports), ("Fleet Locations (Retreats)", ports)):
            self.assertEqual({item.get(LABEL) for item in self.reading.layers[name]}, wanted, name)
            for item in self.reading.layers[name]:
                star = item.find(f"{SVG}path")
                self.assertEqual(star.get(SIDES), "6" if "Army" in name else "3")
                place = Point(*(float(star.get(f"{SIDES[:-5]}{key}")) for key in ("cx", "cy")))
                self.assertLess(self.reading.areas[self.reading.place(item.get(LABEL))[0]].distance(place), 40, f"{name}: {item.get(LABEL)}")

    def test_no_supply_centre_lies_under_a_unit(self):
        size = self.reading.config["svg config"]["unit_radius"] / .65
        places = {}
        for name in ("Army Locations", "Fleet Locations"):
            for item in self.reading.layers[name]:
                star = item.find(f"{SVG}path")
                places.setdefault(self.reading.place(item.get(LABEL))[0], []).append(Point(*(float(star.get(f"{SIDES[:-5]}{key}")) for key in ("cx", "cy"))))
        for item in self.reading.layers["SC Markers"]:
            circle = item.find(f"{SVG}circle")
            centre = Point(float(circle.get("cx")), float(circle.get("cy")))
            self.assertGreater(min(centre.distance(place) for place in places[item.get(LABEL)]), size * .5, item.get(LABEL))

    def test_every_text_can_be_read(self):
        """No name or code lies on another one, and none lies under a unit or a supply centre."""
        centres = [(item.get(LABEL), Point(float(item.find(f"{SVG}circle").get("cx")), float(item.find(f"{SVG}circle").get("cy"))).buffer(
            float(item.find(f"{SVG}circle").get("r")))) for item in self.reading.layers["SC Markers"]]
        texts = written(self.reading)
        self.assertEqual([(first, other) for (first, area), (other, place) in combinations(texts, 2) if area.intersects(place)], [])
        self.assertEqual([(text, name) for text, area in texts for name, place in standing(self.reading) + centres if area.intersection(place).area > area.area * .1], [])

    def test_the_code_of_a_tiny_island_stands_beside_its_unit(self):
        isle = box(47, 37, 53, 43)
        _, _, reading = exported(*drawn({"isle": isle, "ocean": box(0, 0, 100, 80).difference(isle)}, seas="ocean", centres="isle"))
        code = next(area for text, area in written(reading) if text == "Isl")
        self.assertEqual([name for name, place in standing(reading) if code.intersects(place)], [])
        self.assertLess(code.distance(reading.areas["Isle"]), 40)

    def test_names_are_shown_in_full_or_as_the_code(self):
        texts = {" ".join(span.text for span in text.iter(f"{SVG}tspan")) for text in self.reading.layers["Titles"]}
        for row in self.board.regions:
            self.assertTrue(texts & {row["name"], row["code"]}, row["name"])
        self.assertTrue({"St. Petersburg", "Spain", "nc", "sc"} <= texts)

    def test_the_picture_on_the_page_has_no_hidden_layers(self):
        picture = preview(self.board, self.layout, EUROPE["geometry_snapshot"])
        root = ElementTree.fromstring(picture)
        self.assertEqual([layer.get(LABEL) for layer in root.findall(f"{SVG}g") if "none" in layer.get("style")], [])
        self.assertLess(len(picture), len(self.files["traditional_europe/traditional_europe.svg"]))

    def test_the_read_me(self):
        text = self.files["LES MEG.txt"]
        for part in ("Traditional Europe\n==================\n", "SLIK GJØR DU", ".setup_server traditional_europe", ".create_game traditional_europe",
                     BOT_URL, "assets/traditional_europe_adjacencies.txt", "Spa  Spain (nc, sc)", "Hasbro"):
            self.assertIn(part, text)
        with override("en-gb"):
            _, english, _ = exported(self.rules, self.setup, self.layout, EUROPE["geometry_snapshot"], "Traditional Europe")
        self.assertNotRegex(english["READ ME.txt"], "[æøåÆØÅ«»]")

    def test_the_names_people_choose_cannot_break_the_files(self):
        # The \x02 is what a hyphen can become when a name is copied from a PDF. No SVG can hold it.
        _, files, reading = exported(*oddly_named(), name="Evil\x02 </title> \" & {x}\n")
        self.assertEqual(reading.root.find(f"{SVG}title").text, 'Evil </title> " & x')
        self.assertEqual(reading.config["name"], 'Evil </title> " & x')
        self.assertIn("evil_title_x/config.json", files)


class PageTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_user("eier", password="testpassword")
        self.other = users.objects.create_user("annen", password="testpassword")
        self.source, self.setup = fixture_setup(self.owner, region_count=6, nation_count=2)
        self.client.force_login(self.owner)
        self.page_url = reverse("setup_diplomacygm", args=[self.setup.pk])
        self.download_url = reverse("setup_diplomacygm_download", args=[self.setup.pk])

    def page(self):
        response = self.client.get(self.page_url)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def archive(self):
        response = self.client.get(self.download_url)
        self.assertEqual((response.status_code, response["Content-Type"]), (200, "application/zip"))
        with ZipFile(BytesIO(response.content)) as archive:
            self.assertIsNone(archive.testzip())
            return response, {name: archive.read(name).decode() for name in archive.namelist()}

    def test_from_the_setup_to_the_download(self):
        editor = self.client.get(reverse("setup_editor", args=[self.setup.pk])).content.decode()
        self.assertIn(f'href="{self.page_url}" data-setup-save-follow>Bruk i DiplomacyGM</a>', editor)
        page = self.page()
        self.assertIn(f'href="{self.download_url}"', page)
        self.assertIn(f'href="{BOT_URL}" target="_blank" rel="noopener noreferrer"', page)
        self.assertIn('src="data:image/svg+xml;base64,', page)
        self.assertIn("Spillbare land: 2 · Områder: 6 · Forsyningssentre: 6 · For å vinne: 4 · Startenheter: 2", page)
        self.assertIn(".create_game oppsett_2", page)
        response, files = self.archive()
        self.assertEqual(response["Content-Disposition"], 'attachment; filename="oppsett_2-diplomacygm.zip"')
        self.assertIn("no-store", response["Cache-Control"])
        self.assertEqual(sorted(files), ["LES MEG.txt", "oppsett_2/config.json", "oppsett_2/oppsett_2.svg"])
        self.assertNotIn("opprinnelig laget av", files["LES MEG.txt"])
        # Both countries have the same colour here, but the bot must know them apart.
        self.assertEqual(len(Reading(files, "oppsett_2").owners), 2)

    def test_the_first_creator_of_a_copied_map_is_named(self):
        StartSetup.objects.filter(pk=self.setup.pk).update(attribution={"creator": "Kart-Kari"})
        self.assertIn("Kartet er opprinnelig laget av Kart-Kari.", self.archive()[1]["LES MEG.txt"])

    def test_in_english(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        content = re.search(r'<section class="page-intro">.*', self.page(), re.S).group(0).split("<footer")[0]
        self.assertIn("Use the map in DiplomacyGM", content)
        self.assertNotRegex(content, "[æøåÆØÅ«»]")
        self.assertIn("Use in DiplomacyGM</a>", self.client.get(reverse("setup_editor", args=[self.setup.pk])).content.decode())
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
        data = bot_zip(self.setup.name, self.setup.map_rules, self.setup.setup_data, layout, self.setup.map_geometry)
        with ZipFile(BytesIO(data)) as archive:
            self.assertEqual({member.external_attr >> 16 for member in archive.infolist()}, {0o644})
