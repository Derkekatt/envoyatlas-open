"""Make the Krita drawing templates for cosmetic art (OpenRaster, .ora).

One template per kind of art. The sizes, zones and layer names here are the
contract with the website: an uploaded file must have the same canvas size and
a layer or group with the given name ("ramme", "merke", "mønster", and
"landfarge" with "faste farger" for units and supply centre markers). Every
other layer (the guide, the sample picture and the background) is ignored on
upload. See docs/cosmetic_art_templates.md.

    python scripts/art/make_cosmetic_templates.py <output folder>

OpenRaster is a ZIP file: ``mimetype`` (stored first, uncompressed),
``stack.xml`` (the layer tree, topmost first), one PNG per layer in ``data/``,
``mergedimage.png`` and ``Thumbnails/thumbnail.png``. Krita opens and saves it
with layers, groups, names, opacity and visibility.
"""
import argparse
import io
import math
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.sax.saxutils import quoteattr

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from home.unit_symbols import polygons  # noqa: E402 - the symbols on the map, in map units

# Shared with the website (home/cosmetic_art.py will use the same numbers).
FRAME_SIZE = 512            # the frame canvas; the profile picture is the circle below
FRAME_PICTURE_RADIUS = 192  # the edge of the profile picture (diameter 384 = 75 % of the canvas)
FRAME_CLEAR_RADIUS = 168    # nothing inside this circle: the face
FRAME_RING_RADIUS = 224     # the ring lies between the clear circle and this one
TAG_SIZE = 128              # the tag icon, shown at about 16 px before the tag text
TAG_MARGIN = 8
PATTERN_SIZE = 256          # one seamless tile
UNIT_SIZE = 256             # one unit: the army left, the fleet right
UNIT_DRAW_RADIUS = 114      # the unit itself: today's symbols reach this far
UNIT_LIMIT_RADIUS = 123     # the selection ring around the unit (halo 11.5 map units)
CENTRE_SIZE = 256           # a supply centre marker; the square is 32 map units
CENTRE_RING_RADIUS = 96     # today's ring (12 map units)
CENTRE_DOT_RADIUS = 74      # today's dot in the owner's colour (9.2 map units)
CENTRE_LIMIT_RADIUS = 123   # ornaments may reach this far

LIGHT, DARK = (255, 255, 255, 255), (4, 32, 47, 255)          # --surface in light and dark mode
LAND, SEA = (236, 224, 189, 255), (167, 213, 234, 255)        # the map's land and sea
SAMPLE_COUNTRY = (63, 124, 196, 255)                          # a sample country colour
RED, GREEN, ORANGE, GREY = (220, 38, 38, 255), (22, 163, 74, 255), (234, 88, 12, 255), (100, 116, 139, 255)

UNIT_SCALE = UNIT_SIZE / 24  # the 256 px square is 24 map units (the halo is 11.5 units)


@dataclass
class Layer:
    name: str
    image: Image.Image
    visible: bool = True
    opacity: float = 1.0
    locked: bool = False
    selected: bool = False


@dataclass
class Group:
    name: str
    children: list = field(default_factory=list)
    visible: bool = True
    opacity: float = 1.0


def font(size, bold=False):
    for name in (("segoeuib.ttf", "DejaVuSans-Bold.ttf") if bold else ("segoeui.ttf", "DejaVuSans.ttf")):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


def blank(width, height):
    return Image.new("RGBA", (width, height), (0, 0, 0, 0))


def label(draw, xy, text, size=14, fill=(255, 255, 255, 255), anchor="mm", bold=True):
    """Text with a dark edge, readable on light and dark backgrounds."""
    draw.text(xy, text, font=font(size, bold), fill=fill, anchor=anchor, stroke_width=max(2, size // 7), stroke_fill=(15, 23, 42, 255))


def circle(draw, centre, radius, colour, width=3, dash=0):
    x, y = centre
    if not dash:
        draw.ellipse((x - radius, y - radius, x + radius, y + radius), outline=colour, width=width)
        return
    steps = max(12, int(2 * math.pi * radius / dash))
    for step in range(0, steps, 2):
        start, end = 360 * step / steps, 360 * (step + 1) / steps
        draw.arc((x - radius, y - radius, x + radius, y + radius), start, end, fill=colour, width=width)


def cross(draw, centre, size, colour, width=2):
    x, y = centre
    draw.line((x - size, y, x + size, y), fill=colour, width=width)
    draw.line((x, y - size, x, y + size), fill=colour, width=width)


def dashed_rect(draw, box, colour, width=2, dash=8):
    left, top, right, bottom = box
    for start in range(left, right, dash * 2):
        draw.line((start, top, min(start + dash, right), top), fill=colour, width=width)
        draw.line((start, bottom, min(start + dash, right), bottom), fill=colour, width=width)
    for start in range(top, bottom, dash * 2):
        draw.line((left, start, left, min(start + dash, bottom)), fill=colour, width=width)
        draw.line((right, start, right, min(start + dash, bottom)), fill=colour, width=width)


def split_background(width, height, left, right):
    image = Image.new("RGBA", (width, height), left)
    ImageDraw.Draw(image).rectangle((width // 2, 0, width, height), fill=right)
    return image


def drawing_group(name, size):
    """The group the website reads, with one empty layer to draw on."""
    return Group(name, [Layer("tegn her", blank(*size), selected=True)])


# ---------------------------------------------------------------- templates

def frame_template():
    size, centre = FRAME_SIZE, (FRAME_SIZE // 2, FRAME_SIZE // 2)
    background = split_background(size, size, LIGHT, DARK)
    sample = blank(size, size)
    person = ImageDraw.Draw(sample)
    cx, cy = centre
    person.ellipse((cx - FRAME_PICTURE_RADIUS, cy - FRAME_PICTURE_RADIUS, cx + FRAME_PICTURE_RADIUS, cy + FRAME_PICTURE_RADIUS), fill=(143, 179, 201, 255))
    person.ellipse((cx - 62, cy - 98, cx + 62, cy + 26), fill=(220, 234, 242, 255))
    person.ellipse((cx - 135, cy + 60, cx + 135, cy + 300), fill=(220, 234, 242, 255))
    mask = blank(size, size)
    ImageDraw.Draw(mask).ellipse((cx - FRAME_PICTURE_RADIUS, cy - FRAME_PICTURE_RADIUS, cx + FRAME_PICTURE_RADIUS, cy + FRAME_PICTURE_RADIUS), fill=(0, 0, 0, 255))
    sample.putalpha(mask.getchannel("A"))

    guide = blank(size, size)
    draw = ImageDraw.Draw(guide)
    band = blank(size, size)
    band_draw = ImageDraw.Draw(band)
    band_draw.ellipse((cx - FRAME_RING_RADIUS, cy - FRAME_RING_RADIUS, cx + FRAME_RING_RADIUS, cy + FRAME_RING_RADIUS), fill=(22, 163, 74, 70))
    band_draw.ellipse((cx - FRAME_CLEAR_RADIUS, cy - FRAME_CLEAR_RADIUS, cx + FRAME_CLEAR_RADIUS, cy + FRAME_CLEAR_RADIUS), fill=(0, 0, 0, 0))
    guide.alpha_composite(band)
    circle(draw, centre, FRAME_CLEAR_RADIUS, RED, 3)
    circle(draw, centre, FRAME_PICTURE_RADIUS, (255, 255, 255, 255), 2, dash=10)
    circle(draw, centre, FRAME_RING_RADIUS, GREEN, 3)
    circle(draw, centre, size // 2 - 2, ORANGE, 2, dash=12)
    cross(draw, centre, 10, RED)
    label(draw, (cx, cy - 40), "IKKE TEGN HER", 22)
    label(draw, (cx, cy - 12), "(ansiktet)", 16, bold=False)
    label(draw, (cx, cy - FRAME_RING_RADIUS + 26), "RINGEN", 18)
    label(draw, (60, 34), "PYNT", 18)
    label(draw, (60, 56), "helt ut hit", 13, bold=False)
    label(draw, (cx, size - 14), "lys modus  |  mørk modus", 13, bold=False)
    return (size, size), [
        Layer("VEILEDNING – lastes ikke opp", guide, locked=True),
        drawing_group("ramme", (size, size)),
        Layer("eksempelbilde – lastes ikke opp", sample, locked=True),
        Layer("bakgrunn – lastes ikke opp", background, locked=True),
    ]


def tag_template():
    size = TAG_SIZE
    background = split_background(size, size, LIGHT, DARK)
    guide = blank(size, size)
    draw = ImageDraw.Draw(guide)
    dashed_rect(draw, (TAG_MARGIN, TAG_MARGIN, size - TAG_MARGIN - 1, size - TAG_MARGIN - 1), RED, 2, 6)
    cross(draw, (size // 2, size // 2), 5, RED, 1)
    return (size, size), [
        Layer("VEILEDNING – lastes ikke opp", guide, locked=True, opacity=.8),
        drawing_group("merke", (size, size)),
        Layer("bakgrunn – lastes ikke opp", background, locked=True),
    ]


def pattern_template():
    size = PATTERN_SIZE
    background = Image.new("RGBA", (size, size), SAMPLE_COUNTRY)
    example = blank(size, size)
    stripes = ImageDraw.Draw(example)
    for offset in range(-size, 2 * size, 64):
        stripes.line((offset, 0, offset + size, size), fill=(0, 0, 0, 255), width=18)
    guide = blank(size, size)
    draw = ImageDraw.Draw(guide)
    dashed_rect(draw, (0, 0, size - 1, size - 1), ORANGE, 2, 8)
    label(draw, (size // 2, size - 30), "Trykk W: sømløs tegning", 14)
    label(draw, (size // 2, size - 12), "Tegn med svart", 12, bold=False)
    return (size, size), [
        Layer("VEILEDNING – lastes ikke opp", guide, locked=True),
        drawing_group("mønster", (size, size)),
        Layer("eksempel: striper (skjult) – lastes ikke opp", example, visible=False, locked=True, opacity=.35),
        Layer("bakgrunn: prøvefarge – lastes ikke opp", background, locked=True),
    ]


def unit_template():
    width, height = UNIT_SIZE * 2, UNIT_SIZE
    background = blank(width, height)
    ImageDraw.Draw(background).rectangle((0, 0, UNIT_SIZE - 1, height), fill=LAND)
    ImageDraw.Draw(background).rectangle((UNIT_SIZE, 0, width, height), fill=SEA)
    guide = blank(width, height)
    draw = ImageDraw.Draw(guide)
    draw.line((UNIT_SIZE, 0, UNIT_SIZE, height), fill=GREY, width=2)
    for index, (title, kind) in enumerate((("HÆR", "Army"), ("FLÅTE", "Fleet"))):
        centre = (UNIT_SIZE * index + UNIT_SIZE // 2, UNIT_SIZE // 2)
        for shape in polygons(kind, steps=8):
            outline = [(centre[0] + x * UNIT_SCALE, centre[1] + y * UNIT_SCALE) for x, y in shape]
            draw.line(outline + outline[:1], fill=(100, 116, 139, 170), width=2, joint="curve")
        circle(draw, centre, UNIT_DRAW_RADIUS, GREEN, 3)
        circle(draw, centre, UNIT_LIMIT_RADIUS, ORANGE, 2, dash=10)
        cross(draw, centre, 8, RED)
        label(draw, (UNIT_SIZE * index + 10, 16), title, 18, anchor="lm")
    return (width, height), [
        Layer("VEILEDNING – lastes ikke opp", guide, locked=True),
        drawing_group("faste farger", (width, height)),
        drawing_group("landfarge", (width, height)),
        Layer("bakgrunn: land og hav – lastes ikke opp", background, locked=True),
    ]


def centre_template():
    size, centre = CENTRE_SIZE, (CENTRE_SIZE // 2, CENTRE_SIZE // 2)
    background = Image.new("RGBA", (size, size), SAMPLE_COUNTRY)
    example = blank(size, size)
    today = ImageDraw.Draw(example)
    for radius, colour in ((CENTRE_RING_RADIUS, (96, 104, 101, 255)), (CENTRE_RING_RADIUS - 3, LIGHT), (CENTRE_DOT_RADIUS, SAMPLE_COUNTRY)):
        today.ellipse((centre[0] - radius, centre[1] - radius, centre[0] + radius, centre[1] + radius), fill=colour)
    guide = blank(size, size)
    draw = ImageDraw.Draw(guide)
    circle(draw, centre, CENTRE_DOT_RADIUS, (255, 255, 255, 255), 2, dash=8)
    circle(draw, centre, CENTRE_RING_RADIUS, GREEN, 3)
    circle(draw, centre, CENTRE_LIMIT_RADIUS, ORANGE, 2, dash=10)
    cross(draw, centre, 8, RED)
    label(draw, (8, 14), "SC", 18, anchor="lm")
    return (size, size), [
        Layer("VEILEDNING – lastes ikke opp", guide, locked=True),
        drawing_group("faste farger", (size, size)),
        drawing_group("landfarge", (size, size)),
        Layer("eksempel: dagens SC-punkt (skjult) – lastes ikke opp", example, visible=False, locked=True),
        Layer("bakgrunn: landets farge – lastes ikke opp", background, locked=True),
    ]


TEMPLATES = {
    "profilramme.ora": frame_template,
    "merke-ikon.ora": tag_template,
    "landmonster.ora": pattern_template,
    "enheter.ora": unit_template,
    "sc-punkt.ora": centre_template,
}


# ---------------------------------------------------------------- OpenRaster

def _flatten(nodes, size):
    """The visible picture, bottom layer first (Normal blending)."""
    canvas = blank(*size)
    for node in reversed(nodes):
        if not node.visible:
            continue
        if isinstance(node, Group):
            picture = _flatten(node.children, size)
        else:
            picture = blank(*size)
            picture.paste(node.image, (0, 0))
        if node.opacity < 1:
            alpha = picture.getchannel("A").point(lambda value, opacity=node.opacity: round(value * opacity))
            picture.putalpha(alpha)
        canvas.alpha_composite(picture)
    return canvas


def _png(image):
    data = io.BytesIO()
    image.save(data, "PNG", optimize=True)
    return data.getvalue()


def write_ora(path, size, nodes):
    files, counter = {}, [0]

    def xml(node, indent):
        attributes = f'name={quoteattr(node.name)} visibility="{"visible" if node.visible else "hidden"}" opacity="{node.opacity:g}" composite-op="svg:src-over"'
        if isinstance(node, Group):
            inner = "".join(xml(child, indent + 1) for child in node.children)
            return f'{"  " * indent}<stack {attributes} isolation="isolate">\n{inner}{"  " * indent}</stack>\n'
        counter[0] += 1
        source = f"data/layer{counter[0]}.png"
        files[source] = _png(node.image)
        extra = (' edit-locked="true"' if node.locked else "") + (' selected="true"' if node.selected else "")
        return f'{"  " * indent}<layer {attributes} src="{source}" x="0" y="0"{extra}/>\n'

    body = "".join(xml(node, 2) for node in nodes)
    stack = (f'<?xml version="1.0" encoding="UTF-8"?>\n<image version="0.0.6" w="{size[0]}" h="{size[1]}" xres="72" yres="72">\n'
             f'  <stack>\n{body}  </stack>\n</image>\n')
    merged = _flatten(nodes, size)
    thumbnail = merged.copy()
    thumbnail.thumbnail((256, 256))
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(zipfile.ZipInfo("mimetype"), "image/openraster", compress_type=zipfile.ZIP_STORED)
        archive.writestr("stack.xml", stack, compress_type=zipfile.ZIP_DEFLATED)
        for name, data in files.items():
            archive.writestr(name, data, compress_type=zipfile.ZIP_DEFLATED)
        archive.writestr("mergedimage.png", _png(merged), compress_type=zipfile.ZIP_DEFLATED)
        archive.writestr("Thumbnails/thumbnail.png", _png(thumbnail), compress_type=zipfile.ZIP_DEFLATED)
    return merged


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("output", type=Path, help="folder for the .ora files")
    parser.add_argument("--previews", action="store_true", help="also save each template as a PNG picture")
    options = parser.parse_args(argv)
    options.output.mkdir(parents=True, exist_ok=True)
    for name, make in TEMPLATES.items():
        size, nodes = make()
        merged = write_ora(options.output / name, size, nodes)
        if options.previews:
            merged.save(options.output / name.replace(".ora", ".png"))
        print(f"{name}: {size[0]}×{size[1]}")


if __name__ == "__main__":
    main()
