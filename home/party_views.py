"""Setup-first creation, menus and lobby; changes use authenticated POSTs."""
from django.utils.translation import gettext, gettext_lazy, ngettext
from copy import deepcopy
from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import redirect_to_login
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, OperationalError, transaction
from django.db.models import Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .models import Party, PartyDraft, StartSetup
from .party_forms import AdaptSetupForm, JoinPartyForm, MapChoiceForm, PartySettingsForm, SetupChoiceForm
from .compression import compressed_page
from . import party_service
from .party_results import game_map_data, result_context
from .party_rules import start_triggers
from .setup_service import home_nations, homes_by_nation, setup_issues, suggested_start_units_mode


# Keep stored step IDs so existing drafts and editor return links still work.
STEPS = [(2, gettext_lazy('Velg startoppsett')), (3, gettext_lazy('Partiinnstillinger')), (4, gettext_lazy('Kontroller og opprett'))]
RETRY_MESSAGE = gettext_lazy('En annen påmelding eller endring skjer samtidig. Last siden på nytt og prøv igjen.')


def serialize_draft(view):
    """Read POST data only after obtaining a real database write lock."""
    @wraps(view)
    def protected(request, draft_id):
        if request.method != "POST":
            return view(request, draft_id)
        from django.utils import timezone
        try:
            with transaction.atomic():
                touched = PartyDraft.objects.filter(pk=draft_id, owner=request.user).update(updated_at=timezone.now())
                if not touched:
                    get_object_or_404(PartyDraft, pk=draft_id, owner=request.user)
                return view(request, draft_id)
        except (IntegrityError, OperationalError):
            messages.error(request, RETRY_MESSAGE)
            return redirect("party_wizard", draft_id=draft_id)
    return protected


# The light theme's terrain colours; dark mode dims them against a dark map.
TERRAIN_FILLS = {"land": "#ece0bd", "coast": "#e0c98c", "sea": "#a7d5ea"}
BLOCKED_FILL = "#c3ccd1"


def region_colours(regions, setup_data=None, *, game_view=False):
    """Fill, centre colour and occupation per region id, without geometry.

    Shared by SVG previews and the compact play state, so both always agree.
    """
    data = setup_data or {}
    colors = {nation["id"]: nation["color"] for nation in data.get("nations", [])}
    nation_names = {nation["id"]: nation.get("name", nation["id"]) for nation in data.get("nations", [])}
    units = {unit["region"].split("/")[0]: unit for unit in data.get("units", [])}
    owners, territories = data.get("supply_centers", {}), data.get("territories", {})
    result = {}
    for region in regions:
        default = TERRAIN_FILLS.get(region.get("terrain"), "#ccc")
        entry = {}
        if region.get("terrain") == "blocked":
            entry["fill"] = BLOCKED_FILL
        elif game_view and region.get("supply_center") and region.get("terrain") in {"land", "coast"}:
            owner = owners.get(region["id"])
            entry["fill"] = colors.get(owner, default)
            if owner in colors:
                # Whose colour this is: that player's country pattern goes here (map-skins.js).
                entry["fill_nation"] = owner
            entry["sc_owner_name"] = nation_names.get(owner, "")
            unit = units.get(region["id"])
            occupier = unit.get("nation") if unit else None
            if occupier in colors and occupier != owner:
                entry.update(occupier=occupier, occupier_name=nation_names[occupier], occupier_color=colors[occupier])
        else:
            entry["fill"] = colors.get(territories.get(region["id"]), default)
            if territories.get(region["id"]) in colors:
                entry["fill_nation"] = territories[region["id"]]
        entry["sc_color"] = colors.get(owners.get(region["id"]), "#fff")
        if owners.get(region["id"]) in colors:
            # Whose centre this is: that player's supply centre marker goes here (map-skins.js).
            entry["sc_nation"] = owners[region["id"]]
        result[region["id"]] = entry
    return result


def map_preview(board, geometry, setup_data=None, *, game_view=False, layout=None):
    """SVG context. ``game_view`` shows a started game's official centre owners.

    Supply centres change owner only after autumn and its retreats. Coloring a
    centre by its last occupier made a captured-looking centre seem owned while
    the engine (correctly) still gave the original owner its build right. In a
    game view a centre is therefore filled with its actual owner, and another
    country's unit standing in it is reported separately as an occupation.
    Other land keeps the territory colour of its last occupier.

    Outlines, names and symbol positions come from the stored static layout
    (stored_layout.py, 15 December 2026); only colours and units are added
    here. A caller that already holds the layout passes it as ``layout``. In a
    web request a huge map that is not drawn yet raises LayoutPending.
    """
    if layout is None:
        from .stored_layout import static_layout
        layout = static_layout(board, geometry)
    data = setup_data or {}
    colors = {nation["id"]: nation["color"] for nation in data.get("nations", [])}
    units = {unit["region"].split("/")[0]: unit for unit in data.get("units", [])}
    territories, homes, shared = data.get("territories", {}), data.get("homes", {}), data.get("shared_homes", {})
    colours = region_colours(board.get("regions", []), data, game_view=game_view)
    anchors = layout["anchors"]
    regions = []
    for static in layout["regions"]:
        region = dict(static)
        unit = units.get(region["id"])
        region.update(colours.get(region["id"], {"fill": TERRAIN_FILLS.get(region["terrain"], "#ccc"), "sc_color": "#fff"}))
        anchor = anchors.get(unit["region"] if unit else region["id"], {})
        region["unit_x"] = anchor.get("fleet_x", anchor.get("x")) if unit and unit["type"] == "Fleet" and "/" not in unit["region"] else anchor.get("x")
        region["unit_y"] = anchor.get("fleet_y", anchor.get("y")) if unit and unit["type"] == "Fleet" and "/" not in unit["region"] else anchor.get("y")
        region["unit_type"] = unit["type"] if unit else ""
        region["unit_color"] = colors.get(unit["nation"], "#333") if unit else "#333"
        region["sc_color"] = colors.get(data.get("supply_centers", {}).get(region["id"]), "#fff")
        # The country a region starts with, so a country can be highlighted
        # when a player chooses where to play (only start positions, never orders).
        if not game_view:
            region["nation"] = (territories.get(region["id"]) or homes.get(region["id"])
                                or (unit["nation"] if unit else "") or "")
            if region["id"] in shared and region["id"] not in territories:
                # Nobody's land, but the home centre of several countries.
                region["shared_nations"] = " ".join(home_nations(data, region["id"]))
        regions.append(region)
    return {"regions": regions, "width": layout["width"], "height": layout["height"],
            "border_path": layout["border_path"], "symbol_sizes": layout["symbol_sizes"], "has_units": bool(units)}


def map_preview_or_pending(request, board, geometry, setup_data=None, *, game_view=False):
    """A page's map, or «Kartet tegnes …» while the map worker draws a huge map."""
    from .stored_layout import LayoutPending
    from .stored_layout_queue import pending_info
    try:
        return map_preview(board, geometry, setup_data, game_view=game_view)
    except LayoutPending as pending:
        return pending_info(request, pending)


def _decorate_party(party):
    party.player_count = len(party.setup_snapshot.get("nations", []))
    party.joined_count = party.participants.count()
    party.filled_count = party.joined_count
    party.free_count = max(0, party.player_count - party.joined_count)
    return party


@login_required
def party_menu(request):
    from .party_catalog import party_draft_context
    return render(request, "home/party_creation.html", party_draft_context(request))


@login_required
@compressed_page
def party_mine(request):
    from .party_catalog import party_catalog_context
    return render(request, "home/party_list.html", {"mode": "mine", "title": gettext('Mine partier'),
        **party_catalog_context(request, mine_only=True)})


@login_required
@compressed_page
def party_find(request):
    from .party_catalog import party_catalog_context
    return render(request, "home/party_list.html", {"mode": "find", "title": gettext('Finn parti'), **party_catalog_context(request)})


@login_required
def party_examples(request):
    # Preserve old bookmarks without retaining a second setup catalogue.
    return redirect(reverse("setup_list") + "#catalog-official")


@login_required
def party_create(request):
    # Visiting the creation page makes a resumable empty draft, not a party.
    draft = PartyDraft.objects.create(owner=request.user, step=2)
    return redirect("party_wizard", draft_id=draft.pk)


def _wizard_context(request, draft, step, form=None):
    step = max(2, step)
    from .map_access import available_maps, published_map_view
    from .map_snapshots import snapshot_map
    from .catalog import available_setups, catalog_context, owns_setup, published_setup_view
    selected_map = available_maps(request).filter(pk=draft.map_template_id).first() if draft.map_template_id else None
    if selected_map:
        selected_map = published_map_view(request, selected_map)
    selected_setup = published_setup_view(request.user, draft.setup)
    own_setup = bool(selected_setup and owns_setup(request.user, selected_setup))
    if selected_setup:
        selected_setup.start_units_mode = suggested_start_units_mode(selected_setup.setup_data)
    # A setup owns its locked map snapshot even after the original map has
    # been unpublished. Never expose the source's newer private draft here.
    if selected_map is None and selected_setup:
        from types import SimpleNamespace
        selected_map = SimpleNamespace(id=draft.map_template_id, pk=draft.map_template_id,
            name=selected_setup.map_name, map_data=selected_setup.map_rules)
    picker = {}
    if step == 2:
        selected_id = str(draft.setup_id) if draft.setup_id else ""
        picker = catalog_context(request, "setup", selector={"field_name": "setup", "selected_id": selected_id,
            "action_label": gettext('Velg startoppsett'), "action_url": request.get_full_path()})
        picker.update(catalog_picker=True, catalog_select_and_continue=True, catalog_choose_name="choose_setup",
            catalog_input_name="setup", catalog_selected_id=selected_id,
            catalog_card_action_label=gettext('Velg startoppsett'))
    if form is None:
        if step == 2:
            form = SetupChoiceForm(setups=available_setups(request.user), initial={"setup": draft.setup_id})
        elif step == 3:
            form = PartySettingsForm(initial=party_service.settings_initial(draft), password_exists=bool(draft.password_hash),
                                     board=selected_setup.map_rules if selected_setup else None, setup=selected_setup.setup_data if selected_setup else None)
    preview = None
    if selected_setup:
        preview = map_preview_or_pending(request, selected_setup.map_rules, selected_setup.map_geometry, selected_setup.setup_data)
    elif selected_map:
        try:
            snapshot = snapshot_map(selected_map)
            preview = map_preview_or_pending(request, snapshot["map_rules"], snapshot["map_geometry"])
        except (ValueError, TypeError, KeyError, AttributeError):
            preview = None
    initial = party_service.settings_initial(draft)
    total_sc = sum(bool(region.get("supply_center")) for region in selected_setup.map_rules.get("regions", [])) if selected_setup else 0
    summary = {"name": initial.get("name", gettext('Ikke valgt')), "description": initial.get("description", ""),
               "player_count": len(selected_setup.setup_data.get("nations", [])) if selected_setup else 0,
               "access_label": gettext('Passordbeskyttet') if initial.get("access") == "password" else gettext('Åpent'),
               "assignment_label": gettext('Tilfeldig ved start') if initial.get("assignment") == "random" else gettext('Deltakerne velger'),
               "movement_days": initial.get("movement_days", 7), "retreat_hours": initial.get("retreat_hours", 48),
               "build_hours": initial.get("build_hours", 48), "registration_deadline": initial.get("registration_deadline"),
               "victory_sc": total_sc // 2 + 1 if total_sc else 0, "total_sc": total_sc,
               "start_year": initial.get("start_year", 1901), "public_spectators": initial.get("public_spectators", False)}
    from .party_rules import default_rules, describe_victory
    rules = initial.get("rules") or default_rules(selected_setup.map_rules, selected_setup.setup_data) if selected_setup else {}
    summary["victory_rules"] = describe_victory(rules["victory"]) if rules else []
    variants = rules.get("variants", {}) if rules else {}
    build_rule = initial.get("build_rule") or ("anywhere" if variants.get("build_anywhere") else
                                               "imperial" if initial.get("imperial_rules", variants.get("imperial")) else
                                               "coring" if initial.get("coring_enabled", variants.get("coring")) else "standard")
    summary["coring_enabled"] = build_rule in {"coring", "imperial"}
    from .party_rules import chat_info, fog_info, ruleset_info
    summary["ruleset"] = ruleset_info({"variants": {"coring": summary["coring_enabled"], "imperial": build_rule == "imperial",
                                                    "build_anywhere": build_rule == "anywhere"}})
    summary["fog"] = fog_info({"fog": {"mode": initial.get("fog_mode", (rules or {}).get("fog", {}).get("mode")) or None}})
    summary["chat"] = chat_info({"chat": {"anonymous": bool(initial.get("anonymous_chat", (rules or {}).get("chat", {}).get("anonymous")))}})
    summary["early_finish"] = bool(initial.get("early_finish", rules.get("phase", {}).get("early_finish", False)))
    from .party_rules import inactivity_label
    limit = (rules or {}).get("inactivity", {}).get("surrender_after")
    if "inactivity_enabled" in initial:
        limit = initial.get("inactivity_rounds") if initial.get("inactivity_enabled") else None
    summary["inactivity_label"] = inactivity_label(limit)
    from .substitutes import substitutes_info
    summary["substitutes"] = substitutes_info({"substitutes": {"mode": initial.get("substitutes") or (rules or {}).get("substitutes", {}).get("mode", "open")}})
    from .computer_seats import computer_enabled, computer_info, computer_level
    computer = {"enabled": bool(initial.get("computer_players", computer_enabled(rules))),
                "level": initial.get("computer_level") or computer_level(rules)}
    summary["computer"] = computer_info({"computer": computer})
    from .party_rules import commitment_label
    minimum = (rules or {}).get("commitment", {}).get("minimum")
    if "commitment_minimum_enabled" in initial:
        minimum = initial.get("commitment_minimum") if initial.get("commitment_minimum_enabled") else None
    summary["commitment_label"] = commitment_label(minimum)
    summary["game_master"] = bool(initial.get("game_master", (rules or {}).get("game_master", {}).get("enabled", False)))
    from .battles import battles_enabled, battles_info
    summary["battles"] = battles_info({"battles": {"enabled": bool(initial.get("battles", battles_enabled(rules)))}})
    summary["player_start_units"] = initial.get("start_units_mode") == "players"
    summary["units_label"] = gettext('Spillerne velger – alternativ startregel') if summary["player_start_units"] else gettext('Enhetene i startoppsettet')
    from .party_rules import press_info, start_labels, triggers_from
    triggers = set(initial.get("start_triggers") or triggers_from(initial.get("start_mode", "manual")))
    summary["start_labels"] = start_labels(triggers)
    summary["start_label"] = " · ".join(summary["start_labels"])
    summary["press"] = press_info({"chat": {"press": initial.get("chat_press") or (rules or {}).get("chat", {}).get("press", "full")}})
    from .party_timing import settings_timing_initial
    from types import SimpleNamespace
    from .party_timing import duration_labels
    timer_fields = settings_timing_initial(initial)
    timer_seconds = {key: timer_fields[key + "_duration"] * {"minutes": 60, "hours": 3600, "days": 86400}[timer_fields[key + "_unit"]] for key in ("movement", "retreat", "build", "start_units")}
    summary.update({key + "_duration_label": value for key, value in duration_labels(SimpleNamespace(rules={"timers": timer_seconds})).items()})
    if rules and "at" in triggers:
        summary["start_label"] += (gettext('; minst %(minimum)s deltakere; ') % {'minimum': rules['auto']['minimum']}) + (gettext('datamaskinen spiller ubesatte land') if computer["enabled"] else gettext('ubesatte land nøytraliseres') if rules["auto"]["unfilled"] == "neutralize" else gettext('vent til alle er med'))
    return_url = reverse("party_wizard", kwargs={"draft_id": draft.pk})
    from urllib.parse import urlencode
    return_query = urlencode({"next": return_url})
    context = {"draft": draft, "step": step, "display_step": step - 1, "steps": STEPS, "form": form,
               "selected_map": selected_map, "selected_setup": selected_setup, "preview": preview, "summary": summary,
               "previous_available": step > 2, "next_available": step < 4,
               "setup_editor_url": reverse("setup_editor", kwargs={"setup_id": selected_setup.pk}) + "?" + return_query if own_setup else "",
               "setup_copy_url": reverse("setup_copy", kwargs={"setup_id": selected_setup.pk}) + "?" + return_query if selected_setup else "",
               "setup_create_url": reverse("setup_create") + "?" + urlencode({**({"map": str(draft.map_template_id)} if draft.map_template_id else {}), "next": return_url}),
               "return_url": return_url,
               "snapshot_version_changed": bool(selected_setup and selected_map and selected_setup.map_rules.get("version") != selected_map.map_data.get("version"))}
    context.update(picker)
    context["selected_map_version"] = (selected_setup.map_rules.get("version") if selected_setup
        else snapshot["map_rules"].get("version") if preview else None)
    context["maps"] = []
    context["setups"] = picker.get("catalog_items", []) if step == 2 else []
    return context


@login_required
@compressed_page
@serialize_draft
def party_wizard(request, draft_id):
    draft = get_object_or_404(PartyDraft.objects.select_related("map_template", "setup"), pk=draft_id, owner=request.user)
    if draft.settings_data.get("_opened_party_id"):
        return redirect("party_lobby", party_id=draft.settings_data["_opened_party_id"])
    try:
        step = max(1, min(4, int(request.POST.get("step", draft.step) if request.method == "POST" else request.GET.get("step", draft.step))))
    except (ValueError, TypeError):
        step = max(2, min(4, draft.step))
    # Old map-selection POSTs may still arrive from an already open tab. Keep
    # that authenticated path, but all displayed navigation starts at setups.
    if request.method != "POST" or not (request.POST.get("choose_map") or request.POST.get("map_template")):
        step = max(2, step)
    if request.method != "POST":
        if step != draft.step:
            draft.step = step
            draft.save(update_fields=["step", "updated_at"])
        return render(request, "home/party_wizard.html", _wizard_context(request, draft, step))
    action = request.POST.get("action", "save")
    post = request.POST.copy()
    if request.POST.get("choose_map"):
        action = "select"
        post["map_template"] = request.POST["choose_map"]
    elif request.POST.get("choose_setup"):
        action = "next"
        post["setup"] = request.POST["choose_setup"]
    form = None
    from .map_access import available_maps
    if step == 1:
        form = MapChoiceForm(post, maps=available_maps(request))
    elif step == 2:
        from .catalog import available_setups
        form = SetupChoiceForm(post, setups=available_setups(request.user))
    elif step == 3:
        from .catalog import published_setup_view
        chosen_setup = published_setup_view(request.user, draft.setup)
        form = PartySettingsForm(request.POST, password_exists=bool(draft.password_hash),
                                 board=chosen_setup.map_rules if chosen_setup else None, setup=chosen_setup.setup_data if chosen_setup else None)
    if form is not None and not form.is_valid():
        # Moving backwards still preserves completed prior steps, and an empty
        # new selection cannot erase the previously stored selection/settings.
        if step == 3 and action in {"previous", "save"}:
            party_service.save_partial_draft_settings(draft, form)
            draft.step = max(2, step - 1) if action == "previous" else step
            draft.save(update_fields=["settings_data", "password_hash", "step", "updated_at"])
            messages.success(request, gettext('Utkastet er lagret. Ufullstendige felter må fylles ut før påmeldingen åpnes.'))
            return redirect("party_wizard", draft_id=draft.pk)
        if action == "previous":
            draft.step = max(2, step - 1)
            draft.save(update_fields=["step", "updated_at"])
            return redirect("party_wizard", draft_id=draft.pk)
        context = _wizard_context(request, draft, step, form if step != 1 else None)
        if step == 1:
            context["errors"] = [error for errors in form.errors.values() for error in errors]
        return render(request, "home/party_wizard.html", context, status=400)
    if step == 1:
        selected = form.cleaned_data["map_template"]
        if selected.pk != draft.map_template_id:
            if draft.setup_id:
                messages.warning(request, gettext('Du har valgt et annet kart. Tidligere startoppsett er fjernet fra dette partiutkastet; øvrige innstillinger er beholdt.'))
            draft.setup = None
        draft.map_template = selected
    elif step == 2:
        selected = form.cleaned_data["setup"]
        if selected.owner_id != request.user.id or selected.is_builtin:
            # Use the publication directly; the party freezes it when
            # registration opens. Nothing is copied into the user's lists.
            messages.success(request, gettext('Det publiserte startoppsettet brukes direkte. Ingen kopi legges i listene dine; partiet låser den publiserte versjonen når påmeldingen åpnes.'))
        if selected.map_template_id != draft.map_template_id:
            messages.info(request, gettext('Kartvalget er oppdatert til startoppsettets kart. Partinavn, frister og øvrige innstillinger er beholdt.'))
        draft.setup, draft.map_template = selected, selected.map_template
    elif step == 3:
        party_service.save_draft_settings(draft, form.cleaned_data)
    if action == "create" and step == 4:
        try:
            party = party_service.open_registration(draft.pk, request.user)
        except (ValueError, TypeError, KeyError) as error:
            context = _wizard_context(request, draft, step)
            context["error"] = str(error)
            return render(request, "home/party_wizard.html", context, status=400)
        except (IntegrityError, OperationalError):
            messages.error(request, RETRY_MESSAGE)
            return redirect("party_wizard", draft_id=draft.pk)
        messages.success(request, gettext('Partiet er opprettet med låst kart og startoppsett. Påmeldingen er åpen.'))
        return redirect("party_lobby", party_id=party.pk)
    draft.step = max(2, step - 1) if action == "previous" else min(4, step + 1) if action == "next" else max(2, step)
    draft.save(update_fields=["map_template", "setup", "settings_data", "password_hash", "step", "updated_at"])
    if action == "save":
        messages.success(request, gettext('Partiutkastet er lagret.'))
    return redirect("party_wizard", draft_id=draft.pk)


def _inactivity_warning(party, participant):
    """The player's own warning before automatic surrender (home/inactivity.py)."""
    from .inactivity import inactivity_limit, missed_rounds
    limit = inactivity_limit(party)
    if not limit or party.status != "running" or not participant or not participant.nation or participant.surrendered_at:
        return ""
    missed = missed_rounds(party, participant.nation)
    if not missed:
        return ""
    return ngettext('Du har ikke gitt ordre i %(missed)s bevegelsesrunde. Etter %(limit)s runder på rad uten ordre overgir du deg automatisk. Gi ordre eller trykk «Jeg er klar» i spillet.',
                    'Du har ikke gitt ordre i %(missed)s bevegelsesrunder på rad. Etter %(limit)s runder på rad uten ordre overgir du deg automatisk. Gi ordre eller trykk «Jeg er klar» i spillet.',
                    missed) % {"missed": missed, "limit": limit}


def _leads_without_seat(party, user):
    from .game_master import game_master_enabled
    return game_master_enabled(party) and party.owner_id == user.pk


def _game_master_context(party, user, participants, nations):
    """The game master's tools: only for the organiser, who has no seat."""
    from .game_master import is_game_master
    from .gameplay import phase_key
    if not is_game_master(party, user):
        return {"is_game_master": False}
    names = {nation["id"]: nation["name"] for nation in nations}
    players = []
    for item in participants:
        if item.surrendered_at or not item.nation:
            continue
        name, person = names.get(item.nation, item.nation), item.public_profile["display_name"]
        players.append({"id": item.pk, "label": name if person == name else f"{name} – {person}"})
    return {"is_game_master": True, "game_master_players": players, "game_master_phase_key": phase_key(party)}


def _battles_context(party):
    """The phase that waits for its battles (home/battles.py): how many are undecided."""
    from .battles import pending, undecided
    state = pending(party)
    return {"battles_waiting": state is not None, "battles_undecided": undecided(state["battles"]) if state else 0}


def _invite_link(request, party):
    """The link to copy in the lobby: for those who may invite, while the game
    is waiting, and not for games that are joined on a Discord server."""
    from .discord_models import DiscordGame
    from .social_service import may_invite
    if party.status != "waiting" or not request.user.is_authenticated or not may_invite(request.user, party):
        return ""
    if DiscordGame.objects.filter(party=party, server_only=True).exists():
        return ""
    return party_service.invite_url(party)


def _lobby_context(request, party, *, join_form=None, settings_form=None):
    from django.utils import timezone
    from .chat_integration import party_chat_config
    from .profiles import public_profile
    participants = list(party.participants.select_related("user").order_by("joined_at"))
    by_nation = {participant.nation: participant for participant in participants if participant.nation}
    nations = party_service.nation_rows(party.setup_snapshot)
    causes = party_service.surrender_causes(party)
    for nation in nations:
        nation["participant"] = by_nation.get(nation["id"])
        if nation["participant"] and nation["participant"].surrendered_at:
            nation["surrender_label"] = {"inactivity": gettext('Overga seg automatisk (inaktiv)'),
                                         "administrator": gettext('Tvunget til å overgi seg av administrator'),
                                         "game_master": gettext('Tatt ut av spillederen')}.get(
                causes.get(nation["id"]), gettext('Overga seg'))
    from .computer_seats import computer_enabled, computer_nations
    from .substitutes import open_nations
    computers = computer_nations(party)
    waiting_for_substitute = set(open_nations(party)) if party.status == "running" else set()
    for nation in nations:
        nation["open_for_substitute"] = nation["id"] in waiting_for_substitute
        nation["computer"] = nation["id"] in computers
    for item in participants:
        item.nation_display = next((nation["name"] for nation in nations if nation["id"] == item.nation), gettext('Tildeles tilfeldig ved start'))
        item.public_profile = public_profile(item.user, party=party, nation=item.nation)
    free = [nation for nation in nations if not nation["participant"]]
    participant = next((item for item in participants if item.user_id == request.user.pk), None)
    if not participant and party.owner_id != request.user.pk:
        if party.status == "running" and waiting_for_substitute:
            return _substitute_context(request, party)
        if party.status != "waiting":
            raise PermissionDenied(gettext('Bare deltakere og arrangøren kan åpne partiets private lobby. Bruk tilskuersiden dersom den er åpnet.'))
        # Before joining, a player sees the locked start map and where every
        # country starts: at once in an open game (anyone may join it), and in
        # a password game after giving the password. Who plays which country,
        # the game state and the chat stay private for participants.
        unlocked = bool(_admission_marker(request, party))
        show_map = party.access == "open" or unlocked
        context = {"party": party, "admission_only": True,
                "can_join": len(participants) < len(nations) and (party.registration_deadline > timezone.now() or "at" in start_triggers(party)),
                "player_count": len(nations), "waiting_count": len(participants), "free_count": max(0, len(nations) - len(participants)),
                "admission_map": show_map, "admission_locked": party.access == "password" and not unlocked,
                "join_form": join_form or JoinPartyForm(party=party, available_nations=free, password_verified=unlocked),
                **_public_rules_context(party, show_map=show_map)}
        from .commitment import admission_problem as commitment_problem, commitment_score
        context.update(commitment_score=commitment_score(request.user), commitment_problem=commitment_problem(party, request.user))
        if show_map:
            choices = party_service.admission_nations(party)
            for nation in choices:
                nation["summary"] = " · ".join((
                    gettext('Opptatt') if nation["taken"] else gettext('Ledig'),
                    ngettext('%(count)s SC', '%(count)s SC', nation["supply_centres"]) % {"count": nation["supply_centres"]},
                    ngettext('%(count)s enhet', '%(count)s enheter', nation["units"]) % {"count": nation["units"]}))
            context.update(preview=map_preview_or_pending(request, party.map_snapshot, party.geometry_snapshot, party.setup_snapshot),
                           admission_nations=choices)
        return context
    problem = party_service.organizer_start_problem(party) or party_service.start_problem(party, participants, neutralize_unfilled=True)
    removed_nations = []
    if party.assignment == "choose":
        homes = homes_by_nation(party.setup_snapshot)
        for nation in free:
            nation_id = nation["id"]
            removed_nations.append({"id": nation_id, "name": nation["name"],
                "homes": len(homes[nation_id]),
                "units": sum(unit["nation"] == nation_id for unit in party.setup_snapshot.get("units", [])),
                "supply_centres": sum(owner == nation_id for owner in party.setup_snapshot.get("supply_centers", {}).values())})
    from .display_time import display_phase
    phase = display_phase(party, party.position_data.get("phase", {}))
    phase_label = ""
    if phase.get("type") == "StartUnits":
        phase_label = gettext('Valg av startenheter – alternativ startregel')
    elif phase:
        season = gettext('Vinter') if phase.get("type") == "Adjustment" else gettext('Vår') if phase.get('season') == 'Spring' else gettext('Høst')
        phase_label = f"{season} {phase.get('year')} – " + {"Movement": gettext("bevegelse"), "Retreat": gettext("retrett"), "Adjustment": gettext("bygging")}.get(phase.get("type"), str(phase.get("type", "")))
    return {"party": _decorate_party(party), "participants": participants, "nations": nations, "participant": participant,
            "owner_profile": public_profile(party.owner, party=party), "chat_config": party_chat_config(request, party),
            "is_owner": party.owner_id == request.user.pk, "waiting_count": len(participants),
            "free_count": max(0, len(nations) - len(participants)), "player_count": len(nations),
            "available_nations": free, "join_form": join_form or JoinPartyForm(party=party, available_nations=free),
            "settings_form": settings_form or PartySettingsForm(initial=party_service.settings_initial(party), password_exists=bool(party.password_hash), participants_exist=bool(participants),
                board=party.map_snapshot, setup=party.setup_snapshot),
            "can_start": not problem, "start_unavailable_reason": problem,
            "manual_start_needs_neutralization": party.status == "waiting" and len(participants) < len(nations),
            "manual_start_computer": computer_enabled(party),
            "manual_start_unfilled_count": max(0, len(nations) - len(participants)),
            "manual_start_random_assignment": party.assignment == "random",
            "manual_start_removed_nations": removed_nations,
            "manual_start_revision": party.admission_revision,
            "phase_label": phase_label, "adapt_form": _adapt_form(party),
            "inactivity_warning": _inactivity_warning(party, participant),
            **_game_master_context(party, request.user, participants, nations), **_battles_context(party),
            "deadline_expired": party.registration_deadline <= timezone.now(),
            "invite_link": _invite_link(request, party),
            "can_join": (party.status == "waiting" and (party.registration_deadline > timezone.now() or "at" in start_triggers(party))
                         and participant is None and len(participants) < len(nations) and not _leads_without_seat(party, request.user)),
            # After the start the lobby shows the game as it stands (or as it
            # ended), not the start positions; the heading says which.
            "preview": map_preview_or_pending(request, party.map_snapshot, party.geometry_snapshot, game_map_data(party),
                                              game_view=party.status in {"running", "finished"}),
            # Fog of war: the lobby shows the start position until the end.
            "lobby_fog": fog_active(party),
            **result_context(party),
            **_rules_context(party, participant, edit_start=request.GET.get("edit_start") == "1")}


def _substitute_context(request, party):
    """The page for someone outside a running party with a country waiting
    for a substitute (home/substitutes.py). Never who plays which country."""
    from collections import Counter
    from django.utils import timezone
    from .display_time import display_phase
    from .play_screen import phase_label
    from .substitutes import open_nations, take_over_problem
    unlocked = bool(_admission_marker(request, party))
    locked = party.access == "password" and not unlocked
    centres = Counter((party.position_data.get("supply_centers") or {}).values())
    rows = {row["id"]: row for row in party.setup_snapshot.get("nations", [])}
    countries = [{"id": nation, "name": rows[nation].get("name", nation), "color": rows[nation].get("color", ""),
                  "supply_centres": centres[nation]} for nation in open_nations(party) if nation in rows]
    phase = display_phase(party, party.position_data.get("phase", {}))
    # With fog of war the position stays hidden until the new player is in.
    show_map = not locked and not fog_active(party)
    context = {"party": party, "substitute_only": True, "countries": countries, "substitute_locked": locked,
               "substitute_problem": take_over_problem(party, request.user), "phase_label": phase_label(phase) if phase else "",
               "deadline": timezone.localtime(party.phase_deadline) if party.phase_deadline else None,
               "substitute_fog": fog_active(party), **_public_rules_context(party, show_map=not locked)}
    if show_map:
        context["preview"] = map_preview_or_pending(request, party.map_snapshot, party.geometry_snapshot, game_map_data(party), game_view=True)
    return context


def fog_active(party):
    from .fog import fog_active as active
    return active(party)


def _public_rules_context(party, rules=None, *, show_map=True):
    """Rules every visitor may read before joining; no map, state or players.

    A password game keeps even the map's name hidden until the password is
    given, so the copied settings leave it out then (show_map=False).
    """
    from .party_rules import (chat_info, commitment_label, fog_info, inactivity_label, party_rules, press_info,
                              ruleset_info, shared_homes, start_labels, victory_description)
    from .party_timing import duration_labels
    from .battles import battles_info
    from .computer_seats import computer_info
    from .party_settings_text import settings_text
    from .substitutes import substitutes_info
    rules = rules or party_rules(party)
    triggers = start_triggers(party)
    return {"victory_rules": victory_description(party), "start_rules": rules["start_units"], "auto_rules": rules["auto"],
            "start_ways": start_labels(triggers), "start_at_deadline": "at" in triggers,
            "organizer_can_start": "manual" in triggers, "press_rule": press_info(rules),
            "settings_text": settings_text(party, rules, show_map=show_map),
            "phase_durations": duration_labels(party), "coring_enabled": rules.get("variants", {}).get("coring", False),
            "ruleset": ruleset_info(rules), "shared_homes": shared_homes(party, rules) if show_map else [], "fog_rule": fog_info(rules), "chat_rule": chat_info(rules), "early_finish": bool(rules.get("phase", {}).get("early_finish")),
            "inactivity_limit": rules.get("inactivity", {}).get("surrender_after"),
            "inactivity_label": inactivity_label(rules.get("inactivity", {}).get("surrender_after")),
            "game_master_enabled": bool(rules.get("game_master", {}).get("enabled")), "battles_rule": battles_info(rules),
            "commitment_minimum": rules.get("commitment", {}).get("minimum"),
            "commitment_label": commitment_label(rules.get("commitment", {}).get("minimum")),
            "substitutes_rule": substitutes_info(rules), "computer_rule": computer_info(party, show_names=show_map)}


def _start_unit_coasts(party):
    """Coasts of the stored layout, for choosing start fleets on the lobby map."""
    from .stored_layout import LayoutPending, static_layout
    try:
        return static_layout(party.map_snapshot, party.geometry_snapshot)["coasts"]
    except LayoutPending:
        # The map itself shows «Kartet tegnes …» until the map worker is done.
        return {}


def _rules_context(party, participant, *, edit_start=False):
    from .party_rules import party_rules, victory_description
    from .coast_names import location_label
    rules = party_rules(party)
    rows = []
    preselection = party.status == "waiting" and rules["start_units"]["mode"] == "players"
    selection_open = preselection or (party.status == "running" and party.position_data.get("phase", {}).get("type") == "StartUnits")
    from django.utils import timezone
    selection_editable = bool(participant and participant.nation and not participant.surrendered_at and selection_open
        and (preselection or (party.phase_deadline and party.phase_deadline > timezone.now())))
    state = party_service.start_selection_status(party, participant.nation if participant else None)
    can_choose = selection_editable and (not state["saved"] or edit_start)
    if selection_editable:
        config = rules["start_units"]["nations"].get(participant.nation, {})
        regions = {region["id"]: region for region in party.map_snapshot["regions"]}
        selected = {unit["region"].split("/")[0]: unit for unit in party.start_selections.get(participant.nation, [])}
        for region_id in config.get("allowed", []):
            region = regions[region_id]
            choices = [("", gettext('Velg enhetstype')), (f"Army:{region_id}", gettext('Hær'))]
            if region["terrain"] == "coast":
                choices += [(f"Fleet:{region_id}/{coast}", gettext('Flåte – ') + location_label(party.map_snapshot, party.geometry_snapshot, region_id + "/" + coast)) for coast in region.get("coasts", [])] or [(f"Fleet:{region_id}", gettext('Flåte'))]
            unit = selected.get(region_id)
            rows.append({"id": region_id, "name": region["name"], "choices": choices,
                         "selected": f"{unit['type']}:{unit['region']}" if unit else ""})
    return {**_public_rules_context(party, rules),
            # Only the lobby that lets this player choose uses the coasts (15 December 2026).
            "start_unit_rows": rows, "start_unit_coasts": _start_unit_coasts(party) if can_choose else {},
            "can_choose_start_units": can_choose, "start_units_preselection": preselection,
            "start_units_editable": selection_editable, "start_units_saved": state["saved"],
            "start_units_problem": state["problem"], "saved_start_units": state["units"],
            "saved_start_unit_rows": [{"kind": gettext('Hær') if unit["type"] == "Army" else gettext('Flåte'),
                "location": location_label(party.map_snapshot, party.geometry_snapshot, unit["region"])} for unit in state["units"]],
            "start_unit_saved_count": len(state["units"]),
            "start_units_waiting_assignment": bool(preselection and participant and not participant.nation),
            "start_unit_count": rules["start_units"]["nations"].get(participant.nation, {}).get("count", 0) if participant else 0}


def _adapt_form(party, data=None):
    # Same source ID AND exact version; service also compares the whole frozen
    # graph so a wrongly labelled version can never swap the party's map.
    setups = StartSetup.objects.filter(owner=party.owner, map_rules__id=party.map_snapshot.get("id"),
                                      map_rules__version=party.map_snapshot.get("version"))
    return AdaptSetupForm(data, setups=setups)


@login_required
@compressed_page
def party_lobby(request, party_id):
    party = get_object_or_404(Party.objects.select_related("owner"), pk=party_id, is_test=False)
    # The party URL is the normal entry point. Its information page remains
    # explicit, so returning participants never have to repeat admission.
    if request.GET.get("info") != "1" and request.GET.get("edit_start") != "1" and party.status == "running":
        countries = [item["id"] for item in party.setup_snapshot.get("nations", [])]
        if party.participants.filter(user=request.user, nation__in=countries, surrendered_at__isnull=True).exists():
            return redirect("party_play", party_id=party_id)
    context = _lobby_context(request, party)
    if context.get("admission_only"):
        return render(request, "home/party_admission.html", context)
    if context.get("substitute_only"):
        return render(request, "home/party_substitute.html", context)
    context["adapt_form"] = _adapt_form(party)
    return render(request, "home/party_lobby.html", context)


def _action_error(request, error):
    messages.error(request, RETRY_MESSAGE if isinstance(error, (IntegrityError, OperationalError)) else str(error))


ADMISSION_SESSION_KEY = "party_admission_unlocks"
PASSWORD_ATTEMPTS = 10
PASSWORD_ATTEMPT_SECONDS = 600


def _admission_marker(request, party):
    """The visitor's proof for this password game, if it still matches."""
    if party.access != "password":
        return ""
    marker = (request.session.get(ADMISSION_SESSION_KEY) or {}).get(str(party.pk), "")
    return marker if party_service.admission_marker_valid(party, marker) else ""


def _remember_admission(request, party, marker=""):
    unlocks = dict(request.session.get(ADMISSION_SESSION_KEY) or {})
    unlocks.pop(str(party.pk), None)
    if marker:
        unlocks[str(party.pk)] = marker
    # A few recent games are enough; the session never grows without bound.
    request.session[ADMISSION_SESSION_KEY] = dict(list(unlocks.items())[-20:])


def _password_attempt_allowed(request, party):
    # Per account and game, not per IP address: a whole class behind one
    # school network can still join the same password game.
    from .account_security import consume_limit
    return consume_limit("party-password", f"{request.user.pk}:{party.pk}",
                         limit=PASSWORD_ATTEMPTS, seconds=PASSWORD_ATTEMPT_SECONDS)


def _unlock_admission(request, party):
    lobby = redirect("party_lobby", party_id=party.pk)
    if party.access != "password" or party.status not in {"waiting", "running"}:
        return lobby
    if not _password_attempt_allowed(request, party):
        messages.error(request, gettext('For mange forsøk med partipassord. Vent ti minutter og prøv igjen.'))
        return lobby
    if not party_service.check_party_password(party, request.POST.get("party_password", "")):
        messages.error(request, gettext('Feil partipassord.'))
        return lobby
    _remember_admission(request, party, party_service.admission_unlock_marker(party))
    messages.success(request, gettext('Riktig passord. Nå ser du kartet og hvor landene starter.'))
    return lobby


@require_GET
@never_cache
def party_invite(request, party_id, token):
    """An invite link (9 December 2026). In a password game a valid link
    unlocks admission in the visitor's session, exactly as the right password
    does, and then sends them to the lobby; the URL with the secret is not
    shown again. Joining itself (country, deadline, commitment) is unchanged."""
    party = get_object_or_404(Party, pk=party_id, is_test=False)
    # The lobby needs an account: a visitor goes to the login page, which
    # also links to «Opprett konto», and comes back to the lobby afterwards.
    # Logging in or registering keeps the session, and with it the invitation.
    signed_in = request.user.is_authenticated
    lobby = redirect("party_lobby", party_id=party.pk) if signed_in else redirect_to_login(reverse("party_lobby", kwargs={"party_id": party.pk}))
    if party.access != "password":
        return lobby
    if not party_service.invite_token_valid(party, token):
        messages.error(request, gettext('Invitasjonslenken virker ikke lenger. Be arrangøren om en ny lenke.'))
        return lobby
    member = signed_in and party.participants.filter(user=request.user).exists()
    from .substitutes import open_nations
    running_with_seat = party.status == "running" and bool(open_nations(party))
    if (party.status == "waiting" or running_with_seat) and not member and party.owner_id != request.user.pk:
        _remember_admission(request, party, party_service.admission_unlock_marker(party))
        messages.success(request, gettext('Du er invitert. Nå ser du kartet og kan melde deg på uten passord.') if signed_in else
                         gettext('Du er invitert. Logg inn eller opprett en konto, så kan du melde deg på uten passord.'))
    return lobby


@require_POST
def party_join(request, party_id):
    if not request.user.is_authenticated:
        return redirect_to_login(reverse("party_lobby", kwargs={"party_id": party_id}))
    party = get_object_or_404(Party, pk=party_id, is_test=False)
    if party.participants.filter(user=request.user).exists():
        # Refreshes and a stale second tab must not ask for another power or
        # password, nor erase an already confirmed membership/placement.
        return redirect("party_lobby", party_id=party_id)
    if party.status == "running":
        # A running party takes substitutes, not new players (party_substitute).
        return redirect("party_lobby", party_id=party_id)
    if request.POST.get("action") == "unlock":
        return _unlock_admission(request, party)
    marker = _admission_marker(request, party)
    free = [nation for nation in party_service.nation_rows(party.setup_snapshot) if not party.participants.filter(nation=nation["id"]).exists()]
    form = JoinPartyForm(request.POST, party=party, available_nations=free, password_verified=bool(marker))
    if not form.is_valid():
        context = _lobby_context(request, party, join_form=form)
        return render(request, "home/party_admission.html" if context.get("admission_only") else "home/party_lobby.html", context, status=400)
    if party.access == "password" and not marker and not _password_attempt_allowed(request, party):
        messages.error(request, gettext('For mange forsøk med partipassord. Vent ti minutter og prøv igjen.'))
        return redirect("party_lobby", party_id=party_id)
    try:
        party_service.join_party(party_id, request.user, nation=form.cleaned_data.get("nation"),
                                 password=form.cleaned_data.get("party_password", ""), unlock_marker=marker)
    except (ValueError, IntegrityError, OperationalError) as error:
        _action_error(request, error)
    else:
        if marker:
            _remember_admission(request, party)
        messages.success(request, gettext('Du er påmeldt partiet.'))
    return redirect("party_lobby", party_id=party_id)


@login_required
@require_POST
def party_substitute(request, party_id):
    """«Ta over landet»: the first one gets it (home/substitutes.py)."""
    party = get_object_or_404(Party, pk=party_id, is_test=False)
    if request.POST.get("action") == "unlock":
        return _unlock_admission(request, party)
    marker = _admission_marker(request, party)
    if request.POST.get("confirm") != "yes":
        messages.error(request, gettext('Kryss av for at du har lest hva det betyr å ta over landet.'))
        return redirect("party_lobby", party_id=party_id)
    if party.access == "password" and not marker and not _password_attempt_allowed(request, party):
        messages.error(request, gettext('For mange forsøk med partipassord. Vent ti minutter og prøv igjen.'))
        return redirect("party_lobby", party_id=party_id)
    from .substitutes import take_over
    nation = str(request.POST.get("nation", ""))[:100]
    try:
        take_over(party_id, request.user, nation, password=request.POST.get("party_password", ""), unlock_marker=marker)
    except (ValueError, IntegrityError, OperationalError) as error:
        _action_error(request, error)
        return redirect("party_lobby", party_id=party_id)
    if marker:
        _remember_admission(request, party)
    names = {row["id"]: row.get("name", row["id"]) for row in party.setup_snapshot.get("nations", [])}
    messages.success(request, gettext('Du har tatt over %(nation)s. Lykke til!') % {"nation": names.get(nation, nation)})
    return redirect("party_play", party_id=party_id)


@login_required
@require_POST
def party_leave(request, party_id):
    get_object_or_404(Party, pk=party_id, is_test=False)
    try:
        party_service.leave_party(party_id, request.user)
    except (ValueError, IntegrityError, OperationalError) as error:
        _action_error(request, error)
    return redirect("party_lobby", party_id=party_id)


@login_required
@require_POST
def party_settings(request, party_id):
    party = get_object_or_404(Party, pk=party_id, is_test=False)
    if party.owner_id != request.user.pk:
        return HttpResponseForbidden(gettext('Bare arrangøren kan endre innstillingene.'))
    try:
        party, form = party_service.update_settings(party_id, request.user, request.POST)
        if form:
            return render(request, "home/party_lobby.html", _lobby_context(request, party, settings_form=form), status=400)
    except (ValueError, IntegrityError, OperationalError) as error:
        _action_error(request, error)
    else:
        messages.success(request, gettext('Partiinnstillingene er lagret. Kart og startoppsett er fortsatt låst.'))
    return redirect("party_lobby", party_id=party_id)


@login_required
@require_POST
def party_spectators(request, party_id):
    party = get_object_or_404(Party, pk=party_id, is_test=False)
    if party.owner_id != request.user.pk:
        return HttpResponseForbidden(gettext('Bare arrangøren kan endre tilskuertilgangen.'))
    enabled = request.POST.get("public_spectators") == "yes"
    rows = Party.objects.filter(pk=party_id, owner=request.user, is_test=False)
    if enabled:
        rows = rows.filter(access="open").exclude(status="cancelled")
    try:
        changed = rows.update(public_spectators=enabled)
    except OperationalError as error:
        _action_error(request, error)
    else:
        if not changed:
            messages.error(request, gettext('Bare åpne, ordinære partier kan vises offentlig for tilskuere.'))
        else:
            messages.success(request, gettext('Offentlig tilskuertilgang er åpnet.') if enabled else gettext('Offentlig tilskuertilgang er stengt.'))
    return redirect("party_lobby", party_id=party_id)


@login_required
@require_POST
def party_start(request, party_id):
    party = get_object_or_404(Party, pk=party_id, is_test=False)
    if party.owner_id != request.user.pk:
        return HttpResponseForbidden(gettext('Bare arrangøren kan starte partiet.'))
    try:
        revision = request.POST.get("start_revision")
        if revision is not None:
            try:
                revision = int(revision)
            except (TypeError, ValueError) as error:
                raise ValueError(gettext('Last inn lobbyen og bekreft starten på nytt.')) from error
        neutralize = request.POST.get("neutralize_unfilled") == "yes"
        if party.status == "waiting" and party.participants.count() < len(party.setup_snapshot.get("nations", [])) and not neutralize:
            from .computer_seats import computer_enabled
            if computer_enabled(party):
                raise ValueError(gettext('Bekreft at datamaskinen skal spille de ubesatte landene før du starter med ledige plasser.'))
            raise ValueError(gettext('Bekreft at ubesatte land skal gjøres nøytrale før du starter med ledige plasser.'))
        party_service.start_party(party_id, request.user, neutralize_unfilled=neutralize, expected_revision=revision)
    except (ValueError, RuntimeError, IntegrityError, OperationalError) as error:
        _action_error(request, error)
    else:
        messages.success(request, gettext('Partiet er startet. Aktiv fase og frist vises nedenfor.'))
    return redirect("party_lobby", party_id=party_id)


@login_required
@require_POST
def party_cancel(request, party_id):
    party = get_object_or_404(Party, pk=party_id, is_test=False)
    if party.owner_id != request.user.pk:
        return HttpResponseForbidden(gettext('Bare arrangøren kan avlyse partiet.'))
    if request.POST.get("confirm") != "yes":
        messages.error(request, gettext('Bekreft at partiet skal avlyses.'))
        return redirect("party_lobby", party_id=party_id)
    try:
        party_service.cancel_party(party_id, request.user)
    except (ValueError, IntegrityError, OperationalError) as error:
        _action_error(request, error)
    else:
        messages.info(request, gettext('Partiet er avlyst. Deltakere og låste kartdata er bevart.'))
    return redirect("party_lobby", party_id=party_id)


@login_required
@require_POST
def party_adapt(request, party_id):
    from django.core import signing
    party = get_object_or_404(Party.objects.select_related("owner"), pk=party_id, is_test=False)
    if party.owner_id != request.user.pk:
        return HttpResponseForbidden(gettext('Bare arrangøren kan tilpasse oppsettet.'))
    if request.POST.get("action") == "confirm":
        if request.POST.get("confirm") != "yes":
            messages.error(request, gettext('Bekreft endringen av startoppsett før du godtar den.'))
            return redirect("party_lobby", party_id=party_id)
        try:
            payload = signing.loads(request.POST.get("adapt_token", ""), salt="party-setup-preview", max_age=3600)
            if payload["party"] != str(party.pk) or payload["owner"] != request.user.pk:
                raise ValueError(gettext('Forhåndsvisningen tilhører et annet parti eller en annen arrangør.'))
            party_service.adapt_party(party.pk, request.user, payload["setup"],
                                     party_revision=payload["party_revision"], setup_revision=payload["setup_revision"])
        except (signing.BadSignature, ValueError, KeyError, StartSetup.DoesNotExist, IntegrityError, OperationalError) as error:
            _action_error(request, ValueError(gettext('Forhåndsvisningen er utløpt eller ugyldig. Prøv på nytt.')) if isinstance(error, signing.BadSignature) else error)
        else:
            messages.success(request, gettext('Startoppsettet er tilpasset etter bekreftet forhåndsvisning. Eksisterende spillerplasser og kart er bevart.'))
        return redirect("party_lobby", party_id=party_id)
    form = _adapt_form(party, request.POST)
    context = _lobby_context(request, party)
    context["adapt_form"] = form
    if form.is_valid():
        setup = form.cleaned_data["setup"]
        try:
            details = party_service.adaptation_details(party, setup)
        except ValueError as error:
            form.add_error("setup", str(error))
        else:
            context["adapt_preview"] = True
            context["adapt_summary"] = details
            context["preview"] = map_preview_or_pending(request, party.map_snapshot, party.geometry_snapshot, details["data"])
            context["adapt_token"] = signing.dumps({"party": str(party.pk), "owner": request.user.pk,
                "party_revision": party.admission_revision, "setup": str(setup.pk), "setup_revision": setup.revision}, salt="party-setup-preview")
    return render(request, "home/party_lobby.html", context, status=200 if context.get("adapt_preview") else 400)


@login_required
@require_POST
def party_start_units(request, party_id):
    party = get_object_or_404(Party, pk=party_id, is_test=False)
    participant = party.participants.filter(user=request.user).first()
    if not participant:
        return HttpResponseForbidden(gettext('Du må være deltaker for å velge startenheter.'))
    units = []
    try:
        for key, value in request.POST.items():
            if key.startswith("start_unit_") and value:
                kind, region = value.split(":", 1)
                units.append({"type": kind, "region": region, "nation": participant.nation})
        party_service.submit_start_units(party_id, request.user, participant.nation, units)
    except PermissionError as error:
        return HttpResponseForbidden(str(error))
    except (ValueError, IntegrityError, OperationalError) as error:
        _action_error(request, error)
    else:
        messages.success(request, gettext('Startenhetene er lagret. Du kan endre valget fram til fasefristen.'))
    return redirect("party_lobby", party_id=party_id)


@login_required
@require_POST
def party_game_master(request, party_id, action):
    """The game master's three tools (home/game_master.py)."""
    from . import game_master
    get_object_or_404(Party, pk=party_id, is_test=False)
    expected = request.POST.get("phase_key", "")
    try:
        if action == "extend":
            game_master.extend_deadline(party_id, request.user, amount=request.POST.get("amount"),
                                        unit=request.POST.get("unit"), expected_phase=expected)
            done = gettext('Fristen er forlenget. Alle i partiet har fått beskjed.')
        elif action in {"advance", "remove"}:
            if request.POST.get("confirm") != "yes":
                raise ValueError(gettext('Bekreft handlingen med avkrysningen.'))
            if action == "advance":
                from .battles import pending
                if pending(game_master.end_phase_now(party_id, request.user, expected_phase=expected)):
                    messages.success(request, gettext('Ordrene er låst. Nå kan du avgjøre slagene.'))
                    return redirect("party_play", party_id=party_id)
                done = gettext('Fasen er behandlet. Alle i partiet har fått beskjed.')
            else:
                game_master.remove_player(party_id, request.user, participant_id=request.POST.get("participant"),
                                          reason=request.POST.get("reason"), expected_phase=expected)
                done = gettext('Spilleren er tatt ut av partiet. Alle i partiet har fått beskjed.')
        else:
            return HttpResponseForbidden(gettext('Ukjent handling for spilleder.'))
    except PermissionError as error:
        return HttpResponseForbidden(str(error))
    except (ValueError, IntegrityError, OperationalError, OSError) as error:
        _action_error(request, error)
    else:
        messages.success(request, done)
    return redirect(reverse("party_lobby", kwargs={"party_id": party_id}) + "?info=1#game-master-tools")


@login_required
@require_POST
def party_surrender(request, party_id):
    get_object_or_404(Party, pk=party_id, is_test=False)
    if request.POST.get("confirm") != "yes":
        messages.error(request, gettext('Bekreft uttrykkelig at du overgir deg.'))
        return redirect("party_lobby", party_id=party_id)
    try:
        party_service.surrender_party(party_id, request.user)
    except PermissionError as error:
        return HttpResponseForbidden(str(error))
    except (ValueError, IntegrityError, OperationalError) as error:
        _action_error(request, error)
    return redirect("party_lobby", party_id=party_id)
