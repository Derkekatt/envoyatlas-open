"""Private administrator second factor; never registered for raw admin editing."""
import uuid
from django.conf import settings
from django.db import models


class AdminSecondFactor(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE,
        related_name="admin_second_factor")
    secret_encrypted = models.TextField(blank=True)
    pending_encrypted = models.TextField(blank=True)
    pending_nonce = models.CharField(max_length=64, blank=True)
    pending_started_at = models.DateTimeField(null=True, blank=True)
    enabled_at = models.DateTimeField(null=True, blank=True)
    version = models.UUIDField(default=uuid.uuid4, editable=False)
    last_counter = models.BigIntegerField(default=-1)
    recovery_hashes = models.JSONField(default=list, blank=True)

