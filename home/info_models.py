"""Administrator-managed instruction media, separate from players' uploads."""
from django.utils.translation import gettext, gettext_lazy
import uuid
from pathlib import PurePosixPath

from django.db import models


VIDEO_CATEGORIES = [
    ("getting_started", gettext_lazy('Kom i gang')), ("maps", gettext_lazy('Kartverksted')),
    ("setups", gettext_lazy('Startoppsett og partier')), ("playing", gettext_lazy('Ordre og faser')),
    ("community", gettext_lazy('Chat og fellesskap')),
]


def instruction_video_path(instance, filename):
    # The original filename is never used as a path or HTTP filename.
    return f"instruction_videos/{uuid.uuid4().hex}{PurePosixPath(filename).suffix.lower()}"


class HelpVideo(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    title = models.CharField(gettext_lazy('Tittel'), max_length=160)
    description = models.TextField(gettext_lazy('Beskrivelse'), max_length=3000, blank=True)
    category = models.CharField(gettext_lazy('Kategori'), max_length=24, choices=VIDEO_CATEGORIES, default="getting_started")
    display_order = models.PositiveIntegerField(gettext_lazy('Visningsrekkefølge'), default=0)
    published = models.BooleanField(gettext_lazy('Publisert'), default=False)
    external_url = models.URLField(gettext_lazy('Videolenke'), max_length=1000, blank=True)
    file = models.FileField(gettext_lazy('Videofil'), upload_to=instruction_video_path, blank=True)
    file_mime = models.CharField(max_length=32, blank=True, editable=False)
    file_size = models.PositiveBigIntegerField(default=0, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["display_order", "title", "id"]
        verbose_name = gettext_lazy("instruksjonsvideo")
        verbose_name_plural = gettext_lazy("instruksjonsvideoer")
        constraints = [models.CheckConstraint(
            condition=(models.Q(external_url="") & ~models.Q(file="")) |
                      (~models.Q(external_url="") & models.Q(file="")),
            name="help_video_exactly_one_source",
        )]

    def __str__(self):
        return self.title
