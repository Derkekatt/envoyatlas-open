"""Private admin email factors and short-lived, session-bound challenges."""
import uuid

from django.conf import settings
from django.db import models


class EmailSecondFactor(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True,
        on_delete=models.CASCADE, related_name="email_second_factor")
    enabled_at = models.DateTimeField(null=True, blank=True)
    version = models.UUIDField(default=uuid.uuid4, editable=False)
    last_sent_at = models.DateTimeField(null=True, blank=True)


class EmailSecondFactorChallenge(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
        related_name="email_factor_challenges")
    email = models.EmailField()
    purpose = models.CharField(max_length=12)
    session_digest = models.CharField(max_length=64)
    code_digest = models.CharField(max_length=64)
    password_digest = models.CharField(max_length=64)
    factor_version = models.UUIDField()
    sent_at = models.DateTimeField()
    expires_at = models.DateTimeField(db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    used_at = models.DateTimeField(null=True, blank=True)


class SecondFactorEmailChange(models.Model):
    """An address-confirmation link cannot outlive its second-factor consent."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True,
        on_delete=models.CASCADE, related_name="second_factor_email_change")
    verification_nonce = models.CharField(max_length=64)
    password_digest = models.CharField(max_length=64)
    factor_version = models.UUIDField()
    method = models.CharField(max_length=8)
    authorized_at = models.DateTimeField()
