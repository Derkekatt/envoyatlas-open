"""A map and its starting setup for the Discord bot DiplomacyGM (28 December 2026).

DiplomacyGM is a free bot with open source code, made by others. It runs whole
games of Diplomacy on a Discord server. Its map format is also known as the
Imperial Diplomacy standard: a folder with one SVG, where every layer and every
region has a name, and one config.json. This module writes that folder for a
starting setup, as a ZIP.

The format was read from the bot's public source code. None of that code is in
the ZIP: the config file is data about the map, and the drawing is our own.

How our maps are made to fit what the bot does with them:

- Players write the names of the regions in their orders, and the bot only
  reads letters without accents, digits, hyphens, full stops and apostrophes.
  A name is changed to that, and the map shows the changed name. Every region
  also has a code of three characters. The map shows it where a name has no
  room, and players can always write it.
- The bot measures which outlines are close to each other and calls them
  neighbours. It also guesses which land regions share a coast. Every place
  where that differs from the connections here is written in the config file
  (``neighbour_rules``), so units have the same moves as on this site.
- To the bot, every ring of an outline is an area of its own: holes are filled.
- A starting unit belongs to the owner of its region. A unit at sea, or in a
  region that someone else owns, therefore cannot be in the files.
  ``commands`` holds the lines a game master writes to add it.
- A supply centre has one home country at a time, and only that country can
  build there while it also owns the centre. When a home centre is shared,
  ``shared`` holds the line that gives it to each of the countries. The game
  master writes the line of the new owner. If that is forgotten, nobody can
  build there, so a country never builds in a centre that another one holds.
"""
from dataclasses import dataclass, field
import itertools
import json
import math
import re
from xml.sax.saxutils import escape, quoteattr

import numpy
import shapely
from shapely import affinity
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.text import slugify
from django.utils.translation import gettext

from .export_shared import (DIRECTIONS, centre_point, coast_letters, inner_water, map_links, one_line, plain_letters, polygons, region_codes,
                            region_shapes, short_number, shown_names, start_units, zip_bytes)
from .setup_service import home_nations

BOT_URL = "https://github.com/Imperial-Diplomacy/DiplomacyGM"
UNIT = 30               # the width of a unit in the picture, when the size of the map allows it
LARGEST_UNIT = 44
SIDES = (1400, 4000)    # the longest side of the map in the picture, at least and at most
SMALLEST_NAME = 13      # the height of the letters, when units are not smaller than usual
DETAIL = .6             # how much the outlines are simplified, in the same pixels
NEAR = .5               # the bot calls regions that are closer than this neighbours
DPI = 200               # the bot makes its pictures with this many pixels for each inch …
SVG_DPI = 96            # … and an SVG has this many
CHANNELS = 50           # Discord allows this many in a category, and the bot has one category for all the orders

NEUTRAL, NEUTRAL_CENTRE, BLOCKED, SEA = "f5deb3", "ffffff", "a69f8f", "add8e6"
# The names of the bot's own maps, words with a meaning in its commands, and names Windows keeps for itself.
RESERVED_FOLDERS = {"classic", "modern", "impdip", "eraofsolitude", "planiglobii", "fow", "chaos", "con", "prn", "aux", "nul"}
# The players get a role with the name of their country, and the bot gives rights to these roles.
RESERVED_NATIONS = {"none", "neutral", "impassable", "admin", "executive", "moderator", "moderators", "gm", "gm team", "emergency gm", "heavenly angel",
                    "bot manager", "diplogm", "player", "spectator", "country spectator", "dead"}
DIAGONALS = {"ne": (1, -1), "se": (1, 1), "sw": (-1, 1), "nw": (-1, -1)}
FONT = "font-family:sans-serif"


@dataclass
class BotMap:
    """A map and its starting setup in the words of the bot."""
    name: str
    folder: str
    nations: list       # {"id", "label", "name", "color", "centres"}
    regions: list       # {"id", "label", "name", "code", "sea", "centre", "owner", "home", "coasts": {coast here: "nc"}}
    army: set           # frozenset({region id, region id})
    fleet: set          # frozenset({(region id, coast), (region id, coast)}), where the coast is "nc" … or None
    units: list         # {"region", "coast", "nation", "type"}
    commands: list      # what a game master writes to add the other units
    shared: dict        # {name of a shared home centre: {country: what a game master writes when that country owns it}}
    victory: int
    notes: list = field(default_factory=list)   # what differs from the map here, in the reader's language


# Names ---------------------------------------------------------------------

def typed_name(text):
    """A name in the characters a player can write in an order: «Åland & Øsel» → «Aland and Osel»."""
    text = re.sub(r"[‘’`´′‛]", "'", one_line(text)).replace("&", " and ").replace("/", "-")
    text = " ".join(re.sub(r"[^A-Za-z0-9 .'-]+", " ", plain_letters(text)).split()).strip(" '-")
    # The bot would read «Fort SEC» as the south-east coast of «Fort», and the A in «Region A» as an army.
    text = re.sub(r" ([neswc]+c)$", r"-\1", text, flags=re.IGNORECASE)
    text = re.sub(r"^([af]) (?=.)", r"\1-", re.sub(r" ([af])(?= |$)", r"-\1", text, flags=re.IGNORECASE), flags=re.IGNORECASE)
    return f"Region-{text}" if text.lower() in ("a", "f") else text


def _one_word(name):
    """A name in the bot's commands, where a space begins the next word."""
    return name.replace(" ", "_")


def region_key(name):
    """A region name the way the bot compares it."""
    return re.sub(r"[^a-z0-9\s]", "", name.lower())


def nation_key(name):
    """A country name the way the bot compares it."""
    return re.sub(r"[.']", "", name.lower()).replace("-", " ")


def _different_names(items, key, spare, taken=()):
    """{id: name} for ``(id, label)``. A name that needs no change keeps it before one that does."""
    names, taken = {}, set(taken)
    for item_id, label in sorted(items, key=lambda item: typed_name(item[1]) != item[1]):
        name = typed_name(label)
        name = name if key(name).strip() else spare
        for candidate in itertools.chain([name], (f"{name} {count}" for count in itertools.count(2))):
            if key(candidate) not in taken:
                taken.add(key(candidate))
                names[item_id] = candidate
                break
    return names


def _codes(regions, names):
    """{region id: code}. A name of three letters is its own code, so no other region may have it."""
    keys = {region_id: region_key(name) for region_id, name in names.items()}
    own = {region_id: key for region_id, key in keys.items() if re.fullmatch(r"[a-z0-9]{3}", key)}
    codes = region_codes([(region_id, names[region_id], region["terrain"] == "sea")
                          for region_id, region in regions.items() if region_id not in own], own.values())
    return {**codes, **{region_id: key.upper() if regions[region_id]["terrain"] == "sea" else key.capitalize()
                        for region_id, key in own.items()}}


def _coast_codes(coasts, names, points, centre):
    """{coast: "nc"}. The bot only knows coasts whose names are points of the compass."""
    letters, codes = coast_letters(coasts, names, points, centre), {}
    for coast in coasts:
        x, y = points[coast][0] - centre[0], points[coast][1] - centre[1]
        options = [letters[coast].lower()] if letters[coast] in DIRECTIONS else [
            *sorted(DIAGONALS, key=lambda pair: -(x * DIAGONALS[pair][0] + y * DIAGONALS[pair][1])),
            *("".join(pair) for pair in itertools.product("nesw", repeat=2))]
        codes[coast] = next(f"{option}c" for option in options if f"{option}c" not in codes.values())
    return codes


def folder_name(name):
    """The name of the folder, which is also what people write in the bot's commands."""
    folder = slugify(plain_letters(name)).replace("-", "_")[:40].strip("_") or "envoyatlas"
    return f"{folder}_map" if folder in RESERVED_FOLDERS else folder


# The map in the bot's words ------------------------------------------------

def _colours(nations):
    """{nation id: six hex digits}. The bot finds the owner of a region by its colour, so no two may be equal."""
    taken, colours = {NEUTRAL, NEUTRAL_CENTRE, BLOCKED, "000000"}, {}
    for nation in nations:
        value = int(nation["color"].lstrip("#"), 16)
        colour = next(colour for colour in (f"{value ^ change:06x}" for change in itertools.count()) if colour not in taken)
        taken.add(colour)
        colours[nation["id"]] = colour
    return colours


def bot_map(name, rules, setup, layout):
    """Everything about the map except the drawing, and what had to change."""
    from .open_sea import parents
    # The area of an open sea is only scenery; its circles are the regions.
    areas = {circle: area for area, circles in parents(rules).items() for circle in circles}
    regions = {region["id"]: region for region in rules["regions"]
               if region["terrain"] != "blocked" and region["id"] not in areas.values()}
    army, sailing = map_links(rules)
    ports = {end for ends in sailing for end in ends}
    labels = {region_id: one_line(region.get("name")) for region_id, region in regions.items()}
    names = _different_names(labels.items(), region_key, "Region")
    codes = _codes(regions, names)
    nations = _different_names([(nation["id"], one_line(nation["name"])) for nation in setup["nations"]], nation_key, "Country", RESERVED_NATIONS)

    coasts = {}
    for region_id, region in regions.items():
        used = [coast for coast in region.get("coasts", []) if f"{region_id}/{coast}" in ports]
        if len(used) > 1:
            drawn, centre = layout["coasts"].get(region_id, {}), _spot(layout, region_id)
            coasts[region_id] = _coast_codes(used, {coast: drawn.get(coast, {}).get("name") for coast in used},
                                             {coast: _spot(layout, f"{region_id}/{coast}") for coast in used}, centre)

    def place(end):
        region_id, _, coast = end.partition("/")
        return region_id, coasts.get(region_id, {}).get(coast)

    centres = setup.get("supply_centers", {})
    territories = setup.get("territories", {})
    rows, open_centres, shared = {}, [], {}
    for region_id, region in regions.items():
        centre, sea = bool(region.get("supply_center")), region["terrain"] == "sea"
        ground = territories.get(region_id) or territories.get(areas.get(region_id))
        owner = centres.get(region_id) if centre else None if sea else ground
        if centre and ground in nations and owner not in nations and not sea:
            open_centres.append(region_id)
        # The bot has one home country for each centre: the owner, if the centre is shared.
        homes = [nation for nation in home_nations(setup, region_id) if centre and nation in nations]
        home = owner if owner in homes else homes[0] if homes else None
        if len(homes) > 1:
            shared[region_id] = [nation for nation in nations if nation in homes]
        rows[region_id] = {"id": region_id, "label": labels[region_id], "name": names[region_id], "code": codes[region_id],
                           "sea": sea, "centre": centre, "owner": owner if owner in nations else None,
                           "home": home,
                           "coasts": coasts.get(region_id, {})}

    units, commands, waiting = [], [], []
    for unit in start_units(rules, setup):
        region_id, coast = place(unit["region"])
        row, fleet = rows[region_id], unit["type"] == "Fleet"
        coast = coast if fleet else None
        if not row["sea"] and not row["centre"]:
            # The colour of a region without a supply centre follows the unit that stands there, also in the bot.
            row["owner"] = unit["nation"]
        if not row["sea"] and row["owner"] == unit["nation"]:
            units.append({"region": region_id, "coast": coast, "nation": unit["nation"], "type": unit["type"]})
        else:
            waiting.append(region_id)
            commands.append(f'create_unit {"F" if fleet else "A"} {_one_word(nations[unit["nation"]])} '
                            f'{_one_word(names[region_id])}{f" {coast}" if coast else ""}')

    colours = _colours(setup["nations"])
    board = BotMap(
        name=one_line(name), folder=folder_name(name), regions=list(rows.values()), army=army,
        fleet={frozenset(map(place, ends)) for ends in sailing}, units=units, commands=commands,
        shared={names[region_id]: {nations[nation]: f"set_core {_one_word(names[region_id])} {_one_word(nations[nation])}" for nation in homes}
                for region_id, homes in shared.items()},
        victory=sum(row["centre"] for row in rows.values()) // 2 + 1,
        nations=[{"id": nation["id"], "label": one_line(nation["name"]), "name": nations[nation["id"]], "color": colours[nation["id"]],
                  "centres": sum(row["centre"] and row["owner"] == nation["id"] for row in rows.values())} for nation in setup["nations"]])
    if not setup.get("units"):
        board.notes.append(gettext("Startoppsettet har ingen enheter, for hos oss kan spillerne velge dem selv. Derfor får hvert land en hær i hvert hjemmesenter det eier. Vil du bestemme enhetene, setter du dem ut i startoppsettet først."))
    for text, found in (
            (gettext("Boten gir en startenhet til den som eier området. Derfor må den som leder partiet, sette ut enhetene i disse områdene med en kommando: %(names)s."),
             [labels[region_id] for region_id in waiting]),
            (gettext("Disse områdene er nøytrale på kartet i boten, fordi den som eier et område der, også eier forsyningssenteret: %(names)s."),
             [labels[region_id] for region_id in open_centres]),
            (gettext("Disse hjemmesentrene deles av flere land, men boten har bare plass til ett hjemland om gangen for hvert senter: %(names)s. Den som leder partiet, bytter hjemland med en kommando når senteret får ny eier. Blir det glemt, kan ingen bygge der."),
             [f'{centre} ({", ".join(lines)})' for centre, lines in board.shared.items()]),
            (gettext("Spillerne skriver navnene på områdene selv, og boten godtar ikke alle tegn. Disse navnene er derfor endret: %(names)s."),
             [f'{row["label"] or "–"} → {row["name"]}' for row in [*rows.values(), *board.nations] if row["label"] != row["name"]])):
        if found:
            board.notes.append(text % {"names": shown_names(found)})
    if len(board.nations) > CHANNELS:
        board.notes.append(gettext("Discord tillater høyst 50 kanaler i en kategori, og boten legger alle ordrekanalene i én. Med %(count)s land kan ikke alle få sin egen kanal.") % {
            "count": len(board.nations)})
    return board


# Neighbours ----------------------------------------------------------------

def _as_read(rings):
    """The area the bot makes of an outline. Every ring is an area of its own, so holes are filled."""
    areas = [shapely.Polygon(ring) for ring in rings]
    return areas[0] if len(areas) == 1 else shapely.MultiPolygon(areas).buffer(.1)


def neighbour_rules(board, outlines):
    """{region name: corrections} for the config file, so units have the same moves as here.

    ``outlines`` is {region id: rings} as they are written in the SVG. Each
    correction only counts in one direction, so it is written for both regions.
    The distances have a margin: a pair that another computer could measure
    differently gets a rule either way.
    """
    names = {row["id"]: row["name"] for row in board.regions}
    order = {region_id: index for index, region_id in enumerate(names)}
    sea = {row["id"] for row in board.regions if row["sea"]}
    ids = numpy.array(list(names), dtype=object)
    areas = numpy.array([_as_read(outlines[region_id]) for region_id in names], dtype=object)
    tree = shapely.STRtree(areas)

    def close(distance):
        first, second = tree.query(areas, predicate="dwithin", distance=distance)
        return {frozenset(pair) for pair in zip(ids[first], ids[second]) if pair[0] != pair[1]}

    surely, maybe = close(NEAR / 2), close(NEAR * 4)
    sailing, reach, waters = {}, {}, {}
    for ends in board.fleet:
        (first, one), (second, other) = sorted(ends, key=lambda end: order[end[0]])
        sailing.setdefault(frozenset((first, second)), []).append((one, other))
        for (region_id, coast), (neighbour, shore) in (((first, one), (second, other)), ((second, other), (first, one))):
            if coast:
                reach.setdefault((region_id, coast), []).append((order[neighbour], names[neighbour] + (f" {shore}" if shore else "")))
            if neighbour in sea:
                waters.setdefault(region_id, set()).add(neighbour)

    found = {region_id: {} for region_id in names}

    def write(command, pair):
        first, second = pair
        for region_id, neighbour in ((first, second), (second, first)):
            found[region_id].setdefault(command, []).append((order[neighbour], names[neighbour]))

    linked = board.army | set(sailing)
    for pair in linked - surely:
        write("adjacencies", pair)
    for pair in maybe - linked:
        write("remove_adjacencies", pair)
    for pair in linked:
        first, second = pair
        if pair & sea:
            continue
        # Between two land regions the bot always lets armies pass, and fleets when it finds a common coast.
        if pair in sailing:
            if all(coasts == (None, None) for coasts in sailing[pair]):
                write("coastal_adjacencies", pair)
            if pair not in board.army:
                write("remove_adjacent_land", pair)
        elif waters.get(first, set()) & waters.get(second, set()):
            write("remove_adjacent_coasts", pair)
    result = {}
    for row in board.regions:
        rules = {command: [name for _, name in sorted(rows)] for command, rows in sorted(found[row["id"]].items())}
        if row["coasts"]:
            rules["coasts"] = {code: [name for _, name in sorted(set(reach[row["id"], code]))] for code in sorted(row["coasts"].values())}
        if rules:
            result[row["name"]] = rules
    return result


# Drawing -------------------------------------------------------------------

def _spot(layout, location, *, fleet=False):
    """Where a unit stands on the map here. ``location`` is a region, or a region and a coast."""
    region_id, _, coast = location.partition("/")
    if coast and location in layout["anchors"]:
        return layout["anchors"][location]["x"], layout["anchors"][location]["y"]
    anchor = layout["anchors"].get(region_id, {})
    if fleet and "fleet_x" in anchor:
        return anchor["fleet_x"], anchor["fleet_y"]
    return anchor.get("x", layout["width"] / 2), anchor.get("y", layout["height"] / 2)


def _rings(shape):
    """An outline the way it is written: one decimal, no repeated points and no specks."""
    found = []
    for polygon in polygons(shape):
        for ring in (polygon.exterior, *polygon.interiors):
            points = numpy.round(shapely.get_coordinates(ring)[:-1], 1)
            points = points[numpy.any(points != numpy.roll(points, 1, axis=0), axis=1)]
            if len(points) > 2:
                after = numpy.roll(points, -1, axis=0)
                size = abs(float(numpy.sum(points[:, 0] * after[:, 1] - after[:, 0] * points[:, 1]))) / 2
                if size > .05:
                    found.append((size, points))
    return [points for size, points in found if size >= 1] or [points for _, points in sorted(found, key=lambda item: -item[0])[:1]]


def _path(rings):
    # The bot splits the text at spaces and commas, so every number stands alone.
    return " ".join("M " + " ".join(f"{short_number(x)},{short_number(y)}" for x, y in ring.tolist()) + " Z" for ring in rings)


def _text_width(text):
    """How wide a text is in a sans-serif font, for a font size of 1. Rather too wide than too narrow."""
    return sum(.34 if letter in "ijlI.,' " else .42 if letter in "tfr-" else .97 if letter in "mMW" else .82 if letter == "w"
               else .72 if letter.isupper() else .64 for letter in text)


@dataclass
class Drawing:
    """The outlines and the measures of the picture, in its own pixels."""
    scale: float
    width: float        # of the map, without the panel beside it
    height: float
    unit: float         # the width of a unit
    outlines: dict      # {region id: rings}
    shapes: dict        # {region id: shape}, also for scenery and blocked regions
    water: dict         # {region id: rings} of canals and of water inside a land region
    scenery: list       # ids of the areas around the circles of open seas and open land
    blocked: list       # ids of blocked regions


def drawing(board, layout, geometry):
    side = max(float(layout["width"]), float(layout["height"]))
    symbol = float(layout["symbol_sizes"]["unit"])
    scale = min(max(UNIT / symbol, SIDES[0] / side), SIDES[1] / side)
    unit = min(symbol * scale, LARGEST_UNIT)

    def moved(points):
        return numpy.asarray(points, dtype=float) * scale

    drawn = {row["id"]: row for row in layout["regions"]}
    ids = [row["id"] for row in board.regions]
    circles = {region_id: drawn[region_id] for region_id in ids if drawn.get(region_id, {}).get("open_sea_slot")}
    scenery = sorted({circle["open_sea_parent_id"] for circle in circles.values()})
    blocked = [row["id"] for row in layout["regions"] if row["terrain"] == "blocked"]
    shapes = region_shapes(geometry, [region_id for region_id in ids if region_id not in circles] + scenery + blocked, moved, DETAIL)
    for region_id, circle in circles.items():
        shapes[region_id] = shapely.Point(moved((circle["slot_x"], circle["slot_y"]))).buffer(circle["slot_r"] * scale)
    outlines, water = {}, {}
    for region_id in ids:
        outlines[region_id] = _rings(shapes.get(region_id))
        if not outlines[region_id]:
            # A region needs an outline in the bot: a disc where its unit stands.
            shapes[region_id] = shapely.Point(moved(_spot(layout, region_id))).buffer(unit / 2)
            outlines[region_id] = _rings(shapes[region_id])
        row = drawn.get(region_id, {})
        if row.get("water") or row.get("canals"):
            water[region_id] = _rings(inner_water(row, shapes[region_id], moved, unit * .14).simplify(DETAIL / 2))
    return Drawing(scale, float(layout["width"]) * scale, float(layout["height"]) * scale, unit, outlines, shapes, water, scenery, blocked)


def _unit(name, kind, point, unit, colour, *, simple=False):
    """A unit. The bot reads the type from the number of sides, and the place from the centre."""
    sides, turn, reach = (6, 0, .5) if kind == "Army" else (3, math.pi / 2, .6)
    x, y = point

    def star(radius, style):
        corners = [(x + radius * math.cos(turn + index * 2 * math.pi / sides), y + radius * math.sin(turn + index * 2 * math.pi / sides))
                   for index in range(sides)]
        return (f'<path sodipodi:type="star" inkscape:flatsided="true" sodipodi:sides="{sides}" sodipodi:cx="{short_number(x)}" '
                f'sodipodi:cy="{short_number(y)}" sodipodi:r1="{radius:.2f}" sodipodi:r2="{radius * math.cos(math.pi / sides):.2f}" '
                f'sodipodi:arg1="{turn:.4f}" sodipodi:arg2="{turn + math.pi / sides:.4f}" style="{style}" '
                f'd="M {" ".join(f"{px:.2f},{py:.2f}" for px, py in corners)} Z"/>')

    inside = star(unit * (reach - .06), f"fill:#{colour};fill-opacity:1;stroke:#ffffff;stroke-width:{unit * .07:.2f};stroke-linejoin:round")
    outside = "" if simple else star(unit * reach, f"fill:none;stroke:#000000;stroke-width:{unit * .05:.2f};stroke-linejoin:round")
    return f"<g inkscape:label={quoteattr(name)}>{inside}{outside}</g>"


def _beside(shape, point, unit, size, away=()):
    """A place next to a unit for something of this ``size``: inside the region when there is room, and rather far from the points in ``away``."""
    options = [(point[0] + distance * unit * math.cos(angle), point[1] + distance * unit * math.sin(angle))
               for distance in (.95, .75) for angle in (math.radians(turn) for turn in (-135, -45, 135, 45, 180, 0, -90, 90))]
    places = shapely.points(options)
    room = numpy.where(shapely.contains_properly(shape, places), shapely.distance(shape.boundary, places), 0)
    if not room.max() > 0:
        return point[0] - unit * .65, point[1] - unit * .65
    far = shapely.distance(places, shapely.MultiPoint(away)) if away else 0
    return options[int(numpy.argmax(numpy.where(room > 0, numpy.minimum(room, size / 2) + .1 * far, -1)))]


def _lines(name, count):
    """A name on up to ``count`` lines of about the same length."""
    words, lines = name.split(), [""]
    target = math.ceil(len(name) / count)
    for word in words:
        if lines[-1] and len(lines[-1]) + len(word) + 1 > target and len(lines) < count:
            lines.append(word)
        else:
            lines[-1] = f"{lines[-1]} {word}".strip()
    return lines


def _label(name, code, row, drawing):
    """``(x, y, font size, turn, lines, is it the code)`` for a region, or None without a code or room."""
    scale, unit = drawing.scale, drawing.unit
    if row.get("open_sea_slot"):
        size = row["slot_r"] * scale * 1.5 / max(1, _text_width(code or name))
        return row["slot_x"] * scale, row["slot_y"] * scale, size, 0, [code or name], True
    x, y, turn = row["label_x"] * scale, row["label_y"] * scale, row.get("label_rotation") or 0
    if row.get("label_size_manual"):
        # The author has decided how large the name is.
        return x, y, row["label_font_size"] * scale, turn, _lines(name, max(1, len(row["label_lines"]))), False
    areas = [(left * scale, top * scale, width * scale, height * scale) for left, top, width, height in json.loads(row.get("label_areas") or "[]")]
    largest, smallest = unit * .78, min(unit * .42, SMALLEST_NAME)
    for size in (largest * (smallest / largest) ** (step / 7) for step in range(8)):
        for count in (1, 2, 3):
            lines = _lines(name, count)
            wide, high = max(map(_text_width, lines)) * size, len(lines) * size * 1.15
            if turn:
                # The areas are for level names. A name the author has turned stays where it is.
                if drawing.shapes[row["id"]].covers(_label_box((x, y, size, turn, lines, False))):
                    return x, y, size, turn, lines, False
                continue
            area = next((area for area in areas if wide <= area[2] and high <= area[3]), None)
            if area:
                return area[0], area[1], size, 0, lines, False
    if not code:
        return None
    area = max(areas, key=lambda area: min(area[2] / 1.8, area[3]), default=(x, y, unit, unit))
    size = min(max(unit * .5, SMALLEST_NAME * 1.3), max(unit * .4, min(area[2] / _text_width(code), area[3] / 1.1)))
    return area[0], area[1], size, 0, [code], True


def _label_box(label):
    """The area a label covers."""
    x, y, size, turn, lines, _ = label
    wide, high = max(map(_text_width, lines)) * size / 2, len(lines) * size * 1.15 / 2
    return affinity.rotate(shapely.box(x - wide, y - high, x + wide, y + high), turn, origin=(x, y))


def _apart(labels, shapes, things):
    """Move the texts a little, so they do not cover each other or the ``things`` on the map. Those without a shape stay.

    Names in full come first, for they need the most room. Then the codes, from the smallest region."""
    boxes = {key: _label_box(label) for key, label in labels.items() if label}
    moving = sorted((key for key in boxes if shapes[key] is not None), key=lambda key: (labels[key][5], shapes[key].area))
    taken = numpy.array([*things, *(boxes[key] for key in boxes.keys() - set(moving))])
    turns = numpy.linspace(0, 2 * math.pi, 16, endpoint=False)
    steps = numpy.array([(0, 0), *((far * math.cos(turn), far * math.sin(turn)) for far in (.4, .8, 1.2, 1.7, 2.3) for turn in turns)])
    for key in moving:
        (x, y, size, turn, lines, code), shape, place = labels[key], shapes[key], boxes[key]
        if shapely.intersects(taken, place).any():
            at = steps * size + (x, y)
            places = shapely.polygons(shapely.get_coordinates(place)[None, :, :] + (steps * size)[:, None, :])
            near = taken[shapely.dwithin(taken, place, 2.4 * size)]
            # Not on top of something else, inside the region (a code may stand partly outside), and close to where it was.
            cost = (3 * shapely.area(shapely.intersection(places[:, None], near[None, :])).sum(axis=1)
                    - (1 if code else 3) * shapely.area(shapely.intersection(places, shape)) + numpy.hypot(*steps.T) * size * size * .15)
            cost[shapely.distance(shapely.points(at), shape) > size * .4] = math.inf
            best = int(numpy.argmin(cost))
            if math.isfinite(cost[best]):
                place, labels[key] = places[best], (*at[best].tolist(), size, turn, lines, code)
        taken = numpy.append(taken, place)


def _text(x, y, size, lines, style, *, turn=0, anchor="middle"):
    """Lines of text around a point. Inkscape and browsers place this in the same way."""
    first = y - (len(lines) - 1) / 2 * size * 1.15 + size * .35
    spans = "".join(f'<tspan x="{short_number(x)}" y="{short_number(first + index * size * 1.15)}">{escape(line)}</tspan>'
                    for index, line in enumerate(lines))
    turned = f' transform="rotate({short_number(turn)} {short_number(x)} {short_number(y)})"' if turn else ""
    return (f'<text x="{short_number(x)}" y="{short_number(first)}"{turned} style="font-size:{size:.1f}px;{FONT};'
            f'text-anchor:{anchor};{style}">{spans}</text>')


def _panel(board, drawing):
    """The season and the countries beside the map: ``(width, {layer: elements})``.

    The bot writes the season, the name of the game and the number of supply
    centres here, and sorts the countries. It knows a country by its colour.
    """
    size = max(1, max(drawing.width, drawing.height) / 1800)
    count, room = len(board.nations), drawing.height - 210 * size
    for columns in range(1, 7):
        rows = math.ceil(count / columns)
        step = min(56 * size, room / rows)
        if step >= 34 * size:
            break
    step = max(step, 24 * size)
    wide, left, high = 300 * size, drawing.width + 20 * size, step * .84
    width = columns * (wide + 20 * size) + 20 * size
    middle, halo = drawing.width + width / 2, "stroke:#ffffff;stroke-opacity:.65;paint-order:stroke;stroke-linejoin:round;stroke-width"
    banners = []
    for index, nation in enumerate(board.nations):
        x, y = left + index % columns * (wide + 20 * size), 130 * size + index // columns * step
        letter = min(high * .56, (wide - 84 * size) / _text_width(nation["name"]))
        style = f"font-size:{letter:.1f}px;{FONT};fill:#000000;{halo}:{letter * .16:.1f}"
        base = y + high / 2 + letter * .36
        name, score = (f'<text x="{short_number(at)}" y="{short_number(base)}" style="{style};text-anchor:{anchor}">'
                       f'<tspan x="{short_number(at)}" y="{short_number(base)}">{escape(text)}</tspan></text>'
                       for at, anchor, text in ((x + 14 * size, "start", nation["name"]), (x + wide - 14 * size, "end", str(nation["centres"]))))
        banners.append(f'<g><rect x="{short_number(x)}" y="{short_number(y)}" width="{short_number(wide)}" height="{short_number(high)}" '
                       f'rx="{short_number(high * .2)}" style="fill:#{nation["color"]};fill-opacity:1;stroke:#000000;stroke-width:{1.5 * size:.1f}"/>{name}{score}</g>')
    # The longest text the bot writes here is «1901 Spring Retreats».
    title = min(38 * size, (width - 30 * size) / _text_width("1901 Spring Retreats"))
    plain = "fill:#000000"
    return width, {
        "Sidebar": [f'<rect x="{short_number(drawing.width)}" y="0" width="{short_number(width)}" height="{short_number(drawing.height)}" '
                    f'style="fill:#ffffff;fill-opacity:1;stroke:#000000;stroke-width:{2 * size:.1f}"/>',
                    _text(middle, drawing.height - 36 * size, 17 * size, [board.name[:40], "envoyatlas.site"], "fill:#444444")],
        "Season Title": [_text(middle, 48 * size, title, ["1901 Spring Moves"], f"font-weight:bold;{plain}"),
                         _text(middle, 92 * size, title * .7, [" "], plain)],
        "Power Banners": banners}


def _svg(board, layout, drawing, *, preview=False):
    """The drawing. ``preview`` leaves out the layers that only the bot needs."""
    scale, unit, drawn = drawing.scale, drawing.unit, {row["id"]: row for row in layout["regions"]}
    colours = {nation["id"]: nation["color"] for nation in board.nations}
    rows = {row["id"]: row for row in board.regions}
    line = max(1, unit / 30)

    def area(region_id, rings, colour, width, name=None):
        label = f" inkscape:label={quoteattr(name)}" if name else ""
        return (f'<path{label} style="fill:#{colour};fill-opacity:1;fill-rule:evenodd;stroke:#000000;stroke-width:{width * line:.1f};'
                f'stroke-linejoin:round" d="{_path(rings)}"/>') if rings else ""

    def spot(location, *, fleet=False):
        x, y = _spot(layout, location, fleet=fleet)
        return x * scale, y * scale

    panel_width, panel = _panel(board, drawing)
    width, height = drawing.width + panel_width, drawing.height
    layers = {"Background": [f'<rect x="0" y="0" width="{short_number(width)}" height="{short_number(height)}" style="fill:#ffffff;fill-opacity:1"/>'],
              "Region Colors": [], "Water": [], "Impassables": [], "Sea Adjacencies": [], "SC Markers": [], "Titles": [], "Units": []}
    for region_id in drawing.scenery:
        kind = SEA if drawn[region_id].get("open_area_kind") == "sea" else NEUTRAL
        layers["Background"].append(area(region_id, _rings(drawing.shapes.get(region_id)), kind, 2.2))
    for region_id in drawing.blocked:
        layers["Impassables"].append(area(region_id, _rings(drawing.shapes.get(region_id)), BLOCKED, 1.4))
    # Where units and supply centres can stand, first for every region. The names have to keep away from them.
    ports = {end for ends in board.fleet for end in ends}
    places, centres, labels = {}, {}, {}
    for row in board.regions:
        region_id, name, item = row["id"], row["name"], drawn.get(row["id"], {})
        places[region_id] = ([] if row["sea"] else [(name, "Army", spot(region_id))]) + [
            (f"{name} {code}" if code else name, "Fleet", spot(f"{region_id}/{coast}" if coast else region_id, fleet=True))
            for coast, code in row["coasts"].items() or [(None, None)] if coast or row["sea"] or (region_id, None) in ports]
        if row["centre"] and "sc_x" in item:
            centres[region_id] = centre_point(drawing.shapes[region_id], (item["sc_x"] * scale, item["sc_y"] * scale),
                                              [point for _, _, point in places[region_id]], unit * .28, unit)
    for region_id, item in drawn.items():
        row = rows.get(region_id)
        if row or region_id in drawing.scenery or region_id in drawing.blocked:
            labels[region_id] = _label(row["name"] if row else typed_name(item["name"]), row["code"] if row else "", item, drawing)
    things = [shapely.Point(point).buffer(unit * .45) for found in places.values() for _, _, point in found] + [
        shapely.Point(point).buffer(unit * .28) for point in centres.values()]
    # The texts in the circles of an open sea stay, and those with a size the author has chosen.
    _apart(labels, {region_id: None if region_id not in rows or drawn[region_id].get("open_sea_slot") or drawn[region_id].get("label_size_manual")
                    else drawing.shapes[region_id] for region_id in labels}, things)
    # The code of a coast stands beside the place of its fleet, unless the author has put it somewhere.
    coasts, free = {}, {}
    for row in board.regions:
        for coast, code in row["coasts"].items():
            end, place = (row["id"], coast), layout["coasts"].get(row["id"], {}).get(coast, {})
            by_hand, shape = place.get("label_manual") and "label_x" in place, drawing.shapes[row["id"]]
            others = [spot(f'{row["id"]}/{other}', fleet=True) for other in row["coasts"] if other != coast]
            x, y = (place["label_x"] * scale, place["label_y"] * scale) if by_hand else _beside(shape, spot("/".join(end), fleet=True), unit, unit * .8, others)
            coasts[end], free[end] = (x, y, min(unit * .45, 17), place.get("label_rotation") or 0, [code], True), None if by_hand else shape
    _apart(coasts, free, things + [_label_box(label) for label in labels.values() if label])

    halo = "paint-order:stroke;stroke-linejoin:round;stroke-opacity:.75;stroke-width"
    for row in board.regions:
        region_id, name = row["id"], row["name"]
        if row["sea"]:
            layers["Sea Adjacencies"].append(area(region_id, drawing.outlines[region_id], SEA, 2.2, name))
        else:
            layers["Region Colors"].append(area(region_id, drawing.outlines[region_id], colours.get(row["owner"], NEUTRAL), 1.4, name))
            layers["Water"].append(area(region_id, drawing.water.get(region_id), SEA, 1))
        if region_id in centres:
            x, y = map(short_number, centres[region_id])
            # The bot reads the home country from the first circle with a colour, so the white disc below is not a circle.
            layers["SC Markers"].append(
                f'<g inkscape:label={quoteattr(name)}><ellipse style="fill:white;stroke:none" cx="{x}" cy="{y}" rx="{unit * .26:.1f}" ry="{unit * .26:.1f}"/>'
                f'<circle style="fill:none;stroke:#000000;stroke-width:{unit * .045:.1f}" cx="{x}" cy="{y}" r="{unit * .26:.1f}"/>'
                f'<circle style="fill:#{colours.get(row["home"], NEUTRAL_CENTRE)};fill-opacity:1;stroke:#000000;stroke-width:{unit * .045:.1f}" '
                f'cx="{x}" cy="{y}" r="{unit * .15:.1f}"/></g>')
    for region_id, found in labels.items():
        if found:
            row, item = rows.get(region_id), drawn[region_id]
            x, y, size, turn, lines, short = found
            sea = row["sea"] if row else item.get("open_area_kind") == "sea"
            layers["Titles"].append(_text(x, y, size, lines, ("font-style:italic;" if sea or short else "") + (
                "fill:#12344d;stroke:#d7ecf5;" if sea else "fill:#000000;stroke:#ffffff;") + f"{halo}:{size * .2:.1f}", turn=turn))
    layers["Titles"] += [_text(x, y, size, lines, f"font-style:italic;fill:#000000;stroke:#ffffff;{halo}:{unit * .08:.1f}", turn=turn)
                         for x, y, size, turn, lines, _ in coasts.values()]
    for item in board.units:
        coast = next((coast for coast, code in rows[item["region"]]["coasts"].items() if code == item["coast"]), None)
        place = spot(f'{item["region"]}/{coast}' if coast else item["region"], fleet=item["type"] == "Fleet")
        layers["Units"].append(_unit(rows[item["region"]]["name"] + (f' {item["coast"]}' if coast else ""), item["type"], place, unit, colours[item["nation"]]))
    hidden = {} if preview else {
        f"{kind} Locations{end}": [
            _unit(title, kind, _beside(drawing.shapes[region_id], point, unit, unit) if end else point, unit, "9ca3af", simple=index > 0)
            for index, (region_id, title, point) in enumerate(
                (region_id, title, point) for region_id, found in places.items() for title, this, point in found if this == kind)]
        for kind in ("Army", "Fleet") for end in ("", " (Retreats)")}
    layers = {**layers, **hidden, "Unit Output Layer": [], "Orders Output Layer": [], **panel}
    groups = "".join(
        f'<g inkscape:groupmode="layer" id="layer{index}" inkscape:label="{label}" style="display:{"none" if label in hidden else "inline"}">\n'
        + "".join(f"{element}\n" for element in elements if element) + "</g>\n" for index, (label, elements) in enumerate(layers.items(), 1))
    return ('<?xml version="1.0" encoding="UTF-8" standalone="no"?>\n'
            '<svg xmlns="http://www.w3.org/2000/svg" xmlns:svg="http://www.w3.org/2000/svg" '
            'xmlns:inkscape="http://www.inkscape.org/namespaces/inkscape" xmlns:sodipodi="http://sodipodi.sourceforge.net/DTD/sodipodi-0.dtd" '
            f'version="1.1" id="envoyatlas" width="{width * SVG_DPI / DPI:.2f}" height="{height * SVG_DPI / DPI:.2f}" '
            f'viewBox="0 0 {short_number(width)} {short_number(height)}">\n'
            f'<title>{escape(board.name)}</title>\n<defs id="defs1"/>\n{groups}</svg>\n')


# Files ---------------------------------------------------------------------

def config(board, drawing):
    """config.json: the names, the colours, the rules of the game and what the bot cannot see in the drawing."""
    names = {row["id"]: row["name"] for row in board.regions}
    abbreviations = {}
    for row in board.regions:
        # The bot compares names without punctuation, also the ones it finds here.
        full = row["name"] if region_key(row["name"]) == row["name"].lower() else region_key(row["name"])
        abbreviations[row["code"].lower()] = full
        abbreviations.update({f'{row["code"].lower()} {coast}': f"{full} {coast}" for coast in row["coasts"].values()})
    return {
        "name": board.name,
        "file": f"{board.folder}.svg",
        "svg config": {
            "scoreboard": {"sort": True, "indexes": {"1": "__name__", "2": "__score__"}},
            "season_format": {"0": "%Y %S", "1": "%N"},
            "detect_starting_units": True, "unit_type_labeled": False,
            "unit_labels": True, "province_labels": True, "center_labels": True,
            "default_sea_color": SEA, "border_margin_hint": NEAR,
            # Longer than twice any move: the bot lets longer arrows go around the edge of the map.
            "map_width": math.ceil(drawing.width * 2.5),
            "unit_radius": round(drawing.unit * .65, 1), "order_stroke_width": round(max(1.5, drawing.unit * .13), 1),
            "neutral": NEUTRAL, "neutral_sc": NEUTRAL_CENTRE, "impassable": BLOCKED,
            "loc_x_offset": 0, "loc_y_offset": 0, "delete_layer": ["army", "retreat_army", "fleet", "retreat_fleet"]},
        "year": 1901, "first_season": "Spring",
        "build_options": "classic", "victory_conditions": "classic", "victory_count": board.victory,
        "convoyable_islands": "disabled",
        "core_options": {"turns": "2", "supportable": "false", "require_adjacent_ownership": "false", "require_no_enemy_units": "false",
                         "require_no_interactions": "false", "fail_on_adjacent_move": "false"},
        "transformation": "disabled", "dp": "disabled", "fow": "disabled",
        "abbreviations": dict(sorted(abbreviations.items())),
        "overrides": {"provinces": neighbour_rules(board, {region_id: drawing.outlines[region_id] for region_id in names})},
        "players": {nation["name"]: {"color": nation["color"], "iscc": nation["centres"]} for nation in board.nations},
    }


def steps(board):
    """What to do with the download, a few sentences for each step."""
    folder = board.folder
    result = [
        gettext("Boten er gratis og har åpen kode. Den som driver boten, må legge inn kartet. Har du ikke en egen, finner du veiledningen på siden på GitHub."),
        gettext("Pakk ut ZIP-filen, og kopier mappen «%(folder)s» inn i mappen «variants» hos boten.") % {"folder": folder},
        gettext("Lag en rolle som heter «GM» på Discord-serveren din, og gi den til deg selv. Lag også en kategori som heter «GM Channels», med en kanal som heter «admin-chat»."),
        gettext("Skriv .setup_server %(folder)s i «admin-chat». Da lager boten kanaler og roller til landene. Skriv deretter .create_game %(folder)s for å lage partiet.") % {"folder": folder}]
    if board.commands:
        result.append(gettext("Skriv .edit i «admin-chat», og lim inn linjene under ENHETER SOM MÅ SETTES UT i LES MEG.txt i samme melding. Gjør det før det første trekket."))
    result.append(gettext("Skriv .assign_powers @spiller @land i «admin-chat», én linje for hver spiller. Da får spillerne rollen til landet sitt og kanalen der de skriver ordrene."))
    if board.shared:
        result.append(gettext("Hver gang en vinter begynner: Har et delt hjemmesenter fått ny eier, skriver du .edit i «admin-chat» og limer inn linjen for den nye eieren i samme melding. Linjene står under DELTE HJEMMESENTRE i LES MEG.txt. Gjør det før spillerne skriver byggeordrene."))
    return result


def general_notes():
    """True for every map, so the author does not wonder about it."""
    return [gettext("Spillerne skriver ordrene i Discord. De kan bruke navnet på området eller koden på tre tegn. Alle kodene står i LES MEG.txt."),
            gettext("Partiet begynner våren 1901. Et annet år setter du ved «year» i config.json.")]


def _read_me(board, creator):
    lines = [board.name, "=" * len(board.name), "",
             gettext("Kartet er laget på EnvoyAtlas (https://envoyatlas.site) og lastet ned %(date)s for Discord-boten DiplomacyGM.") % {
                 "date": date_format(timezone.localtime(), "DATE_FORMAT")}]
    if creator:
        lines.append(gettext("Kartet er opprinnelig laget av %(creator)s.") % {"creator": one_line(creator)})
    lines += ["", gettext("SLIK GJØR DU"), ""] + [f"{index}. {step}" for index, step in enumerate(steps(board), 1)] + ["", BOT_URL, ""]
    if board.commands:
        lines += [gettext("ENHETER SOM MÅ SETTES UT"), "", ".edit", *board.commands, ""]
    if board.shared:
        lines += [gettext("DELTE HJEMMESENTRE"), "", gettext("Bruk bare linjen for landet som eier senteret nå."), ""]
        for centre in board.shared.values():
            lines += [*centre.values(), ""]
    lines += [gettext("GODT Å VITE"), ""] + [f"- {note}" for note in board.notes + general_notes()]
    lines.append("- " + gettext("Boten husker naboene i filen assets/%(folder)s_adjacencies.txt. Legger du inn kartet på nytt, må du slette den filen først.") % {
        "folder": board.folder})
    lines += ["", gettext("OMRÅDER"), ""] + [
        f'{row["code"]:<5}{row["name"]}' + (f' ({", ".join(sorted(row["coasts"].values()))})' if row["coasts"] else "") for row in board.regions]
    lines += ["", gettext("SPILLBARE LAND"), ""] + [nation["name"] for nation in board.nations]
    lines += ["", gettext("Virker noe ikke? Skriv til oss på https://envoyatlas.site/support/."),
              gettext("DiplomacyGM er laget av andre enn EnvoyAtlas."),
              gettext("Diplomacy er et varemerke som tilhører Hasbro. EnvoyAtlas er ikke tilknyttet, sponset eller godkjent av Hasbro eller Avalon Hill."), ""]
    return "\n".join(lines)


def preview(board, layout, geometry):
    """The map as an SVG for the page, without the layers that only the bot needs."""
    return _svg(board, layout, drawing(board, layout, geometry), preview=True)


def bot_files(board, layout, geometry, *, creator=""):
    """{path in the ZIP: text}."""
    picture = drawing(board, layout, geometry)
    return {gettext("LES MEG.txt"): _read_me(board, creator),
            f"{board.folder}/config.json": json.dumps(config(board, picture), ensure_ascii=False, indent=4) + "\n",
            f"{board.folder}/{board.folder}.svg": _svg(board, layout, picture)}


def bot_zip(name, rules, setup, layout, geometry, *, creator=""):
    """The finished download as bytes."""
    return zip_bytes(bot_files(bot_map(name, rules, setup, layout), layout, geometry, creator=creator))


def zip_name(name):
    return f"{folder_name(name)}-diplomacygm.zip"
