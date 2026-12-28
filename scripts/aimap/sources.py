"""Reference data: borders and coastlines, downloaded once into the cache.

Datasets (names used in spec.json and on the command line):

    ne/countries      Natural Earth 1:50m countries today (public domain)
    ne/countries-10m  the same in more detail (small countries, islands)
    ne/provinces      Natural Earth 1:10m provinces/states/regions today
    ne/land           Natural Earth 1:50m land (coastlines)
    ne/land-10m       the same in more detail
    ne/places         towns and cities today (points, for placing seeds)
    ne/lakes          Natural Earth 1:50m lakes (cut out of the land, so a
                      lake with a sea seed can be played; ne/lakes-10m: more)
    hist/<year>       historical borders from «historical-basemaps» by André
                      Ourednik (GPL-3.0): world_<year>.geojson, for example
                      hist/1914, hist/1815, hist/100, hist/bc200
    file:<path>       any GeoJSON the AI found and saved itself (a path, or one
                      relative to the project folder); used like hist/<year>
                      with h:<name> refs (the name is NAME, name, Name or title)

Only the JSON is read; nothing downloaded is ever run.
"""
import json
import math
import tempfile
import unicodedata
import urllib.request
from difflib import get_close_matches
from pathlib import Path

from .paths import cache_dir

NE_URL = "https://raw.githubusercontent.com/nvkelso/natural-earth-vector/master/geojson/"
HIST_URL = "https://raw.githubusercontent.com/aourednik/historical-basemaps/master/geojson/"
NATURAL_EARTH = {
    "ne/countries": ("ne_50m_admin_0_countries.geojson", "countries"),
    "ne/countries-10m": ("ne_10m_admin_0_countries.geojson", "countries"),
    "ne/provinces": ("ne_10m_admin_1_states_provinces.geojson", "provinces"),
    "ne/land": ("ne_50m_land.geojson", "land"),
    "ne/land-10m": ("ne_10m_land.geojson", "land"),
    "ne/places": ("ne_10m_populated_places_simple.geojson", "places"),
    "ne/lakes": ("ne_50m_lakes.geojson", "lakes"),
    "ne/lakes-10m": ("ne_10m_lakes.geojson", "lakes"),
}
# The snapshots in historical-basemaps (checked 15 December 2026).
HIST_YEARS = ("bc123000 bc10000 bc8000 bc5000 bc4000 bc3000 bc2000 bc1500 bc1000 bc700 bc500 bc400 bc323 "
              "bc300 bc200 bc100 bc1 100 200 300 400 500 600 700 800 900 1000 1100 1200 1279 1300 1400 1492 "
              "1500 1530 1600 1650 1700 1715 1783 1800 1815 1871 1872 1873 1878 1879 1880 1900 1914 1920 1930 "
              "1938 1945 1960 1994 2000 2010 2012").split()
LICENCES = {
    "ne": "Natural Earth (public domain), naturalearthdata.com",
    "hist": "historical-basemaps by André Ourednik (GPL-3.0), github.com/aourednik/historical-basemaps",
}
KM_PER_DEGREE = 111.32


class SourceError(ValueError):
    pass


def fold(text):
    """Compare names without accents, case or extra spaces."""
    text = unicodedata.normalize("NFKD", str(text or ""))
    text = "".join(c for c in text if not unicodedata.combining(c)).lower()
    return " ".join(text.replace("’", "'").replace("`", "'").split())


def dataset_info(name):
    """(file name, url, kind) for a dataset name."""
    if name.startswith("file:"):
        return Path(name[5:]).name, "", "history"
    if name in NATURAL_EARTH:
        file_name, kind = NATURAL_EARTH[name]
        return file_name, NE_URL + file_name, kind
    if name.startswith("hist/"):
        year = name.split("/", 1)[1].lower()
        if year not in HIST_YEARS:
            near = get_close_matches(year, HIST_YEARS, n=4, cutoff=0.3)
            raise SourceError(f"no historical snapshot {year!r}; nearest: {', '.join(near)}. "
                              f"All: {' '.join(HIST_YEARS)}")
        file_name = f"world_{year}.geojson"
        return file_name, HIST_URL + file_name, "history"
    raise SourceError(f"unknown dataset {name!r}; use one of {', '.join(NATURAL_EARTH)} or hist/<year>")


def dataset_path(name):
    if name.startswith("file:"):
        return Path(name[5:])
    file_name, _, _ = dataset_info(name)
    folder = "naturalearth" if name.startswith("ne/") else "historical"
    return cache_dir() / folder / file_name


def fetch(name, *, force=False, quiet=False):
    """Download a dataset into the cache (once). Returns its path."""
    path = dataset_path(name)
    if path.exists() and not force:
        return path
    _, url, _ = dataset_info(name)
    if not url:
        raise SourceError(f"{name}: the file does not exist")
    path.parent.mkdir(parents=True, exist_ok=True)
    if not quiet:
        print(f"downloading {name} from {url}", flush=True)
    request = urllib.request.Request(url, headers={"User-Agent": "EnvoyAtlas-map-workshop"})
    with urllib.request.urlopen(request, timeout=180) as response:
        data = response.read()
    try:
        json.loads(data.decode("utf-8", errors="replace"))
    except ValueError as error:
        raise SourceError(f"{name}: the download is not valid GeoJSON ({error})") from None
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False, suffix=".part") as handle:
        handle.write(data)
    Path(handle.name).replace(path)
    return path


class Feature:
    """One border shape: a country, a province, a historical state or a land mass."""

    __slots__ = ("key", "name", "aliases", "country", "extra", "geometry_json", "_shape", "rank")

    def __init__(self, key, name, aliases, country, extra, geometry_json, rank=None):
        self.key, self.name, self.country, self.extra, self.rank = key, name, country, extra, rank
        self.aliases = {fold(alias) for alias in aliases if alias and str(alias) != "-99"}
        self.geometry_json = geometry_json
        self._shape = None

    @property
    def shape(self):
        if self._shape is None:
            from shapely.geometry import shape
            self._shape = shape(self.geometry_json)
        return self._shape

    def matches(self, text):
        return fold(text) in self.aliases

    def area_km2(self):
        shape = self.shape
        if shape.is_empty:
            return 0.0
        lat = shape.centroid.y
        return abs(shape.area) * KM_PER_DEGREE ** 2 * math.cos(math.radians(lat))

    def centre(self):
        shape = self.shape
        point = shape.representative_point() if not shape.is_empty else None
        return (round(point.x, 2), round(point.y, 2)) if point is not None else (0.0, 0.0)


def _feature(kind, index, properties, geometry):
    p = properties or {}
    if kind == "countries":
        key = p.get("ADM0_A3") or p.get("ISO_A3") or str(index)
        aliases = [key, p.get("ISO_A3"), p.get("NAME"), p.get("NAME_LONG"), p.get("ADMIN"), p.get("NAME_EN"),
                   p.get("FORMAL_EN"), p.get("ABBREV")]
        extra = p.get("SUBREGION") or p.get("CONTINENT") or ""
        return Feature(key, p.get("NAME") or key, aliases, key, extra, geometry)
    if kind == "provinces":
        country = p.get("adm0_a3") or ""
        name = p.get("name") or p.get("name_en") or str(index)
        aliases = [name, p.get("name_en"), p.get("woe_name"), p.get("gn_name"), p.get("name_local")]
        aliases += str(p.get("name_alt") or "").split("|")
        extra = p.get("type_en") or p.get("type") or ""
        return Feature(f"{country}/{name}", name, aliases, country, extra, geometry)
    if kind == "places":
        name = p.get("name") or p.get("nameascii") or str(index)
        country = p.get("adm0_a3") or p.get("sov_a3") or ""
        population = p.get("pop_max") or 0
        return Feature(name, name, [name, p.get("nameascii"), p.get("namealt")], country,
                       f"{p.get('adm0name') or country}, pop {population:,}", geometry, rank=population)
    if kind == "lakes":
        name = p.get("name") or p.get("name_en") or ""
        return Feature(name or f"#{index}", name or f"#{index}", [name, p.get("name_en"), p.get("name_alt")], "",
                       p.get("featurecla") or "Lake", geometry)
    if kind == "history":
        name = str(p.get("NAME") or p.get("name") or p.get("Name") or p.get("NAME_EN") or p.get("name_en")
                   or p.get("title") or "")
        extra = " / ".join(str(value) for value in (p.get("SUBJECTO"), p.get("PARTOF"))
                           if value and value != name) or ""
        return Feature(name or f"#{index}", name or f"#{index}", [name, p.get("ABBREVN")], name, extra, geometry)
    return Feature(str(index), "", [], "", "", geometry)


_LOADED = {}


def load(name):
    """All features of a dataset (downloads it the first time)."""
    if name in _LOADED:
        return _LOADED[name]
    path = fetch(name)
    _, _, kind = dataset_info(name)
    # Some historical files contain a few bytes that are not UTF-8.
    data = json.loads(path.read_bytes().decode("utf-8", errors="replace"))
    features = []
    for index, item in enumerate(data.get("features", [])):
        if item.get("geometry"):
            feature = _feature(kind, index, item.get("properties"), item["geometry"])
            if kind == "history":
                properties = item.get("properties") or {}
                feature.aliases |= {f"subjecto={fold(properties.get('SUBJECTO'))}", f"partof={fold(properties.get('PARTOF'))}",
                                    fold(feature.key)}  # unnamed shapes are found as h:#<number>
            features.append(feature)
    _LOADED[name] = features
    return features


def kind_of(name):
    return dataset_info(name)[2]


def suggestions(text, features, n=5):
    names = sorted({feature.name for feature in features if feature.name})
    folded = {fold(name): name for name in names}
    return [folded[match] for match in get_close_matches(fold(text), list(folded), n=n, cutoff=0.5)]


def find(name, text="", *, country="", bbox=None, limit=60):
    """Rows for the 'find' command: the biggest matching features first."""
    features = load(name)
    rows = []
    wanted, country = fold(text), (country or "").upper()
    for feature in features:
        if country and feature.country.upper() != country:
            continue
        if wanted and not any(wanted in alias for alias in feature.aliases) and wanted not in fold(feature.key):
            continue
        if bbox:
            west, south, east, north = bbox
            left, bottom, right, top = feature.shape.bounds
            if right < west or left > east or top < south or bottom > north:
                continue
        rows.append(feature)
    rows.sort(key=lambda feature: -(feature.rank if feature.rank is not None else feature.area_km2()))
    return rows[:limit], len(rows)
