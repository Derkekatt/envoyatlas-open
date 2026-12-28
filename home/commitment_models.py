"""Commitment ("engasjement"): one row per change, one change per player and round."""
from django.conf import settings
from django.db import models
from django.utils import timezone


class CommitmentRecord(models.Model):
    """A player's commitment after one processed movement round.

    ``score`` is the score after ``change`` (0-100). Without any row a player
    has the starting score of 100. Rows are never edited; the newest row per
    player is the current score (home/commitment.py).
    """
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="commitment_records")
    party = models.ForeignKey("Party", null=True, blank=True, on_delete=models.SET_NULL, related_name="commitment_records")
    party_name = models.CharField(max_length=100, blank=True)
    phase_key = models.CharField(max_length=64)
    phase = models.JSONField(default=dict, blank=True)
    reason = models.CharField(max_length=16)
    change = models.SmallIntegerField()
    score = models.PositiveSmallIntegerField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-id"]
        constraints = [models.UniqueConstraint(fields=["user", "party", "phase_key"], name="one_commitment_change_per_round")]
        indexes = [models.Index(fields=["user", "-id"], name="commitment_latest")]
