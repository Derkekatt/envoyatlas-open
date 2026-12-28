"""Map pictures (PNG) for Discord (8 December 2026).

Discord cannot show the site's SVG map, so the bot sends a picture. It is
drawn from the same data as the game screen (``screen_data``): region
colours, supply centres, names, units with the site's shield and boat, and
orders with their outcome. Nothing secret is drawn unless ``nation`` is given:
then that country's own saved orders are shown (only to its player).

Drawing happens at twice the size and is scaled down, which smooths edges.
The font is DejaVu Sans (home/fonts, free licence), so names keep æ, ø and å.
"""
import io
import math
import re
from pathlib import Path

from django.utils.translation import gettext

FONTS = Path(__file__).resolve().parent / "fonts"
LONG_SIDE = 1600
SUPERSAMPLE = 2
HEADER = 54
FOOTER = 46
INK = (27, 42, 48)
FAILED = (200, 40, 40)
# The site's symbols (play-screen.js), 18 units across.
FLEET = [[(-9, 3), (9, 3), (5, 8), (-5, 8)], [(0, -9), (0, 2), (-8, 1)], [(2, -7), (8, 1), (2, 1)]]
DISLODGED_OFFSET = (15, 11)
_NUMBER = re.compile(r"[-+]?\d*\.?\d+(?:[eE][-+]?\d+)?")


def _clamp(value, low, high):
    return max(low, min(high, value))


def _font(size, bold=False):
    from PIL import ImageFont
    return ImageFont.truetype(str(FONTS / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")), max(6, int(size)))


def _colour(value, default=(200, 200, 200)):
    if not isinstance(value, str) or not value.startswith("#"):
        return default
    value = value[1:]
    if len(value) == 3:
        value = "".join(ch * 2 for ch in value)
    try:
        return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return default


def _rings(path):
    """Polygons of an SVG path with only M, L and Z (as the maps use)."""
    rings, current = [], []
    for command, numbers in re.findall(r"([MLZmlz])([^MLZmlz]*)", path or ""):
        values = [float(value) for value in _NUMBER.findall(numbers)]
        if command in "Mm":
            if len(current) > 2:
                rings.append(current)
            current = []
        if command in "MmLl":
            current.extend(zip(values[0::2], values[1::2]))
        if command in "Zz":
            if len(current) > 2:
                rings.append(current)
            current = []
    if len(current) > 2:
        rings.append(current)
    return rings


def _draw_water(canvas, regions):
    """Water inside amphibious regions, even–odd like the SVG (islands stay land)."""
    from PIL import Image, ImageChops, ImageDraw
    for region in regions:
        for path in region.get("water") or []:
            mask = Image.new("1", canvas.image.size, 0)
            for ring in _rings(path):
                layer = Image.new("1", canvas.image.size, 0)
                ImageDraw.Draw(layer).polygon([canvas.point(x, y) for x, y in ring], fill=1)
                mask = ImageChops.logical_xor(mask, layer)
            canvas.image.paste((167, 213, 234), mask=mask)


def _segments(path):
    segments = []
    for ring in re.split(r"(?=M)", path or ""):
        points = [tuple(map(float, pair)) for pair in zip(*[iter(_NUMBER.findall(ring))] * 2)]
        segments.extend(zip(points, points[1:]))
    return segments


def _army(size):
    """The shield, with its curved bottom as short straight pieces."""
    points = [(-7, -8), (7, -8), (7, 1)]
    for start, control, end in (((7, 1), (6, 6), (0, 9)), ((0, 9), (-6, 6), (-7, 1))):
        for step in range(1, 7):
            t = step / 6
            points.append(((1 - t) ** 2 * start[0] + 2 * (1 - t) * t * control[0] + t * t * end[0],
                           (1 - t) ** 2 * start[1] + 2 * (1 - t) * t * control[1] + t * t * end[1]))
    return [[(x * size, y * size) for x, y in points]]


def _area(ring):
    xs, ys = [p[0] for p in ring], [p[1] for p in ring]
    return (max(xs) - min(xs)) * (max(ys) - min(ys))


def _shorten(start, end, amount):
    dx, dy = end[0] - start[0], end[1] - start[1]
    length = math.hypot(dx, dy) or 1
    return (end[0] - dx / length * amount, end[1] - dy / length * amount)


class _Canvas:
    def __init__(self, data, scale):
        from PIL import Image, ImageDraw
        self.scale = scale
        self.map = data["map"]
        width, height = round(self.map["width"] * scale), round(self.map["height"] * scale)
        self.top = HEADER * SUPERSAMPLE
        self.image = Image.new("RGB", (width, height + self.top + FOOTER * SUPERSAMPLE), (238, 243, 245))
        self.draw = ImageDraw.Draw(self.image)
        # Symbol sizes follow the game screen's limits (map-labels.js) in
        # picture pixels, a little larger at the low end so they read well
        # in a Discord preview.
        sizes, pixels = self.map.get("symbol_sizes") or {}, scale / SUPERSAMPLE
        self.unit = _clamp((sizes.get("unit") or 17) * pixels, 30, 44) / 23 * SUPERSAMPLE
        self.sc = _clamp((sizes.get("sc") or 7) * pixels, 15, 20) / 2 * SUPERSAMPLE
        self.pixels = pixels

    def point(self, x, y):
        return (x * self.scale, y * self.scale + self.top)

    def line(self, start, end, colour, width, dash=None):
        if not dash:
            self.draw.line([start, end], fill=colour, width=max(1, round(width)))
            return
        length = math.hypot(end[0] - start[0], end[1] - start[1])
        steps = max(1, int(length / (dash * 2)))
        for index in range(steps):
            a, b = index / steps, (index + .5) / steps
            self.draw.line([(start[0] + (end[0] - start[0]) * a, start[1] + (end[1] - start[1]) * a),
                            (start[0] + (end[0] - start[0]) * b, start[1] + (end[1] - start[1]) * b)],
                           fill=colour, width=max(1, round(width)))

    def arrow(self, start, end, colour, width, *, failed=False):
        head = width * 3.2
        tip = _shorten(start, end, self.unit * 6)
        base = _shorten(start, tip, head)
        self.line(start, base, INK, width + 3 * SUPERSAMPLE)
        self.line(start, base, colour, width)
        angle = math.atan2(tip[1] - start[1], tip[0] - start[0])
        left = (base[0] + math.cos(angle + math.pi / 2) * head * .6, base[1] + math.sin(angle + math.pi / 2) * head * .6)
        right = (base[0] + math.cos(angle - math.pi / 2) * head * .6, base[1] + math.sin(angle - math.pi / 2) * head * .6)
        self.draw.polygon([tip, left, right], fill=colour, outline=INK)
        if failed:
            self.cross(((start[0] + tip[0]) / 2, (start[1] + tip[1]) / 2))

    def cross(self, centre):
        size = self.unit * 5
        for a, b in (((-1, -1), (1, 1)), ((1, -1), (-1, 1))):
            ends = [(centre[0] + a[0] * size, centre[1] + a[1] * size), (centre[0] + b[0] * size, centre[1] + b[1] * size)]
            self.draw.line(ends, fill=(255, 255, 255), width=round(self.unit * 3.4))
            self.draw.line(ends, fill=FAILED, width=round(self.unit * 2.2))

    def text(self, centre, text, size, *, bold=True, fill=INK, halo=(255, 255, 255), rotation=0):
        from PIL import Image, ImageDraw
        font, stroke = _font(size, bold), max(1, round(size / 7))
        if not rotation:
            self.draw.text(centre, text, font=font, fill=fill, anchor="mm", stroke_width=stroke, stroke_fill=halo)
            return
        # A turned name is drawn on its own layer and pasted in place.
        left, top, right, bottom = self.draw.textbbox((0, 0), text, font=font, anchor="mm", stroke_width=stroke)
        layer = Image.new("RGBA", (int(right - left) + 4, int(bottom - top) + 4), (0, 0, 0, 0))
        ImageDraw.Draw(layer).text((layer.width / 2, layer.height / 2), text, font=font, fill=fill, anchor="mm",
                                   stroke_width=stroke, stroke_fill=halo)
        layer = layer.rotate(-rotation, expand=True, resample=Image.BICUBIC)
        self.image.paste(layer, (round(centre[0] - layer.width / 2), round(centre[1] - layer.height / 2)), layer)

    def symbol(self, centre, kind, colour, *, dislodged=False):
        x, y = centre
        if dislodged:
            x, y = x + DISLODGED_OFFSET[0] * self.unit, y + DISLODGED_OFFSET[1] * self.unit
        shapes = _army(self.unit) if kind == "Army" else [[(px * self.unit, py * self.unit) for px, py in ring] for ring in FLEET]
        rings = [[(x + px, y + py) for px, py in ring] for ring in shapes]
        # A white rim first, so a unit shows on its own country's colour.
        for ring in rings:
            self.draw.line(ring + ring[:1], fill=(255, 255, 255), width=max(2, round(self.unit * 3.6)), joint="curve")
        for ring in rings:
            self.draw.polygon(ring, fill=colour)
            self.draw.line(ring + ring[:1], fill=INK, width=max(1, round(self.unit * 1.3)), joint="curve")
        if kind == "Army":
            for a, b in (((-3, -3), (3, 3)), ((3, -3), (-3, 3))):
                self.draw.line([(x + a[0] * self.unit, y + a[1] * self.unit), (x + b[0] * self.unit, y + b[1] * self.unit)],
                               fill=(255, 255, 255), width=max(1, round(self.unit * 1.6)))
        if dislodged:
            radius = self.unit * 12
            for index in range(12):
                start = index * 30
                self.draw.arc([x - radius, y - radius, x + radius, y + radius], start, start + 16, fill=FAILED, width=max(1, round(self.unit * 1.8)))
        return (x, y)


def _order_points(data, canvas):
    """Where each order's places are on the picture."""
    locations = {item["id"]: item for item in data.get("locations", [])}
    history = data.get("history_view") or {}
    units = history.get("before_units") if history.get("stage") == "orders" and history.get("before_units") else data.get("units", [])
    at = {unit["location"]: canvas.point(unit["x"], unit["y"]) for unit in units if not unit.get("dislodged") or data["phase"]["type"] == "Retreat"}

    def place(location):
        if location in at:
            return at[location]
        item = locations.get(location) or locations.get(str(location).split("/")[0])
        return canvas.point(item["x"], item["y"]) if item else None
    return place


def _draw_orders(canvas, data, colours):
    place = _order_points(data, canvas)
    width = canvas.unit * 2.8
    for row in data.get("orders", []):
        order = row.get("order") or {}
        kind, colour = order.get("kind"), colours.get(row.get("nation_id"), (90, 90, 90))
        failed = row.get("succeeded") is False
        source = place(order.get("from"))
        if source is None:
            continue
        if kind in {"move", "retreat", "move_via_convoy"}:
            target = place(order.get("to"))
            if target:
                canvas.arrow(source, target, colour, width, failed=failed)
        elif kind in {"support_move", "convoy"}:
            helped, target = place(order.get("supported_from")), place(order.get("to"))
            if helped and target:
                middle = ((helped[0] + target[0]) / 2, (helped[1] + target[1]) / 2)
                dash = canvas.unit * (3 if kind == "support_move" else 1.4)
                canvas.line(source, middle, INK, width + 2 * SUPERSAMPLE, dash)
                canvas.line(source, middle, colour, width, dash)
                r = canvas.unit * 3
                canvas.draw.ellipse([middle[0] - r, middle[1] - r, middle[0] + r, middle[1] + r], outline=colour, width=round(width * .7))
                if failed:
                    canvas.cross(((source[0] + middle[0]) / 2, (source[1] + middle[1]) / 2))
        elif kind == "support_hold":
            target = place(order.get("target"))
            if target:
                end = _shorten(source, target, canvas.unit * 12)
                canvas.line(source, end, INK, width + 2 * SUPERSAMPLE, canvas.unit * 3)
                canvas.line(source, end, colour, width, canvas.unit * 3)
                if failed:
                    canvas.cross(((source[0] + end[0]) / 2, (source[1] + end[1]) / 2))
        elif kind == "hold":
            r = canvas.unit * 13
            canvas.draw.ellipse([source[0] - r, source[1] - r, source[0] + r, source[1] + r], outline=colour, width=round(width * .8))
        elif kind == "disband":
            canvas.cross(source)
        elif kind == "build":
            r = canvas.unit * 13
            canvas.draw.ellipse([source[0] - r, source[1] - r, source[0] + r, source[1] + r], outline=colour, width=round(width))
            canvas.symbol(source, order.get("unit_type") or "Army", colour)


def render_data(data, *, title="", subtitle="", long_side=LONG_SIDE, orders=True):
    """A PNG of one screen state (``screen_data`` without ``compact``)."""
    from PIL import Image
    geometry = data["map"]
    scale = long_side / max(geometry["width"], geometry["height"]) * SUPERSAMPLE
    canvas = _Canvas(data, scale)
    regions = sorted(geometry["regions"], key=lambda region: -max((_area(ring) for ring in _rings(region.get("path"))), default=0))
    for region in regions:
        fill = _colour(region.get("fill"), (215, 205, 175))
        for ring in _rings(region.get("path")):
            canvas.draw.polygon([canvas.point(x, y) for x, y in ring], fill=fill)
    _draw_water(canvas, geometry["regions"])
    border = max(1, round(SUPERSAMPLE * 1.1))
    for start, end in _segments(geometry.get("border_path")):
        canvas.draw.line([canvas.point(*start), canvas.point(*end)], fill=(70, 86, 94), width=border)
    for region in geometry["regions"]:
        for canal in region.get("canals") or []:
            for start, end in _segments(canal if isinstance(canal, str) else canal.get("path", "")):
                canvas.draw.line([canvas.point(*start), canvas.point(*end)], fill=(64, 130, 190), width=border * 3)
    for region in geometry["regions"]:
        lines = region.get("label_lines") or [{"text": region.get("name", ""), "dy": 0}]
        natural = region.get("label_font_size") or 12
        size = _clamp(natural * canvas.pixels, 10, 20) * SUPERSAMPLE
        stretch = size / (natural * canvas.scale)
        rotation = region.get("label_rotation") or 0
        for line in lines:
            # Short forms ("Ber…") read as the usual map abbreviations ("Ber").
            words = line.get("text", "")
            if region.get("label_abbreviated"):
                words = words.rstrip("…")
            x, y = canvas.point(region.get("label_x", 0), region.get("label_y", 0))
            canvas.text((x, y + line.get("dy", 0) * canvas.scale * stretch), words, size, rotation=rotation)
    for region in geometry["regions"]:
        if region.get("supply_center"):
            x, y = canvas.point(region["sc_x"], region["sc_y"])
            # The site's mark: a white ring with the owner's colour inside.
            r, inner = canvas.sc, canvas.sc * 9.2 / 12
            canvas.draw.ellipse([x - r, y - r, x + r, y + r], fill=(255, 255, 255), outline=(90, 100, 96), width=SUPERSAMPLE)
            canvas.draw.ellipse([x - inner, y - inner, x + inner, y + inner], fill=_colour(region.get("sc_color"), (255, 255, 255)))
    colours = {}
    for nation in data.get("setup_nations", []):
        colours[nation["id"]] = _colour(nation.get("color"))
    history = data.get("history_view") or {}
    units = history.get("before_units") if history.get("stage") == "orders" and history.get("before_units") else data.get("units", [])
    for unit in units:
        colours.setdefault(unit["nation"], _colour(unit.get("color")))
        canvas.symbol(canvas.point(unit["x"], unit["y"]), unit["type"], _colour(unit.get("color")),
                      dislodged=bool(unit.get("dislodged")) and history.get("stage") != "orders")
    if orders:
        _draw_orders(canvas, data, colours)
    # Title band and the supply centre count.
    canvas.draw.rectangle([0, 0, canvas.image.width, canvas.top], fill=(16, 52, 66))
    canvas.draw.text((14 * SUPERSAMPLE, canvas.top / 2), title, font=_font(20 * SUPERSAMPLE, True), fill=(255, 255, 255), anchor="lm")
    if subtitle:
        canvas.draw.text((canvas.image.width - 14 * SUPERSAMPLE, canvas.top / 2), subtitle, font=_font(16 * SUPERSAMPLE), fill=(220, 236, 240), anchor="rm")
    bottom = canvas.image.height - FOOTER * SUPERSAMPLE
    canvas.draw.rectangle([0, bottom, canvas.image.width, canvas.image.height], fill=(255, 255, 255))
    x = 14 * SUPERSAMPLE
    font = _font(15 * SUPERSAMPLE, True)
    for row in data.get("sc_counts", []):
        label = f"{row['name']} {row['count']}"
        box = 14 * SUPERSAMPLE
        centre = bottom + FOOTER * SUPERSAMPLE / 2
        canvas.draw.rounded_rectangle([x, centre - box / 2, x + box, centre + box / 2], radius=3 * SUPERSAMPLE, fill=_colour(row["color"]), outline=INK)
        x += box + 6 * SUPERSAMPLE
        canvas.draw.text((x, centre), label, font=font, fill=INK, anchor="lm")
        x += canvas.draw.textlength(label, font=font) + 22 * SUPERSAMPLE
        if x > canvas.image.width - 120 * SUPERSAMPLE:
            break
    final = canvas.image.resize((canvas.image.width // SUPERSAMPLE, canvas.image.height // SUPERSAMPLE), Image.LANCZOS)
    output = io.BytesIO()
    final.save(output, format="PNG", optimize=True)
    return output.getvalue()


def sc_counts(party, position=None):
    position = position if position is not None else party.position_data
    counts = {}
    for owner in (position.get("supply_centers") or {}).values():
        counts[owner] = counts.get(owner, 0) + 1
    rows = [{"name": nation["name"], "color": nation.get("color", "#999"), "count": counts.get(nation["id"], 0)}
            for nation in party.setup_snapshot.get("nations", [])]
    return sorted(rows, key=lambda row: (-row["count"], row["name"]))


def render(party, *, record=None, stage="after", nation=None, long_side=LONG_SIDE):
    """The party now (or one stage of a processed phase) as PNG bytes."""
    from .play_screen import phase_label, screen_data
    from .display_time import display_phase
    data = screen_data(party, nation, record=record, stage=stage)
    data["setup_nations"] = party.setup_snapshot.get("nations", [])
    position = (record.after if stage == "after" else record.before) if record is not None else party.position_data
    data["sc_counts"] = sc_counts(party, position)
    if record is not None:
        label = phase_label(display_phase(party, record.before.get("phase", {})))
        subtitle = label + " · " + (gettext('Ordre og utfall') if stage == "orders" else gettext('Etter') if stage == "after" else gettext('Før'))
    else:
        subtitle = data["phase"]["label"] if party.status == "running" else ""
    # Orders show on the "orders and outcomes" picture, and on a player's own
    # map of the current phase (only that country's saved orders).
    orders = stage == "orders" if record is not None else bool(nation)
    return render_data(data, title=party.name, subtitle=subtitle, long_side=long_side, orders=orders)
