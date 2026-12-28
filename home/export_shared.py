"""What the exports to other games have in common (28 December 2026).

«Bruk i 5D Diplomacy» (export_5d.py) and «Bruk i DiplomacyGM»
(export_diplomacygm.py) both write a map and its starting setup in the format of
a program made by others. Here are the parts that do not depend on which one:
short codes for the regions, names in plain letters, who may move where, the
outlines in the pixels of a picture, and the ZIP.
"""
from collections import Counter
from io import BytesIO
import math
import re
import unicodedata
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

import numpy
import shapely
from django.utils import timezone
from django.utils.translation import gettext
from shapely.geometry import MultiPolygon

SMALL_WORDS = {"of", "the", "and", "de", "du", "la", "le", "av", "og", "i"}
WATER_WORDS = {"sea", "ocean", "gulf", "bay", "channel", "strait", "straits", "sound", "mare", "oceanus",
               "hav", "havet", "sjo", "sjoen", "bukt", "bukta", "kanal", "kanalen", "sund", "sundet", "stredet"}
COMPASS = {"N": r"\bn\b|\bnc\b|nor[dt]", "S": r"\bs\b|\bsc\b|sou?th|\bsud|\bsor|\bsyd",
           "E": r"\be\b|\bec\b|\beast|\bost", "W": r"\bw\b|\bwc\b|west|\bvest"}
DIRECTIONS = {"N": (0, -1), "S": (0, 1), "E": (1, 0), "W": (-1, 0)}
# Players of the classic board know these by heart, and the rules below would find others: «Nor» and «NOR».
USUAL_CODES = {"norway": "Nwy", "liverpool": "Lvp", "livonia": "Lvn", "st petersburg": "Stp", "saint petersburg": "Stp", "north sea": "NTH",
               "norwegian sea": "NWG", "helgoland bight": "HEL", "heligoland bight": "HEL", "tyrrhenian sea": "TYS",
               "western mediterranean": "WES", "eastern mediterranean": "EAS"}
_LETTERS = str.maketrans({"ø": "o", "Ø": "O", "æ": "ae", "Æ": "Ae", "œ": "oe", "Œ": "Oe", "ß": "ss", "ł": "l", "Ł": "L",
                          "đ": "d", "Đ": "D", "ð": "d", "Ð": "D", "þ": "th", "Þ": "Th", "ı": "i"})
_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"
SHOWN_NAMES = 12


# Names and codes -----------------------------------------------------------

def plain_letters(text):
    """«Østersjøen» → «Ostersjoen»: only the letters every keyboard has."""
    text = unicodedata.normalize("NFKD", str(text or "").translate(_LETTERS))
    return text.encode("ascii", "ignore").decode()


def one_line(text, limit=100):
    """User text for a comment or a title: never a line break, a brace, or an invisible character no SVG can hold."""
    return re.sub(r"[{}\x00-\x1f\x7f-\x9f\ufffe\uffff]", "", " ".join(str(text or "").split()))[:limit].strip()


def _code_options(name, sea):
    """Codes for one name, the most natural first: «NAO», «NGr», «Par», «IO2»."""
    every = re.findall(r"[A-Za-z0-9]+", re.sub(r"['’`]", "", plain_letters(name)))
    words = [word for word in every if word[0].isalpha()]
    strong = [word for word in words if word.lower() not in SMALL_WORDS] or words
    named = [word for word in strong if not sea or word.lower() not in WATER_WORDS] or strong

    def shaped(code):
        return code.upper() if sea else code[0].upper() + code[1:]

    full = " ".join(every).lower()
    usual = USUAL_CODES.get(full) or USUAL_CODES.get(full.removesuffix(" sea"), "")
    if usual and usual.isupper() == sea:
        yield usual
    if named:
        number = every[-1] if every[-1].isdigit() else ""
        if len(number) in (1, 2) and len(named[0]) >= 3 - len(number):
            yield shaped(named[0][:3 - len(number)].lower() + number)
        if sea and len(strong) > 2:
            yield shaped(strong[0][0] + strong[1][0] + strong[2][0])
        if len(named) > 1 and len(named[1]) > 1:
            yield shaped(named[0][0] + named[1][0].upper() + named[1][1].lower())
            yield shaped(named[0][0] + named[1][:2].lower())
        if len(named[0]) > 2:
            yield shaped(named[0][:3].lower())
        letters = "".join(named).lower()
        for second in range(1, len(letters)):
            # Consonants say more: «Wex» for Wessex before «Wee».
            for third in sorted(letters[second + 1:], key="aeiouy".__contains__):
                yield shaped(letters[0] + letters[second] + third)
    first = named[0][0] if named else "R"
    for number in range(1, len(_DIGITS) ** 2):
        yield shaped(first + _DIGITS[number // len(_DIGITS)] + _DIGITS[number % len(_DIGITS)])


def region_codes(regions, reserved=(), spelled=()):
    """{region id: code} for ``(id, name, is sea)``, in the same way every time.

    No code is one of ``reserved``, or has the letters of one of ``spelled`` with other capitals.
    """
    exact = {code.casefold(): code for code in spelled}

    def options(name, sea):
        return (option for option in _code_options(name, sea) if exact.get(option.casefold(), option) == option)

    first = {region_id: next(options(name, sea)).casefold() for region_id, name, sea in regions}
    wanted = Counter(first.values())
    taken, codes = set(reserved), {}
    # A region that nobody competes with keeps its natural code.
    for region_id, name, sea in sorted(regions, key=lambda region: wanted[first[region[0]]] > 1):
        code = next(option for option in options(name, sea) if option.casefold() not in taken)
        taken.add(code.casefold())
        codes[region_id] = code
    return codes


def coast_letters(coasts, names, points, centre):
    """One letter for each coast: from its name, else from where it lies."""
    letters, free = {}, list("NSEWCABDFGHIJKLMOPQRTUVXYZ")
    for coast in coasts:
        name = plain_letters(names.get(coast)).lower()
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


def shown_names(names):
    """A list for a sentence, cut when a map has very many."""
    names = [name for name in names if name]
    shown = ", ".join(names[:SHOWN_NAMES])
    if len(names) > SHOWN_NAMES:
        shown = gettext("%(names)s og %(count)s til") % {"names": shown, "count": len(names) - SHOWN_NAMES}
    return shown


# Rules ---------------------------------------------------------------------

def map_links(rules):
    """The connections for armies and for fleets, as sets of two places («region» or «region/coast»)."""
    found = {"army": set(), "fleet": set()}
    for link in rules["connections"]:
        for mode in link["modes"]:
            found[mode].add(frozenset((link["from"], link["to"])))
    return found["army"], found["fleet"]


def start_units(rules, setup):
    """The setup's units, or the site's own default when the players choose them."""
    if setup.get("units"):
        return setup["units"]
    from .party_rules import inherited_start_configuration
    return [{"region": region_id, "nation": nation, "type": "Army"}
            for nation, item in inherited_start_configuration(rules, setup).items() for region_id in item["allowed"]]


# Outlines ------------------------------------------------------------------

def polygons(shape):
    """Every polygon in a shape. Cutting one shape with another can also leave loose lines and points."""
    return [part for part in shapely.get_parts(shapely.get_parts(shape)).tolist()
            if part.geom_type == "Polygon" and not part.is_empty] if shape is not None else []


def only_area(shape):
    """The shape without loose lines and points, which later cuts do not accept."""
    return MultiPolygon(polygons(shape))


def short_number(value):
    text = f"{value:.1f}"
    return text[:-2] if text.endswith(".0") else text


def region_shapes(geometry, region_ids, moved, detail):
    """{region id: outline} where ``moved`` turns points of the map into pixels of the picture.

    Neighbours share their borders, so they are simplified together.
    """
    from .heavy_maps import heavy_map
    from .map_symbols import geometry_analysis
    with heavy_map(geometry):
        outlines = geometry_analysis(geometry).shapes
        found = [region_id for region_id in region_ids if region_id in outlines]
        simple = shapely.coverage_simplify(shapely.transform(
            numpy.array([outlines[region_id] for region_id in found], dtype=object), moved), detail)
    return dict(zip(found, simple))


def inner_water(region, shape, moved, width):
    """The canals and the water inside one land region, as an area of the picture."""
    from .map_layout import shore_lines
    from .water_areas import parse_water_path
    return only_area(shapely.union_all(
        [shapely.transform(parse_water_path(path), moved) for path in region.get("water", [])] +
        [shapely.transform(shore_lines(path), moved).buffer(width / 2) for path in region.get("canals", [])]).intersection(shape))


def centre_point(shape, wanted, units, radius, unit):
    """The place of a supply centre, beside the units rather than under them."""
    from .map_display_layout import supply_centre_point
    circles = tuple((x, y, unit / 2 + 1) for x, y in units)
    if shape.is_empty or all(math.hypot(wanted[0] - x, wanted[1] - y) >= room + radius for x, y, room in circles):
        return wanted
    # Not the cached function: these shapes are only needed once.
    return supply_centre_point.__wrapped__(shape, wanted, circles, radius)


# Files ---------------------------------------------------------------------

def zip_bytes(files):
    """``{path: text}`` as a ZIP that every program can read."""
    data, now = BytesIO(), timezone.localtime().timetuple()[:6]
    with ZipFile(data, "w") as archive:
        for path, text in files.items():
            member = ZipInfo(path, now)
            member.external_attr = 0o644 << 16  # readable for every user on Linux
            archive.writestr(member, text, ZIP_DEFLATED)
    return data.getvalue()
