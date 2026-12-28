"""Private phase orders and shared engine history, including isolated test seats."""
from django.conf import settings
from django.db import models


class PartyOrder(models.Model):
    party = models.ForeignKey("Party", on_delete=models.CASCADE, related_name="phase_orders")
    phase_key = models.CharField(max_length=64)
    province = models.CharField(max_length=100)
    nation = models.CharField(max_length=100)
    order = models.JSONField(default=dict)
    submitted_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["party", "phase_key", "province"], name="one_order_per_province_phase")]


class PhaseRecord(models.Model):
    party = models.ForeignKey("Party", on_delete=models.CASCADE, related_name="phase_history")
    phase_key = models.CharField(max_length=64)
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)
    orders = models.JSONField(default=list)
    processed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["processed_at", "id"]
        constraints = [models.UniqueConstraint(fields=["party", "phase_key"], name="one_resolution_per_phase")]


class TestSeat(models.Model):
    party = models.ForeignKey("Party", on_delete=models.CASCADE, related_name="test_seats")
    nation = models.CharField(max_length=100)
    surrendered_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["party", "nation"], name="one_test_seat_per_nation")]


class TestInitialState(models.Model):
    party = models.OneToOneField("Party", on_delete=models.CASCADE, related_name="test_initial_state")
    snapshot = models.JSONField(default=dict)


class PartyEvent(models.Model):
    party = models.ForeignKey("Party", on_delete=models.CASCADE, related_name="events")
    kind = models.CharField(max_length=40)
    message = models.TextField()
    created_at = models.DateTimeField(auto_now_add=True)

    @property
    def localized_message(self):
        from .system_messages import render_system_message
        return render_system_message(self.message)

    class Meta:
        ordering = ["created_at", "id"]
