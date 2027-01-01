"""Move a start setup to another finished map version (21 December 2026).

A setup stores its own frozen copy of the map. When the map is corrected
later, for example a strait made into an amphibious region, the author would
otherwise have to build the whole setup again. Here the countries, owners,
centres and units are carried over by region ID. Whatever no longer fits the
new map is left out and listed before anything is saved.

Existing parties keep their own locked copies and are never changed.
"""
from copy import deepcopy

from django.db.models import Q
from django.db.models.fields.json import KeyTextTransform, KeyTransform
from django.utils.translation import gettext

from .setup_service import home_nations, set_homes, validate_setup

FIELDS = ("territories", "supply_centers", "homes")


def _labels():
    return {"territories": gettext('Territorium'), "supply_centers": gettext('Startsenter'),
            "homes": gettext('Hjemmesenter'), "units": gettext('Startenhet')}


def _fleet_reach(rules):
    """The regions that a fleet reaches directly from each place."""
    reach = {}
    for edge in rules.get("connections", []):
        if "fleet" in edge.get("modes", []):
            for here, there in ((edge["from"], edge["to"]), (edge["to"], edge["from"])):
                reach.setdefault(here, set()).add(there.partition("/")[0])
    return reach


def _coast_that_took_over(base, coasts, before, now, regions):
    """The one coast that still reaches everything a fleet in the plain region reached, or None.

    A region gets a second coast when it also meets the water inside an
    amphibious neighbour. The fleet stays on the side where it stood.
    """
    wanted = {region_id for region_id in before.get(base, ()) if region_id in regions}
    sides = [code for code in coasts if wanted and wanted <= now.get(f"{base}/{code}", set())]
    return sides[0] if len(sides) == 1 else None


def carry_setup(setup_data, old_rules, new_rules):
    """Return (carried setup data, list of left-out or changed items).

    Each item has ``field``, ``label``, ``region``, ``nation`` and ``reason``
    (and ``changed`` when a unit was kept with an adjusted coast).
    """
    data = validate_setup(setup_data, old_rules)
    nations = {item["id"]: item["name"] for item in data["nations"]}
    old_names = {item["id"]: item.get("name") or item["id"] for item in old_rules.get("regions", [])}
    regions = {item["id"]: item for item in new_rules.get("regions", [])}
    labels = _labels()
    before, now = _fleet_reach(old_rules), _fleet_reach(new_rules)
    result = {"schema_version": 1, "nations": deepcopy(data["nations"]), "territories": {},
              "supply_centers": {}, "homes": {}, "units": []}
    report = []

    def note(field, region_id, nation_id, reason, **extra):
        report.append({"field": field, "label": labels[field], "region": old_names.get(region_id, region_id),
                       "nation": nations.get(nation_id, nation_id), "reason": reason, **extra})

    homes = {}
    for field in FIELDS:
        for region_id, owner in data[field].items():
            region = regions.get(region_id)
            for nation_id in home_nations(data, region_id) if field == "homes" else [owner]:
                if region is None:
                    note(field, region_id, nation_id, gettext('Regionen finnes ikke på den nye kartversjonen.'))
                elif region.get("terrain") == "blocked":
                    note(field, region_id, nation_id, gettext('Regionen er blokkert på den nye kartversjonen.'))
                elif field != "territories" and not region.get("supply_center"):
                    note(field, region_id, nation_id, gettext('Regionen er ikke et forsyningssenter på den nye kartversjonen.'))
                elif field == "homes":
                    homes.setdefault(region_id, []).append(nation_id)
                else:
                    result[field][region_id] = nation_id
    set_homes(result, homes)
    for unit in data["units"]:
        base, _, coast = unit["region"].partition("/")
        region = regions.get(base)
        if region is None:
            note("units", base, unit["nation"], gettext('Regionen finnes ikke på den nye kartversjonen.'))
            continue
        location = unit["region"]
        coasts = region.get("coasts") or []
        if unit["type"] == "Fleet":
            # Only an unambiguous coast change is followed: the coast is gone
            # entirely, or a plain region now has exactly one named coast, or
            # exactly one that reaches what the fleet reached before.
            if coast and not coasts:
                location = base
            elif not coast and len(coasts) == 1:
                location = f"{base}/{coasts[0]}"
            elif not coast and (side := _coast_that_took_over(base, coasts, before, now, regions)):
                location = f"{base}/{side}"
        candidate = {**unit, "region": location}
        try:
            validate_setup({"schema_version": 1, "nations": data["nations"], "units": [candidate]}, new_rules)
        except (ValueError, TypeError, KeyError) as error:
            note("units", base, unit["nation"], str(error))
            continue
        if location != unit["region"]:
            note("units", base, unit["nation"], gettext('Flåten står nå på kysten som finnes på den nye kartversjonen.'), changed=True)
        result["units"].append(candidate)
    return validate_setup(result, new_rules), report


def referenced_share(setup_data, new_rules):
    """How many of the regions the setup uses exist on the new map (0–1)."""
    used = {region_id for field in FIELDS for region_id in setup_data.get(field, {})}
    used |= {unit["region"].partition("/")[0] for unit in setup_data.get("units", [])}
    if not used:
        return 1.0
    known = {item["id"] for item in new_rules.get("regions", [])}
    return len(used & known) / len(used)


def _own_maps_q(request):
    from .map_access import local_workshop
    own = Q(owner=request.user)
    if local_workshop(request):
        own |= Q(owner__isnull=True)
    return Q(is_builtin=False) & own


def candidate_versions(request, setup):
    """Finished map versions the setup can move to, without loading any map.

    The user's own maps offer their newest finished version. Public maps
    offer their published finished version: the setup's own source map and
    the official maps. The version the setup already uses is left out.
    """
    from .map_access import available_maps
    from .models import MapVersion
    heavy = ("map_data", "geometry_data", "editor_state", "published_data")
    current = (setup.map_template_id, setup.map_rules.get("version"))
    own_q = _own_maps_q(request)
    maps = available_maps(request)
    own = {board.pk: board for board in maps.filter(own_q).defer(*heavy)}
    newest = {}
    for row in (MapVersion.objects.filter(map_template_id__in=own).order_by("map_template_id", "-version")
                .values("map_template_id", "version", "name")):
        newest.setdefault(row["map_template_id"], row)
    rows = [{"map_id": map_id, "version": row["version"], "name": row["name"], "official": False, "own": True}
            for map_id, row in newest.items()]
    public = (maps.exclude(own_q).filter(Q(is_builtin=True) | Q(pk=setup.map_template_id))
              .filter(published_data__completed=True).defer(*heavy)
              .annotate(_public_version=KeyTextTransform("version", KeyTransform("map_data", "published_data")),
                        _public_name=KeyTextTransform("name", "published_data")))
    for board in public:
        try:
            version = int(board._public_version)
        except (TypeError, ValueError):
            continue
        rows.append({"map_id": board.pk, "version": version, "name": board._public_name or board.name,
                     "official": board.is_builtin, "own": False})
    rows = [row for row in rows if (row["map_id"], row["version"]) != current]
    for row in rows:
        row["source"] = row["map_id"] == setup.map_template_id
        row["key"] = f"{row['map_id']}:{row['version']}"
    rows.sort(key=lambda row: (not row["source"], not row["official"], row["name"].casefold(), -row["version"]))
    return rows


def parse_choice(value):
    """``"<map id>:<version>"`` from the form, or None."""
    import uuid
    map_id, _, version = str(value or "").rpartition(":")
    try:
        return uuid.UUID(map_id), int(version)
    except (ValueError, TypeError):
        return None


def target_snapshot(request, setup, choice):
    """Return (map template, frozen snapshot) for one offered choice, or raise ValueError."""
    if choice is None or not any(row["map_id"] == choice[0] and row["version"] == choice[1]
                                 for row in candidate_versions(request, setup)):
        raise ValueError(gettext('Velg en av de ferdige kartversjonene i listen.'))
    from .map_access import available_maps, published_map_view
    from .map_snapshots import snapshot_map
    board = published_map_view(request, available_maps(request).get(pk=choice[0]))
    return board, snapshot_map(board, version=choice[1])
