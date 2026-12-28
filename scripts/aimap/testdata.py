"""A tiny invented world for the tests (no downloads): a continent in four
countries, one of them in two provinces, an «Old Empire» over the two western
ones in a historical snapshot, an off-map island and an islet too small to keep.

    lon  0-10 AAA | 10-20 BBB | 20-30 DDD | 30-40 CCC (North / South)   lat 0-12
    lon 44-47, lat 4-8: OFF (another country: off-map)
    lon 2-3.5, lat 2-3.5: Test Lake (inside the land)
"""
import json

from .sources import dataset_path


def _box(west, south, east, north):
    return {"type": "Polygon", "coordinates": [[[west, south], [east, south], [east, north], [west, north], [west, south]]]}


def _collection(features):
    return {"type": "FeatureCollection", "features": [{"type": "Feature", "properties": properties, "geometry": geometry}
                                                       for properties, geometry in features]}


def write(cache_home):
    """Write the datasets under AIMAP_HOME=cache_home (call with that set)."""
    countries = [({"ADM0_A3": code, "ISO_A3": code, "NAME": name, "CONTINENT": "Testland"}, _box(*box))
                 for code, name, box in (("AAA", "Alpha", (0, 0, 10, 12)), ("BBB", "Beta", (10, 0, 20, 12)),
                                         ("DDD", "Delta", (20, 0, 30, 12)), ("CCC", "Gamma", (30, 0, 40, 12)),
                                         ("OFF", "Offland", (44, 4, 47, 8)), ("ISL", "Islet", (20, 15, 20.3, 15.3)))]
    provinces = [({"adm0_a3": "CCC", "name": "North", "name_alt": "Upper"}, _box(30, 6, 40, 12)),
                 ({"adm0_a3": "CCC", "name": "South", "woe_name": "North"}, _box(30, 0, 40, 6))]
    land = [({}, _box(0, 0, 40, 12)), ({}, _box(44, 4, 47, 8)), ({}, _box(20, 15, 20.3, 15.3))]
    history = [({"NAME": "Old Empire", "SUBJECTO": "Old Empire", "PARTOF": None}, _box(0, 0, 20, 12)),
               ({"NAME": None}, _box(20, 0, 30, 12))]
    places = [({"name": name, "nameascii": name, "adm0_a3": code, "adm0name": country, "pop_max": population},
               {"type": "Point", "coordinates": point})
              for name, code, country, population, point in (("Alphaville", "AAA", "Alpha", 120000, [5, 6]),
                                                             ("Alphaport", "AAA", "Alpha", 900000, [1, 1]),
                                                             ("Gammaburg", "CCC", "Gamma", 50000, [35, 9]))]
    for name, features in (("ne/countries", countries), ("ne/provinces", provinces), ("ne/land", land),
                           ("hist/1914", history), ("ne/places", places),
                           ("ne/lakes", [({"name": "Test Lake", "featurecla": "Lake"}, _box(2, 2, 3.5, 3.5))])):
        path = dataset_path(name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(_collection(features)), encoding="utf-8")


SPEC = {
    "name": "Testland",
    "description": "The test continent.",
    "sources": {"history": "hist/1914"},
    "margin_km": 600,
    "max_side_px": 600,
    "land": {
        "WES": {"name": "West", "within": "h:Old Empire", "seeds": [[4, 6]]},
        "EAS": {"name": "East", "within": "h:Old Empire", "seeds": [[16, 6]]},
        "DDD": ["Delta", "c:DDD"],
        "CCN": ["Gamma North", "p:CCC/North"],
        "CCS": ["Gamma South", "p:CCC/*"],
    },
    "seas": {
        "NSEA": ["North Sea", [20, 16.5], [5, 15]],
        "SSEA": ["South Sea", [20, -4]],
        "WSEA": ["West Sea", [-5, 6]],
        "ESEA": ["East Sea", [42, 0]],
    },
    "offmap": {"names": [["Offland", 45.5, 6]]},
    "canals": ["DDD"],
    "supply_centres": ["DDD"],
    "nations": {
        "Westia": {"color": "#d1495b", "homes": {"WES": "F", "EAS": "F@SSEA"}},
        "Eastia": {"color": "#3a5fa8", "homes": {"CCN": "A", "CCS": "F"}},
    },
    "setup": {"name": "Testland – 2 nations", "description": "Two nations."},
}
