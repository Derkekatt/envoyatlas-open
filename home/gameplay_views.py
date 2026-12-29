"""Private normal orders and explicitly separate administrator test controls."""
from django.utils.translation import gettext, gettext_lazy
from copy import copy, deepcopy
from functools import lru_cache, wraps
import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import OperationalError
from django.db.models.fields.json import KeyTextTransform
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.functional import SimpleLazyObject
from django.views.decorators.http import require_POST

from . import battles
from .coast_names import location_label
from .display_time import display_phase
from .coring import can_core, core_progress, public_core_context
from .gameplay import KINDS, delete_order, order_sources, phase_key, process_phase, save_order
from .models import Party, StartSetup
from .party_views import map_preview
from .play_api import play_map_url
from .stored_layout import static_layout
from .test_game_service import clone_test_game, create_test_game, expire_test_deadline, fill_test_seats, require_admin, reset_test_game, surrender_test_nation

ORDER_NAMES = {"hold": gettext_lazy('Hold'), "move": gettext_lazy('Flytt'), "move_via_convoy": gettext_lazy('Flytt med konvoi'), "convoy": gettext_lazy('Konvoier hær'),
               "support_hold": gettext_lazy('Støtt hold'), "support_move": gettext_lazy('Støtt flytting'), "retreat": gettext_lazy('Retrett'),
               "build": gettext_lazy('Bygg'), "disband": gettext_lazy('Fjern enhet'), "core": gettext_lazy('Gjør til byggesenter (coring)')}
ORDER_PRIORITY = ("hold", "move", "move_via_convoy", "support_hold", "support_move", "convoy", "core", "retreat", "build", "disband")


def admin_only(view):
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        try:
            require_admin(request.user)
        except PermissionError as error:
            raise PermissionDenied(str(error)) from error
        return view(request, *args, **kwargs)
    return wrapped


def _play_context(party, nation, *, is_test=False, practice=None, full_view=False):
    from .play_screen import coast_names_only, outcome_text
    from .fog import fog_active, fog_coring, fog_mode, fog_position, fog_territories, order_visible, visible_regions
    # The page is mostly place names, the same ones again and again.
    coast_names = SimpleLazyObject(lambda: coast_names_only(party))
    place_name = lru_cache(maxsize=None)(lambda location: location_label(party.map_snapshot, coast_names, location))
    outcome = lru_cache(maxsize=None)(outcome_text)
    nations = party.setup_snapshot.get("nations", [])
    names = {item["id"]: item["name"] for item in nations}
    key = phase_key(party)
    rows = party.phase_orders.filter(phase_key=key)
    solo = bool(practice and practice.solo)
    if not is_test and not solo:
        rows = rows.filter(nation=nation) if nation else rows.none()
    # Fog of war (home/fog.py): the same filter as the map screen.
    fog = fog_mode(party.rules) if fog_active(party) and not full_view else None
    view, history_rows = party, list(party.phase_history.order_by("-id")[:20])
    if fog:
        board = party.map_snapshot
        visible = visible_regions(board, party.position_data, party.territories, nation, fog)
        rows = [row for row in rows if row.nation == nation or row.province in visible]
        view = copy(party)
        view.position_data = fog_position(party.position_data, visible)
        view.territories = fog_territories(party.territories, visible)
        view.phase_meta = deepcopy(party.phase_meta)
        view.phase_meta["coring"] = fog_coring(party.phase_meta.get("coring", {}), visible, nation)
        for record in history_rows:
            before = visible_regions(board, record.before, record.before.get("territories", party.territories), nation, fog)
            after = visible_regions(board, record.after, record.after.get("territories", party.territories), nation, fog)
            record.shown_orders = [order for order in record.orders if order_visible(order, before, after)]
            shown = {order.get("from") for order in record.shown_orders}
            record.shown_resolutions = {location: result for location, result in record.after.get("resolutions", {}).items() if location in shown}
    phase = party.position_data.get("phase", {}).get("type", "")
    sources = order_sources(party, nation) if nation and party.status == "running" else {}
    locations = []
    for region in party.map_snapshot["regions"]:
        locations.append(region["id"])
        locations.extend(region["id"] + "/" + code for code in region.get("coasts", []))
    display_setup = deepcopy(party.setup_snapshot)
    # Before start, the frozen setup is the preview; live position data is empty.
    # Once started, even an empty live position must replace the initial units.
    if party.status != "waiting":
        display_setup["territories"] = deepcopy(view.territories)
        display_setup["supply_centers"] = deepcopy(view.position_data.get("supply_centers", {}))
        display_setup["units"] = [dict(unit, region=location) for location, unit in view.position_data.get("units", {}).items()]
    start_rows, start_count = [], 0
    if phase == "StartUnits" and nation:
        from .party_rules import party_rules
        config = party_rules(party)["start_units"]["nations"].get(nation, {"count": 0, "allowed": []})
        start_count = config["count"]
        regions = {r["id"]: r for r in party.map_snapshot["regions"]}
        selected = {u["region"].split("/")[0]: u["type"] + "|" + u["region"] for u in party.start_selections.get(nation, [])}
        for base in config["allowed"]:
            choices = [("", gettext('Ingen enhet')), ("Army|" + base, gettext('Hær'))]
            if regions[base]["terrain"] == "coast":
                for loc in [base + "/" + code for code in regions[base].get("coasts", [])] or [base]:
                    choices.append(("Fleet|" + loc, gettext('Flåte · ') + place_name(loc)))
            start_rows.append({"id": base, "name": regions[base]["name"], "choices": choices, "selected": selected.get(base, "")})
    from django.utils import timezone
    from .party_service import start_selection_status
    start_state = start_selection_status(party, nation)
    from .party_results import result_context
    return {**result_context(party), "party": party, "nation": nation, "nation_name": names.get(nation, gettext('Ingen spillerplass')),
            "nations": nations, "is_test": is_test, "practice": practice, "solo": solo, "phase_key": key, "phase": phase,
            "source_options": [{"id": key, "name": place_name(key),
                                "unit_type": value["type"], "can_core": can_core(party, nation, key), "core_progress": core_progress(party, nation, key),
                                "terrain": next(r["terrain"] for r in party.map_snapshot["regions"] if r["id"] == key.split("/")[0])} for key, value in sources.items()],
            "location_options": [{"id": loc, "name": place_name(loc)} for loc in locations],
            "order_kinds": [{"id": kind, "name": ORDER_NAMES[kind]} for kind in ORDER_PRIORITY if kind in KINDS.get(phase, set()) and (kind != "core" or any(can_core(party, nation, place) for place in sources))],
            "coring": public_core_context(view), "battles": battles.screen(party, decides=full_view or solo),
            "orders": [{"province": row.province, "nation": names.get(row.nation, row.nation),
                        "text": _order_text(row.order, place_name)} for row in rows],
            "history": [{"phase": display_phase(party, r.before.get("phase")),
                         "orders": [_order_text(o, place_name) for o in (r.shown_orders if fog else r.orders)],
                         "resolutions": [{"location": place_name(location), "text": outcome(result)}
                                         for location, result in (r.shown_resolutions if fog else r.after.get("resolutions", {})).items()],
                         "battles": battles.screen(party, record=r), "at": r.processed_at} for r in history_rows],
            "fog": fog,
            # The play screen draws its map from play_map with JavaScript; the page
            # itself does not use these. They are made only when read (tests and
            # older templates), so a page view never computes a map.
            "preview": SimpleLazyObject(lambda: map_preview(party.map_snapshot, party.geometry_snapshot, display_setup,
                                                            game_view=party.status != "waiting")),
            "coast_display": SimpleLazyObject(lambda: static_layout(party.map_snapshot, party.geometry_snapshot)["coasts"]),
            "events": party.events.order_by("-id")[:15],
            "test_seats": set(party.test_seats.values_list("nation", flat=True)) if is_test else set(),
            "start_rows": start_rows, "start_count": start_count,
            "start_units_saved": start_state["saved"], "start_units_problem": start_state["problem"],
            "start_units_editable": bool(nation and phase == "StartUnits" and party.status == "running"
                and party.phase_deadline and party.phase_deadline > timezone.now()),
            "play_bootstrap": {"data_url": reverse("practice_data" if practice else "test_play_data" if is_test else "play_data", kwargs={"party_id": party.id}),
                               "action_url": reverse("practice_action" if practice else "test_play_action" if is_test else "play_action", kwargs={"party_id": party.id}),
                               "map_url": play_map_url(party, is_test=is_test, practice=bool(practice), nation=nation),
                               "nation": nation, "is_test": is_test, "practice": bool(practice), "solo": solo}}


def _order_text(order, place_name):
    if "units" in order and "kind" not in order:
        units = [gettext("%(unit)s i %(location)s") % {"unit": gettext('Flåte') if unit['type'] == 'Fleet' else gettext('Hær'), "location": place_name(unit['region'])}
                 for unit in order.get("units", [])]
        return gettext("Startenheter: %(units)s") % {"units": ", ".join(units)}
    parts = [ORDER_NAMES.get(order["kind"], order["kind"])]
    for key in ("from", "supported_from", "target", "to"):
        if order.get(key):
            parts.append(place_name(order[key]))
    if order.get("unit_type"):
        parts.append(gettext('Hær') if order["unit_type"] == "Army" else gettext('Flåte'))
    return " · ".join(str(part) for part in parts)


def _save_action(request, party, nation, *, test_admin=False):
    """Returns the message to show for the battles, otherwise None."""
    action, prefix = request.POST.get("action", ""), "battle-"
    if action.startswith("battles-"):
        return battles.decide(party.id, request.user, {key.removeprefix(prefix): value for key, value in request.POST.items() if key.startswith(prefix)},
                              expected_phase=request.POST.get("phase_key", ""), expected_stamp=request.POST.get("stamp", ""),
                              step=action.removeprefix("battles-"))
    if action == "delete":
        delete_order(party.id, request.user, nation, request.POST.get("province", ""),
                     request.POST.get("phase_key", ""), test_admin=test_admin)
    else:
        order = {key: request.POST.get(key, "") for key in ("kind", "from", "to", "target", "supported_from", "unit_type")}
        save_order(party.id, request.user, nation, order, request.POST.get("phase_key", ""), test_admin=test_admin)


@login_required
def party_play(request, party_id):
    party = get_object_or_404(Party.objects.defer("geometry_snapshot"), pk=party_id, is_test=False)
    participant = party.participants.filter(user=request.user).first()
    if not participant and party.owner_id != request.user.id:
        raise PermissionDenied(gettext('Bare deltakere og arrangøren kan åpne dette partiet.'))
    nation = participant.nation if participant and not participant.surrendered_at else None
    simple_play_view = request.GET.get("view") == "orders"
    if request.method == "GET" and party.status == "waiting":
        return redirect("party_lobby", party_id=party.id)
    if request.method == "POST":
        try:
            message = _save_action(request, party, nation)
            messages.success(request, message or gettext('Ordren er lagret. Bare landet ditt kan lese den før behandling.'))
        except PermissionError as error:
            raise PermissionDenied(str(error)) from error
        except (ValueError, OperationalError) as error:
            messages.error(request, str(error))
        destination = reverse("party_play", kwargs={"party_id": party.id})
        return redirect(destination + ("?view=orders" if simple_play_view else ""))
    from .chat_integration import party_chat_config
    from .game_master import is_game_master
    game_master = is_game_master(party, request.user)
    context = _play_context(party, nation, full_view=game_master and nation is None)
    context["can_surrender"] = bool(nation and party.status == "running")
    context["is_game_master"] = game_master
    context["chat_config"] = party_chat_config(request, party)
    context["simple_play_view"] = simple_play_view
    return render(request, "home/gameplay.html", context)


@admin_only
def test_games(request):
    if request.method == "POST":
        try:
            if request.POST.get("source_party"):
                source = get_object_or_404(Party, pk=request.POST["source_party"], is_test=False)
                party = clone_test_game(request.user, source)
            else:
                setup = get_object_or_404(StartSetup, pk=request.POST.get("setup"))
                party = create_test_game(request.user, setup, name=request.POST.get("name", ""))
        except (ValueError, OperationalError) as error:
            messages.error(request, str(error))
        else:
            return redirect("test_game", party_id=party.id)
    # Names only: with every game's map in memory at once the site would stop.
    return render(request, "home/test_games.html", {"test_games": Party.objects.filter(is_test=True, practice__isnull=True).only("name", "status"),
        "setups": StartSetup.objects.select_related("owner").only("name", "map_name", "owner__username").annotate(
            map_version=KeyTextTransform("version", "map_rules")).order_by("-updated_at", "-id"),
        "source_parties": Party.objects.filter(is_test=False).only("name")})


@admin_only
def test_game(request, party_id):
    party = get_object_or_404(Party, pk=party_id, is_test=True, practice__isnull=True)
    nations = [item["id"] for item in party.setup_snapshot.get("nations", [])]
    nation = request.POST.get("nation", request.GET.get("nation", ""))
    if nation not in nations:
        nation = nations[0] if nations else None
    simple_play_view = request.GET.get("view") == "orders"
    if request.method == "POST":
        try:
            action = request.POST.get("action")
            success_message = gettext('Testhandlingen er utført.')
            if action == "fill":
                fill_test_seats(party.id, request.user)
            elif action == "start":
                from .party_service import start_party
                start_party(party.id, request.user)
            elif action == "advance":
                from .play_screen import phase_label
                previous_label = phase_label(display_phase(party, party.position_data.get("phase", {})))
                if not process_phase(party.id, test_admin=request.user, force=True, expected_phase=request.POST.get("phase_key", "")):
                    raise ValueError(gettext('Fasen er allerede behandlet eller har endret seg. Gjeldende fase er lastet inn; ingen ekstra runde ble beregnet.'))
                party.refresh_from_db()
                success_message = (gettext('Beregnet %(previous_label)s. Gjeldende fase: %(value2)s.') % {'previous_label': previous_label, 'value2': phase_label(display_phase(party, party.position_data.get('phase', {})))})
            elif action == "expire":
                expire_test_deadline(party.id, request.user)
            elif action == "reset":
                reset_test_game(party.id, request.user, confirmed=request.POST.get("confirm") == "yes")
            elif action == "surrender":
                surrender_test_nation(party.id, request.user, nation, confirmed=request.POST.get("confirm") == "yes")
            elif action == "start_units":
                from .party_service import submit_start_units
                units = []
                for key, value in request.POST.items():
                    if key.startswith("start_unit_") and value:
                        kind, location = value.split("|", 1)
                        units.append({"nation": nation, "region": location, "type": kind})
                submit_start_units(party.id, request.user, nation, units, allow_test_admin=True)
            else:
                _save_action(request, party, nation, test_admin=True)
            messages.success(request, success_message)
        except (ValueError, OperationalError, PermissionError) as error:
            messages.error(request, str(error))
        from urllib.parse import urlencode
        query = {"nation": nation} if nation else {}
        if simple_play_view:
            query["view"] = "orders"
        return redirect(reverse("test_game", kwargs={"party_id": party.id}) + ("?" + urlencode(query) if query else ""))
    return render(request, "home/gameplay.html", {**_play_context(party, nation, is_test=True),
        "simple_play_view": simple_play_view})
