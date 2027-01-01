"""The symbols of an army (a shield) and a fleet (a sailing boat), 1 January 2027.

The same two symbols stand on every map: the game, the spectators, the lobby,
the editors and the Discord pictures. A white rim makes a unit show on its own
country's colour. Where a player's drawn troops are shown (home/cosmetics.py),
they take the symbol's place.

The browser draws the same shapes: window.mapSymbols.unit in map-labels.js.
"""
import re

from django.utils.html import format_html

# In symbol units, centred on 0,0. With its rim a symbol is SPAN units across.
SPAN = 23
SHAPES = {"Army": "M -7 -8 L 7 -8 L 7 1 Q 6 6 0 9 Q -6 6 -7 1 Z",
          "Fleet": "M -9 3 L 9 3 L 5 8 L -5 8 Z M 0 -9 L 0 2 L -8 1 Z M 2 -7 L 8 1 L 2 1 Z"}
ARMY_MARK = "M -3 -3 L 3 3 M 3 -3 L -3 3"
NO_COUNTRY = "#698d78"
# On a colour brighter than this the cross on the shield is dark, not white.
LIGHT = .45


def is_light(colour):
    """True when a white cross would be hard to see on ``colour`` (#rgb or #rrggbb)."""
    value = str(colour or "").lstrip("#")
    if len(value) == 3:
        value = "".join(character * 2 for character in value)
    try:
        levels = [int(value[index:index + 2], 16) / 255 for index in (0, 2, 4)]
    except ValueError:
        return False
    red, green, blue = (level / 12.92 if level <= .04045 else ((level + .055) / 1.055) ** 2.4 for level in levels)
    return .2126 * red + .7152 * green + .0722 * blue > LIGHT


def unit_symbol(unit_type, colour=NO_COUNTRY):
    """The symbol as SVG (``{% unit_symbol %}`` in a template)."""
    kind, colour = "Fleet" if unit_type == "Fleet" else "Army", colour or NO_COUNTRY
    mark = format_html('<path class="map-unit-mark" d="{}"/>', ARMY_MARK) if kind == "Army" else ""
    return format_html('<g class="map-unit-symbol{}" data-unit-type="{}"><path class="map-unit-rim" d="{}"/>'
                       '<path class="map-unit-body" d="{}" fill="{}"/>{}</g>',
                       " is-light" if is_light(colour) else "", kind, SHAPES[kind], SHAPES[kind], colour, mark)


def polygons(unit_type, steps=6):
    """The symbol as rings of points for a drawing program, a curve as ``steps`` straight pieces."""
    rings = []
    for command, numbers in re.findall(r"([MLQ])([^MLQZ]*)", SHAPES["Fleet" if unit_type == "Fleet" else "Army"]):
        values = [float(number) for number in numbers.split()]
        if command == "M":
            rings.append([tuple(values)])
        elif command == "L":
            rings[-1].append(tuple(values))
        else:
            start, control, end = rings[-1][-1], values[:2], values[2:]
            for step in range(1, steps + 1):
                t = step / steps
                rings[-1].append(tuple((1 - t) ** 2 * start[axis] + 2 * (1 - t) * t * control[axis] + t * t * end[axis] for axis in (0, 1)))
    return rings
