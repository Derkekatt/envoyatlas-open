"""A map and its starting setup for «5D Diplomacy With Multiverse Time Travel» (27 December 2026).

That is a separate free game with open source code, made by others. It has no
map editor: a new map means new data files and one picture for every region.
This module writes those files for a starting setup, as a ZIP whose two folders
are copied over the folders of the game.

The format was read from the game's public source code. None of that code is in
the ZIP: the lists of countries in C# and TypeScript are our own text, which
only uses the names the game looks for.

How our maps are made to fit what the game checks when it starts:

- Every region has a code of three characters that no other region has, also
  when capitals are ignored (the pictures are files on Windows too). No code
  may be a part of another, so they all have the same length. A coast adds
  ``_N``; the game's database has room for five characters.
- A region with several coasts becomes a province for armies with one part for
  each coast. A region with one coast is an ordinary coastal region.
- Two ordinary coastal regions cannot have a connection for fleets only, and a
  coastal region needs at least one connection for fleets only. A region that
  breaks this gets its coast as a separate part. The moves stay the same.
- Regions without any connection, and starting units outside the supply
  centres, are not accepted. They are left out, and ``notes`` tells the author.
"""
from collections import Counter
from dataclasses import dataclass, field
from io import BytesIO
import json
import math
import re
import unicodedata
from xml.sax.saxutils import escape
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import numpy
import shapely
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.text import slugify
from django.utils.translation import gettext
from shapely.geometry import MultiPoint, Point, box

GAME_URL = "https://github.com/Oliveriver/5d-diplomacy-with-multiverse-time-travel"
SIDE = 936          # the inside of a board, in the pixels of the game
GAME_UNIT = 28      # the width of a unit in the game …
GAME_VICTORY = 18   # … and the supply centres needed to win on its own map
DETAIL = 1.0        # how much the outlines are simplified, in the same pixels
WHOLE_COAST = "*"   # the only coast of a region that needs it as a separate part

# The game draws four provinces of its own map in a special way, and Windows
# does not allow the other names for files.
RESERVED_CODES = {"bul", "con", "spa", "stp", "aux", "nul", "prn"}
SMALL_WORDS = {"of", "the", "and", "de", "du", "la", "le", "av", "og", "i"}
WATER_WORDS = {"sea", "ocean", "gulf", "bay", "channel", "strait", "straits", "sound", "mare", "oceanus",
               "hav", "havet", "sjo", "sjoen", "bukt", "bukta", "kanal", "kanalen", "sund", "sundet", "stredet"}
COMPASS = {"N": r"\bn\b|\bnc\b|nor[dt]", "S": r"\bs\b|\bsc\b|sou?th|\bsud|\bsor|\bsyd",
           "E": r"\be\b|\bec\b|\beast|\bost", "W": r"\bw\b|\bwc\b|west|\bvest"}
DIRECTIONS = {"N": (0, -1), "S": (0, 1), "E": (1, 0), "W": (-1, 0)}
_LETTERS = str.maketrans({"ø": "o", "Ø": "O", "æ": "ae", "Æ": "Ae", "œ": "oe", "Œ": "Oe", "ß": "ss", "ł": "l", "Ł": "L",
                          "đ": "d", "Đ": "D", "ð": "d", "Ð": "D", "þ": "th", "Þ": "Th", "ı": "i"})
_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"
SHOWN_NAMES = 12


@dataclass
class GameBoard:
    """A map and its starting setup in the words of the other game."""
    name: str
    nations: list       # {"id", "name", "code", "color"}
    regions: list       # {"id", "coast", "code", "name", "type", "parent", "centre", "owner"}; coasts after their province
    connections: list   # (code, code, "Land" for armies | "Sea" for fleets | "Coast" for both)
    units: list         # {"code", "nation", "type"}
    victory: int
    unit_width: int
    notes: list = field(default_factory=list)   # what differs from the map here, in the reader's language

    def provinces(self):
        return [region for region in self.regions if region["parent"] is None]


# Codes and names -----------------------------------------------------------

def _ascii(text):
    text = unicodedata.normalize("NFKD", str(text or "").translate(_LETTERS))
    return text.encode("ascii", "ignore").decode()


def _one_line(text, limit=100):
    """User text for a comment or a title: never a line break, never a brace."""
    return re.sub(r"[{}]", "", " ".join(str(text or "").split()))[:limit].strip()


def _code_options(name, sea):
    """Codes for one name, the most natural first: «NAO», «NGr», «Par», «IO2»."""
    every = re.findall(r"[A-Za-z0-9]+", re.sub(r"['’`]", "", _ascii(name)))
    words = [word for word in every if word[0].isalpha()]
    strong = [word for word in words if word.lower() not in SMALL_WORDS] or words
    named = [word for word in strong if not sea or word.lower() not in WATER_WORDS] or strong

    def shaped(code):
        return code.upper() if sea else code[0].upper() + code[1:]

    if named:
        number = every[-1] if every[-1].isdigit() else ""
        if len(number) in (1, 2) and len(named[0]) >= 3 - len(number):
            yield shaped(named[0][:3 - len(number)].lower() + number)
        if sea and len(strong) > 2:
            yield shaped(strong[0][0] + strong[1][0] + strong[2][0])
        if len(named) > 1 and len(named[1]) > 1:
            yield shaped(named[0][0] + named[1][0].upper() + named[1][1].lower())
        if len(named[0]) > 2:
            yield shaped(named[0][:3].lower())
        letters = "".join(named).lower()
        for second in range(1, len(letters)):
            for third in range(second + 1, len(letters)):
                yield shaped(letters[0] + letters[second] + letters[third])
    first = named[0][0] if named else "R"
    for number in range(1, len(_DIGITS) ** 2):
        yield shaped(first + _DIGITS[number // len(_DIGITS)] + _DIGITS[number % len(_DIGITS)])


def region_codes(regions):
    """{region id: code} for ``(id, name, is sea)``, in the same way every time."""
    first = {region_id: next(_code_options(name, sea)).casefold() for region_id, name, sea in regions}
    wanted = Counter(first.values())
    taken, codes = set(RESERVED_CODES), {}
    # A region that nobody competes with keeps its natural code.
    for region_id, name, sea in sorted(regions, key=lambda region: wanted[first[region[0]]] > 1):
        code = next(option for option in _code_options(name, sea) if option.casefold() not in taken)
        taken.add(code.casefold())
        codes[region_id] = code
    return codes


def _identifier(text):
    """A name both C# and TypeScript accept: letters and digits, first a letter."""
    text = unicodedata.normalize("NFC", text)
    words = "".join(letter if ord(letter) < 0x10000 and unicodedata.category(letter) in
                    {"Lu", "Ll", "Lt", "Lm", "Lo", "Nl", "Mn", "Mc", "Nd"} else " " for letter in text).split()
    joined = "".join(word[0].upper() + word[1:] for word in words)
    return joined if not joined or unicodedata.category(joined[0])[0] == "L" else "N" + joined


def nation_codes(nations):
    """{nation id: name} as one word; accents only stay in names that need them."""
    taken, codes = {"nation"}, {}
    for nation in nations:
        plain, own = _identifier(_ascii(nation["name"])), _identifier(nation["name"])
        text = (plain if len(plain) * 2 > len(own) else own) or "Country"
        code, number = text, 2
        while code.casefold() in taken:
            code, number = f"{text}{number}", number + 1
        taken.add(code.casefold())
        codes[nation["id"]] = code
    return codes


def _unique_name(name, taken):
    candidate, number = name, 2
    while candidate.casefold() in taken:
        candidate, number = f"{name} ({number})", number + 1
    taken.add(candidate.casefold())
    return candidate


def _coast_letters(coasts, names, points, centre):
    """One letter for each coast: from its name, else from where it lies."""
    letters, free = {}, list("NSEWCABDFGHIJKLMOPQRTUVXYZ")
    for coast in coasts:
        name = _ascii(names.get(coast)).lower()
        found = [letter for letter, pattern in COMPASS.items() if re.search(pattern, name)]
        if len(found) == 1 and found[0] in free:
            letters[coast] = found[0]
            free.remove(found[0])
    for coast in coasts:
        if coast not in letters:
            x, y = points[coast][0] - centre[0], points[coast][1] - centre[1]
            near = sorted((letter for letter in DIRECTIONS if letter in free),
                          key=lambda letter: -(x * DIRECTIONS[letter][0] + y * DIRECTIONS[letter][1]))
            letters[coast] = near[0] if near else free[0]
            free.remove(letters[coast])
    return letters


def _shown(names):
    """A list for a sentence, cut when a map has very many."""
    names = [name for name in names if name]
    shown = ", ".join(names[:SHOWN_NAMES])
    if len(names) > SHOWN_NAMES:
        shown = gettext("%(names)s og %(count)s til") % {"names": shown, "count": len(names) - SHOWN_NAMES}
    return shown


# Rules ---------------------------------------------------------------------

def _links(rules):
    found = {"army": set(), "fleet": set()}
    for link in rules["connections"]:
        for mode in link["modes"]:
            found[mode].add(frozenset((link["from"], link["to"])))
    return found["army"], found["fleet"]


def _fit_coasts(regions, army, fleet):
    """Which regions need their coasts as separate parts in the other game.

    Returns ``(parts, fleet, joined, dropped)``: {region id: coast codes}, the
    fleet connections between the places that are left, the regions whose
    coasts had to become one, and connections the game cannot have.
    """
    order = {region_id: index for index, region_id in enumerate(regions)}
    on_land = {end for ends in army for end in ends}
    sailing = {end for ends in fleet for end in ends}
    parts, joined = {}, []
    for region_id, region in regions.items():
        coasts = [coast for coast in region.get("coasts", []) if f"{region_id}/{coast}" in sailing]
        if len(coasts) > 1 and region_id in on_land:
            parts[region_id] = coasts
        elif len(coasts) > 1:
            joined.append(region_id)
    fleet = {frozenset(end if end.split("/")[0] in parts else end.split("/")[0] for end in ends) for ends in fleet}
    fleet = {ends for ends in fleet if len(ends) == 2}

    def ordinary(end):
        return "/" not in end and end not in parts and regions[end]["terrain"] == "coast"

    waiting = [ends for ends in fleet - army if all(map(ordinary, ends))]
    dropped = [ends for ends in waiting if not ends & on_land]
    fleet -= set(dropped)
    waiting = [ends for ends in waiting if ends & on_land]
    while waiting:
        reasons = Counter(end for ends in waiting for end in ends if end in on_land)
        chosen = max(reasons, key=lambda end: (reasons[end], -order[end]))
        parts[chosen] = [WHOLE_COAST]
        waiting = [ends for ends in waiting if chosen not in ends]
    for region_id in regions:
        links = [ends for ends in fleet if region_id in ends] if ordinary(region_id) else []
        if links and all(ends in army and all(map(ordinary, ends)) for ends in links):
            parts[region_id] = [WHOLE_COAST]
    fleet = {frozenset(f"{end}/{WHOLE_COAST}" if parts.get(end) == [WHOLE_COAST] else end for end in ends) for ends in fleet}
    return parts, fleet, joined, dropped


def _start_units(rules, setup):
    """The setup's units, or the site's own default when the players choose them."""
    if setup.get("units"):
        return setup["units"]
    from .party_rules import inherited_start_configuration
    return [{"region": region_id, "nation": nation, "type": "Army"}
            for nation, item in inherited_start_configuration(rules, setup).items() for region_id in item["allowed"]]


def game_board(name, rules, setup, layout):
    """Everything about the map except the pictures, and what had to change."""
    from .coast_names import shown_coast_name
    from .open_sea import parents
    army, fleet = _links(rules)
    regions = {region["id"]: region for region in rules["regions"] if region["terrain"] != "blocked"}
    parts, fleet, joined, dropped = _fit_coasts(regions, army, fleet)
    sailing = {end for ends in fleet for end in ends}
    connected = {end.split("/")[0] for ends in army | fleet for end in ends}
    labels = {region_id: _one_line(region.get("name")) for region_id, region in regions.items()}
    # The area of an open sea is only scenery; its circles are the regions.
    areas = parents(rules)
    left_out = [region_id for region_id in regions if region_id not in connected and region_id not in areas]
    regions = {region_id: region for region_id, region in regions.items() if region_id in connected}
    owners = setup.get("supply_centers", {})

    codes = region_codes([(region_id, labels[region_id], region["terrain"] == "sea") for region_id, region in regions.items()])
    places, rows, taken = dict(codes), [], set()
    for region_id, region in regions.items():
        title = _unique_name(labels[region_id] or codes[region_id], taken)
        coasts = parts.get(region_id, [])
        kind = "Sea" if region["terrain"] == "sea" else "Coast" if region_id in sailing else "Land"
        row = {"id": region_id, "coast": None, "code": codes[region_id], "name": title, "type": kind, "parent": None,
               "centre": bool(region.get("supply_center")), "owner": owners.get(region_id) if region.get("supply_center") else None}
        rows.append(row)
        drawn, anchor = layout["coasts"].get(region_id, {}), layout["anchors"].get(region_id, {})
        letters = {WHOLE_COAST: "C"} if coasts == [WHOLE_COAST] else _coast_letters(
            coasts, {coast: item["name"] for coast, item in drawn.items()},
            {coast: _anchor(layout, f"{region_id}/{coast}") for coast in coasts}, (anchor.get("x", 0), anchor.get("y", 0)))
        for coast in coasts:
            place = f"{region_id}/{coast}"
            places[place] = f"{codes[region_id]}_{letters[coast]}"
            shown = gettext("kyst") if coast == WHOLE_COAST else _one_line(shown_coast_name(drawn.get(coast, {}).get("name") or coast))
            rows.append({**row, "coast": coast, "code": places[place], "name": _unique_name(f"{title} ({shown})", taken),
                         "type": "Coast", "parent": codes[region_id], "centre": False})

    links = {}
    for kind, pairs in (("Land", army), ("Sea", fleet)):
        for ends in pairs:
            pair = tuple(sorted((places[end] for end in ends), key=str.casefold))
            links[pair] = "Coast" if pair in links else kind

    kinds = {row["code"]: row["type"] for row in rows}
    units, unplaced = [], []
    for unit in _start_units(rules, setup):
        region_id, _, coast = unit["region"].partition("/")
        fleet_part = coast if coast in parts.get(region_id, []) else WHOLE_COAST
        code = places.get(f"{region_id}/{fleet_part}" if unit["type"] == "Fleet" and region_id in parts else region_id)
        if code and regions[region_id].get("supply_center") and not (unit["type"] == "Fleet" and kinds[code] == "Land"):
            units.append({"code": code, "nation": unit["nation"], "type": unit["type"]})
        else:
            unplaced.append(labels.get(region_id))

    nation_names = nation_codes(setup["nations"])
    homes = setup.get("homes", {})
    centres = sum(row["centre"] for row in rows)
    board = GameBoard(
        name=_one_line(name), regions=rows, units=units, victory=centres // 2 + 1, unit_width=unit_width(layout),
        nations=[{"id": nation["id"], "name": _one_line(nation["name"]), "code": nation_names[nation["id"]],
                  "color": nation["color"]} for nation in setup["nations"]],
        connections=sorted(((*pair, kind) for pair, kind in links.items()), key=lambda link: (link[0].casefold(), link[1].casefold())))
    if not setup.get("units"):
        board.notes.append(gettext("Startoppsettet har ingen enheter, for hos oss kan spillerne velge dem selv. Derfor får hvert land en hær i hvert hjemmesenter det eier. Vil du bestemme enhetene, setter du dem ut i startoppsettet først."))
    for text, names in (
            (gettext("Disse områdene har ingen forbindelser og er ikke med. De blir tomme felt på brettet: %(names)s."),
             [labels[region_id] for region_id in left_out]),
            (gettext("Startenheter må stå på et forsyningssenter i 5D Diplomacy. Enhetene i disse områdene er ikke med: %(names)s."), unplaced),
            (gettext("I 5D Diplomacy kan et land bygge i alle forsyningssentrene det eier ved start. Derfor kan det også bygge her: %(names)s."),
             [labels[region_id] for region_id, owner in owners.items() if region_id in regions and homes.get(region_id) != owner]),
            (gettext("Disse hjemmesentrene eies ikke av landet sitt ved start. Derfor kan landet ikke bygge der i 5D Diplomacy: %(names)s."),
             [labels[region_id] for region_id, owner in homes.items() if region_id in regions and owners.get(region_id) != owner]),
            (gettext("Kystene er slått sammen i disse områdene, fordi 5D Diplomacy bare godtar flere kyster der hærer kan komme inn over land: %(names)s."),
             [labels[region_id] for region_id in joined]),
            (gettext("Disse direkte flåteforbindelsene er ikke med, fordi 5D Diplomacy ikke godtar dem mellom to øyer: %(names)s."),
             sorted(" – ".join(sorted(labels[end] for end in ends)) for ends in dropped))):
        if any(names):
            board.notes.append(text % {"names": _shown(names)})
    return board


# Pictures ------------------------------------------------------------------

def _frame(layout):
    """Scale and margins that fit the whole map into the square board."""
    width, height = float(layout["width"]), float(layout["height"])
    scale = SIDE / max(width, height)
    return scale, numpy.array([(SIDE - width * scale) / 2, (SIDE - height * scale) / 2])


def unit_width(layout):
    """A width for the units that suits the size of the regions, never above the game's own."""
    scale, _ = _frame(layout)
    return max(12, min(GAME_UNIT, round(layout["symbol_sizes"]["unit"] * scale * 1.2)))


def _anchor(layout, location):
    """Where a unit stands; the only coast of a region uses its fleet's place."""
    region_id, _, coast = location.partition("/")
    if coast and coast != WHOLE_COAST and location in layout["anchors"]:
        return layout["anchors"][location]["x"], layout["anchors"][location]["y"]
    anchor = layout["anchors"].get(region_id, {})
    if coast == WHOLE_COAST and "fleet_x" in anchor:
        return anchor["fleet_x"], anchor["fleet_y"]
    return anchor.get("x", layout["width"] / 2), anchor.get("y", layout["height"] / 2)


def _polygons(shape):
    return [part for part in shapely.get_parts(shape, return_index=False).tolist()
            if part.geom_type == "Polygon" and not part.is_empty] if shape is not None else []


def _number(value):
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


def _path(shape):
    rings = [ring for polygon in _polygons(shape) for ring in (polygon.exterior, *polygon.interiors)]
    return "".join("M" + " ".join(f"{_number(x)} {_number(y)}" for x, y in shapely.get_coordinates(ring)[:-1].tolist()) + "Z"
                   for ring in rings)


def _coast_shapes(shape, shores):
    """Share a province between its coasts: every spot belongs to the nearest one."""
    points, coasts = [], []
    for index, shore in enumerate(shores):
        spots = numpy.unique(numpy.round(shore, 2), axis=0)
        spots = spots[::max(1, len(spots) // 80)]
        points.append(spots)
        coasts.append(numpy.full(len(spots), index))
    points, coasts = numpy.concatenate(points), numpy.concatenate(coasts)
    _, first = numpy.unique(points, axis=0, return_index=True)
    points, coasts = points[numpy.sort(first)], coasts[numpy.sort(first)]
    cells = shapely.get_parts(shapely.voronoi_polygons(MultiPoint(points), extend_to=box(0, 0, SIDE, SIDE), ordered=True))
    if len(cells) != len(points):
        # Only one known spot in all: every coast shows the whole province.
        return [shape] * len(shores)
    return [shapely.union_all(cells[coasts == index]).intersection(shape) for index in range(len(shores))]


def _centre_point(shape, wanted, units, radius, unit):
    """The place of a supply centre, beside the units rather than under them."""
    from .map_display_layout import supply_centre_point
    circles = tuple((x, y, unit / 2 + 1) for x, y in units)
    if shape.is_empty or all(math.hypot(wanted[0] - x, wanted[1] - y) >= room + radius for x, y, room in circles):
        return wanted
    # Not the cached function: these shapes are only needed once.
    return supply_centre_point.__wrapped__(shape, wanted, circles, radius)


def _dot(point, radius):
    x, y, r = _number(point[0] - radius), _number(point[1]), _number(radius)
    across = _number(radius * 2)
    return (f'<g class="supply-center-dot" stroke="none" fill="#ffffff"><path d="M{x} {y}a{r} {r} 0 1 0 {across} 0'
            f'a{r} {r} 0 1 0 -{across} 0Z"/></g>\n')


def _picture(row, shape, *, line, water=None, dot="", scenery=""):
    """One region on an otherwise empty board, the way the game stacks them.

    The game colours the first "currentColor" of the file, and only what is
    inside the group with pointer-events="auto" can be clicked. The title gives
    the full name when the pointer rests on the region.
    """
    title = escape(row["name"] if row["name"] == row["code"] else f'{row["name"]} ({row["code"]})')
    inside = f'<path class="sea-region" fill="#bae6fd" fill-rule="evenodd" d="{_path(water)}"/>\n' if _polygons(water) else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{SIDE}" height="{SIDE}" viewBox="0 0 {SIDE} {SIDE}" pointer-events="none">\n'
            f'{scenery}<g pointer-events="auto" stroke="#ffffff" stroke-width="{line}" stroke-linejoin="round">\n<title>{title}</title>\n'
            f'<path fill="currentColor" fill-rule="evenodd" d="{_path(shape)}"/>\n{inside}{dot}</g>\n</svg>\n')


def game_pictures(board, layout, geometry):
    """Where the units stand and one SVG for every region and coast.

    Returns ``({code: {"x", "y", "svg"}}, overview)``. The overview is the whole
    map with the codes, for people who edit the files or look up a region.
    """
    from .heavy_maps import heavy_map
    from .map_layout import shore_lines
    from .map_symbols import geometry_analysis
    from .water_areas import parse_water_path
    scale, margin = _frame(layout)

    def moved(points):
        return numpy.asarray(points, dtype=float) * scale + margin

    drawn = {region["id"]: region for region in layout["regions"]}
    provinces = [row for row in board.provinces() if row["id"] in drawn]
    circles = {row["id"]: drawn[row["id"]] for row in provinces if drawn[row["id"]].get("open_sea_slot")}
    areas = {circle["open_sea_parent_id"] for circle in circles.values()}
    wanted = [row["id"] for row in provinces if row["id"] not in circles] + sorted(areas)
    with heavy_map(geometry):
        outlines = geometry_analysis(geometry).shapes
        found = [region_id for region_id in wanted if region_id in outlines]
        # Neighbours share their borders, so they are simplified together.
        simple = shapely.coverage_simplify(shapely.transform(
            numpy.array([outlines[region_id] for region_id in found], dtype=object), moved), DETAIL)
    shapes = dict(zip(found, simple))
    for region_id, circle in circles.items():
        shapes[region_id] = Point(moved((circle["slot_x"], circle["slot_y"]))).buffer(circle["slot_r"] * scale)

    unit = board.unit_width
    radius = max(2.5, unit * 6 / GAME_UNIT)
    line = 1.5 if unit > 16 else 1
    colours = {nation["id"]: nation["color"] for nation in board.nations}
    parts, reach = {}, {}
    for row in board.regions:
        if row["parent"] is not None:
            parts.setdefault(row["id"], []).append(row)
    ids = {row["code"]: row["id"] for row in board.regions}
    for first, second, _ in board.connections:
        for end, other in ((first, ids[second]), (second, ids[first])):
            reach.setdefault(end, set()).add(circles[other]["open_sea_parent_id"] if other in circles else other)
    result, below, above = {}, [], []
    for row in provinces:
        region_id, region = row["id"], drawn[row["id"]]
        coasts = parts.get(region_id, [])
        points = {place["code"]: moved(_anchor(layout, f'{region_id}/{place["coast"]}' if place["coast"] else region_id)).tolist()
                  for place in [row, *coasts]}

        def visible(shape, code):
            # Without an area there would be nothing to click: then a disc where the unit stands.
            return Point(points[code]).buffer(unit / 2) if shape is None or shape.is_empty else shape

        shape = visible(shapes.get(region_id), row["code"])
        water = shapely.union_all(
            [shapely.transform(parse_water_path(path), moved) for path in region.get("water", [])] +
            [shapely.transform(shore_lines(path), moved).buffer(1.75) for path in region.get("canals", [])]).intersection(shape)
        water = water.simplify(DETAIL / 2)
        dot, centre = "", None
        if row["centre"] and "sc_x" in region:
            centre = _centre_point(shape, tuple(moved((region["sc_x"], region["sc_y"])).tolist()), list(points.values()), radius, unit)
            dot = _dot(centre, radius)
        scenery = ""
        if region_id in circles and circles[region_id]["open_sea_parent_id"] in areas:
            # The area around the circles is scenery, drawn with the first of them.
            area = circles[region_id]["open_sea_parent_id"]
            areas.discard(area)
            look = 'class="sea-region" fill="#bae6fd"' if row["type"] == "Sea" else 'fill="#d4d4d8"'
            scenery = f'<path {look} stroke="#ffffff" stroke-width="{line}" fill-rule="evenodd" d="{_path(shapes.get(area))}"/>\n'
        result[row["code"]] = {"svg": _picture(row, shape, line=line, water=water, dot=dot, scenery=scenery)}
        shares = []
        if len(coasts) == 1:
            shares = [shape]
        elif coasts:
            shores = []
            for place in coasts:
                shore = shore_lines(layout["coasts"].get(region_id, {}).get(place["coast"], {}).get("path"))
                if shore is not None:
                    shore = shapely.transform(shore, moved)
                else:
                    # Not stored with the map: where the province meets the regions this coast leads to.
                    seas = [shapes[other] for other in reach[place["code"]] if shapes.get(other) is not None]
                    shore = shape.boundary.intersection(shapely.union_all(seas).buffer(1))
                spots = shapely.get_coordinates(shore)
                shores.append(spots if len(spots) else numpy.array([points[place["code"]]]))
            shares = [visible(share, place["code"]) for share, place in zip(_coast_shapes(shape, shores), coasts)]
        for place, share in zip(coasts, shares):
            holds = centre is not None and share.distance(Point(centre)) < .01
            result[place["code"]] = {"svg": _picture(place, share, line=line, water=water.intersection(share), dot=dot if holds else "")}
        for code, (x, y) in points.items():
            result[code].update(x=min(SIDE, max(0, round(x))), y=min(SIDE, max(0, round(SIDE - y))))
        colour = "#bae6fd" if row["type"] == "Sea" else colours.get(row["owner"], "#fed7aa")
        below.append(scenery + f'<path fill="{colour}" fill-rule="evenodd" d="{_path(shape)}"/>\n'
                     + (f'<path fill="#bae6fd" fill-rule="evenodd" d="{_path(water)}"/>\n' if _polygons(water) else ""))
        above.append(dot)
        for code, (x, y) in points.items():
            size = unit * (.62 if code == row["code"] else .45)
            above.append(f'<text x="{_number(x)}" y="{_number(y)}" font-size="{_number(size)}">{code if code == row["code"] else code[-2:]}</text>\n')
    # Only the map itself, without the empty strips that make the board square.
    left, top, width, high = _number(margin[0]), _number(margin[1]), SIDE - 2 * margin[0], SIDE - 2 * margin[1]
    overview = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{round(width * 2)}" height="{round(high * 2)}" '
                f'viewBox="{left} {top} {_number(width)} {_number(high)}">\n'
                f'<title>{escape(board.name)}</title>\n<rect width="{SIDE}" height="{SIDE}" fill="#ffffff"/>\n'
                f'<g stroke="#ffffff" stroke-width="{line}" stroke-linejoin="round">\n{"".join(below)}</g>\n'
                f'<g font-family="sans-serif" font-weight="700" text-anchor="middle" dominant-baseline="central" fill="#111827" '
                f'stroke="#ffffff" stroke-width="2" stroke-linejoin="round" paint-order="stroke">\n{"".join(above)}</g>\n</svg>\n')
    return result, overview


# Files ---------------------------------------------------------------------

def _json_lines(rows):
    return "[\n" + ",\n".join("  " + json.dumps(row, ensure_ascii=False) for row in rows) + "\n]\n"


def _shades(colour):
    """The colour of a country's regions, and of its units on top of them."""
    channels = [int(colour[index:index + 2], 16) for index in (1, 3, 5)]
    dark = sum(channels) < 180
    return colour, "#" + "".join(f"{round(value + (255 - value) * .3) if dark else round(value * .78):02x}" for value in channels)


def _regions_ts(board, pictures, header):
    codes = {nation["id"]: nation["code"] for nation in board.nations}
    rows = []
    for row in board.regions:
        # The other game counts a province with coast parts as coast here, but as land in regions.json.
        split = any(other["parent"] == row["code"] for other in board.regions) if row["type"] == "Land" else False
        place = pictures[row["code"]]
        rows.append(f'  {row["code"]}: {{ x: {place["x"]}, y: {place["y"]}, type: RegionType.{"Coast" if split else row["type"]}'
                    + (", isSupplyCentre: true" if row["centre"] else "")
                    + (f', homeNation: Nation.{codes[row["owner"]]}' if row["owner"] in codes else "") + " },\n")
    return (header + "import Nation from '../types/enums/nation';\nimport RegionType from '../types/enums/regionType';\n"
            "import Region from '../types/region';\n\nconst regions: { [id: string]: Region } = {\n" + "".join(rows)
            + "};\n\nexport default regions;\n")


NATION_TS = """import themeColours from '../../utils/colours';

enum Nation {
%(names)s}

// For every country: the colour of its regions, and of its units and highlighted regions.
const nationColours: { [nation in Nation]: [string, string] } = {
%(colours)s};

const nations = Object.values(Nation);

const variable = (nation: Nation, isEmphasised: boolean) =>
  `--map-nation-${nations.indexOf(nation)}-${isEmphasised ? 'emphasised' : 'standard'}`;

// The game reads colours from CSS variables, also when it draws distant boards as pictures.
const style = document.createElement('style');
style.textContent = nations
  .map((nation) => {
    const [standard, emphasised] = nationColours[nation];
    return `:root{${variable(nation, false)}:${standard};${variable(nation, true)}:${emphasised}}`;
  })
  .join('');
document.head.append(style);

export const getNationColour = (nation?: Nation, isEmphasised: boolean = true) => {
  if (nation) return `var(${variable(nation, isEmphasised)})`;
  return isEmphasised ? themeColours.unclaimedEmphasised : themeColours.unclaimedStandard;
};

export default Nation;
"""

# The tests of the game are written for its own map and use its countries.
BUILD_TARGETS = """<Project>
  <ItemGroup>
    <Compile Remove="Tests/**/*.cs" />
  </ItemGroup>
</Project>
"""


def steps(board):
    """What to do with the download, one sentence or two for each step."""
    result = [
        gettext("Hent spillet fra siden på GitHub, og få det til å virke med sitt eget kart først. Veiledningen står på samme side."),
        gettext("Pakk ut ZIP-filen. Kopier det som ligger i mappene «server» og «client», inn i mappene med samme navn i spillet, og erstatt filene som finnes fra før. De andre filene i spillet skal bli liggende."),
    ]
    if board.victory != GAME_VICTORY:
        result.append(gettext("Hvor mange forsyningssentre som trengs for å vinne, må du endre selv. Bytt %(old)s med %(new)s ved VictoryRequiredCentreCount i server/Utilities/Constants.cs og ved victoryRequiredCentreCount i client/src/utils/constants.ts.") % {
            "old": GAME_VICTORY, "new": board.victory})
    if board.unit_width < GAME_UNIT:
        result.append(gettext("Bytt %(old)s med %(new)s ved unitWidth i client/src/utils/constants.ts. Da passer enhetene til størrelsen på områdene.") % {
            "old": GAME_UNIT, "new": board.unit_width})
    result.append(gettext("Bygg og start spillet på nytt slik veiledningen sier, og lag et nytt parti. Partier som ble startet med et annet kart, kan ikke spilles videre."))
    return result


def general_notes():
    """True for every map, so the author does not wonder about it."""
    return [gettext("Spillerne ser koder på tre tegn i stedet for navnene. Alle kodene står i LES MEG.txt og på bildet kart-med-koder.svg."),
            gettext("Årstallene begynner alltid på 1901.")]


def _read_me(board, creator):
    lines = [board.name, "=" * len(board.name), "",
             gettext("Kartet er laget på EnvoyAtlas (https://envoyatlas.site) og lastet ned %(date)s for 5D Diplomacy With Multiverse Time Travel.") % {
                 "date": date_format(timezone.localtime(), "DATE_FORMAT")}]
    if creator:
        lines.append(gettext("Kartet er opprinnelig laget av %(creator)s.") % {"creator": _one_line(creator)})
    lines += ["", gettext("SLIK GJØR DU"), ""]
    lines += [f"{number}. {step}" for number, step in enumerate(steps(board), 1)]
    lines += ["", GAME_URL, "", gettext("GODT Å VITE"), ""]
    lines += [f"- {note}" for note in board.notes + general_notes()]
    lines += ["- " + gettext("Spillets egne tester passer bare til standardkartet. Filen server/Directory.Build.targets slår dem av."),
              "- " + gettext("Vil du endre en farge, gjør du det i client/src/types/enums/nation.ts.")]
    lines += ["", gettext("OMRÅDER"), ""] + [f'{row["code"]:<6}{row["name"]}' for row in board.regions]
    lines += ["", gettext("SPILLBARE LAND"), ""] + [nation["code"] if nation["code"] == nation["name"] else f'{nation["code"]} = {nation["name"]}'
                                          for nation in board.nations]
    lines += ["", gettext("Virker noe ikke? Skriv til oss på https://envoyatlas.site/support/."),
              gettext("5D Diplomacy er laget av andre enn EnvoyAtlas."),
              gettext("Diplomacy er et varemerke som tilhører Hasbro. EnvoyAtlas er ikke tilknyttet, sponset eller godkjent av Hasbro eller Avalon Hill."), ""]
    return "\n".join(lines)


def game_files(board, pictures, overview, *, creator=""):
    """{path in the ZIP: text}. The two folders have the same names as in the game."""
    header = f"// {board.name} · https://envoyatlas.site\n"
    codes = {nation["id"]: nation["code"] for nation in board.nations}
    names = [nation["code"] for nation in board.nations]
    centres = [{"location": {"regionId": row["code"]}, **({"owner": codes[row["owner"]]} if row["owner"] in codes else {})}
               for row in board.regions if row["centre"]]
    return {
        gettext("LES MEG.txt"): _read_me(board, creator),
        gettext("kart-med-koder.svg"): overview,
        "server/Data/regions.json": _json_lines(
            {"id": row["code"], "name": row["name"], "type": row["type"], **({"parentId": row["parent"]} if row["parent"] else {})}
            for row in board.regions),
        "server/Data/connections.json": _json_lines({"id": f"{first}-{second}", "type": kind} for first, second, kind in board.connections),
        "server/Data/centres.json": _json_lines(centres),
        "server/Data/units.json": _json_lines(
            {"location": {"regionId": unit["code"]}, "owner": codes[unit["nation"]], "type": unit["type"]} for unit in board.units),
        "server/Enums/Nation.cs": header + "namespace Enums;\n\npublic enum Nation\n{\n" + "".join(f"    {name},\n" for name in names) + "}\n",
        "server/Directory.Build.targets": BUILD_TARGETS,
        "client/src/types/enums/nation.ts": header + NATION_TS % {
            "names": "".join(f"  {name} = '{name}',\n" for name in names),
            "colours": "".join("  [Nation.%s]: ['%s', '%s'],\n" % (nation["code"], *_shades(nation["color"])) for nation in board.nations)},
        "client/src/data/regions.ts": _regions_ts(board, pictures, header),
        **{f"client/src/assets/map/{code}.svg": picture["svg"] for code, picture in pictures.items()},
    }


def game_zip(name, rules, setup, layout, geometry, *, creator=""):
    """The finished download as bytes."""
    board = game_board(name, rules, setup, layout)
    pictures, overview = game_pictures(board, layout, geometry)
    data, now = BytesIO(), timezone.localtime().timetuple()[:6]
    with ZipFile(data, "w") as archive:
        for path, text in game_files(board, pictures, overview, creator=creator).items():
            member = ZipInfo(path, now)
            member.external_attr = 0o644 << 16  # readable for every user on Linux
            archive.writestr(member, text, ZIP_DEFLATED)
    return data.getvalue()


def zip_name(name):
    return f'{(slugify(name) or "map")[:60]}-5d-diplomacy.zip'
