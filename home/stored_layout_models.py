"""The stored static picture of a map (15 December 2026, see stored_layout.py)."""
from django.db import models


class StoredMapLayout(models.Model):
    """Outlines, names, symbol and unit positions of one map, in one language.

    Derived and disposable: the key is the map content (``fingerprint``), the
    language and the layout code (``version``). A row that no longer matches
    is simply computed again. ``source`` holds the map (compressed JSON) only
    while the map worker has still to compute it; ``data`` the result.
    """
    PENDING, RUNNING, READY, FAILED = "pending", "running", "ready", "failed"

    fingerprint = models.CharField(max_length=32)
    language = models.CharField(max_length=16)
    version = models.CharField(max_length=32)
    state = models.CharField(max_length=8, default=PENDING)
    heavy = models.BooleanField(default=False)
    source = models.BinaryField(blank=True, default=b"")
    data = models.BinaryField(blank=True, default=b"")
    attempts = models.PositiveSmallIntegerField(default=0)
    # Only the kind of error from the last failed attempt; never map data.
    error = models.CharField(max_length=200, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    used_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["fingerprint", "language", "version"], name="one_stored_map_layout")]
        indexes = [models.Index(fields=["state", "created_at"], name="stored_layout_queue")]
