"""Uploaded cosmetic art: read an OpenRaster (.ora) file drawn in a template.

The templates (scripts/art/make_cosmetic_templates.py, guide in
docs/cosmetic_art_templates.md) are the contract. A file must have the
template's canvas size and a layer or group with a fixed name:

- frame ("ramme", 512 x 512): drawn over the profile picture, which is the
  circle of radius 192 in the middle;
- tag ("merke", 128 x 128): a small icon before the tag text;
- pattern ("mønster", 256 x 256): one seamless tile, coloured on the map;
- unit ("landfarge" and "faste farger", 512 x 256): the army in the left
  square and the fleet in the right one. "landfarge" is drawn in greys and
  multiplied by the country colour; "faste farger" keeps its colours;
- sc ("landfarge" and "faste farger", 256 x 256): the marker on a supply
  centre. Today's ring is the circle of radius 96 in the middle.

Everything else in the file (the guide, the sample picture and the
background) is ignored. Inside a group, visible layers are combined with
Normal blending, opacity and the x/y offsets Krita writes; any other blending
mode is refused with an explanation. The result is a few small PNG pictures
for the website (``process``).
"""
import io
import math
import unicodedata
import xml.etree.ElementTree as ElementTree
import zipfile
from dataclasses import dataclass, field

from PIL import Image, ImageChops, UnidentifiedImageError
from django.utils.translation import gettext

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_ENTRIES = 500
MAX_UNCOMPRESSED_BYTES = 300 * 1024 * 1024
MAX_LAYER_PIXELS = 4096 * 4096

FRAME_SIZE, FRAME_PICTURE_RADIUS, FRAME_CLEAR_RADIUS = 512, 192, 168
TAG_SIZE, TAG_MARGIN = 128, 8
PATTERN_SIZE = 256
UNIT_SIZE, UNIT_LIMIT_RADIUS = 256, 123
CENTRE_SIZE, CENTRE_RING_RADIUS, CENTRE_LIMIT_RADIUS = 256, 96, 123

# Kind -> (canvas size, group names (first is the one in the template), output size per picture).
SPECS = {
    "frame": ((FRAME_SIZE, FRAME_SIZE), ("ramme",), 256),
    "tag": ((TAG_SIZE, TAG_SIZE), ("merke",), 64),
    "pattern": ((PATTERN_SIZE, PATTERN_SIZE), ("mønster", "monster"), PATTERN_SIZE),
    "unit": ((UNIT_SIZE * 2, UNIT_SIZE), ("landfarge", "faste farger"), 128),
    "sc": ((CENTRE_SIZE, CENTRE_SIZE), ("landfarge", "faste farger"), 96),
}
NORMAL = {"", "svg:src-over"}


class ArtError(ValueError):
    pass


@dataclass
class Result:
    pictures: dict                      # part -> PNG bytes
    warnings: list = field(default_factory=list)


def _name(value):
    return unicodedata.normalize("NFC", (value or "").strip()).casefold()


def _png(image):
    data = io.BytesIO()
    image.save(data, "PNG", optimize=True)
    return data.getvalue()


def _resize(image, size):
    if image.size == (size, size) or image.size == size:
        return image
    target = (size, size) if isinstance(size, int) else size
    # Premultiplied alpha, so transparent pixels do not bleed dark edges.
    return image.convert("RGBa").resize(target, Image.Resampling.LANCZOS).convert("RGBA")


class _Document:
    def __init__(self, upload):
        data = upload.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise ArtError(gettext('Filen er for stor (over 20 MB).'))
        try:
            self.archive = zipfile.ZipFile(io.BytesIO(data))
            infos = self.archive.infolist()
        except (zipfile.BadZipFile, OSError) as error:
            raise ArtError(gettext('Filen er ikke en OpenRaster-fil (.ora). Lagre tegningen som .ora i Krita.')) from error
        if len(infos) > MAX_ENTRIES or sum(info.file_size for info in infos) > MAX_UNCOMPRESSED_BYTES:
            raise ArtError(gettext('Filen har for mange eller for store lag.'))
        self.names = {info.filename for info in infos}
        try:
            mimetype = self.archive.read("mimetype").strip()
            stack = self.archive.read("stack.xml")
        except (KeyError, zipfile.BadZipFile, OSError) as error:
            raise ArtError(gettext('Filen er ikke en OpenRaster-fil (.ora). Lagre tegningen som .ora i Krita.')) from error
        if mimetype != b"image/openraster":
            raise ArtError(gettext('Filen er ikke en OpenRaster-fil (.ora). Lagre tegningen som .ora i Krita.'))
        if b"<!DOCTYPE" in stack or b"<!ENTITY" in stack:
            raise ArtError(gettext('Lagoversikten i filen kan ikke leses.'))
        try:
            self.root = ElementTree.fromstring(stack)
            self.size = (int(self.root.get("w", "0")), int(self.root.get("h", "0")))
        except (ElementTree.ParseError, ValueError) as error:
            raise ArtError(gettext('Lagoversikten i filen kan ikke leses.')) from error
        if self.root.tag != "image":
            raise ArtError(gettext('Lagoversikten i filen kan ikke leses.'))

    def find(self, names):
        """The first layer or group (top first) with one of ``names``."""
        wanted = {_name(name) for name in names}
        for element in self.root.iter():
            if element.tag in {"stack", "layer"} and element is not self.root and _name(element.get("name")) in wanted:
                return element
        return None

    def _picture(self, element):
        source = element.get("src") or ""
        if source not in self.names:
            raise ArtError(gettext('Laget «%(name)s» mangler bildet sitt i filen.') % {"name": element.get("name", "")})
        try:
            with Image.open(io.BytesIO(self.archive.read(source))) as picture:
                if picture.format != "PNG" or picture.width * picture.height > MAX_LAYER_PIXELS:
                    raise ArtError(gettext('Laget «%(name)s» kan ikke leses.') % {"name": element.get("name", "")})
                return picture.convert("RGBA")
        except (UnidentifiedImageError, OSError, Image.DecompressionBombError) as error:
            raise ArtError(gettext('Laget «%(name)s» kan ikke leses.') % {"name": element.get("name", "")}) from error

    def render(self, element):
        """The element as a picture of the canvas size (Normal blending only)."""
        canvas = Image.new("RGBA", self.size, (0, 0, 0, 0))
        if element.tag == "layer":
            picture = self._picture(element)
            try:
                left, top = round(float(element.get("x", "0"))), round(float(element.get("y", "0")))
            except ValueError:
                left = top = 0
            # Krita crops a layer to what is drawn; it may also reach outside the canvas.
            crop = (max(0, -left), max(0, -top), min(picture.width, self.size[0] - left), min(picture.height, self.size[1] - top))
            if crop[2] > crop[0] and crop[3] > crop[1]:
                canvas.alpha_composite(picture.crop(crop), (max(0, left), max(0, top)))
            return canvas
        for child in reversed(list(element)):
            if child.tag not in {"stack", "layer"} or child.get("visibility", "visible") == "hidden":
                continue
            mode = child.get("composite-op", "")
            if mode not in NORMAL:
                raise ArtError(gettext('Laget «%(name)s» bruker blandingsmodusen «%(mode)s». Slå det sammen med laget under (Ctrl+E) '
                                       'eller bruk «Normal».') % {"name": child.get("name", ""), "mode": mode.removeprefix("svg:")})
            part = self.render(child)
            try:
                opacity = min(1., max(0., float(child.get("opacity", "1"))))
            except ValueError:
                opacity = 1.
            if opacity < 1:
                part.putalpha(part.getchannel("A").point(lambda value: round(value * opacity)))
            canvas.alpha_composite(part)
        return canvas

    def group(self, names):
        element = self.find(names)
        if element is None:
            raise ArtError(gettext('Fant ikke gruppen «%(name)s». Tegn inni gruppen med dette navnet i malen, og ikke gi den nytt navn.')
                           % {"name": names[0]})
        picture = self.render(element)
        try:
            opacity = min(1., max(0., float(element.get("opacity", "1"))))
        except ValueError:
            opacity = 1.
        if opacity < 1:
            picture.putalpha(picture.getchannel("A").point(lambda value: round(value * opacity)))
        return picture


def _share(picture, inside):
    """The share of the pixels where ``inside(x, y)`` that are drawn (alpha over 40)."""
    alpha = picture.getchannel("A")
    width, height = picture.size
    pixels = alpha.load()
    total = drawn = 0
    for y in range(0, height, 2):
        for x in range(0, width, 2):
            if inside(x, y):
                total += 1
                drawn += pixels[x, y] > 40
    return drawn / total if total else 0.


def _empty(picture):
    return picture.getchannel("A").getbbox() is None


def _frame(document, size):
    picture = document.group(SPECS["frame"][1])
    if _empty(picture):
        raise ArtError(gettext('Gruppen «ramme» er tom.'))
    warnings = []
    centre = FRAME_SIZE / 2
    face = _share(picture, lambda x, y: math.hypot(x - centre, y - centre) < FRAME_CLEAR_RADIUS)
    if face > .03:
        warnings.append(gettext('Rammen dekker %(share)s %% av ansiktet (innenfor den røde sirkelen i malen).') % {"share": round(face * 100)})
    return Result({"frame": _png(_resize(picture, size))}, warnings)


def _tag(document, size):
    picture = document.group(SPECS["tag"][1])
    if _empty(picture):
        raise ArtError(gettext('Gruppen «merke» er tom.'))
    warnings = []
    edge = _share(picture, lambda x, y: not (TAG_MARGIN <= x < TAG_SIZE - TAG_MARGIN and TAG_MARGIN <= y < TAG_SIZE - TAG_MARGIN))
    if edge > .02:
        warnings.append(gettext('Ikonet går utenfor den røde firkanten i malen og kan bli kuttet eller se trangt ut.'))
    return Result({"icon": _png(_resize(picture, size))}, warnings)


def _pattern(document, size):
    picture = document.group(SPECS["pattern"][1])
    # Only where and how strongly: black at full opacity is the full pattern; grey or soft is weaker.
    strength = picture.convert("L").point(lambda value: 255 - value)
    alpha = ImageChops.multiply(picture.getchannel("A"), strength)
    if alpha.getbbox() is None:
        raise ArtError(gettext('Gruppen «mønster» er tom.'))
    tile = Image.merge("RGBA", (Image.new("L", picture.size, 255),) * 3 + (alpha,))
    warnings = []
    cover = sum(alpha.tobytes()) / (255 * picture.width * picture.height)
    if cover > .5:
        warnings.append(gettext('Mønsteret dekker %(share)s %% av ruten. Landets farge, navnene og enhetene kan bli vanskelige å se.')
                        % {"share": round(cover * 100)})
    elif cover < .03:
        warnings.append(gettext('Mønsteret er veldig svakt (%(share)s %% av ruten) og kan bli vanskelig å se.') % {"share": max(1, round(cover * 100))})
    return Result({"tile": _png(_resize(tile, size))}, warnings)


def _outside(tone, fixed, radius):
    """Is something drawn more than ``radius`` from the middle?"""
    both = tone.copy()
    both.alpha_composite(fixed)
    centre = both.width / 2
    return _share(both, lambda x, y: math.hypot(x - centre, y - centre) > radius) > .005


def _country_pictures(tone, fixed, size):
    """"landfarge" in greys (the map multiplies it by the country colour) and "faste farger", as PNG."""
    grey = tone.convert("L")
    return _png(_resize(Image.merge("RGBA", (grey, grey, grey, tone.getchannel("A"))), size)), _png(_resize(fixed, size))


def _unit(document, size):
    tone, fixed = document.group(("landfarge",)), document.group(("faste farger",))
    pictures, warnings = {}, []
    for side, title, left in (("army", gettext('Hæren (venstre rute)'), 0), ("fleet", gettext('Flåten (høyre rute)'), UNIT_SIZE)):
        box = (left, 0, left + UNIT_SIZE, UNIT_SIZE)
        part_tone, part_fixed = tone.crop(box), fixed.crop(box)
        if _empty(part_tone) and _empty(part_fixed):
            raise ArtError(gettext('%(unit)s er tom. Tegn både hæren og flåten.') % {"unit": title})
        if _outside(part_tone, part_fixed, UNIT_LIMIT_RADIUS):
            warnings.append(gettext('%(unit)s går utenfor den oransje ringen i malen og kan dekke naboområdene.') % {"unit": title})
        pictures[f"{side}_tone"], pictures[f"{side}_fixed"] = _country_pictures(part_tone, part_fixed, size)
    return Result(pictures, warnings)


def _centre(document, size):
    tone, fixed = document.group(("landfarge",)), document.group(("faste farger",))
    if _empty(tone) and _empty(fixed):
        raise ArtError(gettext('Både «landfarge» og «faste farger» er tomme.'))
    warnings = []
    if _empty(tone):
        warnings.append(gettext('«landfarge» er tom, så SC-punktet får samme farge for alle land.'))
    if _empty(fixed):
        warnings.append(gettext('«faste farger» er tom. SC-punktet står på landets egen farge og trenger en kant for å synes.'))
    if _outside(tone, fixed, CENTRE_LIMIT_RADIUS):
        warnings.append(gettext('SC-punktet går utenfor den oransje ringen i malen og kan dekke naboområdene.'))
    pictures = dict(zip(("tone", "fixed"), _country_pictures(tone, fixed, size)))
    return Result(pictures, warnings)


PROCESSORS = {"frame": _frame, "tag": _tag, "pattern": _pattern, "unit": _unit, "sc": _centre}


def process(kind, upload):
    """Check an uploaded .ora file for ``kind`` and make the web pictures, or raise ArtError."""
    if kind not in SPECS:
        raise ArtError(gettext('Ukjent type.'))
    document = _Document(upload)
    expected = SPECS[kind][0]
    if document.size != expected:
        raise ArtError(gettext('Lerretet er %(width)s × %(height)s px, men malen er %(expected_width)s × %(expected_height)s px. '
                               'Bruk malen og ikke endre lerretsstørrelsen.')
                       % {"width": document.size[0], "height": document.size[1], "expected_width": expected[0], "expected_height": expected[1]})
    return PROCESSORS[kind](document, SPECS[kind][2])
