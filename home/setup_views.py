"""Owned setup drafts with frozen map snapshots and optimistic save locking."""
from django.utils.translation import gettext, gettext_lazy
from base64 import b64encode
from copy import deepcopy
import json
import uuid

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import OperationalError, transaction
from django.db.models import F
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST
from django.views.decorators.cache import never_cache

from .map_access import available_maps, can_edit_map, published_map_view
from .coast_names import coast_display_context
from .heavy_maps import heavy_map
from .map_completion import MapCompletionError, complete_map, map_fingerprint
from .map_snapshots import snapshot_map
from .map_symbols import geometry_analysis, render_geometry, svg_region_context, symbol_context, unique_border_path
from .models import MapTemplate, MapVersion, Party, PartyDraft, StartSetup
from .catalog import available_setups, catalog_context, copy_attribution, published_setup
from .access import check_new_content, limits_new_content, login_for_action
from .compression import compressed_page
from .setup_service import empty_setup, export_setup, publication_issues, setup_counts, setup_issues, suggested_start_units_mode, validate_setup


def _safe_next(request):
    target = request.POST.get("next", request.GET.get("next", ""))
    if target and url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()},
                                                 require_https=request.is_secure()):
        return target
    return ""


def setup_map_context(setup):
    """Shared preview context; decoding reuses the existing immutable cache."""
    geometry = setup.map_geometry
    # A huge map is built by one thread at a time (home/heavy_maps.py).
    with heavy_map(geometry):
        return _setup_map_context(setup, geometry)


def _setup_map_context(setup, geometry):
    analysis = geometry_analysis(geometry)
    regions = setup.map_rules.get("regions", [])
    svg_regions = svg_region_context(geometry, regions, analysis=analysis)
    symbols = symbol_context(geometry, regions, analysis=analysis)
    for region in svg_regions:
        region.update(symbols.get(region["id"], {}))
    coasts = coast_display_context(setup.map_rules, geometry)
    from .map_display_layout import symbol_sizes
    from .map_layout import unit_anchor_context
    for region in svg_regions:
        region["coast_labels"] = [{"code": code, **item} for code, item in coasts.get(region["id"], {}).items()]
    return {"svg_regions": svg_regions, "coast_display": coasts, "unit_anchors": unit_anchor_context(setup.map_rules, geometry, analysis=analysis, coast_display=coasts), "geometry_width": geometry["width"],
            "geometry_height": geometry["height"], "border_path": unique_border_path(geometry, analysis=analysis),
            "symbol_sizes": symbol_sizes(analysis, regions)}


@never_cache
@login_required
@compressed_page
@require_GET
def setup_list(request):
    context = catalog_context(request, "setup")
    context.update(setups=context["catalog_items"], next_url=_safe_next(request))
    return render(request, "home/setup_list.html", context)


def setup_map_preflight(request, board):
    """Preview the same safe coast proposals used by Fullfør kart, read-only."""
    from .map_validation import CHECK_ERRORS, prepare_completion
    geometry = render_geometry(board)
    try:
        analysis = geometry_analysis(geometry)
    except CHECK_ERRORS:
        analysis = None
    prepared = prepare_completion(board.map_data, geometry, analysis=analysis)
    names = {region["id"]: region.get("name") or region["id"] for region in board.map_data.get("regions", [])}
    for severity in ("errors", "warnings"):
        for issue in prepared["report"][severity]:
            issue["region_names"] = [names.get(region_id, region_id) for region_id in issue.get("region_ids", [])]
    for proposal in prepared["coast_proposals"]:
        proposal["region_name"] = names.get(proposal["region_id"], proposal["region_id"])
        for component in proposal["components"]:
            component["sea_names"] = [names.get(region_id, region_id) for region_id in component["sea_ids"]] + [
                gettext('vannet i %(name)s') % {"name": names.get(region_id, region_id)} for region_id in component["water_ids"]]
    data = prepared["map_data"]
    return {"map_id": str(board.id), "name": board.name, "revision": board.map_data.get("version", 1),
            "fingerprint": map_fingerprint(board.map_data, geometry, board.name),
            "report": prepared["report"], "coast_proposals": prepared["coast_proposals"],
            "can_complete": can_edit_map(request, board),
            "editor_url": reverse("map_editor", kwargs={"map_id": board.id}),
            "army_count": sum("army" in edge.get("modes", []) for edge in data.get("connections", [])),
            "fleet_count": sum("fleet" in edge.get("modes", []) for edge in data.get("connections", [])),
            "geographic_count": sum(len(items) for items in data.get("geographic_neighbors", {}).values()) // 2}


def new_setup_name(user, map_name):
    """The map's name, or «‹name› 2», 3 … when the user already has a setup with that name."""
    base = " ".join(str(map_name or "").split())[:94] or gettext('Startoppsett')
    taken = set(StartSetup.objects.filter(owner=user, name__startswith=base).values_list("name", flat=True))
    number = 1
    while (base if number == 1 else f"{base} {number}") in taken:
        number += 1
    return base if number == 1 else f"{base} {number}"


@login_required
@compressed_page
def setup_create(request):
    maps = available_maps(request).prefetch_related("approved_versions")
    next_url = _safe_next(request)
    saved = request.session.get("setup_create_picker", {})
    if saved.get("next", "") != next_url:
        saved = {}
    values = request.POST if request.method == "POST" else request.GET
    selected_map = (values.get("choose_map") or values.get("map_choice") or values.get("map_id")
                    or values.get("map") or saved.get("map", ""))
    # A remembered version belongs to its remembered map. Following another
    # map's "create setup" link must not request that old version on the newly
    # selected map, or bypass its draft preflight with an unrelated version.
    saved_version = saved.get("version", "") if selected_map == saved.get("map") else ""
    selected_version = values.get("map_version", values.get("version", saved_version))
    form_name = values.get("name", saved.get("name", ""))[:100]
    if values.get("choose_map") or (values.get("map_choice") and values.get("map_choice") != values.get("map_id")):
        selected_version = ""
    if ":" in selected_map:
        selected_map, selected_version = selected_map.rsplit(":", 1)
    try:
        board = maps.filter(pk=uuid.UUID(selected_map)).first() if selected_map else None
    except (ValueError, TypeError, AttributeError):
        board = None
    if board:
        published_map_view(request, board)
        board.completed_versions = ([] if getattr(board, "_catalog_publication", False) else list(board.approved_versions.all()))
        if getattr(board, "_catalog_publication", False) and board.published_data.get("completed"):
            from types import SimpleNamespace
            board.completed_versions = [SimpleNamespace(name=board.name, version=board.map_data["version"], map_rules=board.map_data)]
        if not selected_version and board.completed_versions:
            selected_version = str(board.completed_versions[0].version)
    needs_preflight = bool(board and not board.completed_versions and not selected_version)
    # Confirmation revalidates inside complete_map; don't compute twice on it.
    preflight = (setup_map_preflight(request, board) if needs_preflight and
                 not (request.method == "POST" and request.POST.get("action") == "complete") else None)
    if request.method == "POST":
        try:
            map_id = uuid.UUID(selected_map)
        except (ValueError, TypeError, AttributeError):
            return JsonResponse({"error": gettext('Velg et gyldig kart.')}, status=400)
        map_template = published_map_view(request, get_object_or_404(maps, id=map_id))
        name = form_name.strip()
        action = "select" if request.POST.get("choose_map") else request.POST.get("action")
        if action in {"select", "preview"}:
            request.session["setup_create_picker"] = {"map": selected_map, "version": str(selected_version),
                                                       "name": form_name, "next": next_url}
            if not preflight:
                messages.info(request, gettext('Den ferdige kartversjonen kan brukes. Velg navn og opprett utkast når du er klar.'))
        elif len(name) > 100:
            messages.error(request, gettext('Skriv et oppsettnavn mellom 1 og 100 tegn.'))
        else:
            # The name is optional (14 December 2026): without one the setup
            # gets the map's name and can be renamed in the setup editor.
            name = name or new_setup_name(request.user, map_template.name)
            try:
                check_new_content(request.user)
                version = int(selected_version) if selected_version else None
                if request.POST.get("action") == "complete" and request.POST.get("preview_map") != str(map_template.id):
                    raise ValueError(gettext('Du har valgt et annet kart. Kontroller det valgte kartet før du bekrefter.'))
                if needs_preflight and request.POST.get("action") == "complete":
                    if not can_edit_map(request, map_template):
                        raise ValueError(gettext('Bare kartets eier kan godkjenne dette utkastet. Lag en egen kopi i kartverkstedet.'))
                    if request.POST.get("preview_map") != str(map_template.id) or not request.POST.get("map_fingerprint"):
                        raise ValueError(gettext('Se kartkontrollen nedenfor og bekreft forslagene før kartet fullføres.'))
                    try:
                        revision = int(request.POST.get("map_revision", ""))
                    except ValueError:
                        raise ValueError(gettext('Kartkontrollen mangler gyldig versjon. Kontroller kartet på nytt før du bekrefter.')) from None
                    with transaction.atomic():
                        approved_board, _, _, _ = complete_map(map_template.id, revision,
                            fingerprint=request.POST["map_fingerprint"])
                        snapshot = snapshot_map(approved_board, version=approved_board.map_data["version"])
                        setup = StartSetup.objects.create(owner=request.user, map_template=approved_board,
                            name=name, setup_data=empty_setup(), **snapshot)
                else:
                    if preflight and (preflight["coast_proposals"] or not preflight["report"]["valid"]):
                        raise ValueError(gettext('Kartet må fullføres før du lager startoppsett. Se kontrollen nedenfor og bekreft kystforslagene når feilene er avklart.'))
                    # Preserve existing validated legacy maps without approval.
                    # A published map is used directly: the setup stores its own
                    # frozen copy of the published version, so no private map
                    # copy is added to the creator's map list.
                    snapshot = snapshot_map(map_template, version=version)
                    setup = StartSetup.objects.create(owner=request.user, map_template=map_template,
                        name=name, setup_data=empty_setup(),
                        attribution=(copy_attribution(map_template) if map_template.owner_id not in {None, request.user.id} else {}),
                        **snapshot)
            except ValueError as error:
                messages.error(request, str(error))
                if needs_preflight and (preflight is None or isinstance(error, MapCompletionError)):
                    map_template.refresh_from_db()
                    preflight = setup_map_preflight(request, map_template)
            except OperationalError:
                messages.error(request, gettext('Kartet lagres i en annen fane. Navnet er beholdt; kontroller og prøv igjen.'))
            else:
                request.session.pop("setup_create_picker", None)
                target = reverse("setup_editor", kwargs={"setup_id": setup.id})
                next_url = _safe_next(request)
                if next_url:
                    from urllib.parse import urlencode
                    target += "?" + urlencode({"next": next_url})
                return redirect(target)
    if needs_preflight and preflight is None:
        preflight = setup_map_preflight(request, board)
    context = catalog_context(request, "map", selector={"field_name": "map_choice", "selected_id": selected_map,
        "action_label": gettext('Velg kart'), "action_url": request.get_full_path()})
    context.update(selected_board=board, selected_map=selected_map, selected_version=str(selected_version),
        next_url=next_url, form_name=form_name, map_preflight=preflight, catalog_picker=True,
        catalog_choose_name="choose_map", catalog_input_name="map_choice", catalog_selected_id=selected_map,
        catalog_card_action_label=gettext('Velg kart'))
    return render(request, "home/setup_create.html", context)


@compressed_page
@login_required
@require_GET
def setup_editor(request, setup_id):
    setup = get_object_or_404(StartSetup.objects.select_related("map_template"), id=setup_id, owner=request.user,
                             is_builtin=False, archived_at__isnull=True)
    context = setup_map_context(setup)
    mode = suggested_start_units_mode(setup.setup_data)
    # Compare with the version this user may see: their own draft, or the
    # source's current publication. Another creator's private draft stays hidden.
    from .map_access import can_read_map
    board = setup.map_template
    source_changed = False
    if can_read_map(request, board):
        board = published_map_view(request, board)
        source_changed = board.map_data.get("version") != setup.map_rules.get("version")
    context.update(setup=setup, setup_data=setup.setup_data, map_rules=setup.map_rules,
                   counts=setup_counts(setup.setup_data), issues=setup_issues(setup.setup_data, setup.map_rules, require_units=mode != "players"),
                   export_issues=setup_issues(setup.setup_data, setup.map_rules), start_units_mode=mode,
                   next_url=_safe_next(request), source_changed=source_changed)
    return render(request, "home/setup_editor.html", context)


@never_cache
@login_required
def setup_rebase(request, setup_id):
    """«Bytt kartversjon»: carry the setup to a corrected map (home/setup_rebase.py)."""
    from .setup_rebase import candidate_versions, carry_setup, parse_choice, referenced_share, target_snapshot
    setup = get_object_or_404(StartSetup.objects.select_related("map_template"), id=setup_id, owner=request.user,
                              is_builtin=False, archived_at__isnull=True)
    values = request.POST if request.method == "POST" else request.GET
    choice_key = str(values.get("version", ""))[:100]
    here = reverse("setup_rebase", kwargs={"setup_id": setup.id})
    preview = None
    if choice_key:
        try:
            board, snapshot = target_snapshot(request, setup, parse_choice(choice_key))
            carried, report = carry_setup(setup.setup_data, setup.map_rules, snapshot["map_rules"])
        except (ValueError, TypeError, KeyError) as error:
            messages.error(request, str(error))
            return redirect(here)
        if request.method == "POST":
            if request.POST.get("confirm") != "yes":
                messages.error(request, gettext('Se gjennom hva som endres, og bekreft før du bytter kartversjon.'))
                return redirect(f"{here}?version={choice_key}")
            fields = {"map_template_id": board.pk, "map_name": snapshot["map_name"], "map_rules": snapshot["map_rules"],
                      "map_geometry": snapshot["map_geometry"], "setup_data": carried,
                      "revision": F("revision") + 1, "updated_at": timezone.now()}
            if not setup.attribution and board.owner_id not in {None, request.user.id}:
                fields["attribution"] = copy_attribution(board)
            try:
                revision = int(request.POST.get("revision", ""))
            except ValueError:
                revision = -1
            with transaction.atomic():
                updated = StartSetup.objects.filter(id=setup.id, owner=request.user, is_builtin=False,
                                                    revision=revision).update(**fields)
            if not updated:
                messages.error(request, gettext('Oppsettet er endret i en annen fane. Se gjennom endringene på nytt før du bekrefter.'))
                return redirect(f"{here}?version={choice_key}")
            message = gettext('Startoppsettet bruker nå «%(map)s», versjon %(version)s. Partier som allerede er opprettet, beholder sin egen kartversjon.') % {
                "map": snapshot["map_name"], "version": snapshot["map_rules"].get("version", 1)}
            if setup.is_shared:
                message += " " + gettext('Publiser oppsettet på nytt for at andre skal få den nye kartversjonen.')
            messages.success(request, message)
            return redirect("setup_editor", setup_id=setup.id)
        preview = {"key": choice_key, "map_name": snapshot["map_name"], "version": snapshot["map_rules"].get("version", 1),
                   "dropped": [item for item in report if not item.get("changed")],
                   "changed": [item for item in report if item.get("changed")],
                   "kept": {field: len(carried[field]) for field in ("territories", "supply_centers", "homes", "units")},
                   "unfamiliar": referenced_share(setup.setup_data, snapshot["map_rules"]) < .5}
    return render(request, "home/setup_rebase.html", {
        "setup": setup, "candidates": candidate_versions(request, setup), "preview": preview, "selected": choice_key})


@login_required
@require_POST
def setup_save(request, setup_id):
    try:
        body = json.loads(request.body)
        if not isinstance(body, dict):
            raise ValueError(gettext('Forventet oppsettdata.'))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse({"error": gettext('Ugyldig oppsettdata.')}, status=400)
    try:
        return _save_setup(request, setup_id, body)
    except OperationalError:
        return JsonResponse({"error": gettext('Endringen kunne ikke lagres akkurat nå. Arbeidet ditt er bevart i denne fanen; prøv å lagre igjen.')}, status=409)


def _save_setup(request, setup_id, body):
    with transaction.atomic():
        setup = get_object_or_404(StartSetup.objects.select_for_update(), id=setup_id, owner=request.user,
                                 is_builtin=False, archived_at__isnull=True)
        if type(body.get("revision")) is not int or body["revision"] != setup.revision:
            return JsonResponse({"error": gettext('Oppsettet er endret i en annen fane. Last siden på nytt før du lagrer.')}, status=409)
        name = body.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            return JsonResponse({"error": gettext('Oppsettnavnet må ha mellom 1 og 100 tegn.')}, status=400)
        try:
            data = validate_setup(body.get("setup_data"), setup.map_rules)
        except (ValueError, TypeError, KeyError) as error:
            return JsonResponse({"error": str(error)}, status=400)
        old_ids = {nation["id"] for nation in setup.setup_data.get("nations", [])}
        new_ids = {nation["id"] for nation in data["nations"]}
        removed = old_ids - new_ids
        confirmations = body.get("confirm_removed_nations", [])
        if not isinstance(confirmations, list) or not removed.issubset(set(str(item) for item in confirmations)):
            counts = setup_counts(setup.setup_data)
            return JsonResponse({"error": gettext('Bekreft hvilke land som skal fjernes og hvordan tilordningene tømmes.'),
                                 "removed_nations": [{"id": item, "counts": counts[item]} for item in sorted(removed)]}, status=400)
        if setup.name != name.strip() or setup.setup_data != data:
            updated = StartSetup.objects.filter(id=setup.id, owner=request.user, revision=body["revision"]).update(
                name=name.strip(), setup_data=data, revision=F("revision") + 1, updated_at=timezone.now())
            if not updated:
                return JsonResponse({"error": gettext('Oppsettet ble nettopp endret i en annen fane. Last siden på nytt før du lagrer.')}, status=409)
            setup.name, setup.setup_data = name.strip(), data
            setup.revision += 1
        mode = suggested_start_units_mode(data)
        return JsonResponse({"revision": setup.revision, "setup_data": data,
                             "counts": setup_counts(data), "issues": setup_issues(data, setup.map_rules, require_units=mode != "players"),
                             "export_issues": setup_issues(data, setup.map_rules), "start_units_mode": mode})


@login_for_action(lambda request, setup_id: reverse("catalog_detail", kwargs={"kind": "setup", "target_id": setup_id}))
@require_POST
@limits_new_content("setup_list")
def setup_copy(request, setup_id):
    source = get_object_or_404(available_setups(request.user), id=setup_id)
    copy = copy_setup_for_user(request.user, source)
    target = reverse("setup_editor", kwargs={"setup_id": copy.id})
    next_url = _safe_next(request)
    if next_url:
        from urllib.parse import urlencode
        target += "?" + urlencode({"next": next_url})
    return redirect(target)


def copy_setup_for_user(user, source):
    """An explicit Copy makes one editable setup, never an extra map copy."""
    own = source.owner_id == user.id and not source.is_builtin
    data = ({"name": source.name, "description": source.description, "map_name": source.map_name,
        "map_rules": source.map_rules, "map_geometry": source.map_geometry, "setup_data": source.setup_data}
        if own else published_setup(source))
    with transaction.atomic():
        # The setup carries its own frozen map rules and geometry. The source
        # map is only a reference; it is not copied into the user's map list
        # and its private newer drafts are never read through this setup.
        board = source.map_template
        rules, geometry = deepcopy(data["map_rules"]), deepcopy(data["map_geometry"])
        copy = StartSetup.objects.create(owner=user, map_template=board,
            name=(data["name"][:94] + gettext(' – kopi'))[:100], description=data.get("description", ""), map_name=data["map_name"],
            map_rules=rules, map_geometry=geometry, setup_data=deepcopy(data["setup_data"]),
            attribution=copy_attribution(source))
    return copy


@login_required
@require_GET
def setup_export(request, setup_id):
    setup = get_object_or_404(StartSetup, id=setup_id, owner=request.user, is_builtin=False, archived_at__isnull=True)
    try:
        data = export_setup(setup)
    except ValueError as error:
        return JsonResponse({"error": str(error)}, status=409)
    response = HttpResponse(json.dumps(data, ensure_ascii=False, indent=2), content_type='application/json; charset=utf-8')
    response["Content-Disposition"] = ('attachment; filename="setup-%(id)s-r%(revision)s.json"' % {'id': setup.id, 'revision': setup.revision})
    return response


def _setup_for_export(request, setup_id):
    """An own setup, what it still lacks, its layout, and the drawing a huge map waits for."""
    from .stored_layout import LayoutPending, static_layout
    setup = get_object_or_404(StartSetup, id=setup_id, owner=request.user, is_builtin=False, archived_at__isnull=True)
    issues, layout, pending = publication_issues(setup.setup_data, setup.map_rules), None, None
    if not issues:
        try:
            layout = static_layout(setup.map_rules, setup.map_geometry)
        except LayoutPending as error:
            pending = error
    return setup, issues, layout, pending


def _export_page(request, setup_id, make, **texts):
    """The map as it looks in another program, the download and what to do with it.

    ``make(setup, layout)`` returns the picture (SVG) and the facts about the map there.
    """
    from .stored_layout_queue import pending_info
    setup, issues, layout, pending = _setup_for_export(request, setup_id)
    context = {"setup": setup, "issues": issues, "map_pending": pending_info(request, pending) if pending else None, **texts}
    if layout is not None:
        picture, facts = make(setup, layout)
        context.update(facts, picture="data:image/svg+xml;base64," + b64encode(picture.encode()).decode())
    return render(request, "home/setup_game_export.html", context)


def _export_download(request, setup_id, page, make_zip, zip_name):
    """The ZIP. When it cannot be made yet, the page says why."""
    setup, _, layout, _ = _setup_for_export(request, setup_id)
    if layout is None:
        return redirect(page, setup_id=setup.id)
    data = make_zip(setup.name, setup.map_rules, setup.setup_data, layout, setup.map_geometry,
                    creator=(setup.attribution or {}).get("creator", ""))
    response = HttpResponse(data, content_type="application/zip")
    response["Content-Disposition"] = f'attachment; filename="{zip_name(setup.name)}"'
    return response


@never_cache
@login_required
@compressed_page
@require_GET
def setup_5d(request, setup_id):
    """«Bruk i 5D Diplomacy»."""
    from . import export_5d

    def make(setup, layout):
        board = export_5d.game_board(setup.name, setup.map_rules, setup.setup_data, layout)
        _, overview = export_5d.game_pictures(board, layout, setup.map_geometry)
        return overview, {"steps": export_5d.steps(board), "notes": [*board.notes, *export_5d.general_notes()], "victory": board.victory,
                          "nation_count": len(board.nations), "region_count": len(board.provinces()), "unit_count": len(board.units),
                          "centre_count": sum(row["centre"] for row in board.regions)}

    return _export_page(
        request, setup_id, make, download_url=reverse("setup_5d_download", args=[setup_id]), project_url=export_5d.GAME_URL,
        title=gettext("Bruk kartet i 5D Diplomacy"),
        intro=gettext("5D Diplomacy With Multiverse Time Travel er et eget, gratis spill der enhetene også kan flytte til andre år og andre tidslinjer. Her laster du ned kartet ditt i formatet det spillet bruker. Spillet kjører på din egen maskin, ikke på EnvoyAtlas."),
        picture_text=gettext("Kartet med kodene områdene får i 5D Diplomacy"),
        caption=gettext("Slik blir kartet. Kodene er navnene på områdene i 5D Diplomacy, og bildet følger med i nedlastingen."),
        project_text=gettext("Åpne spillets side på GitHub"), made_by=gettext("5D Diplomacy er laget av andre enn EnvoyAtlas."))


@never_cache
@login_required
@require_GET
def setup_5d_download(request, setup_id):
    from .export_5d import game_zip, zip_name
    return _export_download(request, setup_id, "setup_5d", game_zip, zip_name)


@never_cache
@login_required
@compressed_page
@require_GET
def setup_diplomacygm(request, setup_id):
    """«Bruk i DiplomacyGM»."""
    from . import export_diplomacygm

    def make(setup, layout):
        board = export_diplomacygm.bot_map(setup.name, setup.map_rules, setup.setup_data, layout)
        return export_diplomacygm.preview(board, layout, setup.map_geometry), {
            "steps": export_diplomacygm.steps(board), "notes": [*board.notes, *export_diplomacygm.general_notes()], "victory": board.victory,
            "nation_count": len(board.nations), "region_count": len(board.regions), "unit_count": len(board.units) + len(board.commands),
            "centre_count": sum(row["centre"] for row in board.regions)}

    return _export_page(
        request, setup_id, make, download_url=reverse("setup_diplomacygm_download", args=[setup_id]), project_url=export_diplomacygm.BOT_URL,
        title=gettext("Bruk kartet i DiplomacyGM"),
        intro=gettext("DiplomacyGM er en gratis bot som styrer hele partier på en Discord-server. Her laster du ned kartet ditt i formatet boten bruker, det samme som i Imperial Diplomacy. Boten kjører hos den som driver den, ikke på EnvoyAtlas."),
        picture_text=gettext("Kartet slik det blir i DiplomacyGM"),
        caption=gettext("Slik tegner boten kartet. Der navnet ikke får plass, står koden på tre tegn. Spillerne kan alltid skrive koden i stedet for navnet."),
        project_text=gettext("Åpne botens side på GitHub"), made_by=gettext("DiplomacyGM er laget av andre enn EnvoyAtlas."))


@never_cache
@login_required
@require_GET
def setup_diplomacygm_download(request, setup_id):
    from .export_diplomacygm import bot_zip, zip_name
    return _export_download(request, setup_id, "setup_diplomacygm", bot_zip, zip_name)


@login_required
@require_POST
@transaction.atomic
def setup_share(request, setup_id):
    StartSetup.objects.filter(pk=setup_id).update(updated_at=F("updated_at"))
    setup = get_object_or_404(StartSetup, id=setup_id, owner=request.user, is_builtin=False, archived_at__isnull=True)
    sharing = request.POST.get("shared") == "yes"
    from .moderation_service import guard_publication
    try:
        guard_publication("setup", setup_id)
    except ValueError as error:
        messages.error(request, str(error))
        return redirect("setup_list")
    if sharing and request.POST.get("confirm_map_share") != "yes":
        messages.error(request, gettext('Bekreft at denne låste kartversjonens geometri, navn, terreng, SC og forbindelser deles sammen med startoppsettet. Kildekartet og originalbildet forblir private.'))
        return redirect("setup_list")
    if sharing:
        if publication_issues(setup.setup_data, setup.map_rules):
            # The detail page lists everything that is missing next to the button.
            messages.error(request, gettext('Startoppsettet er ikke ferdig ennå. Se listen over hva som mangler.'))
            return redirect(reverse("catalog_detail", kwargs={"kind": "setup", "target_id": setup.pk}) + f"#catalog-missing-{setup.pk}")
        setup.published_data = {"name": setup.name, "description": request.POST.get("description", setup.description).strip()[:2000],
            "map_name": setup.map_name, "map_rules": deepcopy(setup.map_rules), "map_geometry": deepcopy(setup.map_geometry),
            "setup_data": deepcopy(setup.setup_data), "revision": setup.revision, "published_at": timezone.now().isoformat()}
    else:
        setup.published_data = {}
    setup.is_shared = sharing
    setup.description = request.POST.get("description", setup.description).strip()[:2000]
    setup.save(update_fields=["is_shared", "description", "published_data", "updated_at"])
    messages.success(request, gettext('Startoppsettet og dets låste kartversjon er publisert. Kildekartet er ikke publisert. Senere redigeringer krever ny publisering.') if sharing else gettext('Startoppsettet er avpublisert. Kopier og eksisterende partier er uendret.'))
    return redirect("setup_list")


def setup_in_use(setup):
    """A game or a game draft was made with this setup: it is archived, never deleted."""
    return PartyDraft.objects.filter(setup=setup).exists() or Party.objects.filter(setup_rules__id=str(setup.pk)).exists()


@login_required
@require_POST
def setup_remove(request, setup_id):
    setup = get_object_or_404(StartSetup, id=setup_id, owner=request.user, is_builtin=False)
    if request.POST.get("confirm") != "yes":
        messages.error(request, gettext('Bekreft sletting eller arkivering av startoppsettet.'))
        return redirect(reverse("setup_list") + "?category=mine")
    if request.POST.get("action") == "delete" and not setup_in_use(setup):
        setup.delete()
        messages.success(request, gettext('Startoppsettet er slettet. Eksisterende låste partidatasett endres ikke.'))
    else:
        setup.archived_at, setup.is_shared, setup.published_data = timezone.now(), False, {}
        setup.save(update_fields=["archived_at", "is_shared", "published_data", "updated_at"])
        messages.success(request, gettext('Startoppsettet er arkivert og avpublisert. Partiutkast og partihistorikk beholder referansene og sine låste data.'))
    return redirect(reverse("setup_list") + "?category=mine")


@login_required
@require_POST
def setup_restore(request, setup_id):
    setup = get_object_or_404(StartSetup, id=setup_id, owner=request.user, is_builtin=False)
    setup.archived_at = None
    setup.save(update_fields=["archived_at", "updated_at"])
    messages.success(request, gettext('Startoppsettet er gjenopprettet som privat innhold.'))
    return redirect(reverse("setup_list") + "?category=mine")


@login_for_action(lambda request, setup_id: reverse("catalog_detail", kwargs={"kind": "setup", "target_id": setup_id}))
@require_POST
def setup_party(request, setup_id):
    setup = get_object_or_404(available_setups(request.user), id=setup_id)
    # Published and official setups are used directly. The party locks their
    # published snapshot when registration opens; no private copy is made.
    draft = PartyDraft.objects.create(owner=request.user, map_template=setup.map_template, setup=setup, step=3)
    return redirect("party_wizard", draft_id=draft.pk)
