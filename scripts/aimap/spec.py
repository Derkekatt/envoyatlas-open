"""spec.json: the one file that describes a map project. See GUIDE.md, «The spec».

Short forms keep the file small:
    "land": {"MOR": ["Morocco", "c:MAR"]}                 name + area refs
    "seas": {"GOG": ["Gulf of Guinea", [-4, 2.5], [1, 1]]} name + seed points
The long forms are objects: {"name", "area", "within", "seeds", "sc"}.
"""
import json
import re
from pathlib import Path

from .sources import fold

CODE = re.compile(r"[A-Z][A-Z0-9_]{0,9}\Z")
COLOUR = re.compile(r"#[0-9a-fA-F]{6}\Z")
UNIT = re.compile(r"(A|F)(@[A-Z][A-Z0-9_]{0,9})?\Z")
DEFAULT_SOURCES = {"countries": "ne/countries", "provinces": "ne/provinces", "land": "", "lakes": "ne/lakes",
                   "history": ""}
# land "" = ne/land, or ne/land-10m when the countries are the 10m set.
# lakes are cut out of the land ("" = none): unseeded lakes are filled again by the regions around them.


class SpecError(ValueError):
    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))


def slug(name):
    text = fold(name)
    text = re.sub(r"[^a-z0-9]+", "-", text).strip("-")
    return text or "nation"


def _point(value):
    return (isinstance(value, (list, tuple)) and len(value) == 2
            and all(isinstance(number, (int, float)) for number in value)
            and -180 <= value[0] <= 360 and -90 <= value[1] <= 90)


def _refs(value):
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return list(value)
    raise TypeError


def _region(code, value, *, sea, problems):
    where = f"{'seas' if sea else 'land'}.{code}"
    if isinstance(value, list):
        if not value or not isinstance(value[0], str):
            problems.append(f"{where}: a list must start with the region's name")
            return None
        if sea:
            value = {"name": value[0], "seeds": value[1:]}
        else:
            value = {"name": value[0], "area": value[1:]}
    if not isinstance(value, dict):
        problems.append(f"{where}: give a list [name, ...] or an object {{\"name\": ...}}")
        return None
    unknown = set(value) - {"name", "area", "within", "seeds", "sc", "note"}
    if unknown:
        problems.append(f"{where}: unknown fields {sorted(unknown)}")
    name = value.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
        problems.append(f"{where}: the name must be 1-100 characters")
        name = code
    try:
        area, within = _refs(value.get("area")), _refs(value.get("within"))
    except TypeError:
        problems.append(f"{where}: 'area' and 'within' are a ref string or a list of ref strings")
        area, within = [], []
    if len(within) > 1:
        problems.append(f"{where}: 'within' is one ref (combine with ' & ' or ' - ' if needed)")
    seeds = value.get("seeds") or []
    if not isinstance(seeds, list) or not all(_point(point) for point in seeds):
        problems.append(f"{where}: seeds are [longitude, latitude] pairs")
        seeds = []
    if sea and not seeds and not area:
        problems.append(f"{where}: a sea needs at least one seed point in open water (or an 'area')")
    if not sea and not area and not seeds:
        problems.append(f"{where}: a land region needs an 'area' or 'seeds' with 'within'")
    if not sea and seeds and not within and not area:
        problems.append(f"{where}: seeds need 'within' (the shape the seeds share between them)")
    return {"code": code, "name": name.strip(), "area": area, "within": within[0] if within else "",
            "seeds": [tuple(point) for point in seeds], "sc": bool(value.get("sc"))}


def parse(data, *, base_codes=None):
    """Check a spec (a dict) and return the normalised form. Raises SpecError."""
    problems = []
    if not isinstance(data, dict):
        raise SpecError(["spec.json must be a JSON object"])
    known = {"name", "description", "sources", "frame", "margin_km", "projection", "km_per_px", "max_side_px",
             "min_island_km2", "land", "seas", "offmap", "canals", "straits", "coast_names", "supply_centres", "nations",
             "setup", "base", "notes", "references"}
    unknown = set(data) - known
    if unknown:
        problems.append(f"unknown top-level fields {sorted(unknown)} (put free text in 'notes')")
    name = data.get("name")
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
        problems.append("name: the map's name must be 1-100 characters")
        name = "Map"
    description = data.get("description") or ""
    if not isinstance(description, str) or len(description) > 2000:
        problems.append("description: text of at most 2000 characters")
        description = ""
    sources = dict(DEFAULT_SOURCES)
    if not isinstance(data.get("sources", {}), dict):
        problems.append("sources: an object such as {\"history\": \"hist/1914\"}")
    else:
        for key, value in (data.get("sources") or {}).items():
            if key not in sources or not isinstance(value, str):
                problems.append(f"sources.{key}: unknown source (use {', '.join(DEFAULT_SOURCES)})")
            else:
                sources[key] = value

    base = data.get("base") or ""
    land, seas, codes = {}, {}, set()
    if base:
        if data.get("land") or data.get("seas"):
            problems.append("base: a project made from an existing map takes its regions from that map; "
                            "remove 'land' and 'seas'")
        codes = set(base_codes or ())
    else:
        for group, target, sea in (("land", land, False), ("seas", seas, True)):
            raw = data.get(group) or {}
            if not isinstance(raw, dict):
                problems.append(f"{group}: an object of CODE: region")
                continue
            for code, value in raw.items():
                if not CODE.fullmatch(code) or code.startswith("X_"):
                    problems.append(f"{group}.{code}: codes are 1-10 of A-Z, 0-9, _ and start with a letter (not X_)")
                    continue
                if code in codes:
                    problems.append(f"{group}.{code}: the code is used twice")
                    continue
                region = _region(code, value, sea=sea, problems=problems)
                if region:
                    codes.add(code)
                    target[code] = region
        if not land:
            problems.append("land: the map needs land regions")
        names = {}
        for region in list(land.values()) + list(seas.values()):
            key = fold(region["name"])
            if key in names:
                problems.append(f"{region['code']}: the name {region['name']!r} is also used by {names[key]}")
            names[key] = region["code"]
    land_codes = set(land) if not base else codes

    frame = data.get("frame") or {}
    bbox = frame.get("bbox") if isinstance(frame, dict) else None
    if bbox is not None and not (isinstance(bbox, list) and len(bbox) == 4 and all(isinstance(v, (int, float)) for v in bbox)
                                 and bbox[0] < bbox[2] and bbox[1] < bbox[3]):
        problems.append("frame.bbox: [west, south, east, north] in degrees")
        bbox = None
    margin = data.get("margin_km", 300)
    if isinstance(margin, (int, float)):
        margin = [margin] * 4
    if not (isinstance(margin, list) and len(margin) == 4 and all(isinstance(v, (int, float)) and v >= 0 for v in margin)):
        problems.append("margin_km: a number or [left, right, bottom, top] in km")
        margin = [300] * 4
    projection = data.get("projection") or {}
    if not isinstance(projection, dict) or any(not isinstance(projection.get(k, 0), (int, float)) for k in ("lon0", "lat0")):
        problems.append("projection: {\"lon0\": degrees, \"lat0\": degrees}")
        projection = {}
    km_per_px = data.get("km_per_px")
    if km_per_px is not None and not (isinstance(km_per_px, (int, float)) and 0.05 <= km_per_px <= 100):
        problems.append("km_per_px: a number between 0.05 and 100")
        km_per_px = None
    max_side = data.get("max_side_px", 2600)
    if not isinstance(max_side, int) or not 600 <= max_side <= 4000:
        problems.append("max_side_px: a whole number from 600 to 4000")
        max_side = 2600
    min_island = data.get("min_island_km2")
    if min_island is not None and not (isinstance(min_island, (int, float)) and min_island >= 0):
        problems.append("min_island_km2: a number of km² (0 or more)")
        min_island = None

    offmap = data.get("offmap") or {}
    offmap_names, offmap_water = [], []
    if not isinstance(offmap, dict):
        problems.append("offmap: {\"names\": [[name, lon, lat]], \"water\": [[lon, lat]]}")
    else:
        for item in offmap.get("names") or []:
            if (isinstance(item, list) and len(item) == 3 and isinstance(item[0], str) and 1 <= len(item[0].strip()) <= 100
                    and _point(item[1:])):
                offmap_names.append((item[0].strip(), item[1], item[2]))
            else:
                problems.append(f"offmap.names: {item!r} is not [name, lon, lat]")
        for item in offmap.get("water") or []:
            if _point(item):
                offmap_water.append(tuple(item))
            else:
                problems.append(f"offmap.water: {item!r} is not [lon, lat]")

    canals = data.get("canals") or []
    if not isinstance(canals, list) or any(code not in land_codes for code in canals):
        problems.append("canals: a list of land region codes (each gets one coast for all its seas)")
        canals = [code for code in canals if code in land_codes] if isinstance(canals, list) else []
    straits, raw_straits = {}, data.get("straits") or {}
    if not isinstance(raw_straits, dict):
        problems.append("straits: {REGION: ref or [refs]} (the water that belongs to the region)")
        raw_straits = {}
    for code, value in raw_straits.items():
        try:
            straits[code] = _refs(value)
        except TypeError:
            straits[code] = []
        if base:
            problems.append(f"straits.{code}: not for a copied map; merge land and sea in the map workshop (step 2)")
        elif code not in land_codes or not straits[code]:
            problems.append(f"straits.{code}: a land region code with a ref (or a list of refs) for its water")
    coast_names = data.get("coast_names") or {}
    if not isinstance(coast_names, dict):
        problems.append("coast_names: {REGION: {SEA: \"North\"}}")
        coast_names = {}
    for code, names in coast_names.items():
        if code not in land_codes or not isinstance(names, dict) or not all(
                isinstance(name, str) and 1 <= len(name.strip()) <= 100 for name in names.values()):
            problems.append(f"coast_names.{code}: {{SEA_CODE: \"name\"}} for a land region")

    centres = data.get("supply_centres") or []
    if not isinstance(centres, list) or any(code not in land_codes for code in centres):
        bad = [code for code in centres if code not in land_codes] if isinstance(centres, list) else centres
        problems.append(f"supply_centres: land region codes only (not {bad})")
        centres = [code for code in centres if code in land_codes] if isinstance(centres, list) else []
    centres = list(dict.fromkeys(centres + [code for code, region in land.items() if region["sc"]]))

    nations, owner_of_home = [], {}
    raw_nations = data.get("nations") or {}
    if not isinstance(raw_nations, dict):
        problems.append("nations: an object of \"Name\": {color, homes, territory}")
        raw_nations = {}
    ids = set()
    for nation_name, value in raw_nations.items():
        where = f"nations.{nation_name}"
        if not isinstance(value, dict):
            problems.append(f"{where}: an object with color and homes")
            continue
        unknown = set(value) - {"color", "homes", "territory", "units", "id"}
        if unknown:
            problems.append(f"{where}: unknown fields {sorted(unknown)}")
        if not 1 <= len(nation_name.strip()) <= 100:
            problems.append(f"{where}: the name must be 1-100 characters")
        nation_id = value.get("id") or slug(nation_name)
        if not re.fullmatch(r"[a-z0-9][a-z0-9_-]*", nation_id) or nation_id in ids:
            problems.append(f"{where}: id {nation_id!r} must be unique, lowercase a-z, 0-9, - or _")
        ids.add(nation_id)
        colour = value.get("color", "")
        if not isinstance(colour, str) or not COLOUR.fullmatch(colour):
            problems.append(f"{where}: color is #rrggbb")
        homes = value.get("homes") or {}
        units = value.get("units") or {}
        for field, items in (("homes", homes), ("units", units)):
            if not isinstance(items, dict):
                problems.append(f"{where}.{field}: {{REGION: \"A\" | \"F\" | \"F@SEA\" | \"\"}}")
                continue
            for code, unit in items.items():
                if code not in land_codes:
                    problems.append(f"{where}.{field}.{code}: not a land region")
                elif unit and not (isinstance(unit, str) and UNIT.fullmatch(unit)):
                    problems.append(f"{where}.{field}.{code}: unit is A (army), F (fleet), F@SEA (fleet on the "
                                    f"coast by that sea) or \"\" (no unit)")
        if not isinstance(homes, dict) or not homes:
            problems.append(f"{where}: needs at least one home centre")
            homes = {}
        if not isinstance(units, dict):
            units = {}
        for code in homes:
            if code in owner_of_home:
                problems.append(f"{where}.homes.{code}: already a home of {owner_of_home[code]}")
            owner_of_home[code] = nation_name
        territory = value.get("territory") or []
        if not isinstance(territory, list) or any(code not in land_codes for code in territory):
            problems.append(f"{where}.territory: a list of land region codes")
            territory = []
        nations.append({"id": nation_id, "name": nation_name.strip(), "color": str(colour).lower(),
                        "homes": dict(homes), "territory": list(territory), "units": dict(units)})
    if raw_nations and len(nations) < 2:
        problems.append("nations: a setup needs at least two nations")
    for code in owner_of_home:
        if code in centres:
            problems.append(f"supply_centres.{code}: a home centre is already a supply centre; list only neutral ones")

    setup = data.get("setup") or {}
    if not isinstance(setup, dict):
        problems.append("setup: {\"name\": ..., \"description\": ...}")
        setup = {}
    setup_name = setup.get("name") or f"{name.strip()} – {len(nations)} nations"
    if not isinstance(setup_name, str) or not 1 <= len(setup_name) <= 100:
        problems.append("setup.name: 1-100 characters")
    if problems:
        raise SpecError(problems)
    return {
        "name": name.strip(), "description": description.strip(), "sources": sources, "base": base,
        "frame_bbox": bbox, "margin_km": margin, "projection": projection, "km_per_px": km_per_px,
        "max_side_px": max_side, "min_island_km2": min_island, "land": land, "seas": seas,
        "offmap_names": offmap_names, "offmap_water": offmap_water, "canals": list(canals),
        "straits": straits,
        "coast_names": {code: {sea: name.strip() for sea, name in names.items()} for code, names in coast_names.items()},
        "supply_centres": centres, "nations": nations,
        "setup": {"name": setup_name, "description": str(setup.get("description") or "").strip()},
        "references": data.get("references") or [],
    }


def dumps(data):
    """JSON with one region, sea or nation per line: short to read and easy to edit."""
    lines = ["{"]
    keys = list(data)
    for index, key in enumerate(keys):
        value, comma = data[key], "," if index < len(keys) - 1 else ""
        if isinstance(value, dict) and key in ("land", "seas", "straits", "nations", "coast_names") and value:
            items = list(value.items())
            lines.append(f" {json.dumps(key)}: {{")
            lines += [f"  {json.dumps(k, ensure_ascii=False)}: {json.dumps(v, ensure_ascii=False)}"
                      + ("," if i < len(items) - 1 else "") for i, (k, v) in enumerate(items)]
            lines.append(" }" + comma)
        else:
            lines.append(f" {json.dumps(key)}: {json.dumps(value, ensure_ascii=False)}{comma}")
    lines.append("}")
    return "\n".join(lines) + "\n"


def load(project):
    path = Path(project) / "spec.json"
    if not path.exists():
        raise SpecError([f"{path} does not exist; make it with: new <name>"])
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as error:
        raise SpecError([f"spec.json is not valid JSON: {error}"]) from None
    for key, value in (data.get("sources") or {}).items():
        if isinstance(value, str) and value.startswith("file:") and not Path(value[5:]).is_absolute():
            data["sources"][key] = "file:" + str((Path(project) / value[5:]).resolve())
    base_codes = None
    if data.get("base"):
        codes_file = Path(project) / "base" / "codes.json"
        if codes_file.exists():
            base_codes = json.loads(codes_file.read_text(encoding="utf-8")).get("codes", {}).keys()
    return parse(data, base_codes=base_codes)


TEMPLATE = {
    "name": "New map",
    "description": "One or two sentences shown in the map list. Say where the borders come from.",
    "references": ["Where the borders come from: datasets, web pages, books (for the next AI and the user)"],
    "notes": "Free text for the next AI: decisions, what is left to do.",
    "sources": {"countries": "ne/countries", "provinces": "ne/provinces", "land": "ne/land"},
    "margin_km": 300,
    "land": {
        "AAA": ["Example country", "c:FRA"],
        "BBB": ["Example provinces", "p:ESP/Cataluña,Aragón"],
    },
    "seas": {
        "SSS": ["Example Sea", [4.0, 40.0]],
    },
    "offmap": {"names": [], "water": []},
    "canals": [],
    "coast_names": {},
    "supply_centres": [],
    "nations": {},
    "setup": {"name": "", "description": ""},
}
