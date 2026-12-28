"""Likes are public counts; favorites are private bookmarks, never grants."""
from django.utils.translation import gettext, gettext_lazy
from django.conf import settings
from django.db import models


class CatalogReaction(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    kind = models.CharField(max_length=8, choices=(("map", gettext_lazy('Kart')), ("setup", gettext_lazy('Startoppsett'))))
    target_id = models.UUIDField()
    liked = models.BooleanField(default=False)
    favorite = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "kind", "target_id"], name="one_catalog_reaction_per_user"),
            models.CheckConstraint(condition=models.Q(kind__in=["map", "setup"]), name="valid_catalog_reaction_kind"),
        ]
        indexes = [models.Index(fields=["kind", "target_id", "liked"], name="catalog_public_likes"),
                   models.Index(fields=["user", "kind", "favorite"], name="catalog_own_favorites")]


class CatalogPreview(models.Model):
    """Derived, disposable card data: a simplified map thumbnail and counts.

    One row per item and visibility scope (owner's draft or public snapshot).
    The stamp identifies the content version; a mismatch is simply recomputed.
    Catalogue pages therefore never decode full map geometry per request.
    """
    kind = models.CharField(max_length=8)
    target_id = models.UUIDField()
    scope = models.CharField(max_length=8)
    stamp = models.CharField(max_length=128)
    data = models.JSONField(default=dict)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["kind", "target_id", "scope"], name="one_catalog_preview_per_scope")]
