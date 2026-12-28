"""Existing import/repair algorithms, isolated from web request execution."""
from copy import deepcopy
from types import SimpleNamespace

from django.db import transaction
from django.http import QueryDict
from django.utils import timezone, translation

from .map_job_models import MapJob
from .map_jobs import data_fingerprint, fail_job, source_fingerprint, _release_input
from .models import GeometryRepairDraft, MapImportDraft, MapTemplate


class StaleMapJob(ValueError):
    pass


def _post(values):
    post = QueryDict(mutable=True)
    for key, value in values.items():
        post.setlist(key, value)
    return post


def _read_image(image):
    from .image_import import MAX_IMAGE_BYTES
    with image.storage.open(image.name, "rb") as stream:
        return stream.read(MAX_IMAGE_BYTES + 1)


def _check_board(job, board):
    from .geometry_views import fingerprint
    if (not job.owner.is_active or board.archived_at is not None or board.is_builtin
            or (board.owner_id != job.owner_id and board.owner_id is not None)
            or fingerprint(board) != job.base_fingerprint):
        raise StaleMapJob


def _read_source(job):
    if job.source_draft_id is None:
        return None
    model = MapImportDraft if job.kind == "reanalyze" else GeometryRepairDraft
    source = model.objects.filter(pk=job.source_draft_id, map_template_id=job.map_template_id).first()
    if source is None or source_fingerprint(source) != job.source_fingerprint:
        raise StaleMapJob
    base = source.preview_data.get("base_fingerprint") if isinstance(source, MapImportDraft) else source.base_fingerprint
    if base and base != job.base_fingerprint:
        raise StaleMapJob
    return source


def _view_cache(preview):
    """Cache pure presentation values; translated explanations stay in views."""
    from .geometry_views import current_region_parts
    from .map_symbols import geometry_analysis, svg_region_context, symbol_context, unique_border_path
    from .unassigned_batch import candidate_targets
    data, geometry = preview["map_data"], preview["geometry_data"]
    analysis = geometry_analysis(geometry)
    symbols = symbol_context(geometry, data["regions"], analysis=analysis)
    regions = svg_region_context(geometry, data["regions"], analysis=analysis, open_sea_slots=False)
    for region in regions:
        region.update(symbols.get(region["id"], {}))
    preview["view_cache"] = {"signature": data_fingerprint([data, geometry]), "svg_regions": regions,
        "border_path": unique_border_path(geometry, analysis=analysis),
        "targets": candidate_targets(preview, analysis=analysis),
        "parts": current_region_parts(preview, analysis=analysis)}


def compute_job(job, board, source):
    """No open database transaction while OpenCV/GEOS is computing."""
    from .geometry_views import fingerprint, selection_state, prepare_geometry_update
    from .image_import import analyze_image
    from .geometry_repair import diagnose_and_repair
    from .map_symbols import json_copy, render_geometry
    params = deepcopy(job.parameters)
    if job.kind in {"import", "reanalyze"}:
        image = job.input_image if job.kind == "import" else source.source_image
        preview = analyze_image(_read_image(image), image.name, params.pop("threshold"), params.pop("minimum_area"), **params)
        preview["base_fingerprint"] = job.base_fingerprint
        return {"preview_data": preview, "input_name": image.name}
    post = _post(params.pop("post", {}))
    if job.kind == "repair":
        # Opening the same proposal reuses saved work, including all later edits.
        existing = next((draft for draft in GeometryRepairDraft.objects.filter(
            map_template=board, base_fingerprint=job.base_fingerprint).order_by("-created_at")
            if draft.preview_data.get("request_parameters") == params), None)
        if existing is not None:
            # Plain JSON: the codec copies a whole preview far faster than deepcopy.
            source_data = json_copy(existing.preview_data)
            source_data["selection"] = selection_state(board, source_data["current"], SimpleNamespace(POST=post), source_data.get("selection"))
            _view_cache(source_data["current"])
            return {"preview_data": source_data, "reuse_id": str(existing.pk), "reuse_fingerprint": source_fingerprint(existing)}
        image_bytes = _read_image(board.source_image) if board.source_image else None
        preview = diagnose_and_repair(board.map_data, render_geometry(board), image_bytes,
            params["threshold"], params["smoothing"], params["minimum_area"], compute_terrain=True)
        _view_cache(preview)
        return {"preview_data": {"initial": json_copy(preview), "current": preview, "operations": [],
            "request_parameters": params, "selection": selection_state(board, preview, SimpleNamespace(POST=post))}}
    if job.kind == "repair_update":
        data = prepare_geometry_update(board, source, post)
        _view_cache(data["current"])
        return {"preview_data": data}
    raise ValueError


def execute_claimed_job(job_id, token):
    """The child calls this while holding its own host lease lane."""
    from .geometry_views import fingerprint
    from .map_source_storage import lock_source_map
    from .resource_limits import media_owner
    try:
        job = MapJob.objects.select_related("owner", "map_template").get(pk=job_id, status="running", claim_token=token)
        board = job.map_template
        _check_board(job, board)
        source = _read_source(job)
        with translation.override("nb"), media_owner(job.owner_id):
            result = compute_job(job, board, source)
        # Acquire locks only to verify freshness and attach the finished draft.
        with transaction.atomic():
            lock_source_map(board.pk)
            current_job = MapJob.objects.select_for_update().get(pk=job.pk, status="running", claim_token=token)
            current_board = MapTemplate.objects.get(pk=board.pk)
            _check_board(current_job, current_board)
            current_source = _read_source(current_job)
            if job.kind == "import":
                draft = MapImportDraft.objects.create(map_template=current_board, preview_data=result["preview_data"], source_image=result["input_name"])
                kind = "import"
            elif job.kind == "reanalyze":
                MapImportDraft.objects.filter(pk=current_source.pk).update(preview_data=result["preview_data"])
                draft, kind = current_source, "import"
            elif job.kind == "repair_update":
                GeometryRepairDraft.objects.filter(pk=current_source.pk).update(preview_data=result["preview_data"])
                draft, kind = current_source, "geometry"
            elif result.get("reuse_id"):
                draft = GeometryRepairDraft.objects.filter(pk=result["reuse_id"], map_template=current_board).first()
                if draft is None or source_fingerprint(draft) != result["reuse_fingerprint"]:
                    raise StaleMapJob
                GeometryRepairDraft.objects.filter(pk=draft.pk).update(preview_data=result["preview_data"])
                kind = "geometry"
            else:
                draft = GeometryRepairDraft.objects.create(map_template=current_board, base_fingerprint=job.base_fingerprint,
                    preview_data=result["preview_data"])
                kind = "geometry"
            MapJob.objects.filter(pk=job.pk, status="running", claim_token=token).update(status="succeeded", result_kind=kind,
                result_id=draft.pk, finished_at=timezone.now())
            _release_input(current_job)
        return True
    except (StaleMapJob, MapJob.DoesNotExist, MapTemplate.DoesNotExist):
        fail_job(job_id, token, "stale")
    except Exception as error:
        # Never copy arbitrary backend exceptions, paths or submitted data into
        # status responses/logs. Existing domain errors can be recognised later.
        from .image_import import ImageImportError
        from .geometry_repair import GeometryRepairError
        code = "invalid" if isinstance(error, (ImageImportError, GeometryRepairError, ValueError, TypeError)) else "worker_error"
        fail_job(job_id, token, code)
    return False
