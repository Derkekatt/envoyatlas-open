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
- In the game, a country can build in the centres it owns at the start. When the
  home centres here are others, or are shared, the ZIP also holds a list of them
  and changes that rule while the game is being built (HOME_TARGETS for the
  server, VITE_CONFIG for the page). The files of the game itself stay as they
  are, and the build stops with an explanation if they no longer fit.
"""
from collections import Counter
from dataclasses import dataclass, field
import json
import math
import re
import unicodedata
from xml.sax.saxutils import escape

import numpy
import shapely
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.text import slugify
from django.utils.translation import gettext
from shapely.geometry import Point

from . import export_shared
from .export_shared import (centre_point, coast_letters, inner_water, map_links, one_line, only_area, plain_letters, polygons, region_shapes,
                            short_number, shown_names, start_units, zip_bytes)
from .setup_service import home_nations

GAME_URL = "https://github.com/Oliveriver/5d-diplomacy-with-multiverse-time-travel"
SIDE = 936          # the inside of a board, in the pixels of the game
GAME_UNIT = 28      # the width of a unit in the game …
GAME_VICTORY = 18   # … and the supply centres needed to win on its own map
DETAIL = 1.0        # how much the outlines are simplified, in the same pixels
WHOLE_COAST = "*"   # the only coast of a region that needs it as a separate part

# The game draws four provinces of its own map in a special way, and Windows
# does not allow the other names for files.
RESERVED_CODES = {"bul", "con", "spa", "stp", "aux", "nul", "prn"}
# The pictures of its own map. On Windows and Mac a file that is replaced keeps its
# old name, also when only the capitals differ, and then the game does not find
# the new picture and shows nothing at all. No code differs from these in that way.
GAME_PICTURES = ("ADR AEG Alb Ank Apu Arm BAL BAR Bel Ber BLA Boh BOT Bre Bud Bur Cly Den EAS Edi ENG Fin Gal Gas Gre HEL Hol ION IRI Kie Lon "
                 "Lvn Lvp LYO MAO Mar Mos Mun Naf NAO Nap NTH NWG Nwy Par Pic Pie Por Pru Rom Ruh Rum Ser Sev Sil SKA Smy Swe Syr Tri Tun "
                 "Tus Tyr TYS Ukr Ven Vie Wal War WES Yor").split()


@dataclass
class GameBoard:
    """A map and its starting setup in the words of the other game."""
    name: str
    nations: list       # {"id", "name", "code", "color"}
    regions: list       # {"id", "coast", "code", "name", "type", "parent", "centre", "owner", "homes"}; coasts after their province
    connections: list   # (code, code, "Land" for armies | "Sea" for fleets | "Coast" for both)
    units: list         # {"code", "nation", "type"}
    victory: int
    unit_width: int
    notes: list = field(default_factory=list)   # what differs from the map here, in the reader's language

    def provinces(self):
        return [region for region in self.regions if region["parent"] is None]

    def own_homes(self):
        """The centres where somebody else than the owner at the start can build, or several countries, or nobody."""
        return [region for region in self.provinces() if region["centre"] and region["homes"] != [region["owner"]] * bool(region["owner"])]


# Codes and names -----------------------------------------------------------

def region_codes(regions):
    """{region id: code}, without the codes the game or Windows uses for something else."""
    return export_shared.region_codes(regions, RESERVED_CODES, GAME_PICTURES)


def _identifier(text):
    """A name both C# and TypeScript accept: letters and digits, first a letter."""
    text = re.sub(r"['’`´]", "", unicodedata.normalize("NFC", text))
    words = "".join(letter if ord(letter) < 0x10000 and unicodedata.category(letter) in
                    {"Lu", "Ll", "Lt", "Lm", "Lo", "Nl", "Mn", "Mc", "Nd"} else " " for letter in text).split()
    joined = "".join(word[0].upper() + word[1:] for word in words)
    return joined if not joined or unicodedata.category(joined[0])[0] == "L" else "N" + joined


def nation_codes(nations):
    """{nation id: name} as one word; accents only stay in names that need them."""
    taken, codes = {"nation"}, {}
    for nation in nations:
        plain, own = _identifier(plain_letters(nation["name"])), _identifier(nation["name"])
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


def _builders(board, row):
    """Who can build in this centre, with the names of the countries."""
    return ", ".join(nation["name"] for nation in board.nations if nation["id"] in row["homes"]) or gettext("ingen land")


# Rules ---------------------------------------------------------------------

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
        return "/" not in end and end not in parts and regions[end]["terrain"] != "sea"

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


def game_board(name, rules, setup, layout):
    """Everything about the map except the pictures, and what had to change."""
    from .coast_names import shown_coast_name
    from .open_sea import parents
    army, fleet = map_links(rules)
    regions = {region["id"]: region for region in rules["regions"] if region["terrain"] != "blocked"}
    parts, fleet, joined, dropped = _fit_coasts(regions, army, fleet)
    sailing = {end for ends in fleet for end in ends}
    connected = {end.split("/")[0] for ends in army | fleet for end in ends}
    labels = {region_id: one_line(region.get("name")) for region_id, region in regions.items()}
    # The area of an open sea is only scenery; its circles are the regions.
    areas = parents(rules)
    left_out = [region_id for region_id in regions if region_id not in connected and region_id not in areas]
    regions = {region_id: region for region_id, region in regions.items() if region_id in connected}
    owners, countries = setup.get("supply_centers", {}), {nation["id"]: one_line(nation["name"]) for nation in setup["nations"]}

    codes = region_codes([(region_id, labels[region_id], region["terrain"] == "sea") for region_id, region in regions.items()])
    places, rows, taken = dict(codes), [], set()
    for region_id, region in regions.items():
        title = _unique_name(labels[region_id] or codes[region_id], taken)
        coasts = parts.get(region_id, [])
        kind = "Sea" if region["terrain"] == "sea" else "Coast" if region_id in sailing else "Land"
        row = {"id": region_id, "coast": None, "code": codes[region_id], "name": title, "type": kind, "parent": None,
               "centre": bool(region.get("supply_center")), "owner": owners.get(region_id) if region.get("supply_center") else None,
               "homes": [nation for nation in home_nations(setup, region_id) if nation in countries] if region.get("supply_center") else []}
        rows.append(row)
        drawn, anchor = layout["coasts"].get(region_id, {}), layout["anchors"].get(region_id, {})
        letters = {WHOLE_COAST: "C"} if coasts == [WHOLE_COAST] else coast_letters(
            coasts, {coast: item["name"] for coast, item in drawn.items()},
            {coast: _anchor(layout, f"{region_id}/{coast}") for coast in coasts}, (anchor.get("x", 0), anchor.get("y", 0)))
        for coast in coasts:
            place = f"{region_id}/{coast}"
            places[place] = f"{codes[region_id]}_{letters[coast]}"
            shown = gettext("kyst") if coast == WHOLE_COAST else one_line(shown_coast_name(drawn.get(coast, {}).get("name") or coast))
            rows.append({**row, "coast": coast, "code": places[place], "name": _unique_name(f"{title} ({shown})", taken),
                         "type": "Coast", "parent": codes[region_id], "centre": False})

    links = {}
    for kind, pairs in (("Land", army), ("Sea", fleet)):
        for ends in pairs:
            pair = tuple(sorted((places[end] for end in ends), key=str.casefold))
            links[pair] = "Coast" if pair in links else kind

    kinds = {row["code"]: row["type"] for row in rows}
    units, unplaced = [], []
    for unit in start_units(rules, setup):
        region_id, _, coast = unit["region"].partition("/")
        fleet_part = coast if coast in parts.get(region_id, []) else WHOLE_COAST
        code = places.get(f"{region_id}/{fleet_part}" if unit["type"] == "Fleet" and region_id in parts else region_id)
        if code and regions[region_id].get("supply_center") and not (unit["type"] == "Fleet" and kinds[code] == "Land"):
            units.append({"code": code, "nation": unit["nation"], "type": unit["type"]})
        else:
            unplaced.append(labels.get(region_id))

    nation_names = nation_codes(setup["nations"])
    centres = sum(row["centre"] for row in rows)
    board = GameBoard(
        name=one_line(name), regions=rows, units=units, victory=centres // 2 + 1, unit_width=unit_width(layout),
        nations=[{"id": nation["id"], "name": countries[nation["id"]], "code": nation_names[nation["id"]],
                  "color": nation["color"]} for nation in setup["nations"]],
        connections=sorted(((*pair, kind) for pair, kind in links.items()), key=lambda link: (link[0].casefold(), link[1].casefold())))
    if not setup.get("units"):
        board.notes.append(gettext("Startoppsettet har ingen enheter, for hos oss kan spillerne velge dem selv. Derfor får hvert land en hær i hvert hjemmesenter det eier. Vil du bestemme enhetene, setter du dem ut i startoppsettet først."))
    for text, names in (
            (gettext("Disse områdene har ingen forbindelser og er ikke med. De blir tomme felt på brettet: %(names)s."),
             [labels[region_id] for region_id in left_out]),
            (gettext("Startenheter må stå på et forsyningssenter i 5D Diplomacy. Enhetene i disse områdene er ikke med: %(names)s."), unplaced),
            (gettext("I disse forsyningssentrene bestemmer startoppsettet hvem som kan bygge, også i 5D Diplomacy: %(names)s. Et land kan bare bygge der når det selv eier senteret og ingen står der."),
             [f'{labels[row["id"]]} ({_builders(board, row)})' for row in board.own_homes()]),
            (gettext("Kystene er slått sammen i disse områdene, fordi 5D Diplomacy bare godtar flere kyster der hærer kan komme inn over land: %(names)s."),
             [labels[region_id] for region_id in joined]),
            (gettext("Disse direkte flåteforbindelsene er ikke med, fordi 5D Diplomacy ikke godtar dem mellom to øyer: %(names)s."),
             sorted(" – ".join(sorted(labels[end] for end in ends)) for ends in dropped))):
        if any(names):
            board.notes.append(text % {"names": shown_names(names)})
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


def _path(shape):
    rings = [ring for polygon in polygons(shape) for ring in (polygon.exterior, *polygon.interiors)]
    return "".join("M" + " ".join(f"{short_number(x)} {short_number(y)}" for x, y in shapely.get_coordinates(ring)[:-1].tolist()) + "Z"
                   for ring in rings)


def _nearest_areas(points):
    """For each point, the part of a large square that is nearer to it than to the other points.

    Such an area is where many half planes overlap, and all of them hold the
    point. Turned inside out around the point, the half planes are points
    themselves: the sides of their convex hull are the corners of the area.
    The ready-made voronoi_polygons gives wrong areas for points on straight
    lines, and many coasts are straight.
    """
    away = points[None] - points[:, None]
    far = (away ** 2).sum(axis=-1)
    numpy.fill_diagonal(far, numpy.inf)
    sides = numpy.array([[1, 0], [0, 1], [-1, 0], [0, -1]]) / numpy.concatenate([2 * SIDE - points, SIDE + points], axis=1)[..., None]
    hulls = shapely.convex_hull(shapely.multipoints(numpy.concatenate([2 * away / far[..., None], sides], axis=1)))
    ends, owner = shapely.get_coordinates(hulls, return_index=True)
    same = owner[:-1] == owner[1:]
    first, second, owner = ends[:-1][same], ends[1:][same], owner[:-1][same]
    turn = first[:, 0] * second[:, 1] - first[:, 1] * second[:, 0]
    corners = points[owner] + numpy.stack([second[:, 1] - first[:, 1], first[:, 0] - second[:, 0]], axis=1) / turn[:, None]
    return shapely.convex_hull(shapely.multipoints(corners, indices=owner))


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
    areas, shares = _nearest_areas(points), []
    for index in range(len(shores)):
        # Out and in again by a hair closes the slit there can be where two areas of the same coast meet.
        own = shapely.union_all(areas[coasts == index], grid_size=.001).buffer(.01, join_style="mitre").buffer(-.01, join_style="mitre")
        shares.append(only_area(own.intersection(shape, grid_size=.001)))
    return shares


def _dot(point, radius):
    x, y, r = short_number(point[0] - radius), short_number(point[1]), short_number(radius)
    across = short_number(radius * 2)
    return (f'<g class="supply-center-dot" stroke="none" fill="#ffffff"><path d="M{x} {y}a{r} {r} 0 1 0 {across} 0'
            f'a{r} {r} 0 1 0 -{across} 0Z"/></g>\n')


def _picture(row, shape, *, line, water=None, dot="", scenery=""):
    """One region on an otherwise empty board, the way the game stacks them.

    The game colours the first "currentColor" of the file, and only what is
    inside the group with pointer-events="auto" can be clicked. The title gives
    the full name when the pointer rests on the region.
    """
    title = escape(row["name"] if row["name"] == row["code"] else f'{row["name"]} ({row["code"]})')
    inside = f'<path class="sea-region" fill="#bae6fd" fill-rule="evenodd" d="{_path(water)}"/>\n' if polygons(water) else ""
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{SIDE}" height="{SIDE}" viewBox="0 0 {SIDE} {SIDE}" pointer-events="none">\n'
            f'{scenery}<g pointer-events="auto" stroke="#ffffff" stroke-width="{line}" stroke-linejoin="round">\n<title>{title}</title>\n'
            f'<path fill="currentColor" fill-rule="evenodd" d="{_path(shape)}"/>\n{inside}{dot}</g>\n</svg>\n')


def game_pictures(board, layout, geometry):
    """Where the units stand and one SVG for every region and coast.

    Returns ``({code: {"x", "y", "svg"}}, overview)``. The overview is the whole
    map with the codes, for people who edit the files or look up a region.
    """
    from .map_layout import shore_lines
    scale, margin = _frame(layout)

    def moved(points):
        return numpy.asarray(points, dtype=float) * scale + margin

    drawn = {region["id"]: region for region in layout["regions"]}
    provinces = [row for row in board.provinces() if row["id"] in drawn]
    circles = {row["id"]: drawn[row["id"]] for row in provinces if drawn[row["id"]].get("open_sea_slot")}
    areas = {circle["open_sea_parent_id"] for circle in circles.values()}
    wanted = [row["id"] for row in provinces if row["id"] not in circles] + sorted(areas)
    shapes = region_shapes(geometry, wanted, moved, DETAIL)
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
        water = inner_water(region, shape, moved, 3.5).simplify(DETAIL / 2)
        dot, centre = "", None
        if row["centre"] and "sc_x" in region:
            centre = centre_point(shape, tuple(moved((region["sc_x"], region["sc_y"])).tolist()), list(points.values()), radius, unit)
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
                # A long straight coast has few points of its own.
                spots = shapely.get_coordinates(shapely.segmentize(shore, unit))
                shores.append(spots if len(spots) else numpy.array([points[place["code"]]]))
            shares = [visible(share, place["code"]) for share, place in zip(_coast_shapes(shape, shores), coasts)]
        for place, share in zip(coasts, shares):
            holds = centre is not None and share.distance(Point(centre)) < .01
            result[place["code"]] = {"svg": _picture(place, share, line=line, water=water.intersection(share), dot=dot if holds else "")}
        for code, (x, y) in points.items():
            result[code].update(x=min(SIDE, max(0, round(x))), y=min(SIDE, max(0, round(SIDE - y))))
        colour = "#bae6fd" if row["type"] == "Sea" else colours.get(row["owner"], "#fed7aa")
        below.append(scenery + f'<path fill="{colour}" fill-rule="evenodd" d="{_path(shape)}"/>\n'
                     + (f'<path fill="#bae6fd" fill-rule="evenodd" d="{_path(water)}"/>\n' if polygons(water) else ""))
        above.append(dot)
        for code, (x, y) in points.items():
            size = unit * (.62 if code == row["code"] else .45)
            above.append(f'<text x="{short_number(x)}" y="{short_number(y)}" font-size="{short_number(size)}">{code if code == row["code"] else code[-2:]}</text>\n')
    # Only the map itself, without the empty strips that make the board square.
    left, top, width, high = short_number(margin[0]), short_number(margin[1]), SIDE - 2 * margin[0], SIDE - 2 * margin[1]
    overview = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{round(width * 2)}" height="{round(high * 2)}" '
                f'viewBox="{left} {top} {short_number(width)} {short_number(high)}">\n'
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


def _nation_list(board, row):
    """Who can build in this centre. A list looks the same in C# and in TypeScript."""
    return "[" + ", ".join("Nation." + nation["code"] for nation in board.nations if nation["id"] in row["homes"]) + "]"


def _regions_ts(board, pictures, header):
    codes = {nation["id"]: nation["code"] for nation in board.nations}
    own_homes, rows = {row["id"] for row in board.own_homes()}, []
    for row in board.regions:
        # The other game counts a province with coast parts as coast here, but as land in regions.json.
        split = any(other["parent"] == row["code"] for other in board.regions) if row["type"] == "Land" else False
        place = pictures[row["code"]]
        rows.append(f'  {row["code"]}: {{ x: {place["x"]}, y: {place["y"]}, type: RegionType.{"Coast" if split else row["type"]}'
                    + (", isSupplyCentre: true" if row["centre"] else "")
                    + (f', homeNation: Nation.{codes[row["owner"]]}' if row["owner"] in codes else "")
                    + (f", homeNations: {_nation_list(board, row)}" if row["id"] in own_homes else "") + " },\n")
    kind = "Region & { homeNations?: Nation[] }" if own_homes else "Region"
    return (header + "import Nation from '../types/enums/nation';\nimport RegionType from '../types/enums/regionType';\n"
            f"import Region from '../types/region';\n\nconst regions: {{ [id: string]: {kind} }} = {{\n" + "".join(rows)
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
%s</Project>
"""

# Only for maps where the home centres are not simply the centres every country owns at the start.
HOME_CENTRES = """
// The countries that can build in these supply centres. In the others it is the country that has the centre at the start.
public static class HomeCentres
{
    private static readonly Dictionary<string, Nation[]> nations = new()
    {
%s    };

    public static bool Include(string centre, Nation? first, Nation nation)
        => nations.TryGetValue(centre, out var homes) ? homes.Contains(nation) : first == nation;
}
"""

HOME_TARGETS = """
  <!-- The game lets a country build in the supply centres it has at the start. On this map some centres are home
       centres for other countries, or for several. The server is therefore built with one condition changed: it asks
       the list HomeCentres in Enums/Nation.cs. The file of the game itself stays as it is. -->
  <ItemGroup>
    <Compile Remove="Adjudication/Validation/Validator.cs" />
  </ItemGroup>
  <Target Name="UseHomeCentres" BeforeTargets="CoreCompile">
    <PropertyGroup>
      <HomeCentresRule>$([System.IO.File]::ReadAllText('$(MSBuildProjectDirectory)/Adjudication/Validation/Validator.cs'))</HomeCentresRule>
      <HomeCentresOld>originalCentre.Owner == unit.Owner</HomeCentresOld>
      <HomeCentresNew>HomeCentres.Include(originalCentre.Location.RegionId, originalCentre.Owner, unit.Owner)</HomeCentresNew>
    </PropertyGroup>
    <Error Condition="!$(HomeCentresRule.Contains($(HomeCentresOld)))" Text="Adjudication/Validation/Validator.cs has changed, so the home centres of this map cannot be used. To play without them, delete everything about HomeCentres in server/Directory.Build.targets and the file client/vite.config.js." />
    <WriteLinesToFile File="$(IntermediateOutputPath)Validator.cs" Lines="$([MSBuild]::Escape($(HomeCentresRule.Replace($(HomeCentresOld), $(HomeCentresNew)))))" Overwrite="true" WriteOnlyWhenDifferent="true" />
    <ItemGroup>
      <Compile Include="$(IntermediateOutputPath)Validator.cs" />
      <FileWrites Include="$(IntermediateOutputPath)Validator.cs" />
    </ItemGroup>
  </Target>
"""

# Vite reads this file before the vite.config.ts of the game. Without «homeNations» in regions.ts, the page works as it
# always does, so the file can stay when somebody puts in another map.
VITE_CONFIG = """// The page of the game knows one home country for each supply centre: the one that has it at the start.
// Maps from https://envoyatlas.site can have others, or several. They stand as «homeNations» in src/data/regions.ts,
// and these three places are changed to use them while the page is built. The files of the game stay as they are.
import config from './vite.config.ts';

const places = {
  'src/components/user-interface/BuildOption.tsx': [
    'regions[location.region].homeNation',
    'homeOf(regions[location.region], owner)',
  ],
  'src/hooks/useOrderEntryReducer.tsx': [
    'regions[location.region].homeNation',
    'homeOf(regions[location.region], unit?.owner ?? player)',
  ],
  'src/hooks/useSelectLocation.tsx': [
    'regions[baseRegion]',
    '{ ...regions[baseRegion], homeNation: homeOf(regions[baseRegion], owner) }',
  ],
};

// The country itself if it is one of the home countries, and the first of them when no country is given.
const homeOf = `
const homeOf = ({ homeNation, homeNations = [homeNation] }, nation) =>
  homeNations.find((home) => home === (nation ?? home));
`;

const homeCentres = {
  name: 'envoyatlas-home-centres',
  enforce: 'pre',
  transform(code, id) {
    const file = Object.keys(places).find((name) => id.split('?')[0].endsWith(name));
    if (!file) return null;
    const [old, changed] = places[file];
    if (code.split(old).length !== 2) {
      this.error(`${file} has changed, so the home centres of this map cannot be used. To play without them, delete client/vite.config.js and everything about HomeCentres in server/Directory.Build.targets.`);
    }
    return { code: code.replace(old, changed) + homeOf, map: null };
  },
};

export default { ...config, plugins: [homeCentres, ...config.plugins] };
"""


def steps(board):
    """What to do with the download, one sentence or two for each step."""
    result = [
        gettext("Hent spillet fra siden på GitHub, og få det til å virke med sitt eget kart først. Veiledningen står på samme side."),
        gettext("Slett bildene i mappen client/src/assets/map i spillet. De hører til kartet som ligger der nå."),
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
        lines.append(gettext("Kartet er opprinnelig laget av %(creator)s.") % {"creator": one_line(creator)})
    lines += ["", gettext("SLIK GJØR DU"), ""]
    lines += [f"{number}. {step}" for number, step in enumerate(steps(board), 1)]
    lines += ["", GAME_URL, "", gettext("GODT Å VITE"), ""]
    lines += [f"- {note}" for note in board.notes + general_notes()]
    if board.own_homes():
        lines.append("- " + gettext("Regelen for hvem som kan bygge hvor, ligger i filene server/Directory.Build.targets og client/vite.config.js. Spillets egne filer blir ikke endret."))
    lines += ["- " + gettext("Spillets egne tester passer bare til standardkartet. Filen server/Directory.Build.targets slår dem av."),
              "- " + gettext("Vil du endre en farge, gjør du det i client/src/types/enums/nation.ts."),
              "- " + gettext("Stopp serveren og ta en kopi av filen 5dDiplomacy.db mellom rundene. I utgaven fra desember 2025 kan et parti bli umulig å åpne når en hær går i land med støtte mens noen angriper flåten dens."),
              "- " + gettext("Lar du andre spille på din utgave, må de kunne få koden til den, også med endringene dine. Det krever lisensen til spillet (AGPL), og veiledningen sier hvordan.")]
    lines += ["", gettext("OMRÅDER"), ""] + [f'{row["code"]:<6}{row["name"]}' for row in board.regions]
    if board.own_homes():
        lines += ["", gettext("HVEM KAN BYGGE HVOR"), "", gettext("I de andre forsyningssentrene kan bare landet som eier senteret ved start, bygge."), ""]
        lines += [f'{row["code"]:<6}{row["name"]}: {_builders(board, row)}' for row in board.own_homes()]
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
    names, own_homes = [nation["code"] for nation in board.nations], board.own_homes()
    home_centres = HOME_CENTRES % "".join(f'        ["{row["code"]}"] = {_nation_list(board, row)},\n' for row in own_homes) if own_homes else ""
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
        "server/Enums/Nation.cs": header + "namespace Enums;\n\npublic enum Nation\n{\n" + "".join(f"    {name},\n" for name in names) + "}\n" + home_centres,
        "server/Directory.Build.targets": BUILD_TARGETS % (HOME_TARGETS if own_homes else ""),
        "client/src/types/enums/nation.ts": header + NATION_TS % {
            "names": "".join(f"  {name} = '{name}',\n" for name in names),
            "colours": "".join("  [Nation.%s]: ['%s', '%s'],\n" % (nation["code"], *_shades(nation["color"])) for nation in board.nations)},
        "client/src/data/regions.ts": _regions_ts(board, pictures, header),
        **({"client/vite.config.js": VITE_CONFIG} if own_homes else {}),
        **{f"client/src/assets/map/{code}.svg": picture["svg"] for code, picture in pictures.items()},
    }


def game_zip(name, rules, setup, layout, geometry, *, creator=""):
    """The finished download as bytes."""
    board = game_board(name, rules, setup, layout)
    pictures, overview = game_pictures(board, layout, geometry)
    return zip_bytes(game_files(board, pictures, overview, creator=creator))


def zip_name(name):
    return f'{(slugify(name) or "map")[:60]}-5d-diplomacy.zip'
