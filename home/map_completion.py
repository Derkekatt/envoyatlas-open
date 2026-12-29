"""Finish map drafts using the existing geometry and movement graph."""
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy
import hashlib
import json

from django.db import transaction, OperationalError
from django.db.models import F
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from .compression import compressed_page
from .map_symbols import geometry_analysis, render_geometry
from .models import MapTemplate, MapVersion


def map_fingerprint(data, geometry, name):
    value = [data, geometry, name]
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def completion_state(board, *, geometry=None):
    latest = board.approved_versions.first()
    if latest is None:
        return {"current": False, "version": None, "latest_version": None, "setup_url": ""}
    geometry = render_geometry(board) if geometry is None else geometry
    current = latest.fingerprint == map_fingerprint(board.map_data, geometry, board.name)
    return {"current": current, "version": latest.version if current else None,
            "latest_version": latest.version, "setup_url": reverse("setup_create") + f"?map={board.id}&version={latest.version}"}


def completion_payload(board, prepared, geometry, analysis):
    from .connections import map_connection_context
    from .connection_views import graph_is_saved
    data = prepared["map_data"]
    graph = map_connection_context(data, geometry, analysis=analysis) if analysis is not None else {
        "regions": [], "connections": [], "geographic_neighbors": {}, "locations": [], "overrides": [],
        "conflicts": [], "warnings": [], "export_ready": False}
    graph["saved"] = graph_is_saved(board.map_data, graph)
    graph["export_ready"] = bool(prepared["report"]["valid"] and graph["saved"])
    graph["export_errors"] = [item["message"] for item in prepared["report"]["errors"]]
    graph["export_url"] = reverse("godip_export", kwargs={"map_id": board.id})
    return {"revision": board.map_data.get("version", 1), "report": prepared["report"],
            "coast_proposals": prepared.get("coast_proposals", []), "completion": completion_state(board, geometry=geometry),
            "graph": graph, "regions": deepcopy(board.map_data.get("regions", []))}


@require_GET
@compressed_page
def map_validation(request, map_id):
    from .map_validation import prepare_completion
    board = get_object_or_404(MapTemplate, id=map_id)
    geometry = render_geometry(board)
    from .map_validation import CHECK_ERRORS
    try:
        analysis = geometry_analysis(geometry)
    except CHECK_ERRORS:
        analysis = None
    prepared = prepare_completion(board.map_data, geometry, analysis=analysis)
    return JsonResponse(completion_payload(board, prepared, geometry, analysis))


class MapCompletionError(ValueError):
    def __init__(self, message, *, status=400, result=None):
        super().__init__(message)
        self.status = status
        self.result = result or {}


def complete_map(map_id, revision, *, fingerprint=None):
    """Shared atomic approval for the editor and the setup creation form.

    Views enforce ownership; a preview fingerprint additionally protects the
    setup confirmation from changes made since its displayed coast proposals.
    """
    from .map_validation import prepare_completion
    from .godip_export import export_map
    with transaction.atomic():
        # Obtain a real write lock before reads on SQLite as well.
        MapTemplate.objects.filter(id=map_id).update(map_data=F("map_data"))
        board = get_object_or_404(MapTemplate.objects.select_for_update(), id=map_id)
        current_revision = board.map_data.get("version", 1)
        if type(revision) is not int or revision != current_revision:
            raise MapCompletionError(gettext('Kartet er endret i en annen fane. Lagre og kontroller den nyere versjonen før fullføring.'), status=409)
        geometry = render_geometry(board)
        if fingerprint is not None and fingerprint != map_fingerprint(board.map_data, geometry, board.name):
            raise MapCompletionError(gettext('Kartet er endret siden forhåndskontrollen. Se de oppdaterte forslagene før du bekrefter igjen.'), status=409)
        from .map_validation import CHECK_ERRORS
        try:
            analysis = geometry_analysis(geometry)
        except CHECK_ERRORS:
            analysis = None
        prepared = prepare_completion(board.map_data, geometry, analysis=analysis)
        if not prepared["report"]["valid"]:
            raise MapCompletionError(gettext('Kartet har blokkerende feil. Rett de markerte problemene og prøv igjen.'),
                result=completion_payload(board, prepared, geometry, analysis))
        data = prepared["map_data"]
        latest = board.approved_versions.first()
        # A derived graph/coast change also creates a new map revision.
        if data != board.map_data:
            data["version"] = current_revision + 1
        approved_fingerprint = map_fingerprint(data, geometry, board.name)
        existing = board.approved_versions.filter(version=data["version"]).first()
        if existing and existing.fingerprint != approved_fingerprint:
            data["version"] = max(data["version"], latest.version) + 1
            approved_fingerprint = map_fingerprint(data, geometry, board.name)
            existing = None
        rules = export_map(data)
        if data != board.map_data:
            board.map_data = deepcopy(data)
            board.save(update_fields=["map_data", "updated_at"])
        if existing is None:
            MapVersion.objects.create(map_template=board, version=data["version"], name=board.name,
                map_data=deepcopy(data), map_rules=deepcopy(rules), geometry_data=deepcopy(geometry),
                fingerprint=approved_fingerprint, validation=deepcopy(prepared["report"]))
        return board, prepared, geometry, analysis


@require_POST
def map_complete(request, map_id):
    try:
        payload = json.loads(request.body)
        if not isinstance(payload, dict):
            raise ValueError(gettext('Fullføring krever kartets gjeldende versjon.'))
        board, prepared, geometry, analysis = complete_map(map_id, payload.get("revision"))
        result = completion_payload(board, prepared, geometry, analysis)
        result["completed"] = True
        return JsonResponse(result)
    except MapCompletionError as error:
        return JsonResponse(dict(error.result, error=str(error)), status=error.status)
    except (ValueError, TypeError, KeyError) as error:
        return JsonResponse({"error": str(error)}, status=400)
    except OperationalError:
        return JsonResponse({"error": gettext('Kartet lagres i en annen fane. Utkastet er beholdt; prøv igjen.')}, status=409)
