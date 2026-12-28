"""Private support cases and non-secret outgoing mail identity settings."""
from django.utils.translation import gettext, gettext_lazy
import uuid

from django.conf import settings
from django.db import models


class SiteEmailConfiguration(models.Model):
    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    site_name = models.CharField(gettext_lazy('Nettstednavn'), max_length=80, default="EnvoyAtlas")
    public_support_email = models.EmailField(gettext_lazy('Offentlig supportadresse'), blank=True)
    support_notification_email = models.EmailField(gettext_lazy('Privat mottaker for supportvarsler'), blank=True)
    from_email = models.EmailField(gettext_lazy('Avsenderadresse'), blank=True)
    from_name = models.CharField(gettext_lazy('Avsendernavn'), max_length=80, blank=True)
    reply_to_email = models.EmailField(gettext_lazy('Svaradresse'), blank=True)
    # «Støtt oss»: the public page on Buy Me a Coffee (12 December 2026). Kept on
    # this one site row, which every page already reads for site_name, so the
    # menu needs no extra query. Empty = the button is hidden. db_default keeps
    # an older release working if it has to be rolled back after the migration.
    support_url = models.URLField(gettext_lazy('Lenke til Buy Me a Coffee'), max_length=300, blank=True, default="", db_default="")
    # Links to EnvoyAtlas on other sites (15 December 2026), shown at the foot
    # of every page and on the About page. Set on Administrasjon → Lenker til
    # fellesskapet; an empty field is simply left out. Same row, same reason.
    discord_url = models.URLField(gettext_lazy('Lenke til Discord'), max_length=300, blank=True, default="", db_default="")
    youtube_url = models.URLField(gettext_lazy('Lenke til YouTube'), max_length=300, blank=True, default="", db_default="")
    tiktok_url = models.URLField(gettext_lazy('Lenke til TikTok'), max_length=300, blank=True, default="", db_default="")
    x_url = models.URLField(gettext_lazy('Lenke til X'), max_length=300, blank=True, default="", db_default="")
    reddit_url = models.URLField(gettext_lazy('Lenke til Reddit'), max_length=300, blank=True, default="", db_default="")
    # The Discord channel where parties that allow it ask for substitutes
    # (21 December 2026, home/substitutes.py). Only a channel ID, never a token.
    discord_substitute_channel = models.CharField(gettext_lazy('Discord-kanal for innbyttere (kanal-ID)'), max_length=24,
                                                  blank=True, default="", db_default="")
    updated_by =models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    updated_at = models.DateTimeField(auto_now=True)
    test_digest = models.CharField(max_length=64, blank=True, editable=False)
    test_sent_at = models.DateTimeField(null=True, editable=False)
    test_recipient = models.EmailField(blank=True, editable=False)
    outbound_verified_at = models.DateTimeField(null=True, editable=False)

    class Meta:
        verbose_name = gettext_lazy("e-postinnstillinger")
        permissions = [("manage_site_email", gettext_lazy('Kan administrere nettstedets e-postinnstillinger'))]

    def save(self, *args, **kwargs):
        self.pk = 1
        return super().save(*args, **kwargs)


class SupportCase(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="support_cases")
    subject = models.CharField(max_length=160)
    category = models.CharField(max_length=24)
    contact_email = models.EmailField(blank=True)
    message = models.TextField(max_length=4000)
    status = models.CharField(max_length=16, default="new", choices=[("new", gettext_lazy('Ny')), ("working", gettext_lazy('Under behandling')), ("closed", gettext_lazy('Løst'))])
    assigned_to = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="assigned_support_cases")
    deduplication_key = models.CharField(max_length=64, unique=True, editable=False)
    email_status = models.CharField(max_length=24, default="not_configured")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at", "id"]
        permissions = [("handle_support", gettext_lazy('Kan behandle private supportsaker'))]

    @property
    def case_number(self):
        return "S-" + self.id.hex[:12].upper()


class SupportReply(models.Model):
    case = models.ForeignKey(SupportCase, on_delete=models.CASCADE, related_name="replies")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    body = models.TextField(max_length=4000)
    internal = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]

