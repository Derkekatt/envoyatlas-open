"""Public positions and private orders for the existing game engine pipeline.

The locked map of a party never changes while it is played, yet every poll
used to rebuild and resend its full geometry (about 1 MB for the Europe map).
The play screen now loads that static map once (``static_map_payload``, cached
per map content and by the browser) and polls a compact, geometry-free state
(``screen_data(..., compact=True)``). The full format is kept unchanged for
older open pages and other callers.
"""
from django.utils.translation import gettext, gettext_lazy
from collections import OrderedDict
from copy import copy, deepcopy
from functools import lru_cache
import json
import threading

from django.utils import timezone
from django.utils.functional import SimpleLazyObject

from . import battles
from .coast_names import location_label
from .compression import pack
from .gameplay import KINDS, controls_every_country, order_sources, phase_action_nations, phase_key
from .party_rules import party_rules, victory_description
from .party_views import map_preview, region_colours
from .stored_layout import current_language, layout_fingerprint, static_layout
from .display_time import display_phase
from .coring import can_core, core_progress, engine_rights, public_core_context, validate_core
from .cosmetics import nation_cosmetics

# Per-region fields that depend on the game state. The static map keeps only
# neutral default colours; the compact state sends the regions that differ.
STATE_ONLY_REGION_FIELDS = ("sc_owner_name", "occupier", "occupier_name", "occupier_color",
                            "unit_x", "unit_y", "unit_type", "unit_color")
_STATIC_MAPS = OrderedDict()
_STATIC_LOCK = threading.Lock()
_STATIC_LIMIT = 8


class _MapFacts(OrderedDict):
    """Something small worked out from a party's map, kept per process.

    A drawing is most of what a game weighs, and a party's map never changes
    after the party is made. With these kept, neither the page that opens a
    game nor the question for news every 15 seconds has to read the drawing.
    """

    def __init__(self, make, limit=512):
        super().__init__()
        self.make, self.limit = make, limit

    def of(self, party):
        key = str(party.pk)
        with _STATIC_LOCK:
            if key in self:
                self.move_to_end(key)
                return self[key]
        value = self.make(party)
        with _STATIC_LOCK:
            self[key] = value
            while len(self) > self.limit:
                self.popitem(last=False)
        return value


def _coast_names(party):
    shapes = party.geometry_snapshot.get("objects", {}).get("regions", {}).get("geometries", [])
    return {"objects": {"regions": {"geometries": [
        {"id": shape.get("id"), "properties": {"coast_names": shape["properties"]["coast_names"]}}
        for shape in shapes if (shape.get("properties") or {}).get("coast_names")]}}}


_COAST_NAMES = _MapFacts(_coast_names)
_FINGERPRINTS = _MapFacts(lambda party: layout_fingerprint(party.map_snapshot, party.geometry_snapshot))


def coast_names_only(party):
    """The drawn map with nothing but the names of its coasts, for ``location_label``."""
    return _COAST_NAMES.of(party)


def map_fingerprint(party):
    """Content key of the locked map; about 9 ms to work out for the Europe map."""
    return _FINGERPRINTS.of(party)


def static_map_key(party, fingerprint=None):
    """Map content and language: names of coasts and the map notes are translated."""
    return f"{fingerprint or map_fingerprint(party)}-{current_language()}"


def static_map_payload(party, fingerprint=None):
    """Serialized static map (JSON and gzip), cached per map content and language.

    Contains only geometry, names, coasts, anchors and the map control notes:
    no position, ownership, orders or anything private. A content key keeps
    different parties and edited test maps apart. Built from the stored
    layout (stored_layout.py); in a web request a huge map that is not drawn
    yet raises LayoutPending, which the play screen answers with «Kartet tegnes …».
    """
    fingerprint = fingerprint or map_fingerprint(party)
    cache_key = static_map_key(party, fingerprint)
    with _STATIC_LOCK:
        entry = _STATIC_MAPS.get(cache_key)
        if entry is not None:
            _STATIC_MAPS.move_to_end(cache_key)
            return entry
    layout = static_layout(party.map_snapshot, party.geometry_snapshot, fingerprint=fingerprint)
    locations, coasts = layout["anchors"], layout["coasts"]
    preview = map_preview(party.map_snapshot, party.geometry_snapshot, None, layout=layout)
    for region in preview["regions"]:
        region.update({key: locations.get(region["id"], {}).get(key, 0) for key in ("x", "y")})
        for key in STATE_ONLY_REGION_FIELDS:
            region.pop(key, None)
    payload = {"fingerprint": fingerprint,
               "map": {"width": preview["width"], "height": preview["height"], "border_path": preview["border_path"],
                       "regions": preview["regions"], "coasts": coasts, "symbol_sizes": preview["symbol_sizes"]},
               "locations": list(locations.values()),
               "warnings": layout["warnings"]}
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
    entry = {"fingerprint": fingerprint, "key": cache_key, "body": body, "gzip": pack(body)}
    with _STATIC_LOCK:
        _STATIC_MAPS[cache_key] = entry
        while len(_STATIC_MAPS) > _STATIC_LIMIT:
            _STATIC_MAPS.popitem(last=False)
    return entry


def _compact_regions(board, data, game_view):
    """Only regions whose colours or occupation differ from the static map."""
    regions = board.get("regions", [])
    defaults = region_colours(regions)
    current = region_colours(regions, data, game_view=game_view)
    return {region_id: entry for region_id, entry in current.items() if entry != defaults.get(region_id)}


ACTION_NAMES = {"hold": gettext_lazy('Hold'), "move": gettext_lazy('Flytt'), "move_via_convoy": gettext_lazy('Flytt med konvoi'),
                "support_hold": gettext_lazy('Støtt en enhet som holder'), "support_move": gettext_lazy('Støtt en flytting'),
                "convoy": gettext_lazy('Konvoier en hær'), "retreat": gettext_lazy('Retrett'), "build": gettext_lazy('Bygg'), "disband": gettext_lazy('Fjern enhet'),
                "core": gettext_lazy('Gjør til byggesenter (coring)')}


def phase_label(phase):
    if not phase:
        return gettext('Venter på start')
    kind = phase.get("type")
    if kind == "StartUnits":
        return gettext('Oppstart – velg startenheter')
    season = gettext('Vår') if phase.get("season") == "Spring" else gettext('Høst')
    if kind == "Adjustment":
        season = gettext('Vinter')
    label = {"Movement": gettext('bevegelse (forhandling og ordre)'), "Retreat": gettext('retrett – bare fordrevne enheter'), "Adjustment": gettext('bygging og fjerning')}.get(kind, kind)
    return f"{season} {phase.get('year', '')} – {label}"


def order_text(order, board, geometry, units=None):
    """Descriptions reveal the issued order, never another player's draft."""
    loc = lambda value: location_label(board, geometry, value)
    source = order.get("from", "")
    unit = (units or {}).get(source, {})
    label = gettext('Flåten') if unit.get("type", order.get("unit_type")) == "Fleet" else gettext('Hæren')
    prefix = gettext('%(unit)s i %(location)s') % {'unit': label, 'location': loc(source)}
    kind = order.get("kind")
    if kind == "hold":
        return gettext('%(unit)s holder') % {'unit': prefix}
    if kind == "core":
        return gettext('%(unit)s gjør forsyningssenteret til byggesenter (coring)') % {'unit': prefix}
    if kind in {"move", "move_via_convoy", "retreat"}:
        verb = gettext('trekker seg tilbake til') if kind == "retreat" else gettext('flytter til')
        return f"{prefix} {verb} {loc(order.get('to', ''))}" + (gettext(' med konvoi') if kind == "move_via_convoy" else "")
    if kind == "support_hold":
        return (gettext('%(prefix)s støtter enheten i %(value2)s som holder') % {'prefix': prefix, 'value2': loc(order.get('target', ''))})
    if kind == "support_move":
        return (gettext('%(prefix)s støtter flytting fra %(value2)s til %(value3)s') % {'prefix': prefix, 'value2': loc(order.get('supported_from', '')), 'value3': loc(order.get('to', ''))})
    if kind == "convoy":
        return (gettext('%(prefix)s konvoierer hæren fra %(value2)s til %(value3)s') % {'prefix': prefix, 'value2': loc(order.get('supported_from', '')), 'value3': loc(order.get('to', ''))})
    if kind == "build":
        return (gettext('Bygg %(value1)s i %(value2)s') % {'value1': gettext('en flåte') if order.get('unit_type') == 'Fleet' else gettext('en hær'), 'value2': loc(source)})
    return (gettext('Fjern %(value1)s i %(value2)s') % {'value1': label.lower(), 'value2': loc(source)})


def outcome_text(result):
    if result == "CoreProgress:1/2":
        return gettext('Coring: 1 av 2 bevegelsesfaser fullført. Velg coring på nytt i neste bevegelsesfase for å fullføre.')
    if result in {"CoreCompleted", "CoreProgress:2/2"}:
        return gettext('Coring er fullført. Dette forsyningssenteret er nå et byggesenter for landet, så lenge det er eid og ledig og du har rett til å bygge.')
    interrupted = {
        "attack": gettext('Coring ble avbrutt av et angrep fra et annet land, selv om angrepet ikke lyktes.'),
        "unit_changed": gettext('Coring ble avbrutt fordi den samme enheten ikke ble stående i forsyningssenteret.'),
        "ownership_lost": gettext('Coring ble avbrutt fordi landet ikke lenger eier forsyningssenteret.'),
        "not_ordered": gettext('Coring ble avbrutt fordi enheten ikke fikk coring-ordre i neste bevegelsesfase.'),
        "ineligible": gettext('Coring ble avbrutt fordi forsyningssenteret ikke lenger oppfyller kravene.'),
    }
    if str(result).startswith("CoreInterrupted:"):
        return interrupted.get(str(result).partition(":")[2], gettext('Coring ble avbrutt. Fremdriften er tilbakestilt.'))
    if result == "CoreSupportNotAllowed":
        return gettext('En enhet som utfører coring, kan ikke motta støtte til forsvar. Coring forsvarer med styrke én.')
    if result in {None, "", "OK"}:
        return gettext('Ordren ble utført.')
    # The game master decided the battle (home/battles.py).
    if str(result).startswith("BattleLost:"):
        return gettext('Enheten tapte slaget og kom ikke fram.')
    if str(result).startswith("BattleDrawn:"):
        return gettext('Ingen vant slaget, så enheten kom ikke fram.')
    lower = str(result).lower()
    for token, message in (("bounce", gettext('Trekket ble stanset av en konflikt eller en forsvarende enhet.')),
                           ("supportbroken", gettext('Støtten ble brutt av et angrep.')),
                           ("invalidsupporteeorder", gettext('Den støttede enhetens ordre passet ikke med støtteordren. Støtte til hold krever at enheten blir stående; støtte til flytting må ha samme mål.')),
                           ("support", gettext('Støtten kunne ikke brukes i denne situasjonen.')),
                           ("convoy", gettext('Konvoien manglet en sammenhengende kjede eller ble brutt.')),
                           ("dislodg", gettext('Enheten ble fordrevet og må trekke seg tilbake eller fjernes.')),
                           ("illegal", gettext('Ordren var ikke lovlig i den behandlede stillingen.'))):
        if token in lower:
            return message
    return gettext('Ordren kunne ikke utføres etter spillreglene i denne stillingen.')


def location_geometry(party):
    """Display anchors and coasts of the stored layout (stored_layout.py).

    Automatic armies keep off hand-placed supply centres. A new copy per call.
    """
    layout = static_layout(party.map_snapshot, party.geometry_snapshot)
    return layout["anchors"], layout["coasts"]


def adjustment_summary(party, nation, chosen=None):
    """``chosen``: how many orders the country has, when the caller knows it."""
    if party.position_data.get("phase", {}).get("type") != "Adjustment":
        return None
    centers = sum(owner == nation for owner in party.position_data.get("supply_centers", {}).values())
    count = sum(unit["nation"] == nation for unit in party.position_data.get("units", {}).values())
    allowed = max(0, centers - count)
    removals = max(0, count - centers)
    sites = len({place.split("/")[0] for place, unit in order_sources(party, nation).items() if unit["type"] == "build"})
    usable = min(allowed, sites)
    if chosen is None:
        chosen = party.phase_orders.filter(phase_key=phase_key(party), nation=nation,
            order__kind="build" if allowed else "disband").count()
    if removals:
        explanation = (gettext('Du må fjerne %(removals)s enheter. %(chosen)s er valgt; %(value3)s gjenstår.') % {'removals': removals, 'chosen': chosen, 'value3': max(0, removals - chosen)})
    elif allowed > sites:
        explanation = (gettext('Du har rett til %(allowed)s bygg, men bare %(sites)s ledige, eide byggesentre. %(value3)s bygg må stå ubrukt.') % {'allowed': allowed, 'sites': sites, 'value3': allowed - sites})
    else:
        explanation = (gettext('Du kan bygge %(allowed)s enheter og har %(sites)s tilgjengelige byggeplasser.') % {'allowed': allowed, 'sites': sites})
    return {"allowed_builds": allowed, "required_disbands": removals, "available_sites": sites,
            "usable_builds": usable, "unusable_builds": allowed - usable,
            "chosen": chosen, "remaining": max(0, (removals or usable) - chosen), "explanation": explanation}


def _country_rows(party, rows):
    """A solo game: what every country still lacks, and where it can act.

    The play screen changes country when the player clicks one of ``places``.
    """
    from .party_service import start_selection_status
    phase = party.position_data.get("phase", {}).get("type")
    acting = phase_action_nations(party) if party.status == "running" else set()
    given = {}
    for row in rows:
        given.setdefault(row["nation_id"], set()).add(row["province"])
    alive = set(party.position_data.get("supply_centers", {}).values()) | {
        unit["nation"] for key in ("units", "dislodged") for unit in party.position_data.get(key, {}).values()}
    start = party_rules(party)["start_units"]["nations"] if phase == "StartUnits" else {}
    result = []
    for country in party.setup_snapshot.get("nations", []):
        nation = country["id"]
        places, missing = [], 0
        if nation in start and nation in acting:
            places = start[nation]["allowed"]
            missing = 0 if start_selection_status(party, nation)["saved"] else start[nation]["count"]
        elif nation in acting:
            places = sorted(order_sources(party, nation))
            ordered = given.get(nation, set())
            missing = (adjustment_summary(party, nation, len(ordered))["remaining"] if phase == "Adjustment"
                       else len({place.split("/")[0] for place in places} - ordered))
        result.append({"id": nation, "name": country["name"], "color": country["color"], "places": places, "missing": missing,
                       "out": party.status != "waiting" and nation not in alive and phase != "StartUnits"})
    return result


def finished_phases(party):
    """(id, phase, skipped, time) of every finished phase, newest first.

    The database picks these out: the records hold the whole position before
    and after each phase, and a long game has more than a hundred of them.
    """
    rows = party.phase_history.order_by("-id").values_list("id", "before__phase", "after__processing__skipped", "processed_at")
    return [(record_id, phase or {}, skipped, processed_at) for record_id, phase, skipped, processed_at in rows]


def screen_data(party, nation, *, is_test=False, record=None, stage="after", compact=False, full_view=False):
    """Screen state. ``compact`` omits the static map; clients merge it locally.

    The view is a shallow copy: locked map/geometry snapshots are only read,
    and every field changed for a history view is replaced, never mutated.
    With fog of war (home/fog.py) everything ``nation`` cannot see is removed
    here; ``full_view`` (the game master) shows the whole board.

    The compact state is asked for all the time, so it reads neither the drawn
    map (play_api leaves it out) nor the full records of earlier phases.
    """
    now = timezone.now()
    coast_names = SimpleLazyObject(lambda: coast_names_only(party))
    solo = controls_every_country(party)
    view = copy(party)
    history_view = None
    if record is not None:
        view.position_data = deepcopy(record.after if stage == "after" else record.before)
        # Read the public coring state from this record, never today's state.
        view.phase_meta = deepcopy(party.phase_meta)
        view.phase_meta["coring"] = deepcopy(view.position_data.get("coring", {}))
        metadata = view.position_data.get("territories")
        # New records store occupation; older records can be reconstructed.
        if metadata is None:
            metadata = deepcopy(party.test_initial_state.snapshot.get("setup_snapshot", {}).get("territories", {})) if is_test and hasattr(party, "test_initial_state") else deepcopy(party.setup_snapshot.get("territories", {}))
            for earlier in party.phase_history.filter(id__lt=record.id).order_by("id"):
                for place, unit in earlier.after.get("units", {}).items():
                    metadata[place.split("/")[0]] = unit["nation"]
            if stage == "after":
                for place, unit in record.after.get("units", {}).items():
                    metadata[place.split("/")[0]] = unit["nation"]
        view.territories = metadata
        view.status = "history"
        view.phase_deadline = None
        history_view = {"id": record.id, "stage": stage, "label": phase_label(display_phase(party, record.before.get("phase", {}))),
                        "phase_type": record.before.get("phase", {}).get("type"),
                        "outcomes": [{"location": location, "name": location_label(party.map_snapshot, coast_names, location),
                                      "result": result, "text": location_label(party.map_snapshot, coast_names, location) + ": " + outcome_text(result)} for location, result in record.after.get("resolutions", {}).items()]}
    from .fog import fog_active, fog_coring, fog_mode, fog_position, fog_territories, order_visible, visible_regions
    fog = fog_mode(party.rules) if fog_active(party) and not full_view else None
    fog_view = None
    if fog:
        visible = visible_regions(party.map_snapshot, view.position_data, view.territories, nation, fog)
        if record is not None:
            # Orders were given in the "before" position; a unit that moved
            # into view is shown with its order as well.
            before_visible = visible_regions(party.map_snapshot, record.before,
                                             record.before.get("territories", view.territories), nation, fog)
            after_visible = visible_regions(party.map_snapshot, record.after,
                                            record.after.get("territories", view.territories), nation, fog)
        view.position_data = fog_position(view.position_data, visible)
        view.territories = fog_territories(view.territories, visible)
        view.phase_meta = deepcopy(view.phase_meta)
        view.phase_meta["coring"] = fog_coring(view.phase_meta.get("coring", {}), visible, nation)
        fog_view = {"mode": fog, "visible": sorted(visible)}
    names = {item["id"]: item["name"] for item in party.setup_snapshot.get("nations", [])}
    colors = {item["id"]: item["color"] for item in party.setup_snapshot.get("nations", [])}
    data = deepcopy(view.setup_snapshot)
    if view.status != "waiting":
        data.update(territories=deepcopy(view.territories), supply_centers=deepcopy(view.position_data.get("supply_centers", {})),
                    units=[dict(value, region=location) for location, value in view.position_data.get("units", {}).items()])
    if compact:
        # No geometry work: the client already holds the static map.
        locations, coasts, preview, layout = {}, {}, None, None
    else:
        layout = static_layout(view.map_snapshot, view.geometry_snapshot)
        locations, coasts = layout["anchors"], layout["coasts"]
        preview = map_preview(view.map_snapshot, view.geometry_snapshot, data, layout=layout,
                              game_view=view.status != "waiting")
        for region in preview["regions"]:
            region.update({key: locations.get(region["id"], {}).get(key, 0) for key in ("x", "y")})
    region_terrain = {region["id"]: region.get("terrain") for region in party.map_snapshot.get("regions", [])}

    def place_name(location):
        return location_label(party.map_snapshot, coast_names, location) if compact else locations.get(location, {}).get("name", location)

    def place_terrain(location):
        return ("coast" if "/" in location else region_terrain.get(location)) if compact else locations.get(location, {}).get("terrain")
    phase = view.position_data.get("phase", {})
    actual_can_edit = bool(nation and party.status == "running" and party.phase_deadline and party.phase_deadline > now)
    if actual_can_edit:
        if is_test:
            actual_can_edit = party.test_seats.filter(nation=nation, surrendered_at__isnull=True).exists()
        elif not solo:
            actual_can_edit = party.participants.filter(nation=nation, surrendered_at__isnull=True).exists()
    can_edit = actual_can_edit and record is None
    positions = view.position_data.get("units", {}) if view.status != "waiting" else {u["region"]: u for u in data.get("units", [])}
    source_map = order_sources(view, nation) if nation and record is None and view.status == "running" else {}
    units = []
    def describe_unit(location, unit, dislodged=False):
        row = {"location": location, "base": location.split("/")[0], "type": unit["type"], "nation": unit["nation"],
               "nation_name": names.get(unit["nation"], unit["nation"]),
               "color": colors.get(unit["nation"], "#555555"), "owned": unit["nation"] == nation,
               "selectable": bool(can_edit and unit["nation"] == nation and location in source_map and (phase.get("type") != "Retreat" or dislodged)), "dislodged": dislodged,
               "core_progress": core_progress(view, unit["nation"], location) if not dislodged else 0}
        if not compact:
            # Compact clients place units with the anchors of the static map.
            point = locations.get(location, locations.get(location.split("/")[0], {}))
            fleet_anchor = unit["type"] == "Fleet" and "/" not in location
            row.update(name=point.get("name", location),
                       x=point.get("fleet_x", point.get("x", 0)) if fleet_anchor else point.get("x", 0),
                       y=point.get("fleet_y", point.get("y", 0)) if fleet_anchor else point.get("y", 0))
        return row
    for location, unit in positions.items():
        units.append(describe_unit(location, unit))
    for location, unit in view.position_data.get("dislodged", {}).items():
        units.append(describe_unit(location, unit, True))
    if record:
        before_position = fog_position(record.before, before_visible) if fog else record.before
        history_view["before_units"] = [describe_unit(location, unit) for location, unit in before_position.get("units", {}).items()]
        history_view["before_units"].extend(describe_unit(location, unit, True) for location, unit in before_position.get("dislodged", {}).items())
    sources = [{"id": source, "name": place_name(source), "unit_type": unit["type"], "terrain": place_terrain(source),
                "can_core": can_core(view, nation, source), "core_progress": core_progress(view, nation, source),
                **({} if compact else {"x": locations.get(source, {}).get("x", 0), "y": locations.get(source, {}).get("y", 0)})}
               for source, unit in source_map.items()]
    if record and record.before.get("phase", {}).get("type") == "StartUnits":
        # StartUnits records contain choices, not movement orders. Represent
        # confirmed/default placements as read-only placement symbols.
        rows = [{"order": {"kind": "build", "from": location, "unit_type": unit["type"]},
                 "nation_id": unit["nation"], "province": location.split("/")[0]}
                for location, unit in record.after.get("units", {}).items()]
    elif record:
        original_units = record.before.get("dislodged" if record.before.get("phase", {}).get("type") == "Retreat" else "units", {})
        rows = [{"order": order, "nation_id": original_units.get(order.get("from"), {}).get("nation", ""),
                 "province": order.get("from", "").split("/")[0]} for order in record.orders]
        ordered = {row["province"] for row in rows}
        historical_type = record.before.get("phase", {}).get("type")
        if historical_type in {"Movement", "Retreat"}:
            for location, unit in original_units.items():
                if location.split("/")[0] not in ordered:
                    rows.append({"order": {"kind": "hold" if historical_type == "Movement" else "disband", "from": location},
                                 "nation_id": unit["nation"], "province": location.split("/")[0], "automatic": True})
    else:
        query = party.phase_orders.filter(phase_key=phase_key(party))
        if not is_test and not solo:
            query = query.filter(nation=nation) if nation else query.none()
        rows = [{"order": item.order, "nation_id": item.nation, "province": item.province} for item in query]
        if fog:
            rows = [row for row in rows if row["nation_id"] == nation or row["province"] in visible]
    if fog and record:
        if record.before.get("phase", {}).get("type") == "StartUnits":
            rows = [row for row in rows if row["nation_id"] == nation or row["province"] in after_visible]
        else:
            rows = [row for row in rows if row["nation_id"] == nation or order_visible(row["order"], before_visible, after_visible)]
        shown = {row["order"].get("from") for row in rows}
        history_view["outcomes"] = [item for item in history_view["outcomes"] if item["location"] in shown]
    description_position = record.before if record else view.position_data
    description_units = description_position.get("dislodged" if description_position.get("phase", {}).get("type") == "Retreat" else "units", {})
    orders = [dict(row, nation=names.get(row["nation_id"], row["nation_id"]),
                   text=order_text(row["order"], party.map_snapshot, coast_names, description_units)) for row in rows]
    for row in orders:
        raw = record.after.get("resolutions", {}).get(row["order"].get("from"), "OK") if record else None
        row.update(result=raw, succeeded=raw in {"OK", "CoreProgress:1/2", "CoreProgress:2/2", "CoreCompleted"} if record else None,
                   explanation=outcome_text(raw) if record else gettext('Ordren er lagret. Utfallet avgjøres når alle ordre behandles samlet.'))
        if record and record.before.get("phase", {}).get("type") == "Movement":
            base = row["province"]
            row["dislodged"] = any(place.split("/")[0] == base and unit["nation"] == row["nation_id"]
                                   for place, unit in record.after.get("dislodged", {}).items())
            if row["dislodged"]:
                attacker = next((place for place, victim in record.after.get("dislodgers", {}).items() if victim.split("/")[0] == base), None)
                row["explanation"] += gettext(' Enheten ble fordrevet') + (gettext(' av angrepet fra ') + location_label(party.map_snapshot, coast_names, attacker) if attacker else gettext(' av et sterkere angrep')) + gettext(' og må trekke seg tilbake eller fjernes.')
    if history_view:
        by_source = {row["order"].get("from"): row for row in orders}
        for outcome in history_view["outcomes"]:
            row = by_source.get(outcome["location"])
            if row:
                outcome["text"] = outcome["name"] + ": " + row["explanation"]
    rules = party_rules(party)
    config = rules["start_units"]["nations"].get(nation, {"count": 0, "allowed": []})
    start_status = {"saved": False, "problem": ""}
    if phase.get("type") == "StartUnits":
        from .party_service import start_selection_status
        start_status = start_selection_status(party, nation)
    start_rows = []
    if phase.get("type") == "StartUnits":
        regions = {r["id"]: r for r in party.map_snapshot["regions"]}
        for base in config["allowed"]:
            choices = [{"value": "Army|" + base, "label": gettext('Hær')}]
            if regions[base]["terrain"] == "coast":
                choices.extend({"value": "Fleet|" + place, "label": gettext('Flåte – ') + place_name(place)}
                               for place in ([base + "/" + code for code in regions[base].get("coasts", [])] or [base]))
            start_rows.append({"id": base, "name": regions[base]["name"], "choices": choices})
    own_orders = [row for row in rows if row["nation_id"] == nation]
    if phase.get("type") == "StartUnits":
        missing = 0 if start_status["saved"] or not nation else max(1, config["count"] - len(party.start_selections.get(nation, [])))
    elif phase.get("type") == "Adjustment":
        centers = sum(owner == nation for owner in view.position_data.get("supply_centers", {}).values())
        count = sum(unit["nation"] == nation for unit in positions.values())
        required = min(centers - count, len({place.split('/')[0] for place, item in source_map.items() if item['type'] == 'build'})) if centers > count else count - centers
        missing = max(0, required - len(own_orders))
    else:
        missing = len({source.split("/")[0] for source in source_map} - {row["province"] for row in own_orders})
    from .gameplay import readiness
    if not compact:
        # The map notes of the stored layout: the locked map is the same.
        warnings = layout["warnings"]
    result = deepcopy(party.result)
    if party.status == "finished":
        # Players' names with their countries, never the stored country IDs.
        from .party_results import result_summary, winner_labels
        result["winner_names"] = winner_labels(party)
        result["summary"] = result_summary(result["winner_names"])
    actual_phase = party.position_data.get("phase", {})
    current_phase = {"key": phase_key(party), "type": actual_phase.get("type", "Waiting"), "label": phase_label(display_phase(party, actual_phase)),
                     "year": display_phase(party, actual_phase).get("year"), "season": actual_phase.get("season"), "can_edit": actual_can_edit,
                     "deadline": party.phase_deadline.isoformat() if party.phase_deadline else None, "server_now": now.isoformat(),
                     "battles": battles.pending(party) is not None}
    history = [{"id": record_id, "phase_type": earlier.get("type"),
                "label": phase_label(display_phase(party, earlier)) + (gettext(' (automatisk uten handlinger)') if skipped else ""),
                "processed_at": processed_at.isoformat()} for record_id, earlier, skipped, processed_at in finished_phases(party)]
    newest_movement = next((row for row in history if row["phase_type"] == "Movement"), None)
    from .leaderboard import leaderboard_data
    coring = public_core_context(view)
    for item in coring.get("last_results", []):
        item.update(name=location_label(view.map_snapshot, coast_names, item["region"]),
                    nation_name=names.get(item["nation"], item["nation"]), text=outcome_text(item["status"]))
    skins, unit_skins, sc_skins = nation_cosmetics(party)
    response = {"coring": coring, "leaderboard": leaderboard_data(party, None if solo else nation, record=record, stage=stage), "party": {"id": str(party.id), "name": party.name, "status": party.status, "is_test": is_test,
                       "early_finish_enabled": bool(rules.get("phase", {}).get("early_finish")), "victory_rules": victory_description(party)},
            "nation": {"id": nation, "name": names.get(nation, gettext('Tilskuer')), "color": colors.get(nation, "#555555")},
            "phase": {"key": phase_key(party), "type": phase.get("type", "Waiting"), "label": phase_label(display_phase(party, phase)),
                      "year": display_phase(party, phase).get("year"), "season": phase.get("season"), "can_edit": can_edit,
                      "deadline": party.phase_deadline.isoformat() if party.phase_deadline and record is None else None,
                      "server_now": now.isoformat(), "missing_orders": missing},
            "units": units, "sources": sources,
            "order_kinds": ([{"id": kind, "name": name} for kind, name in ACTION_NAMES.items() if kind in KINDS.get(phase.get("type"), set()) and not kind.startswith("support_") and (kind != "core" or any(item["can_core"] for item in sources))] + ([{"id": "support", "name": gettext('Støtt')}] if phase.get("type") == "Movement" else [])),
            "orders": orders, "start": {"count": config["count"], "rows": start_rows, "selection": deepcopy(party.start_selections.get(nation, [])),
                                         "saved": start_status["saved"], "problem": start_status["problem"]},
            "readiness": readiness(party), "history": history, "current_phase": current_phase,
            "newest_movement_record": newest_movement, "adjustment": adjustment_summary(party, nation),
            "history_view": history_view, "result": result,
            "inactivity": _inactivity_state(party, nation),
            # The round waits for the game master, or how its battles ended.
            "battles": battles.screen(party, decides=full_view or solo, record=record),
            # Fog of war: the regions this view shows (None without fog).
            "fog": fog_view,
            # The players' chosen country patterns, troop art and supply centre markers (home/cosmetics.py).
            "skins": skins, "unit_skins": unit_skins, "sc_skins": sc_skins}
    if solo:
        response["countries"] = _country_rows(party, rows if record is None else [])
    if compact:
        response.update(format="state", regions=_compact_regions(view.map_snapshot, data, view.status != "waiting"))
    else:
        response.update(map={**preview, "coasts": coasts}, locations=list(locations.values()), warnings=warnings)
    return response


def _inactivity_state(party, nation):
    """Only the viewer's own count, for the warning before automatic surrender."""
    from .inactivity import inactivity_limit, missed_rounds
    limit = inactivity_limit(party)
    return {"limit": limit, "missed": missed_rounds(party, nation) if limit and nation else 0}


@lru_cache(maxsize=96)
def _support_matrix(board_json, setup_json, public_json, source):
    """One independent engine batch, based solely on the public position.

    The cache key includes the exact graph and position, never saved orders.
    Each candidate is validated independently by the same GoDip rule path used
    when committing orders, including potential moves via convoy.
    """
    from .engine_runtime import resolve_position
    board, setup, position = json.loads(board_json), json.loads(setup_json), json.loads(public_json)
    unit = position.get("units", {}).get(source)
    if unit is None:
        return {}
    mode = "army" if unit["type"] == "Army" else "fleet"
    destinations = set()
    for edge in board.get("connections", []):
        if mode in edge.get("modes", []):
            if edge["from"] == source:
                destinations.add(edge["to"].split("/")[0])
            if edge["to"] == source:
                destinations.add(edge["from"].split("/")[0])
    orders, tags = [], []
    for supportee in sorted(position.get("units", {})):
        if supportee.split("/")[0] == source.split("/")[0]:
            continue
        if supportee.split("/")[0] in destinations:
            orders.append({"kind": "support_hold", "from": source, "target": supportee})
            tags.append((supportee, None))
        for target in sorted(destinations - {supportee.split("/")[0]}):
            orders.append({"kind": "support_move", "from": source, "supported_from": supportee, "to": target})
            tags.append((supportee, target))
    if not orders:
        return {}
    result = resolve_position(board, setup, position, orders, validate=True)
    statuses = result.get("order_validations", [])
    if len(statuses) != len(orders):
        # A locally configured older executable can still validate correctly;
        # only the new batch acceleration is unavailable in that binary.
        statuses = [resolve_position(board, setup, position, [order], validate=True).get("validations", {}).get(source) for order in orders]
    result = {}
    for (supportee, target), status in zip(tags, statuses):
        if status == "OK":
            entry = result.setdefault(supportee, {"can_hold": False, "targets": []})
            if target is None:
                entry["can_hold"] = True
            else:
                entry["targets"].append(target)
    return result


def legal_options(party, nation, source, kind, *, supported_from="", unit_type=""):
    """Candidates checked by GoDip without reading anyone's secret orders."""
    from .engine_runtime import resolve_position
    from .fog import fog_active, fog_mode, fog_position, visible_regions
    if fog_active(party):
        # Fog of war: candidates are checked against what this country can
        # see, so the offered choices never reveal a hidden unit.
        view = copy(party)
        view.position_data = fog_position(party.position_data, visible_regions(
            party.map_snapshot, party.position_data, party.territories, nation, fog_mode(party.rules)))
        party = view
    sources = order_sources(party, nation)
    phase = party.position_data.get("phase", {}).get("type")
    if source not in sources or not (kind in KINDS.get(phase, set()) or kind == "support" and phase == "Movement"):
        raise ValueError(gettext('Velg din egen enhet og en handling i denne fasen.'))
    if kind == "core":
        validate_core(party, nation, source)
        return {"stage": "none", "units": [], "targets": [],
                "explanation": gettext('Velg coring i to bevegelsesfaser på rad. Angrep fra et annet land avbryter forsøket. Enheten kan ikke motta støtte mens den utfører coring.')}
    if kind == "support":
        public = {field: party.position_data[field] for field in ("phase", "units", "supply_centers") if field in party.position_data}
        matrix = _support_matrix(json.dumps(party.map_snapshot, sort_keys=True), json.dumps(party.setup_rules, sort_keys=True), json.dumps(public, sort_keys=True), source)
        if not supported_from:
            return {"stage": "unit", "units": list(matrix), "targets": [], "can_hold": False,
                    "explanation": gettext('Klikk en markert enhet som du vil støtte. Du trenger ikke kjenne ordren dens.')}
        if supported_from not in matrix:
            raise ValueError(gettext('Denne enheten kan ikke få regelmessig støtte fra den valgte enheten i denne stillingen.'))
        entry = matrix[supported_from]
        return {"stage": "target", "units": [], "targets": list(entry["targets"]), "can_hold": entry["can_hold"],
                "explanation": gettext('Klikk et markert mål, eller velg støtte til hold. Støtten må passe enhetens ordre for å få effekt.')}
    region_map = {r["id"]: r for r in party.map_snapshot["regions"]}
    locations = {r["id"] for r in party.map_snapshot["regions"]}
    locations.update(r["id"] + "/" + code for r in party.map_snapshot["regions"] for code in r.get("coasts", []))
    base_order = {"kind": kind, "from": source}
    def allowed(orders):
        """The orders the rules allow. GoDip is started once and judges each order alone."""
        if not orders:
            return []
        rights = engine_rights(party)
        def ask(some):
            return resolve_position(party.map_snapshot, party.setup_rules, party.position_data, some, validate=True, **rights)
        statuses = ask(orders).get("order_validations", [])
        if len(statuses) != len(orders):
            # An older engine program answers per place only, so ask one at a time.
            statuses = [ask([order]).get("validations", {}).get(order["from"]) for order in orders]
        return [order for order, status in zip(orders, statuses) if status == "OK"]
    def reachable(unit, *, support=False):
        mode = "army" if sources[source]["type"] == "Army" else "fleet"
        result = set()
        for edge in party.map_snapshot.get("connections", []):
            if mode not in edge.get("modes", []):
                continue
            if edge["from"] == unit:
                result.add(edge["to"])
            elif edge["to"] == unit:
                result.add(edge["from"])
        return {value.split("/")[0] for value in result} if support else result
    if kind in {"support_move", "convoy"} and not supported_from:
        candidates = [place for place, unit in party.position_data.get("units", {}).items() if place != source
                      and (kind != "convoy" or unit["type"] == "Army" and region_map[place.split("/")[0]]["terrain"] == "coast")]
        return {"stage": "unit", "units": candidates, "targets": [],
                "explanation": gettext('Velg enheten som skal støttes.') if kind == "support_move" else gettext('Velg hæren som skal konvoieres.')}
    if kind == "support_hold":
        candidates = [place for place in party.position_data.get("units", {}) if place != source and place.split("/")[0] in reachable(source, support=True)]
        return {"stage": "unit", "units": [order["target"] for order in allowed([dict(base_order, target=place) for place in candidates])],
                "targets": [], "explanation": gettext('Velg enheten som skal støttes mens den holder.')}
    if kind in {"hold", "disband"}:
        return {"stage": "none", "units": [], "targets": [], "explanation": gettext('Lagre ordren. Utfallet avgjøres ved samlet behandling.')}
    if kind == "build":
        if unit_type not in {"Army", "Fleet"}:
            raise ValueError(gettext('Velg hær eller flåte.'))
        base = source.split("/")[0]
        candidates = [base] if unit_type == "Army" else [base + "/" + code for code in region_map[base].get("coasts", [])] or [base]
        targets = [order["from"] for order in allowed([{"kind": "build", "from": place, "unit_type": unit_type} for place in candidates])]
    else:
        if kind in {"move", "retreat"}:
            candidates = reachable(source)
        elif kind == "support_move":
            if supported_from not in party.position_data.get("units", {}):
                raise ValueError(gettext('Velg en eksisterende enhet som skal støttes.'))
            candidates = reachable(source, support=True)
        else:
            candidates = [r["id"] for r in party.map_snapshot["regions"] if r["terrain"] == "coast" and r["id"] != source.split("/")[0]]
        if supported_from:
            base_order["supported_from"] = supported_from
        targets = [order["to"] for order in allowed([dict(base_order, to=place) for place in sorted(candidates)])]
    return {"stage": "target", "units": [], "targets": targets,
            "explanation": gettext('Markerte mål kan brukes i en ordre. Andre spilleres ordre avgjør om den lykkes.')}
