"""Public spectator payloads are assembled from a small server-side allowlist.

Never call the participant screen_data() function here: its order, readiness,
start-choice and identity fields are private even if a browser hides them.
"""
from django.utils.translation import gettext, gettext_lazy
from collections import OrderedDict
from copy import deepcopy
import threading

from .cosmetics import nation_cosmetics
from .display_time import display_phase
from .leaderboard import leaderboard_data
from .party_views import map_preview, region_colours
from .play_screen import finished_phases, map_fingerprint, order_text, outcome_text, phase_label
from .stored_layout import current_language, static_layout

# Geometry-derived parts of the locked map are identical for every request.
# They are cached per map content; colours and units are computed per request.
STATIC_REGION_FIELDS = ("id", "name", "terrain", "supply_center", "path", "sc_x", "sc_y", "label_x", "label_y",
                        "label_font_size", "label_rotation", "label_manual", "label_size_manual", "label_areas", "canals", "water", "open_sea_slot", "open_area_kind", "slot_index")
DYNAMIC_REGION_FIELDS = ("fill", "fill_nation", "sc_color", "sc_nation", "sc_owner_name", "occupier", "occupier_name", "occupier_color")
_STATIC = OrderedDict()
_STATIC_LOCK = threading.Lock()
_STATIC_LIMIT = 8


def _static_map(party):
    """Geometry-derived parts of the stored layout (stored_layout.py), per map and language."""
    fingerprint = map_fingerprint(party)
    cache_key = (fingerprint, current_language())
    with _STATIC_LOCK:
        entry = _STATIC.get(cache_key)
        if entry is not None:
            _STATIC.move_to_end(cache_key)
            return entry
    board, geometry = party.map_snapshot, party.geometry_snapshot
    layout = static_layout(board, geometry, fingerprint=fingerprint)
    anchors, coast_context = layout["anchors"], layout["coasts"]
    preview = map_preview(board, geometry, None, layout=layout)
    entry = {"width": preview["width"], "height": preview["height"], "border_path": preview["border_path"],
             "symbol_sizes": preview["symbol_sizes"],
             "regions": [{key: region[key] for key in STATIC_REGION_FIELDS if key in region} for region in preview["regions"]],
             "anchors": anchors,
             "coasts": [{"region": region_id, "code": code,
                         **{key: item[key] for key in ("name", "label_x", "label_y", "label_font_size", "label_rotation", "label_manual", "label_size_manual") if key in item}}
                        for region_id, items in coast_context.items() for code, item in items.items() if item.get("show_label", True)]}
    with _STATIC_LOCK:
        _STATIC[cache_key] = entry
        while len(_STATIC) > _STATIC_LIMIT:
            _STATIC.popitem(last=False)
    return entry


def public_parties():
    from .models import Party
    return Party.objects.filter(public_spectators=True, access="open", is_test=False).exclude(status="cancelled")


def _phase(party, phase):
    shown = display_phase(party, phase)
    return {"year": shown.get("year"), "season": shown.get("season"), "type": shown.get("type", "Waiting"),
            "label": phase_label(shown)}


def _territories(party, record, stage):
    if record is None:
        return deepcopy(party.territories if party.status != "waiting" else party.setup_snapshot.get("territories", {}))
    position = record.after if stage == "after" else record.before
    if "territories" in position:
        return deepcopy(position["territories"])
    result = deepcopy(party.setup_snapshot.get("territories", {}))
    for earlier in party.phase_history.filter(id__lt=record.id).order_by("id"):
        result.update({place.split("/")[0]: unit["nation"] for place, unit in earlier.after.get("units", {}).items()})
    if stage == "after":
        result.update({place.split("/")[0]: unit["nation"] for place, unit in record.after.get("units", {}).items()})
    return result


def spectator_data(party, *, record=None, stage="after"):
    if record is not None and record.party_id != party.pk:
        raise ValueError(gettext('Historikken tilhører et annet parti.'))
    if stage not in {"before", "after"}:
        raise ValueError(gettext('Velg før eller etter den ferdigbehandlede fasen.'))
    position = deepcopy((record.after if stage == "after" else record.before) if record else party.position_data)
    from .fog import fog_active, fog_position
    # Fog of war: spectators see no position until the game has ended.
    fogged = fog_active(party)
    if fogged:
        position = fog_position(position, set())
    board, geometry = party.map_snapshot, party.geometry_snapshot
    nations = [{key: nation.get(key, "") for key in ("id", "name", "color")}
               for nation in party.setup_snapshot.get("nations", [])]
    colors = {nation["id"]: nation["color"] for nation in nations}
    setup = {"nations": nations, "territories": {} if fogged else _territories(party, record, stage),
             "supply_centers": position.get("supply_centers", party.setup_snapshot.get("supply_centers", {})),
             "units": [dict(unit, region=location) for location, unit in position.get("units", {}).items()]}
    static = _static_map(party)
    colours = region_colours(board.get("regions", []), setup, game_view=party.status != "waiting")
    regions = [{**region, **{key: value for key, value in colours.get(region["id"], {}).items() if key in DYNAMIC_REGION_FIELDS}}
               for region in static["regions"]]
    anchors = static["anchors"]
    units = []
    for displaced, collection in ((False, position.get("units", {})), (True, position.get("dislodged", {}))):
        for location, unit in collection.items():
            point = anchors.get(location, anchors.get(location.split("/")[0], {}))
            fleet = unit.get("type") == "Fleet" and "/" not in location
            units.append({"location": location, "base": location.split("/")[0], "nation": unit.get("nation", ""),
                          "type": unit.get("type", ""), "color": colors.get(unit.get("nation"), "#555555"),
                          "x": point.get("fleet_x" if fleet else "x", point.get("x", 0)),
                          "y": point.get("fleet_y" if fleet else "y", point.get("y", 0)), "dislodged": displaced})
    history = [{"id": record_id, "label": _phase(party, phase)["label"],
                "processed_at": processed_at.isoformat()} for record_id, phase, _skipped, processed_at in finished_phases(party)]
    # Only completed records may contribute orders. No PartyOrder query is
    # made, and no caller-supplied phase key can select current secret orders.
    outcomes = []
    if record and not fogged:
        kind = record.before.get("phase", {}).get("type")
        original = record.before.get("dislodged" if kind == "Retreat" else "units", {})
        completed_orders = record.orders
        if kind == "StartUnits":
            completed_orders = [{"kind": "build", "from": location, "unit_type": unit["type"]}
                                for location, unit in record.after.get("units", {}).items()]
        elif kind in {"Movement", "Retreat"}:
            ordered = {row.get("from", "").split("/")[0] for row in completed_orders}
            completed_orders = list(completed_orders) + [{"kind": "hold" if kind == "Movement" else "disband", "from": location}
                for location in original if location.split("/")[0] not in ordered]
        for raw_order in completed_orders:
            order = {key: raw_order[key] for key in ("kind", "from", "to", "target", "supported_from", "unit_type") if key in raw_order}
            result = record.after.get("resolutions", {}).get(order.get("from"), "OK")
            outcomes.append({"order": order, "text": order_text(order, board, geometry, original),
                             "succeeded": result in {None, "", "OK"}, "explanation": outcome_text(result)})
    skins, unit_skins, sc_skins = nation_cosmetics(party)
    return {"party": {"id": str(party.pk), "name": party.name, "status": party.status},
            "phase": _phase(party, position.get("phase", {})), "nations": nations,
            "map": {"width": static["width"], "height": static["height"], "border_path": static["border_path"], "regions": regions,
                    "coasts": static["coasts"], "symbol_sizes": static.get("symbol_sizes", {})},
            "units": units, "leaderboard": leaderboard_data(party, record=record, stage=stage),
            "history": history, "history_view": {"id": record.pk, "stage": stage,
                "label": _phase(party, record.before.get("phase", {}))["label"]} if record else None,
            "outcomes": outcomes, "skins": skins, "unit_skins": unit_skins, "sc_skins": sc_skins, "fog": fogged,
            "result": {"winners": [value for value in party.result.get("winners", []) if value in colors]} if party.status == "finished" else {}}
