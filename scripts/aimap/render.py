"""A check picture of the finished map and setup, drawn from the workshop's own geometry.

Nation colours on their territory, neutral land and sea in the site's light
theme, a ring for every supply centre and A/F for every starting unit. It is
a picture for checking (small enough for an AI to look at), not the site's
own drawing.
"""
from PIL import Image, ImageDraw, ImageFont

from .balance import THEME


def _rgb(colour):
    return tuple(int(colour[i:i + 2], 16) for i in (1, 3, 5))


def _font(size):
    for name in ("arialbd.ttf", "arial.ttf", "DejaVuSans-Bold.ttf", "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default()


def _anchor(shape):
    from shapely.ops import polylabel
    if shape.geom_type == "MultiPolygon":
        shape = max(shape.geoms, key=lambda part: part.area)
    try:
        point = polylabel(shape, tolerance=1.0)
    except Exception:  # noqa: BLE001 - odd shapes fall back to a point inside
        point = shape.representative_point()
    return point.x, point.y


def render_setup(board, setup_data, path, *, max_side=1800, codes=None):
    from home.map_symbols import geometry_analysis, render_geometry
    analysis = geometry_analysis(render_geometry(board))
    regions = {region["id"]: region for region in board.map_data["regions"]}
    shapes = {region_id: shape for region_id, shape in analysis.shapes.items() if not shape.is_empty}
    right = max(shape.bounds[2] for shape in shapes.values())
    bottom = max(shape.bounds[3] for shape in shapes.values())
    scale = min(1.0, max_side / max(right, bottom))
    size = (int(right * scale) + 2, int(bottom * scale) + 2)
    picture = Image.new("RGB", size, (255, 255, 255))
    draw = ImageDraw.Draw(picture)
    nations = {nation["id"]: nation for nation in (setup_data or {}).get("nations", [])}
    owner = (setup_data or {}).get("territories", {})

    def rings(shape):
        parts = shape.geoms if shape.geom_type == "MultiPolygon" else [shape]
        for part in parts:
            yield [(x * scale, y * scale) for x, y in part.exterior.coords], \
                [[(x * scale, y * scale) for x, y in ring.coords] for ring in part.interiors]

    for region_id, shape in shapes.items():
        region = regions.get(region_id, {})
        terrain = region.get("terrain")
        if terrain == "sea":
            colour = _rgb(THEME["sea (light)"])
        elif terrain == "blocked":
            colour = (155, 155, 155)
        elif owner.get(region_id) in nations:
            colour = _rgb(nations[owner[region_id]]["color"])
        else:
            colour = _rgb(THEME["land (light)"])
        for outer, holes in rings(shape):
            draw.polygon(outer, fill=colour)
            for hole in holes:
                draw.polygon(hole, fill=(255, 255, 255))
    for shape in shapes.values():
        for outer, holes in rings(shape):
            draw.line(outer + outer[:1], fill=(40, 40, 40), width=1)
    font, small = _font(13), _font(10)
    units = {unit["region"].split("/")[0]: unit for unit in (setup_data or {}).get("units", [])}
    for region_id, shape in shapes.items():
        region = regions.get(region_id, {})
        x, y = (value * scale for value in _anchor(shape))
        label = (codes or {}).get(region_id) or region.get("name", "")
        if region.get("terrain") == "blocked":
            label = region.get("name", "")
        box = draw.textbbox((0, 0), label, font=small)
        draw.text((x - (box[2] - box[0]) / 2, y - 18), label, fill=(20, 20, 60), font=small)
        if region.get("supply_center"):
            draw.ellipse((x - 4, y + 9, x + 4, y + 17), outline=(0, 0, 0), width=2,
                         fill=_rgb(nations[setup_data["supply_centers"][region_id]]["color"])
                         if setup_data and setup_data.get("supply_centers", {}).get(region_id) in nations else (255, 255, 255))
        unit = units.get(region_id)
        if unit:
            colour = _rgb(nations[unit["nation"]]["color"]) if unit["nation"] in nations else (0, 0, 0)
            draw.ellipse((x - 8, y - 8, x + 8, y + 8), fill=colour, outline=(0, 0, 0), width=2)
            letter = "A" if unit["type"] == "Army" else "F"
            box = draw.textbbox((0, 0), letter, font=font)
            draw.text((x - (box[2] - box[0]) / 2, y - (box[3] - box[1]) / 2 - 2), letter, fill=(255, 255, 255), font=font)
    picture.save(path)
    return path
