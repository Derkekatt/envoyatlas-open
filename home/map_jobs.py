"""Short queue transactions; CPU-heavy operations run only in the map worker."""
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
import json
from pathlib import PurePosixPath
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import F
from django.urls import reverse
from django.http import JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.utils.translation import gettext

from .map_job_models import MapJob, MapJobQueue
from .models import MapImportDraft, GeometryRepairDraft, MapTemplate
from .social_service import _retry_busy_write


ACTIVE = ("queued", "running")
KINDS = {"import", "reanalyze", "repair", "repair_update"}


def queued_response(request, job):
    url = reverse("map_job_status", kwargs={"map_id": job.map_template_id, "job_id": job.pk})
    if "application/json" in request.headers.get("Accept", "") or request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return JsonResponse({"job_url": url, "redirect_url": url}, status=202)
    return redirect(url)


def job_post(post):
    """Never persist CSRF/session tokens or unrelated submitted fields."""
    allowed = {"action", "assignments", "merges", "candidate_id", "candidate_ids", "source_id", "source_ids", "target_id", "terrain", "name",
        "name_resolution", "resolved_name", "sc_resolution", "coast_resolution", "part_index", "selection_mode",
        "selected_region_ids", "selected_part_id", "selected_candidate_ids", "multi_select", "draft_revision",
        "split_line", "split_name_1", "split_name_2"}
    return {key: post.getlist(key) for key in allowed if key in post}


def jobs_enabled():
    # Production settings enforce the queue. Reading the configured value also
    # preserves explicit isolated test/development overrides of DEBUG.
    return bool(getattr(settings, "MAP_JOBS_ENABLED", not settings.DEBUG))


def data_fingerprint(value):
    return sha256(json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def source_fingerprint(draft):
    return data_fingerprint([draft.preview_data, draft.source_image.name if isinstance(draft, MapImportDraft) else ""])


def _queue_lock():
    MapJobQueue.objects.get_or_create(pk=1)
    MapJobQueue.objects.filter(pk=1).update(revision=F("revision") + 1)


@_retry_busy_write
def enqueue_job(request, board, kind, parameters, *, source_draft=None, image_bytes=None, filename=""):
    from .geometry_views import fingerprint
    from .map_access import can_edit_map
    if kind not in KINDS or not request.user.is_authenticated or not request.user.is_active or not can_edit_map(request, board):
        raise ValidationError(gettext("Kartberegningen kunne ikke bestilles. Logg inn og prøv igjen."))
    if not isinstance(parameters, dict) or len(json.dumps(parameters)) > 128 * 1024:
        raise ValidationError(gettext("Velg færre områder om gangen og prøv igjen."))
    if image_bytes is not None and (not image_bytes or len(image_bytes) > 8 * 1024 * 1024):
        raise ValidationError(gettext("Bildet er for stort. Maksimal filstørrelse er 8 MB."))
    base = fingerprint(board)
    source = source_fingerprint(source_draft) if source_draft is not None else ""
    saved_name = ""
    field = MapJob._meta.get_field("input_image")
    try:
        with transaction.atomic():
            _queue_lock()
            existing = MapJob.objects.filter(map_template=board, status__in=ACTIVE).first()
            if existing:
                if (existing.owner_id == request.user.pk and existing.kind == kind and existing.parameters == parameters
                        and existing.base_fingerprint == base and existing.source_fingerprint == source and image_bytes is None):
                    return existing
                raise ValidationError(gettext("Dette kartet har allerede en beregning i kø eller under arbeid. Vent til den er ferdig, eller avbestill køjobben."))
            if MapJob.objects.filter(status="queued").count() >= getattr(settings, "MAP_JOB_MAX_WAITING", 8):
                raise ValidationError(gettext("Køen for kartberegninger er full. Arbeidet ditt er beholdt; prøv igjen om litt."))
            if MapJob.objects.filter(owner=request.user, status__in=ACTIVE).count() >= getattr(settings, "MAP_JOB_MAX_PER_USER", 2):
                raise ValidationError(gettext("Du har allerede to kartberegninger i kø eller under arbeid. Vent til én er ferdig."))
            job_id = uuid.uuid4()
            if image_bytes is not None:
                from .resource_limits import ensure_media_capacity, media_owner
                ensure_media_capacity(request.user, len(image_bytes))
                # Filename is descriptive input to the decoder only. Storage
                # paths are ours and never include the uploaded basename.
                suffix = PurePosixPath(filename.replace("\\", "/")).suffix.lower()
                if suffix not in {".png", ".jpg", ".jpeg"}:
                    raise ValidationError(gettext("Velg et PNG- eller JPG-bilde først."))
                with media_owner(request.user.pk):
                    saved_name = field.storage.save("map_job_inputs/" + job_id.hex + suffix, ContentFile(image_bytes))
            return MapJob.objects.create(id=job_id, owner=request.user, map_template=board, kind=kind,
                parameters=deepcopy(parameters), base_fingerprint=base,
                source_draft_id=source_draft.pk if source_draft else None, source_fingerprint=source,
                input_image=saved_name, expires_at=timezone.now() + timedelta(hours=getattr(settings, "MAP_JOB_TTL_HOURS", 24)))
    except Exception:
        if saved_name:
            field.storage.delete(saved_name)
        raise


def _release_input(job):
    if not job.input_image:
        return
    from .map_source_storage import remove_unused_source_after_commit
    storage, name = job.input_image.storage, job.input_image.name
    MapJob.objects.filter(pk=job.pk).update(input_image="")
    job.input_image = ""
    remove_unused_source_after_commit(storage, name)


def cancel_job(job, user):
    with transaction.atomic():
        changed = MapJob.objects.filter(pk=job.pk, owner=user, status="queued").update(
            status="cancelled", finished_at=timezone.now())
        if changed:
            _release_input(job)
    return bool(changed)


def result_url(job):
    if job.status != "succeeded" or job.result_id is None:
        return ""
    model = MapImportDraft if job.result_kind == "import" else GeometryRepairDraft
    if job.result_kind not in {"import", "geometry"} or not model.objects.filter(pk=job.result_id, map_template_id=job.map_template_id).exists():
        return ""
    return reverse("image_import_review" if job.result_kind == "import" else "geometry_review",
                   kwargs={"map_id": job.map_template_id, "draft_id": job.result_id})


def job_message(job):
    if job.status == "queued":
        return gettext("Beregningen venter i kø. Du kan fortsette andre steder og komme tilbake hit.")
    if job.status == "running":
        return gettext("Kartet beregnes i bakgrunnen. Det lagrede kartet er ikke endret.")
    if job.status == "succeeded":
        return gettext("Forhåndsvisningen er klar. Kontroller resultatet før du godtar endringene.")
    if job.status == "cancelled":
        return gettext("Beregningen er avbestilt. Det lagrede kartet er ikke endret.")
    if job.error_code == "stale":
        return gettext("Kartet eller utkastet ble endret mens jobben ventet. Nyere redigeringer er beholdt; bestill en ny forhåndsvisning.")
    if job.error_code == "timeout":
        return gettext("Beregningen brukte for lang tid og ble stoppet. Prøv et mindre kartutsnitt eller færre endringer. Kartet er beholdt.")
    if job.error_code in {"interrupted", "expired"}:
        return gettext("Beregningen ble avbrutt eller køtiden utløp. Kartet er beholdt; bestill jobben på nytt.")
    return gettext("Beregningen kunne ikke fullføres. Kartet er beholdt. Kontroller valgene og prøv igjen.")


def fail_job(job_id, token, code, *, detail=""):
    with transaction.atomic():
        job = MapJob.objects.filter(pk=job_id, claim_token=token, status="running").first()
        if job is not None:
            MapJob.objects.filter(pk=job.pk, claim_token=token, status="running").update(
                status="failed", error_code=code, error_detail=detail[:2000], finished_at=timezone.now())
            _release_input(job)


def cleanup_jobs():
    now = timezone.now()
    with transaction.atomic():
        expired = list(MapJob.objects.filter(status="queued", expires_at__lte=now))
        for job in expired:
            MapJob.objects.filter(pk=job.pk, status="queued").update(status="failed", error_code="expired", finished_at=now)
            _release_input(job)
        cutoff = now - timedelta(hours=getattr(settings, "MAP_JOB_TTL_HOURS", 24))
        finished = list(MapJob.objects.exclude(status__in=ACTIVE).filter(finished_at__lt=cutoff))
        for job in finished:
            _release_input(job)
            job.delete()
    return len(expired) + len(finished)


def claim_next_job():
    """Call only while both host-lock lanes were verified free."""
    with transaction.atomic():
        _queue_lock()
        # With no parent/child holding the host lease, running rows are remains
        # of a stopped worker. Never repeat their operation automatically.
        for abandoned in MapJob.objects.filter(status="running"):
            fail_job(abandoned.pk, abandoned.claim_token, "interrupted")
        job = MapJob.objects.select_for_update().filter(status="queued", expires_at__gt=timezone.now()).first()
        if job is None:
            return None
        token = uuid.uuid4()
        changed = MapJob.objects.filter(pk=job.pk, status="queued").update(status="running", claim_token=token, started_at=timezone.now())
        if not changed:
            return None
        job.refresh_from_db()
        return job
