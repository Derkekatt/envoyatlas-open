"""Start positions belong to a reusable setup, never to the map template."""
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy
import re


ID = re.compile(r"[a-z0-9][a-z0-9_-]*\Z")
COLOR = re.compile(r"#[0-9a-fA-F]{6}\Z")


def empty_setup():
    return {"schema_version": 1, "nations": [], "territories": {},
            "supply_centers": {}, "homes": {}, "units": []}


# A home centre can belong to several countries (29 December 2026). ``homes``
# has the first of them, as in every older setup, and ``shared_homes`` the
# others: {region: [countries]}. That field is only there when it is needed.
# All of them have the same right. The engine gives a build to the one that owns
# the centre at that moment, so nobody can build where another country rules.

def home_nations(data, region_id):
    """The countries that have this supply centre as a home centre."""
    first = data.get("homes", {}).get(region_id)
    return [first, *data.get("shared_homes", {}).get(region_id, [])] if first else []


def homes_by_nation(data):
    """{country: [its home centres]}, also the ones it shares."""
    result = {nation["id"]: [] for nation in data.get("nations", [])}
    for region_id in data.get("homes", {}):
        for nation_id in home_nations(data, region_id):
            if nation_id in result:
                result[nation_id].append(region_id)
    return result


def set_homes(data, homes):
    """Store {region: [countries]}. A region without countries is no home centre."""
    data["homes"] = {region_id: nations[0] for region_id, nations in homes.items() if nations}
    shared = {region_id: nations[1:] for region_id, nations in homes.items() if len(nations) > 1}
    data.pop("shared_homes", None)
    if shared:
        data["shared_homes"] = shared


def validate_setup(data, map_rules, *, require_ready=False):
    """Validate a copy; an unfinished draft may have no countries or units."""
    if not isinstance(data, dict) or data.get("schema_version") != 1:
        raise ValueError(gettext('Startoppsettet må ha formatversjon 1.'))
    result = empty_setup()
    raw_nations = data.get("nations", [])
    if not isinstance(raw_nations, list):
        raise ValueError(gettext('Landlisten må være en liste.'))
    nation_ids, names = set(), set()
    for item in raw_nations:
        if not isinstance(item, dict):
            raise ValueError(gettext('Hvert land må ha ID, navn og farge.'))
        nation_id, name, color = item.get("id"), item.get("name"), item.get("color")
        if not isinstance(nation_id, str) or not ID.fullmatch(nation_id) or nation_id in nation_ids:
            raise ValueError(gettext('Land må ha forskjellige stabile ID-er.'))
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            raise ValueError(gettext('Landnavn må ha mellom 1 og 100 tegn.'))
        name = name.strip()
        if name.casefold() in names:
            raise ValueError(gettext('To spillbare land kan ikke ha samme navn.'))
        if not isinstance(color, str) or not COLOR.fullmatch(color):
            raise ValueError(gettext('Velg en gyldig farge for hvert land.'))
        nation_ids.add(nation_id)
        names.add(name.casefold())
        result["nations"].append({"id": nation_id, "name": name, "color": color.lower()})
    regions = {item["id"]: item for item in map_rules.get("regions", [])}
    homes = {}
    for field, label in (("territories", gettext('Territorium')), ("supply_centers", gettext('Startsenter')),
                         ("homes", gettext('Hjemmesenter')), ("shared_homes", gettext('Hjemmesenter'))):
        assignments = data.get(field, {})
        if not isinstance(assignments, dict) or field == "shared_homes" and not all(isinstance(value, list) for value in assignments.values()):
            raise ValueError((gettext('%(label)s må være en tilordning fra region til land.') % {'label': label}))
        for region_id, value in assignments.items():
            for nation_id in value if field == "shared_homes" else [value]:
                if region_id not in regions:
                    raise ValueError((gettext('%(label)s viser til ukjent region: %(region_id)s.') % {'label': label, 'region_id': region_id}))
                if regions[region_id].get("terrain") == "blocked":
                    raise ValueError((gettext('%(value1)s er blokkert og kan ikke ha eier, startsenter eller hjemmesenter.') % {'value1': regions[region_id].get('name', region_id)}))
                if nation_id not in nation_ids:
                    raise ValueError((gettext('%(label)s viser til et land som ikke finnes i oppsettet.') % {'label': label}))
                if field != "territories" and not regions[region_id].get("supply_center"):
                    raise ValueError((gettext('%(value1)s er ikke et forsyningssenter på grunnkartet.') % {'value1': regions[region_id].get('name', region_id)}))
                if field in {"homes", "shared_homes"}:
                    homes.setdefault(region_id, []).append(nation_id)
                else:
                    result[field][region_id] = nation_id
    # The first country stays first. The others follow the list of countries,
    # so the same choices are always stored in the same way.
    order = {nation["id"]: index for index, nation in enumerate(result["nations"])}
    set_homes(result, {region_id: [first, *sorted(set(others) - {first}, key=order.get)] for region_id, (first, *others) in homes.items()})
    units = data.get("units", [])
    if not isinstance(units, list):
        raise ValueError(gettext('Startenheter må være en liste.'))
    occupied = set()
    from .open_sea import kinds as open_area_kinds
    oceans = open_area_kinds(map_rules)
    for unit in units:
        if not isinstance(unit, dict) or not isinstance(unit.get("region"), str):
            raise ValueError(gettext('En startenhet må ha region, land og enhetstype.'))
        location = unit["region"]
        parts = location.split("/")
        base = parts[0]
        if len(parts) > 2 or base not in regions:
            raise ValueError((gettext('Startenheten viser til en ukjent region: %(location)s.') % {'location': location}))
        region = regions[base]
        if region.get("terrain") == "blocked":
            raise ValueError((gettext('%(value1)s er blokkert og kan ikke ha enheter.') % {'value1': region.get('name', base)}))
        if oceans.get(base) == "sea":
            raise ValueError(gettext('%(name)s er et åpent hav. Plasser flåten i en av sirklene.') % {'name': region.get('name', base)})
        if base in oceans:
            raise ValueError(gettext('%(name)s er et åpent landområde. Plasser enheten i en av sirklene.') % {'name': region.get('name', base)})
        kind, nation = unit.get("type"), unit.get("nation")
        if nation not in nation_ids or kind not in {"Army", "Fleet"}:
            raise ValueError(gettext('Velg et eksisterende land og hær eller flåte for enheten.'))
        named = len(parts) == 2
        if kind == "Army" and (named or region["terrain"] not in {"land", "coast"}):
            raise ValueError(gettext('En hær må stå i en land- eller kystregion, uten kystkode.'))
        if kind == "Fleet":
            coasts = region.get("coasts", [])
            if region["terrain"] not in {"coast", "sea"}:
                raise ValueError(gettext('En flåte kan ikke stå i innland.'))
            if coasts and (not named or parts[1] not in coasts):
                raise ValueError((gettext('Velg riktig separat kyst for flåten i %(value1)s.') % {'value1': region.get('name', base)}))
            if named and (not coasts or parts[1] not in coasts):
                raise ValueError(gettext('Flåten viser til en kyst som ikke finnes på kartet.'))
        if base in occupied:
            raise ValueError(gettext('Det kan stå høyst én startenhet per provins, også ved separate kyster.'))
        occupied.add(base)
        result["units"].append({"region": location, "nation": nation, "type": kind})
    if require_ready:
        issues = _ready_issues(result)
        if issues:
            raise ValueError(" ".join(issues))
    return result


def setup_counts(data):
    counts = {nation["id"]: {"territories": 0, "supply_centers": 0, "homes": 0, "units": 0}
              for nation in data.get("nations", [])}
    for field in ("territories", "supply_centers"):
        for nation in data.get(field, {}).values():
            if nation in counts:
                counts[nation][field] += 1
    for nation, places in homes_by_nation(data).items():
        counts[nation]["homes"] = len(places)
    for unit in data.get("units", []):
        if unit.get("nation") in counts:
            counts[unit["nation"]]["units"] += 1
    return counts


def suggested_start_units_mode(data):
    """An empty unit list is prepared for player choices, not invented armies."""
    return "setup" if data.get("units") else "players"


def _ready_issues(data, *, require_units=True):
    issues = []
    if len(data["nations"]) < 2:
        issues.append(gettext('Legg til minst to spillbare land før partiet åpnes.'))
    counts, homes = setup_counts(data), homes_by_nation(data)
    for nation in data["nations"]:
        requirements = [("homes", gettext("hjemmesenter")), ("supply_centers", gettext("startsenter"))]
        if require_units:
            requirements.append(("units", gettext("startenhet")))
        missing = [label for field, label in requirements if not counts[nation["id"]][field]]
        if missing:
            issues.append(gettext("%(name)s mangler %(requirements)s.") % {
                "name": nation["name"], "requirements": ", ".join(missing)})
        elif not require_units and not any(data["supply_centers"].get(place) == nation["id"] for place in homes[nation["id"]]):
            issues.append((gettext('%(name)s mangler et eid hjemmesenter som startsted.') % {'name': nation['name']}))
    return issues


def setup_issues(data, map_rules, *, require_units=True):
    try:
        normalized = validate_setup(data, map_rules)
    except (ValueError, TypeError, KeyError) as error:
        return [str(error)]
    return _ready_issues(normalized, require_units=require_units)


def publication_issues(data, map_rules):
    """What a setup still lacks before it can be published, made official or played.

    The same check is used by the catalogue card, «Publiser» and «Gjør offisielt»,
    so the list shown in advance is exactly what the buttons would refuse."""
    return setup_issues(data, map_rules, require_units=suggested_start_units_mode(data) != "players")


MISSING_SHOWN = 10


def missing_overflow(issues):
    """How many issues are left out of a short list of the first MISSING_SHOWN."""
    return max(0, len(issues) - MISSING_SHOWN)


def export_setup(setup_or_data, map_rules=None, *, setup_id=None, require_ready=True):
    """Canonical bridge setup. Country names/colors and ownership stay outside."""
    if hasattr(setup_or_data, "setup_data"):
        data = setup_or_data.setup_data
        map_rules = setup_or_data.map_rules if map_rules is None else map_rules
        setup_id = str(setup_or_data.id) if setup_id is None else setup_id
    else:
        data = setup_or_data
    if not isinstance(map_rules, dict) or not isinstance(setup_id, str) or not ID.fullmatch(setup_id):
        raise ValueError(gettext('Eksport krever et låst kart og en stabil startoppsett-ID.'))
    normalized = validate_setup(data, map_rules, require_ready=require_ready)
    # GoDip defaults home centers to their home owner. Include neutral centers
    # explicitly so SC ownership is genuinely independent from home ownership.
    centers = {region["id"]: normalized["supply_centers"].get(region["id"], "Neutral")
               for region in map_rules["regions"] if region.get("supply_center")}
    return {"id": setup_id, "map_id": map_rules["id"], "map_version": map_rules["version"],
            "nations": [nation["id"] for nation in normalized["nations"]],
            "homes": homes_by_nation(normalized), "supply_centers": centers, "units": deepcopy(normalized["units"])}
