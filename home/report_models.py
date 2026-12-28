"""Confidential allegations and bounded evidence, separate from game orders."""
from django.utils.translation import gettext, gettext_lazy
import uuid

from django.conf import settings
from django.db import models
from django.utils import timezone


REPORT_CATEGORIES = [("language", gettext_lazy('Upassende språk')), ("harassment", gettext_lazy('Trakassering')),
                     ("cheating", gettext_lazy('Mistanke om forbudte jukseverktøy')), ("profile", gettext_lazy('Navn eller profilbilde')),
                     ("content", gettext_lazy('Upassende publisert innhold')), ("other", gettext_lazy('Annet'))]
REPORT_STATUSES = [("new", gettext_lazy('Ny')), ("reviewing", gettext_lazy('Under behandling')), ("resolved", gettext_lazy('Løst')), ("rejected", gettext_lazy('Avvist'))]


class ModerationReport(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    reporter = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                                 related_name="submitted_reports")
    reported_user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                                      related_name="reports_about_account")
    party = models.ForeignKey("home.Party", null=True, blank=True, on_delete=models.SET_NULL)
    target_kind = models.CharField(max_length=12)
    target_id = models.CharField(max_length=100)
    target_label = models.CharField(max_length=200)
    target_url = models.CharField(max_length=250, blank=True)
    category = models.CharField(max_length=16, choices=REPORT_CATEGORIES)
    description = models.TextField(max_length=2000)
    fingerprint = models.CharField(max_length=64)
    status = models.CharField(max_length=12, choices=REPORT_STATUSES, default="new", db_index=True)
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                    related_name="assigned_reports")
    decision = models.TextField(max_length=3000, blank=True)
    archived = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(default=timezone.now, db_index=True)
    updated_at = models.DateTimeField(auto_now=True)
    closed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        permissions = [("review_report", gettext_lazy('Kan behandle fortrolige rapporter og lese avgrenset rapportbevis'))]
        constraints = [models.UniqueConstraint(fields=["reporter", "fingerprint"], name="one_identical_user_report")]

    @property
    def case_number(self):
        return f"R-{self.pk}"


class ReportEvidence(models.Model):
    report = models.OneToOneField(ModerationReport, primary_key=True, on_delete=models.CASCADE, related_name="evidence")
    # Explicit allowlist snapshots only: no positions, order payloads, email,
    # whole chat archives, current group membership or session tokens.
    snapshot = models.JSONField(default=dict)
    captured_at = models.DateTimeField(default=timezone.now)


class ReportNote(models.Model):
    report = models.ForeignKey(ModerationReport, on_delete=models.CASCADE, related_name="notes")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    text = models.TextField(max_length=3000)
    created_at = models.DateTimeField(default=timezone.now)


class ReportAudit(models.Model):
    # No FK to the case: deletion leaves only the case UUID, action, actor and
    # time. Never copy allegations or evidence into the administration log.
    case_id = models.UUIDField(db_index=True)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=32)
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-created_at"]
