"""Notifications by e-mail and push (8 December 2026).

Each row in Notification is one message to one person, created when something
happens (a new phase, a deadline, a chat message) and sent by the game worker.
The text is written when it is sent, in the person's own language, and the
rows are deleted after 30 days.
"""
from django.conf import settings
from django.db import models
from django.utils import timezone


class NotificationSettings(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE,
                                related_name="notification_settings")
    # {"new_phase": {"email": false, "push": true}, ...}; missing entries use
    # the defaults in home/notifications.py.
    choices = models.JSONField(default=dict)
    # Language for e-mails and push texts, from the person's last visit.
    language = models.CharField(max_length=8, default="nb")
    updated_at = models.DateTimeField(auto_now=True)


class PushSubscription(models.Model):
    """One browser or installed app that has allowed notifications."""
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="push_subscriptions")
    endpoint = models.CharField(max_length=1000, unique=True)
    p256dh = models.CharField(max_length=200)
    auth = models.CharField(max_length=100)
    label = models.CharField(max_length=80, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    last_used_at = models.DateTimeField(null=True, blank=True)
    failures = models.PositiveSmallIntegerField(default=0)


class Notification(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="notifications")
    kind = models.CharField(max_length=24)
    # Makes every notification happen once: "phase:<party>:<phase>:<user>".
    key = models.CharField(max_length=200, unique=True)
    party = models.ForeignKey("Party", null=True, blank=True, on_delete=models.CASCADE, related_name="notifications")
    data = models.JSONField(default=dict)
    send_after = models.DateTimeField(default=timezone.now)
    created_at = models.DateTimeField(default=timezone.now)
    processed_at = models.DateTimeField(null=True, blank=True)
    email_status = models.CharField(max_length=12, blank=True)
    push_status = models.CharField(max_length=12, blank=True)
    discord_status = models.CharField(max_length=12, blank=True)

    class Meta:
        indexes = [models.Index(fields=["processed_at", "send_after"], name="notification_due")]


class NotificationMarker(models.Model):
    """Remembers that a phase or a deadline has already been looked at."""
    key = models.CharField(max_length=200, unique=True)
    created_at = models.DateTimeField(default=timezone.now)
