"""Private status and cancellation; only workers perform heavy calculations."""
from django.contrib.auth.decorators import login_required
from django.db.models import Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .map_job_models import MapJob
from .map_jobs import cancel_job, job_message, result_url


def _job(request, map_id, job_id):
    rows = MapJob.objects.select_related("map_template").filter(map_template_id=map_id)
    if not request.user.is_staff:
        rows = rows.filter(owner=request.user)
    return get_object_or_404(rows, pk=job_id)


def status_payload(job):
    waiting = MapJob.objects.filter(status="queued").filter(
        Q(created_at__lt=job.created_at) | Q(created_at=job.created_at, id__lt=job.id)).count()
    return {"status": job.status, "label": str(job.get_status_display()), "message": job_message(job),
            "position": waiting + 1 if job.status == "queued" else None,
            "result_url": result_url(job) if job.status == "succeeded" else "",
            "can_cancel": job.status == "queued"}


@login_required
@never_cache
@require_GET
def map_job_status(request, map_id, job_id):
    job = _job(request, map_id, job_id)
    payload = status_payload(job)
    if "application/json" in request.headers.get("Accept", ""):
        return JsonResponse(payload)
    return render(request, "home/map_job_status.html", {"job": job, "job_status": payload,
        "status_url": reverse("map_job_status", kwargs={"map_id": map_id, "job_id": job_id})})


@login_required
@never_cache
@require_POST
def map_job_cancel(request, map_id, job_id):
    job = _job(request, map_id, job_id)
    cancel_job(job, request.user)
    return redirect("map_job_status", map_id=map_id, job_id=job_id)
