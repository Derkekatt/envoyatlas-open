"""Export only rule-engine fields, preserving the editor's stable IDs.

Geometry, source images and editing choices remain in the map template. The
strict Go adapter receives the resolved movement graph and named coast nodes.
"""
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy
import re


ID_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]*\Z")


def _valid_id(value):
    return isinstance(value, str) and bool(ID_PATTERN.fullmatch(value))


def validate_export_geometry(map_data, geometry_data, *, analysis=None):
    """Check the playable coverage through the editor's cached analysis."""
    from .geometry_repair import playable_shape
    from .map_symbols import geometry_analysis
    analysis = analysis if analysis is not None else geometry_analysis(geometry_data)
    from .open_sea import slot_ids
    # Open-area circles are rule provinces drawn inside their area's shape.
    region_ids = {region["id"] for region in map_data.get("regions", [])} - slot_ids(map_data)
    if region_ids != set(analysis.shapes):
        raise ValueError(gettext('Alle regioner må ha en gyldig form. Fordel ufordelte områder før kartet kan brukes.'))
    if geometry_data.get("unassigned"):
        raise ValueError(gettext('Fordel alle ufordelte områder før kartet kan brukes.'))
    if analysis.invalid_ids:
        raise ValueError(gettext('Rett ugyldige regionformer før kartet kan brukes.'))
    if any(shape.is_empty or not shape.is_valid or shape.geom_type not in {"Polygon", "MultiPolygon"}
           for shape in analysis.shapes.values()):
        raise ValueError(gettext('Alle regioner må ha en gyldig land- eller sjøform før kartet kan brukes.'))
    playable = playable_shape(geometry_data)
    coverage = analysis.coverage
    if playable.difference(coverage).area > 1e-5:
        raise ValueError(gettext('Kartet har glipper eller ufordelte områder. Fordel dem før kartet kan brukes.'))
    if coverage.difference(playable).area > 1e-5:
        raise ValueError(gettext('Regiongeometri ligger utenfor det spillbare kartområdet.'))
    if sum(shape.area for shape in analysis.shapes.values()) - coverage.area > 1e-5:
        raise ValueError(gettext('Regionene overlapper. Rett overlappene før kartet kan brukes.'))


def export_map(map_data, geometry_data=None, *, require_complete=True, analysis=None):
    """Return canonical GoDip JSON data without changing the saved template.

    An optional geometry snapshot refreshes suggestions through the same core
    used by the editor. Coast assignment and manual references must be resolved
    rather than silently becoming missing fleet connections in the export.
    """
    if geometry_data is not None:
        from .map_symbols import geometry_analysis
        from .connections import recompute_connections
        analysis = analysis if analysis is not None else geometry_analysis(geometry_data)
        if require_complete:
            validate_export_geometry(map_data, geometry_data, analysis=analysis)
        data = recompute_connections(map_data, geometry_data, analysis=analysis)
    else:
        data = deepcopy(map_data)
    from .open_sea import expand_for_export
    data, open_seas = expand_for_export(data)
    conflicts = data.get("connection_state", {}).get("conflicts", [])
    if require_complete and conflicts:
        messages = "; ".join(str(conflict.get("message", gettext('Uavklart forbindelse'))) for conflict in conflicts)
        raise ValueError((gettext('Forbindelsene må avklares før kartet kan brukes: %(messages)s') % {'messages': messages}))
    schema_version = data.get("schema_version", 1)
    if type(schema_version) is not int or schema_version != 1 or not _valid_id(data.get("id")):
        raise ValueError(gettext('Kartet må ha schema_version 1 og en stabil gyldig kart-ID.'))
    version = data.get("version")
    if type(version) is not int or version < 1:
        raise ValueError(gettext('Kartversjonen må være et heltall fra 1.'))
    exported = {"schema_version": 1, "id": data["id"], "version": version, "regions": [], "connections": []}
    region_ids, locations = set(), set()
    for region in data.get("regions", []):
        region_id = region.get("id")
        if not _valid_id(region_id) or region_id in region_ids:
            raise ValueError((gettext('Ugyldig eller gjentatt region-ID: %(region_id)r.') % {'region_id': region_id}))
        region_ids.add(region_id)
        locations.add(region_id)
        terrain = region.get("terrain")
        if terrain not in {"land", "coast", "sea", "blocked"}:
            raise ValueError((gettext('Region %(region_id)s må ha valgt terreng.') % {'region_id': region_id}))
        name = region.get("name", "")
        if not isinstance(name, str):
            raise ValueError((gettext('Region %(region_id)s må ha et tekstnavn.') % {'region_id': region_id}))
        sc = region.get("supply_center", False)
        if type(sc) is not bool or (terrain in {"sea", "blocked"} and sc):
            raise ValueError((gettext('Ugyldig forsyningssenter i region %(region_id)s.') % {'region_id': region_id}))
        if terrain == "blocked" and region.get("owner") not in (None, "", "Neutral"):
            raise ValueError((gettext('Blokkert område %(region_id)s kan ikke ha en eier.') % {'region_id': region_id}))
        item = {"id": region_id, "name": name, "terrain": terrain, "supply_center": sc}
        coasts = region.get("coasts", [])
        if not isinstance(coasts, list) or any(not _valid_id(coast) for coast in coasts) or len(set(coasts)) != len(coasts):
            raise ValueError((gettext('Region %(region_id)s har ugyldige eller gjentatte kyst-ID-er.') % {'region_id': region_id}))
        if coasts:
            if terrain != "coast":
                raise ValueError((gettext('Bare kystregioner kan ha separate kyster: %(region_id)s.') % {'region_id': region_id}))
            item["coasts"] = list(coasts)
            locations.update(f"{region_id}/{coast}" for coast in coasts)
        exported["regions"].append(item)
    if not region_ids:
        raise ValueError(gettext('Kartet må ha minst én region.'))
    by_id = {region["id"]: region for region in exported["regions"]}
    seen = set()
    for connection in data.get("connections", []):
        source, target = connection.get("from"), connection.get("to")
        modes = connection.get("modes", [])
        if source not in locations or target not in locations or source == target:
            raise ValueError((gettext('Forbindelsen %(source)r → %(target)r viser til en ukjent region eller kyst.') % {'source': source, 'target': target}))
        if not isinstance(modes, list) or not modes or any(mode not in {"army", "fleet"} for mode in modes):
            raise ValueError(gettext('En forbindelse må ha hær- eller flåtemodus.'))
        for mode in modes:
            key = (tuple(sorted((source, target))), mode)
            if key in seen:
                raise ValueError((gettext('Gjentatt forbindelse: %(source)s → %(target)s (%(mode)s).') % {'source': source, 'target': target, 'mode': mode}))
            seen.add(key)
            for location in (source, target):
                parts = location.split("/")
                region = by_id[parts[0]]
                named_coast = len(parts) == 2
                if region["terrain"] == "blocked":
                    raise ValueError(gettext('Blokkerte områder kan ikke ha hær- eller flåteforbindelser.'))
                if mode == "army" and (named_coast or region["terrain"] == "sea"):
                    raise ValueError(gettext('Hærforbindelser kan ikke gå gjennom sjø eller en separat flåtekyst.'))
                if mode == "fleet" and (region["terrain"] == "land" or (region.get("coasts") and not named_coast)):
                    raise ValueError(gettext('Flåteforbindelser må bruke sjø eller riktig navngitt kyst.'))
        exported["connections"].append({"from": source, "to": target, "modes": list(modes)})
    if open_seas:
        # Display metadata only; engine_runtime strips it for the Go adapter.
        from .open_sea import export_metadata
        exported.update(export_metadata(data))
    return exported
