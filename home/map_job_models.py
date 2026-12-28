"""Bounded, private heavy-map work; outputs are still unapproved drafts."""
import uuid

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.db.models.signals import post_delete
from django.dispatch import receiver
from django.utils.translation import gettext_lazy


class MapJobQueue(models.Model):
    """One row serialises queue admission on SQLite and PostgreSQL."""
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    revision = models.PositiveBigIntegerField(default=0)


class MapJob(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    owner = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    map_template = models.ForeignKey("home.MapTemplate", on_delete=models.CASCADE, related_name="heavy_jobs")
    kind = models.CharField(max_length=24)
    status = models.CharField(max_length=12, default="queued", choices=[
        ("queued", gettext_lazy("Venter på kartberegning")), ("running", gettext_lazy("Kartberegning pågår")),
        ("succeeded", gettext_lazy("Forhåndsvisningen er klar")), ("failed", gettext_lazy("Kartberegningen ble avbrutt")),
        ("cancelled", gettext_lazy("Kartberegningen er avbestilt"))])
    parameters = models.JSONField(default=dict)
    input_image = models.FileField(upload_to="map_job_inputs/", blank=True)
    base_fingerprint = models.CharField(max_length=64)
    source_draft_id = models.UUIDField(null=True, blank=True)
    source_fingerprint = models.CharField(max_length=64, blank=True)
    claim_token = models.UUIDField(null=True, blank=True, editable=False)
    result_kind = models.CharField(max_length=12, blank=True)
    result_id = models.UUIDField(null=True, blank=True)
    error_code = models.CharField(max_length=24, blank=True)
    error_detail = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    finished_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField()

    class Meta:
        ordering = ["created_at", "id"]
        indexes = [models.Index(fields=["status", "created_at"], name="map_job_status_created")]
        constraints = [models.UniqueConstraint(fields=["map_template"],
            condition=Q(status__in=["queued", "running"]), name="one_active_heavy_job_per_map")]


@receiver(post_delete, sender=MapJob)
def release_deleted_job_input(sender, instance, using, **kwargs):
    # Cascade deletion of a map/account must not leave an untracked queued
    # upload. An accepted import may already reference the same immutable file.
    if instance.input_image:
        from .map_source_storage import remove_unused_source_after_commit
        remove_unused_source_after_commit(instance.input_image.storage, instance.input_image.name, using=using)
