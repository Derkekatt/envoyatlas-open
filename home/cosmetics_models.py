"""Cosmetics ("kosmetikk"): the items a user owns.

What a user shows is stored on Profile (one field per kind: ``frame``,
``tag``, ``pattern``, ``unit`` and ``sc``), so pages that already load the
profile need no extra query. The items themselves are defined in code
(home/cosmetics.py) or uploaded (CosmeticArt).
"""
from django.conf import settings
from django.db import models
from django.utils import timezone


class UserCosmetic(models.Model):
    """One cosmetic item a user owns.

    ``key`` names an item in the registry in home/cosmetics.py. An item that
    is later removed from the registry is kept here, but never shown.
    ``source`` says how the user got it: "admin" (given by an administrator)
    for now; later ways to get items can use their own value.
    """
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="cosmetics")
    key = models.CharField(max_length=64)
    source = models.CharField(max_length=32, default="admin")
    note = models.CharField(max_length=200, blank=True)
    granted_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="granted_cosmetics")
    granted_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["key"]
        constraints = [models.UniqueConstraint(fields=["user", "key"], name="one_cosmetic_item_per_user")]


class CosmeticArt(models.Model):
    """A cosmetic item drawn in a template and uploaded by an administrator.

    The file is read by home/cosmetic_art.py; the web pictures are stored in
    CosmeticArtImage, so they are part of the database backup and can be
    served with long browser caching. A draft is only seen by administrators;
    a published item can be given to users like the items in the code
    (home/cosmetics.py). Names and tag texts are given in both languages.
    """
    DRAFT, PUBLISHED = "draft", "published"
    key = models.CharField(max_length=64, unique=True)
    kind = models.CharField(max_length=16)
    name_nb = models.CharField(max_length=80)
    name_en = models.CharField(max_length=80)
    label_nb = models.CharField(max_length=40, blank=True)
    label_en = models.CharField(max_length=40, blank=True)
    style = models.CharField(max_length=16, blank=True)          # tag colour or pattern tone
    status = models.CharField(max_length=16, default=DRAFT)
    pictures = models.JSONField(default=dict)                    # part -> digest of a CosmeticArtImage
    warnings = models.JSONField(default=list)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="uploaded_cosmetic_art")
    created_at = models.DateTimeField(default=timezone.now)
    updated_at = models.DateTimeField(auto_now=True)
    published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["kind", "name_nb"]


class CosmeticArtImage(models.Model):
    """One picture of an uploaded item, or the uploaded file itself (part "source", never served)."""
    art = models.ForeignKey(CosmeticArt, on_delete=models.CASCADE, related_name="images")
    part = models.CharField(max_length=32)
    digest = models.CharField(max_length=64, db_index=True)
    data = models.BinaryField()
    created_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["art", "part", "-created_at"]
