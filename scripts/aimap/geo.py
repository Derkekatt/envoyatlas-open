"""Step «geo»: from spec.json to a black-and-white border image (no Django needed).

Writes into <project>/build/:
    borders.png   the image the map workshop imports (1-pixel black lines on white)
    labels.npy    which region every pixel belongs to
    labels.json   region table, projection, neighbours, warnings
    preview.png   coloured check image with region codes (small enough to look at)

How a land region gets its pixels (in spec order):
    1. 'area' refs are painted; a later region paints over an earlier one
       ('within' does not clip the area: write 'A & B' for an intersection).
    2. 'seeds' grow inside the region's 'within' shape, sharing it with the
       other regions that have the same 'within' (a Voronoi-like split).
       Provinces from one country ('p:XXX/...') share that country this way,
       so gaps between the province shapes and the country border are filled.
    3. Land left over inside the play area joins the nearest region.
    4. Each region keeps its largest piece (small islands are dropped).
Land outside the play area becomes off-map («blocked»). Water with a sea
seed is shared by the seas; other open water joins the nearest off-map area;
lakes join the land around them.
"""
import json
import math
import re

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

from . import sources
from .sources import SourceError, fold

R = 6371.0088
LINE = 0
SMALL_AREA_PX = 200  # off-map water smaller than this is not an area of its own


class GeoError(ValueError):
    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))


class Projection:
    """Lambert azimuthal equal-area: areas stay true, shapes near the centre too."""

    def __init__(self, lon0, lat0):
        self.lon0, self.lat0 = float(lon0), float(lat0)
        self.sin0, self.cos0 = math.sin(math.radians(lat0)), math.cos(math.radians(lat0))

    def forward(self, lon, lat):
        lam = np.radians(np.asarray(lon, float) - self.lon0)
        phi = np.radians(np.asarray(lat, float))
        sinp, cosp, cosl = np.sin(phi), np.cos(phi), np.cos(lam)
        k = np.sqrt(2 / np.maximum(1 + self.sin0 * sinp + self.cos0 * cosp * cosl, 1e-12))
        return R * k * cosp * np.sin(lam), R * k * (self.cos0 * sinp - self.sin0 * cosp * cosl)

    def inverse(self, x, y):
        x, y = np.asarray(x, float), np.asarray(y, float)
        rho = np.hypot(x, y)
        c = 2 * np.arcsin(np.clip(rho / (2 * R), -1, 1))
        sinc, cosc = np.sin(c), np.cos(c)
        safe = np.where(rho > 0, rho, 1)
        phi = np.arcsin(np.clip(cosc * self.sin0 + np.where(rho > 0, y * sinc * self.cos0 / safe, 0), -1, 1))
        lam = np.arctan2(x * sinc, rho * self.cos0 * cosc - y * self.sin0 * sinc)
        return np.degrees(lam) + self.lon0, np.degrees(phi)


class Grid:
    def __init__(self, projection, x0, y0, km_per_px, width, height):
        self.projection, self.x0, self.y0, self.k = projection, x0, y0, km_per_px
        self.width, self.height = width, height
        corners = np.array([(px, py) for px in np.linspace(0, width, 40) for py in (0, height)] +
                           [(px, py) for py in np.linspace(0, height, 40) for px in (0, width)])
        lon, lat = self.lonlat(corners[:, 0], corners[:, 1])
        pad = 2.0
        self.lonlat_bounds = (float(lon.min()) - pad, float(lat.min()) - pad, float(lon.max()) + pad, float(lat.max()) + pad)

    def px(self, lon, lat):
        x, y = self.projection.forward(lon, lat)
        return (x - self.x0) / self.k, (self.y0 - y) / self.k

    def lonlat(self, px, py):
        return self.projection.inverse(np.asarray(px, float) * self.k + self.x0, self.y0 - np.asarray(py, float) * self.k)

    def empty(self, dtype=bool):
        return np.zeros((self.height, self.width), dtype)

    def km2(self, pixels):
        return pixels * self.k * self.k


def polygons(geometry):
    kind = geometry.geom_type
    if kind == "Polygon":
        yield geometry
    elif kind in ("MultiPolygon", "GeometryCollection"):
        for part in geometry.geoms:
            yield from polygons(part)


def paint(grid, mask, geometry):
    """Fill a lon/lat polygon into a bool mask (holes stay as they were)."""
    west, south, east, north = grid.lonlat_bounds
    layer = np.zeros(mask.shape, np.uint8)
    drawn = False
    for polygon in polygons(geometry):
        left, bottom, right, top = polygon.bounds
        if right < west or left > east or top < south or bottom > north:
            continue
        rings = [np.asarray(polygon.exterior.coords)] + [np.asarray(ring.coords) for ring in polygon.interiors]
        for index, ring in enumerate(rings):
            if len(ring) < 3:
                continue
            px, py = grid.px(ring[:, 0], ring[:, 1])
            points = np.clip(np.round(np.stack([px, py], axis=1) * 8), -2 ** 28, 2 ** 28).astype(np.int32)
            cv2.fillPoly(layer, [points], 0 if index else 1, lineType=cv2.LINE_8, shift=3)
            drawn = True
    if drawn:
        mask |= layer.astype(bool)
    return mask


def boxes(array):
    """{value: (top, bottom, left, right)} for every value in a label array, in one pass."""
    flat = array.ravel()
    order = np.argsort(flat, kind="stable")
    values, starts = np.unique(flat[order], return_index=True)
    ends = np.append(starts[1:], len(flat))
    width = array.shape[1]
    result = {}
    for value, start, end in zip(values.tolist(), starts.tolist(), ends.tolist()):
        index = order[start:end]
        rows, cols = index // width, index % width
        result[value] = (int(rows.min()), int(rows.max()) + 1, int(cols.min()), int(cols.max()) + 1)
    return result


def window(box, pad, shape):
    top, bottom, left, right = box
    return (slice(max(0, top - pad), min(shape[0], bottom + pad)), slice(max(0, left - pad), min(shape[1], right + pad)))


def grow(labels, mask, iterations=20000):
    """Spread labels into the free pixels of mask, one ring at a time (only inside mask's box)."""
    labels = labels.copy()
    rows, cols = np.nonzero(mask.any(axis=1))[0], np.nonzero(mask.any(axis=0))[0]
    if not len(rows):
        return labels
    area = window((rows[0], rows[-1] + 1, cols[0], cols[-1] + 1), 1, labels.shape)
    labels[area] = _grow(labels[area].copy(), mask[area], iterations)
    return labels


def _grow(labels, mask, iterations):
    todo = mask & (labels == 0)
    square, cross = np.ones((3, 3), np.uint8), cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
    for step in range(iterations):
        if not todo.any():
            break
        grown = cv2.dilate(labels, square if step % 2 else cross)
        new = todo & (grown > 0)
        if not new.any():
            break
        labels[new] = grown[new]
        todo &= ~new
    return labels


def components(mask):
    count, parts, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=4)
    return count, parts, stats


TERM = re.compile(r"\s+([&-])\s+")


class Refs:
    """Turns ref strings ('c:FRA', 'p:ESP/Aragón', 'h:Roman Empire', 'box:...') into pixel masks."""

    def __init__(self, spec, grid=None):
        self.spec, self.grid = spec, grid
        self.sources = dict(spec["sources"])
        if not self.sources.get("land"):
            self.sources["land"] = "ne/land-10m" if self.sources["countries"].endswith("-10m") else "ne/land"
        self.cache, self.problems = {}, []
        self._claimed = None

    # ---- parsing -------------------------------------------------------
    def terms(self, expression):
        parts = TERM.split(expression.strip())
        return [("|", parts[0])] + [(parts[i], parts[i + 1]) for i in range(1, len(parts) - 1, 2)]

    def _all_expressions(self):
        for region in self.spec["land"].values():
            yield from region["area"]
            if region["within"]:
                yield region["within"]
        for region in self.spec["seas"].values():
            yield from region["area"]
        for area in self.spec["straits"].values():
            yield from area

    def claimed(self, country):
        """Keys of the provinces named in any 'p:XXX/names' ref (what 'p:XXX/*' leaves out)."""
        if self._claimed is None:
            self._claimed = {}
            for expression in self._all_expressions():
                for _, term in self.terms(expression):
                    if term.startswith("p:") and "/" in term:
                        code, names = term[2:].split("/", 1)
                        if names.strip() != "*":
                            keys = {f.key for f in self.provinces(code, names, quiet=True)}
                            self._claimed.setdefault(code.strip().upper(), set()).update(keys)
        return self._claimed.get(country, set())

    # ---- features ------------------------------------------------------
    def _dataset(self, key):
        name = self.sources.get(key)
        if not name:
            raise SourceError(f"sources.{key} is not set (for example \"hist/1914\")")
        return sources.load(name)

    def countries(self, keys):
        features = self._dataset("countries")
        found = []
        for key in keys.split("+"):
            key = key.strip()
            hits = [f for f in features if f.matches(key)]
            if not hits:
                self.problems.append(f"c:{key}: no such country in {self.sources['countries']}; "
                                     f"near: {', '.join(sources.suggestions(key, features)) or '-'} "
                                     f"(use find {self.sources['countries']} <text>)")
            found += hits
        return found

    def provinces(self, country, names, *, quiet=False):
        country = country.strip().upper()
        features = [f for f in self._dataset("provinces") if f.country.upper() == country]
        if not features:
            if not quiet:
                self.problems.append(f"p:{country}: no provinces for country code {country} (codes are ADM0_A3, e.g. FRA)")
            return []
        if names.strip() == "*":
            claimed = self.claimed(country)
            return [f for f in features if f.key not in claimed]
        found = []
        for name in names.split(","):
            name = name.strip()
            if not name:
                continue
            # The real name first; other names (alternative spellings) only when nothing has that name.
            hits = [f for f in features if fold(f.name) == fold(name)] or [f for f in features if f.matches(name)]
            if not hits and not quiet:
                self.problems.append(f"p:{country}/{name}: no such province; near: "
                                     f"{', '.join(sources.suggestions(name, features)) or '-'} "
                                     f"(use find ne/provinces --country {country})")
            found += hits
        return found

    def history(self, term):
        head, _, names = term.partition(":")
        field = {"h": "", "hs": "subjecto=", "hp": "partof="}[head.split("@")[0]]
        dataset = f"hist/{head.split('@')[1]}" if "@" in head else self.sources.get("history")
        if not dataset:
            raise SourceError(f"{term}: set sources.history (for example \"hist/1914\") or write h@1914:Name")
        features = sources.load(dataset)
        found = []
        for name in names.split("+"):
            key = field + fold(name)
            hits = [f for f in features if key in f.aliases]
            if not hits:
                self.problems.append(f"{head}:{name.strip()}: nothing in {dataset}; near: "
                                     f"{', '.join(sources.suggestions(name, features)) or '-'} (use find {dataset} <text>)")
            found += hits
        return found

    @staticmethod
    def numbers(text, count=None):
        values = [float(v) for v in re.split(r"[\s,]+", text.strip()) if v]
        if count is not None and len(values) != count:
            raise ValueError
        return values

    # ---- bounds (lon/lat) for the automatic frame ----------------------
    def bounds(self, expression):
        result = None
        for operator, term in self.terms(expression):
            box = self._term_bounds(term)
            if box is None:
                continue
            if result is None or operator == "|":
                result = box if result is None else _union(result, box)
            elif operator == "&":
                result = (max(result[0], box[0]), max(result[1], box[1]), min(result[2], box[2]), min(result[3], box[3]))
        return result

    def _term_bounds(self, term):
        try:
            if term.startswith("c:"):
                return _union_all(f.shape.bounds for f in self.countries(term[2:]))
            if term.startswith("p:"):
                country, _, names = term[2:].partition("/")
                return _union_all(f.shape.bounds for f in self.provinces(country, names or "*"))
            if re.match(r"h[sp]?(@[a-z0-9]+)?:", term):
                return _union_all(f.shape.bounds for f in self.history(term))
            if term.startswith("box:"):
                west, south, east, north = self.numbers(term[4:], 4)
                return (west, south, east, north)
            if term.startswith("poly:"):
                values = self.numbers(term[5:])
                return (min(values[0::2]), min(values[1::2]), max(values[0::2]), max(values[1::2]))
            if term.startswith("circle:"):
                lon, lat, km = self.numbers(term[7:], 3)
                d = km / sources.KM_PER_DEGREE
                return (lon - d / max(math.cos(math.radians(lat)), 0.1), lat - d,
                        lon + d / max(math.cos(math.radians(lat)), 0.1), lat + d)
        except (ValueError, IndexError):
            return None
        return None

    # ---- masks ---------------------------------------------------------
    def mask(self, expression, labels=None, codes=None, where=""):
        result = None
        for operator, term in self.terms(expression):
            try:
                layer = self._term_mask(term, labels, codes)
            except (ValueError, IndexError):
                self.problems.append(f"{where}: cannot read {term!r} (see GUIDE.md, «Area refs»)")
                layer = self.grid.empty()
            except SourceError as error:
                self.problems.append(f"{where}: {error}")
                layer = self.grid.empty()
            if result is None:
                result = layer.copy()
            elif operator == "&":
                result &= layer
            else:
                result &= ~layer
        return result if result is not None else self.grid.empty()

    def _term_mask(self, term, labels, codes):
        if term.startswith("@"):
            code = term[1:].strip()
            if not codes or code not in codes:
                raise ValueError
            return labels == codes[code]
        if term in self.cache:
            return self.cache[term]
        grid = self.grid
        mask = grid.empty()
        if term == "land":
            mask = self.land()
        elif term == "all":
            mask[:] = True
        elif term.startswith("c:"):
            for feature in self.countries(term[2:]):
                paint(grid, mask, feature.shape)
        elif term.startswith("p:"):
            country, _, names = term[2:].partition("/")
            for feature in self.provinces(country, names or "*"):
                paint(grid, mask, feature.shape)
            # Province outlines are more detailed than country outlines: keep them inside the country.
            outline = self.countries_quiet(country)
            if outline is not None:
                mask &= outline
        elif re.match(r"h[sp]?(@[a-z0-9]+)?:", term):
            for feature in self.history(term):
                paint(grid, mask, feature.shape)
        elif term.startswith("box:"):
            from shapely.geometry import box
            west, south, east, north = self.numbers(term[4:], 4)
            paint(grid, mask, box(west, south, east, north).segmentize(0.25))
        elif term.startswith("poly:"):
            from shapely.geometry import Polygon
            values = self.numbers(term[5:])
            if len(values) < 6 or len(values) % 2:
                raise ValueError
            paint(grid, mask, Polygon(list(zip(values[0::2], values[1::2]))).segmentize(0.25))
        elif term.startswith("circle:"):
            lon, lat, km = self.numbers(term[7:], 3)
            px, py = grid.px(lon, lat)
            layer = np.zeros(mask.shape, np.uint8)
            cv2.circle(layer, (int(round(float(px))), int(round(float(py)))), max(1, int(round(km / grid.k))), 1, -1)
            mask = layer.astype(bool)
        else:
            raise ValueError
        self.cache[term] = mask
        return mask

    def countries_quiet(self, key):
        term = f"c:{key.strip().upper()}"
        if term not in self.cache:
            hits = [f for f in self._dataset("countries") if f.matches(key.strip())]
            if not hits:
                return None
            mask = self.grid.empty()
            for feature in hits:
                paint(self.grid, mask, feature.shape)
            self.cache[term] = mask
        return self.cache[term]

    def land(self):
        if "land" not in self.cache:
            mask = self.grid.empty()
            for feature in sources.load(self.sources["land"]):
                paint(self.grid, mask, feature.shape)
            if self.sources.get("lakes"):
                lakes = self.grid.empty()
                for feature in sources.load(self.sources["lakes"]):
                    paint(self.grid, lakes, feature.shape)
                mask &= ~lakes
            self.cache["land"] = mask
        return self.cache["land"]


def _contains(shape, point):
    try:
        return shape.contains(point)
    except Exception:  # noqa: BLE001 - some downloaded shapes are invalid; they just do not name anything
        return False


def _union(a, b):
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _union_all(boxes):
    result = None
    for box in boxes:
        result = box if result is None else _union(result, box)
    return result


def make_grid(spec, refs):
    """Projection, scale and frame: from the spec, or around the land regions."""
    if spec["frame_bbox"]:
        bounds = tuple(spec["frame_bbox"])
        margins = [0, 0, 0, 0]
    else:
        bounds = None
        for region in spec["land"].values():
            for expression in region["area"] + ([region["within"]] if region["within"] else []):
                box = refs.bounds(expression)
                if box:
                    bounds = box if bounds is None else _union(bounds, box)
            for lon, lat in region["seeds"]:
                bounds = (lon, lat, lon, lat) if bounds is None else _union(bounds, (lon, lat, lon, lat))
        if bounds is None:
            raise GeoError(refs.problems or ["no land region has a shape: check the area refs"])
        margins = spec["margin_km"]
    west, south, east, north = bounds
    projection = Projection(spec["projection"].get("lon0", (west + east) / 2), spec["projection"].get("lat0", (south + north) / 2))
    edge = np.linspace(0, 1, 120)
    lon = np.concatenate([west + (east - west) * edge, np.full(120, east), west + (east - west) * edge, np.full(120, west)])
    lat = np.concatenate([np.full(120, south), south + (north - south) * edge, np.full(120, north), south + (north - south) * edge])
    x, y = projection.forward(lon, lat)
    left, right, bottom, top = x.min(), x.max(), y.min(), y.max()
    if not spec["frame_bbox"]:
        # Hug the land regions in the projection: the lon/lat box around a wide area (a continent
        # across 150 degrees of longitude) is far bigger than the land once it is projected.
        hugged = _hug(spec, refs, projection, left, right, bottom, top)
        if hugged:
            left, right, bottom, top = hugged
    left, right = left - margins[0], right + margins[1]
    bottom, top = bottom - margins[2], top + margins[3]
    k = spec["km_per_px"]
    if not k:
        k = max(right - left, top - bottom) / spec["max_side_px"]
        k = float(f"{k:.2g}") if k < 10 else round(k)
        while max(right - left, top - bottom) / k > spec["max_side_px"] * 1.02:
            k *= 1.05
    width, height = int(math.ceil((right - left) / k)), int(math.ceil((top - bottom) / k))
    if width * height > 15_000_000 or max(width, height) > 7900:
        raise GeoError([f"the image would be {width} x {height} px; raise km_per_px or lower max_side_px"])
    return Grid(projection, left, top, k, width, height)


def _hug(spec, refs, projection, left, right, bottom, top):
    """The projected extent of the land regions (areas, 'within' shapes and seeds), from a coarse picture."""
    k = max(right - left, top - bottom) / 1200
    grid = Grid(projection, left, top, k, int(math.ceil((right - left) / k)), int(math.ceil((top - bottom) / k)))
    saved = refs.grid, refs.cache, list(refs.problems)
    refs.grid, refs.cache = grid, {}
    try:
        painted = grid.empty()
        for region in spec["land"].values():
            for expression in region["area"] + ([region["within"]] if region["within"] else []):
                if "@" not in expression:
                    painted |= refs.mask(expression)
        painted &= refs.land()
        for region in spec["land"].values():
            for lon, lat in region["seeds"]:
                px, py = grid.px(lon, lat)
                if 0 <= px < grid.width and 0 <= py < grid.height:
                    painted[int(py), int(px)] = True
    finally:
        refs.grid, refs.cache, refs.problems = saved[0], {}, saved[2]
    rows, columns = np.nonzero(painted)
    if not len(rows):
        return None
    return (left + columns.min() * k, left + (columns.max() + 1) * k,
            top - (rows.max() + 1) * k, top - rows.min() * k)


def majority(array, size):
    """Each pixel takes the most common value around it (only near each value's own pixels)."""
    best_count = np.zeros(array.shape, np.float32)
    best = array.copy()
    for value, box in boxes(array).items():
        area = window(box, size // 2 + 1, array.shape)
        count = cv2.boxFilter((array[area] == value).astype(np.float32), -1, (size, size), normalize=False,
                              borderType=cv2.BORDER_REPLICATE)
        current = best_count[area]
        better = count > current + 0.5
        best[area][better] = value
        np.maximum(current, count, out=current)
    return best


def keep_largest(labels, value, box=None):
    """Keep a label's largest 4-connected piece; returns the dropped pieces (size, x, y)."""
    if box is None:
        rows, cols = np.nonzero((labels == value).any(axis=1))[0], np.nonzero((labels == value).any(axis=0))[0]
        if not len(rows):
            return []
        box = (rows[0], rows[-1] + 1, cols[0], cols[-1] + 1)
    area = window(box, 0, labels.shape)
    sub = labels[area]
    count, parts, stats = components(sub == value)
    if count <= 2:
        return []
    largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
    dropped = []
    for part in range(1, count):
        if part != largest:
            piece = parts == part
            ys, xs = np.nonzero(piece)
            dropped.append((int(stats[part, cv2.CC_STAT_AREA]), float(xs.mean()) + area[1].start,
                            float(ys.mean()) + area[0].start))
            sub[piece] = 0
    return dropped


def interior_point(mask, box=None):
    """The point furthest from the edge of a mask, and that distance in px."""
    area = window(box, 1, mask.shape) if box else (slice(None), slice(None))
    distance = cv2.distanceTransform(np.pad(mask[area].astype(np.uint8), 1), cv2.DIST_L2, 5)[1:-1, 1:-1]
    y, x = np.unravel_index(int(np.argmax(distance)), distance.shape)
    return int(x) + (area[1].start or 0), int(y) + (area[0].start or 0), float(distance[y, x])


def edges(final):
    """1-pixel border lines on the side of the higher label: still a closed barrier between regions."""
    edge = np.zeros(final.shape, bool)
    right, left = final[:, 1:], final[:, :-1]
    edge[:, 1:] |= right > left
    edge[:, :-1] |= left > right
    down, up = final[1:, :], final[:-1, :]
    edge[1:, :] |= down > up
    edge[:-1, :] |= up > down
    return edge


def merge_pieces(final):
    """A region must be one piece: a piece cut off from the rest (a lagoon behind a thin sand bar,
    a strip between two lines) goes to the neighbour it shares the most border with.
    Returns the number of pieces moved."""
    moved = 0
    kernel = np.ones((3, 3), np.uint8)
    for value, box in boxes(final).items():
        area = window(box, 1, final.shape)
        sub = final[area]
        count, parts, stats = components(sub == value)
        if count <= 2:
            continue
        largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
        for part in range(1, count):
            if part == largest:
                continue
            piece = parts == part
            ring = cv2.dilate(piece.astype(np.uint8), kernel).astype(bool) & ~piece
            around = sub[ring]
            around = around[around != value]
            if len(around):
                values, counts = np.unique(around, return_counts=True)
                sub[piece] = values[int(np.argmax(counts))]
                moved += 1
    return moved


def remove_pockets(final, rounds=8):
    """Every region must be ONE white area in the line image. Where lines cut off a pocket
    (a neck one or two pixels wide), the pocket goes to the neighbouring region.
    Returns (pockets left, label values with no white area at all)."""
    for _ in range(rounds):
        edge = edges(final)
        count, parts, stats = components(~edge)
        owner = np.zeros(count, np.int64)
        owner[parts[~edge]] = final[~edge]
        largest = {}
        for part in range(1, count):
            value = int(owner[part])
            if value not in largest or stats[part, cv2.CC_STAT_AREA] > stats[largest[value], cv2.CC_STAT_AREA]:
                largest[value] = part
        pockets = [part for part in range(1, count) if largest.get(int(owner[part])) != part]
        if not pockets:
            break
        kernel = np.ones((3, 3), np.uint8)
        for part in pockets:
            left, top, width, height = (int(v) for v in stats[part, :4])
            area = window((top, top + height, left, left + width), 4, final.shape)
            value = int(owner[part])
            pocket = parts[area] == part
            zone = cv2.dilate(pocket.astype(np.uint8), kernel).astype(bool) & (final[area] == value)
            ring = cv2.dilate(zone.astype(np.uint8), np.ones((5, 5), np.uint8)).astype(bool) & (final[area] != value)
            around = final[area][ring]
            if len(around):
                values, counts = np.unique(around, return_counts=True)
                final[area][zone] = values[int(np.argmax(counts))]
    edge = edges(final)
    count, parts, _ = components(~edge)
    white = set(np.unique(final[~edge]).tolist())
    lineless = [value for value in np.unique(final).tolist() if value not in white]
    return count - 1 - len(white), lineless


def build(spec, build_dir, *, log=print):
    """Run the whole geometry step. Returns the report dict; raises GeoError on errors."""
    build_dir.mkdir(parents=True, exist_ok=True)
    refs = Refs(spec)
    grid = make_grid(spec, refs)
    refs.grid = grid
    if refs.problems:
        raise GeoError(sorted(set(refs.problems)))
    log(f"image {grid.width} x {grid.height} px, {grid.k:g} km per px, centre "
        f"{grid.projection.lon0:.1f}, {grid.projection.lat0:.1f}")
    warnings, problems = [], []
    min_island_px = (spec["min_island_km2"] / grid.k ** 2) if spec["min_island_km2"] is not None else 300
    land_mask = refs.land()

    land_codes, sea_codes = list(spec["land"]), list(spec["seas"])
    ids = {code: index + 1 for index, code in enumerate(land_codes + sea_codes)}
    labels = grid.empty(np.uint16)
    play = grid.empty()
    containers = {}

    # 1. Land regions: painted areas, in spec order
    for code, region in spec["land"].items():
        where = f"land.{code}"
        explicit = grid.empty()
        for expression in region["area"]:
            explicit |= refs.mask(expression, labels, ids, where)
        explicit &= land_mask
        container_key = region["within"]
        if not container_key and region["area"]:
            terms = [term for expression in region["area"] for _, term in refs.terms(expression)]
            countries = {term[2:].partition("/")[0].strip().upper() for term in terms if term.startswith("p:")}
            if len(countries) == 1 and all(term.startswith("p:") for term in terms):
                container_key = f"c:{countries.pop()}"
        if container_key:
            if container_key not in containers:
                containers[container_key] = (refs.mask(container_key, labels, ids, where) & land_mask, [])
            container = containers[container_key][0]
            containers[container_key][1].append(code)
            play |= container
        labels[explicit] = ids[code]
        play |= explicit
        if not explicit.any() and not region["seeds"]:
            problems.append(f"{where}: its area has no land inside the map frame")
    if refs.problems:
        raise GeoError(sorted(set(refs.problems)))

    # 2. Seeds, then each shared shape is split between its regions
    for code, region in spec["land"].items():
        if not region["seeds"]:
            continue
        key = region["within"] or None
        container = containers[key][0] if key in containers else land_mask
        for lon, lat in region["seeds"]:
            px, py = (int(v) for v in grid.px(lon, lat))
            if not (0 <= px < grid.width and 0 <= py < grid.height) or not container[py, px]:
                problems.append(f"land.{code}: seed {lon}, {lat} is not on land inside its 'within' shape")
                continue
            if labels[py, px] not in (0, ids[code]):
                other = (land_codes + sea_codes)[labels[py, px] - 1]
                problems.append(f"land.{code}: seed {lon}, {lat} lies in {other}'s painted area")
                continue
            disc = np.zeros(labels.shape, np.uint8)
            cv2.circle(disc, (px, py), 2, 1, -1)
            labels[disc.astype(bool) & container & (labels == 0)] = ids[code]
    # The smallest shapes first: a province shared by two regions is split between them before the
    # country around it fills the gaps between province outlines.
    for key, (container, members) in sorted(containers.items(), key=lambda item: int(item[1][0].sum())):
        member_ids = [ids[code] for code in members]
        own = np.where(np.isin(labels, member_ids), labels, 0).astype(np.uint16)
        free = container & (labels == 0)
        grown = grow(own, free)
        labels[free & (grown > 0)] = grown[free & (grown > 0)]

    # 3. Leftover land in the play area joins its nearest region
    free = play & (labels == 0)
    if free.any():
        grown = grow(labels, free)
        labels[free] = grown[free]

    # 3b. Straits: water that belongs to a land region. It counts as the region's own ground from
    # here on (so it also ties its islands together) and is drawn as water in the finished map.
    straits = grid.empty(np.uint16)
    for code, area in spec["straits"].items():
        mask = grid.empty()
        for expression in area:
            mask |= refs.mask(expression, labels, ids, f"straits.{code}")
        mask &= ~land_mask & (straits == 0)
        if not mask.any():
            problems.append(f"straits.{code}: there is no water in that area")
        straits[mask] = ids[code]
        labels[mask] = ids[code]
    if refs.problems:
        raise GeoError(sorted(set(refs.problems)))
    solid = land_mask  # the real land, for drawing the water later

    # 4. One piece per region
    label_boxes = boxes(labels)
    for code in land_codes:
        if ids[code] not in label_boxes:
            continue
        for size, x, y in keep_largest(labels, ids[code], label_boxes[ids[code]]):
            if size >= min_island_px:
                lon, lat = grid.lonlat(x, y)
                warnings.append(f"{code}: a separate piece of {grid.km2(size):,.0f} km² near {float(lon):.1f}, "
                                f"{float(lat):.1f} was dropped; give it its own region if it should be played")

    # 5. Off-map land: thick parts become blocked areas, thin strips join their neighbours
    off = land_mask & (labels == 0)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (7, 7))
    core = cv2.morphologyEx(off.astype(np.uint8), cv2.MORPH_OPEN, kernel).astype(bool)
    count, parts, stats = components(core)
    blocked = grid.empty(np.uint16)
    next_block = 1
    for part in range(1, count):
        if stats[part, cv2.CC_STAT_AREA] >= min_island_px:
            blocked[parts == part] = next_block
            next_block += 1
    BLOCK = 30000
    combined = np.where(blocked > 0, BLOCK + blocked, labels).astype(np.uint16)
    absorb = off & (blocked == 0)
    combined = grow(combined, absorb)
    # Land pieces not reached (small islands far from anything) become water.
    land_final = combined > 0

    # 6. Water: seas grow from their seeds, other open water goes off-map, lakes are filled
    water = ~land_final
    OFF = 29999
    sea_layer = grid.empty(np.uint16)
    for code, region in spec["seas"].items():
        for expression in region["area"]:
            sea_layer[refs.mask(expression, combined, ids, f"seas.{code}") & water] = ids[code]
        for lon, lat in region["seeds"]:
            px, py = (int(v) for v in grid.px(lon, lat))
            if not (0 <= px < grid.width and 0 <= py < grid.height) or not water[py, px]:
                problems.append(f"seas.{code}: seed {lon}, {lat} is not in water inside the frame")
                continue
            cv2.circle(sea_layer, (px, py), 3, int(ids[code]), -1)
    for lon, lat in spec["offmap_water"]:
        px, py = (int(v) for v in grid.px(lon, lat))
        if 0 <= px < grid.width and 0 <= py < grid.height and water[py, px]:
            cv2.circle(sea_layer, (px, py), 3, OFF, -1)
        else:
            warnings.append(f"offmap.water: {lon}, {lat} is not in water inside the frame")
    if refs.problems:
        raise GeoError(sorted(set(refs.problems)))
    sea_layer[~water] = 0
    count, parts, _ = components(water)
    edge_parts = set(np.unique(np.concatenate([parts[0], parts[-1], parts[:, 0], parts[:, -1]]))) - {0}
    seeded_parts = set(np.unique(parts[sea_layer > 0])) - {0}
    seeded = np.isin(parts, list(seeded_parts))
    seas = grow(sea_layer, seeded)
    offmap_water = (seeded & ((seas == OFF) | (seas == 0))) | (np.isin(parts, list(edge_parts - seeded_parts)))
    lakes = water & ~seeded & ~offmap_water
    combined = np.where(seeded & ~offmap_water, seas, combined).astype(np.uint16)
    if lakes.any():
        combined = grow(combined, lakes)
    # Water claimed by offmap.water seeds becomes off-map water of its own (grey, with its coastlines);
    # other open water joins the off-map land beside it.
    claimed = seeded & (seas == OFF)
    count, claimed_parts, claimed_stats = components(claimed)
    for part in range(1, count):
        if claimed_stats[part, cv2.CC_STAT_AREA] >= SMALL_AREA_PX:
            combined[claimed_parts == part] = BLOCK + next_block
            next_block += 1
    rest = offmap_water & (combined < BLOCK)
    with_water = grow(np.where(combined >= BLOCK, combined, 0).astype(np.uint16), rest)
    combined[rest] = with_water[rest]
    left = rest & (combined == 0)
    if left.any():
        count, parts, stats = components(left)
        crumbs = np.zeros(left.shape, bool)
        named = False
        for part in range(1, count):
            if stats[part, cv2.CC_STAT_AREA] < SMALL_AREA_PX:
                # A few pixels of water cut off at the edge: the import would lose an area that small,
                # so they join what lies beside them.
                crumbs |= parts == part
                continue
            combined[parts == part] = BLOCK + next_block
            next_block += 1
            named = True
        if crumbs.any():
            combined[crumbs] = grow(combined, crumbs)[crumbs]
        if named:
            warnings.append("open water at the edge has no sea seed and no off-map land beside it: it became "
                            "an off-map «Open Sea» area (add a sea seed if it should be played)")

    # 7. Names for the off-map areas
    table = {}
    final = np.zeros(combined.shape, np.int32)
    for code in land_codes + sea_codes:
        table[ids[code]] = {"code": code, "kind": "land" if code in spec["land"] else "sea",
                            "name": (spec["land"].get(code) or spec["seas"].get(code))["name"]}
        final[combined == ids[code]] = ids[code]
    used_names = {fold(item["name"]) for item in table.values()}
    used_codes = {item["code"] for item in table.values()}
    next_id = len(table) + 1
    countries = None
    for value in sorted(set(np.unique(combined)) - {0}):
        if value < BLOCK:
            continue
        mask = combined == value
        name = None
        for candidate, lon, lat in spec["offmap_names"]:
            px, py = (int(v) for v in grid.px(lon, lat))
            if 0 <= px < grid.width and 0 <= py < grid.height and mask[py, px]:
                name = candidate
                break
        if name is None:
            x, y, _ = interior_point(mask & land_final) if (mask & land_final).any() else interior_point(mask)
            lon, lat = (float(v) for v in grid.lonlat(x, y))
            if (mask & land_final).any():
                if countries is None:
                    # A historical map names the land after the states of its own time first.
                    countries = []
                    for key in ("history", "countries"):
                        try:
                            countries += [f for f in refs._dataset(key) if f.name and not f.name.startswith("#")]
                        except SourceError:
                            pass
                from shapely.geometry import Point
                point = Point(lon, lat)
                name = next((f.name for f in countries if f.shape.bounds[0] <= lon <= f.shape.bounds[2]
                             and f.shape.bounds[1] <= lat <= f.shape.bounds[3] and _contains(f.shape, point)), None)
                name = name or "Off-map land"
                warnings.append(f"off-map area at {lon:.1f}, {lat:.1f} was named {name!r} automatically "
                                f"(set offmap.names to choose)")
            else:
                name = "Open Sea"
        unique, number = name, 2
        while fold(unique) in used_names:
            unique, number = f"{name} {number}", number + 1
        if unique != name and name != "Open Sea":
            warnings.append(f"off-map area {name!r} is called {unique!r} because the name is taken "
                            f"(by a region or another off-map area): rename one of them")
        used_names.add(fold(unique))
        code = base = "X_" + re.sub(r"[^A-Z0-9]+", "_", fold(unique).upper()).strip("_")[:20]
        number = 2
        while code in used_codes:
            code, number = f"{base}_{number}", number + 1
        used_codes.add(code)
        table[next_id] = {"code": code, "kind": "blocked", "name": unique}
        final[mask] = next_id
        next_id += 1

    # 8. Tidy: stray pixels, then a majority filter against pockets one or two pixels wide
    for value, box in boxes(final).items():
        if value not in table:
            continue
        area = window(box, 0, final.shape)
        sub = final[area]
        count, parts, stats = components(sub == value)
        if count > 2:
            largest = 1 + int(np.argmax(stats[1:, cv2.CC_STAT_AREA]))
            for part in range(1, count):
                if part != largest and stats[part, cv2.CC_STAT_AREA] < 50:
                    sub[parts == part] = 0
    if (final == 0).any():
        final = grow(final.astype(np.uint16), final == 0).astype(np.int32)
    before = final.copy()
    for _ in range(2):
        final = majority(final, 5)
    after = boxes(final)
    for value in list(table):
        if value not in after:
            final[before == value] = value
        else:
            keep_largest(final, value, after[value])
    if (final == 0).any():
        final = grow(final.astype(np.uint16), final == 0).astype(np.int32)

    for _ in range(4):
        leftover, lineless = remove_pockets(final)
        if not merge_pieces(final):
            break
    if leftover:
        problems.append(f"{leftover} small pockets in the line image could not be removed (thin necks): "
                        f"widen the narrow places or raise max_side_px")
    for value in lineless:
        problems.append(f"{table[value]['code']} is so thin that it is all border line: make it wider")

    # 9. Checks
    sizes, label_room = {}, {}
    final_boxes = boxes(final)
    for value, info in table.items():
        if value not in final_boxes:
            problems.append(f"{info['code']} ({info['name']}) ended up empty: give it a bigger area or move its seed")
            continue
        box = final_boxes[value]
        mask = np.zeros(final.shape, bool)
        area_slice = window(box, 0, final.shape)
        mask[area_slice] = final[area_slice] == value
        area = int(mask[area_slice].sum())
        sizes[info["code"]] = area
        count, _, _ = components(mask[area_slice])
        if count > 2:
            problems.append(f"{info['code']} is in {count - 1} pieces")
        x, y, radius = interior_point(mask, box)
        info.update(px=area, x=x, y=y, room=round(radius, 1))
        lon, lat = grid.lonlat(x, y)
        info["lonlat"] = [round(float(lon), 2), round(float(lat), 2)]
        info["km2"] = round(grid.km2(area))
        label_room[info["code"]] = radius
    neighbours = {}
    for a, b in ((final[:, 1:], final[:, :-1]), (final[1:, :], final[:-1, :])):
        different = a != b
        pairs = np.stack([np.minimum(a[different], b[different]), np.maximum(a[different], b[different])], axis=1)
        if len(pairs):
            unique, counts = np.unique(pairs, axis=0, return_counts=True)
            for (p, q), n in zip(unique.tolist(), counts.tolist()):
                neighbours[(p, q)] = neighbours.get((p, q), 0) + n
    adjacency = []
    for (p, q), length in sorted(neighbours.items()):
        a, b = table[p], table[q]
        adjacency.append([a["code"], b["code"], length])
        if length < 4 and "blocked" not in (a["kind"], b["kind"]):
            ys, xs = np.nonzero((final == p) & (cv2.dilate((final == q).astype(np.uint8), np.ones((3, 3), np.uint8)) > 0))
            lon, lat = grid.lonlat(float(xs.mean()), float(ys.mean())) if len(xs) else (float("nan"), float("nan"))
            warnings.append(f"{a['code']} and {b['code']} touch along only {length} px near {float(lon):.2f}, "
                            f"{float(lat):.2f}: they may or may not become neighbours; widen the contact or "
                            f"separate them (e.g. a small circle: ref painted by a third region)")
    for value, info in table.items():
        if info["kind"] == "land" and info.get("room", 99) < 7:
            warnings.append(f"{info['code']} is very small (room for a {2 * info['room']:.0f} px circle): "
                            f"units and names will be cramped")
    for code in sea_codes:
        touches = {pair[0] if pair[1] == code else pair[1] for pair in adjacency if code in pair[:2]}
        if not any(spec["land"].get(other) for other in touches):
            warnings.append(f"{code} touches no land region (a sea only fleets can cross)")

    # 10. The images
    edge = edges(final)
    cv2.imwrite(str(build_dir / "borders.png"), np.where(edge, LINE, 255).astype(np.uint8))
    np.save(build_dir / "labels.npy", final)
    # A little too wide towards the sea: the workshop cuts the water off at the region's own border.
    own = ((straits > 0) & (straits == final)).astype(np.uint8)
    wide = cv2.dilate(own, np.ones((7, 7), np.uint8)).astype(bool) & (~solid | (own > 0))
    cv2.imwrite(str(build_dir / "straits.png"), np.where(wide, 255, 0).astype(np.uint8))
    _preview(build_dir / "preview.png", final, edge, table)
    meta = {"width": grid.width, "height": grid.height, "km_per_px": grid.k, "x0": grid.x0, "y0": grid.y0,
            "lon0": grid.projection.lon0, "lat0": grid.projection.lat0,
            "table": {str(key): value for key, value in table.items()}, "adjacency": adjacency,
            "warnings": warnings, "problems": problems}
    (build_dir / "labels.json").write_text(json.dumps(meta, ensure_ascii=False, indent=0), encoding="utf-8")
    counts = {kind: sum(1 for item in table.values() if item["kind"] == kind) for kind in ("land", "sea", "blocked")}
    smallest = sorted((info["px"], info["code"]) for info in table.values() if info["kind"] == "land" and "px" in info)[:6]
    report = {"size": [grid.width, grid.height], "km_per_px": grid.k, "regions": counts,
              "smallest_land_px": smallest, "warnings": warnings, "problems": problems}
    if problems:
        raise GeoError(problems)
    return report


def _preview(path, final, edge, table, max_side=1800):
    rng = np.random.default_rng(7)
    palette = np.full((max(table) + 1, 3), 255, np.uint8)
    for value, info in table.items():
        if info["kind"] == "sea":
            palette[value] = (170 + rng.integers(0, 40), 200 + rng.integers(0, 30), 240)
        elif info["kind"] == "blocked":
            palette[value] = (150, 150, 150)
        else:
            palette[value] = (200 + rng.integers(0, 50), 185 + rng.integers(0, 50), 140 + rng.integers(0, 60))
    image = palette[final]
    image[edge] = 0
    scale = min(1.0, max_side / max(final.shape))
    picture = Image.fromarray(image)
    if scale < 1:
        thick = cv2.dilate(edge.astype(np.uint8), np.ones((2, 2), np.uint8)).astype(bool)
        image[thick] = 0
        picture = Image.fromarray(image).resize((int(final.shape[1] * scale), int(final.shape[0] * scale)), Image.LANCZOS)
    draw = ImageDraw.Draw(picture)
    try:
        font = ImageFont.truetype("arial.ttf", 15)
        small = ImageFont.truetype("arial.ttf", 12)
    except OSError:
        font = small = ImageFont.load_default()
    for info in table.values():
        if "x" not in info:
            continue
        text = info["name"] if info["kind"] == "blocked" else info["code"]
        use = small if info["kind"] == "blocked" else font
        box = draw.textbbox((0, 0), text, font=use)
        x, y = info["x"] * scale, info["y"] * scale
        draw.text((x - (box[2] - box[0]) / 2, y - (box[3] - box[1]) / 2 - 2), text,
                  fill=(0, 0, 90) if info["kind"] == "sea" else (0, 0, 0), font=use)
    picture.save(path)
