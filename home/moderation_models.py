"""Append-only administrative decisions; no chat or secret-order snapshots."""
from django.utils.translation import gettext, gettext_lazy
from django.conf import settings
from django.db import models
from django.utils import timezone


class ModerationAction(models.Model):
    KINDS = [("warning", gettext_lazy('Advarsel')), ("chat_timeout", gettext_lazy('Chat-timeout')),
             ("suspended", gettext_lazy('Midlertidig kontosperre')), ("banned", gettext_lazy('Permanent kontosperre')),
             ("revoke", gettext_lazy('Opphevet reaksjon')), ("avatar_removed", gettext_lazy('Profilbilde fjernet')),
             ("name_change", gettext_lazy('Krav om nytt visningsnavn')), ("quarantine", gettext_lazy('Publisering i karantene')),
             ("party_cancel", gettext_lazy('Parti avbrutt')), ("party_phase", gettext_lazy('Fase behandlet')),
             ("party_victory", gettext_lazy('Seierskontroll')),
             ("party_surrender", gettext_lazy('Tvunget til å overgi seg'))]
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL,
                              related_name="moderation_decisions")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                             related_name="moderation_history")
    party = models.ForeignKey("home.Party", null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="moderation_history")
    target_kind = models.CharField(max_length=12, blank=True)
    target_id = models.UUIDField(null=True, blank=True)
    kind = models.CharField(max_length=24, choices=KINDS)
    reason = models.CharField(max_length=1000)
    expires_at = models.DateTimeField(null=True, blank=True)
    reversal_of = models.OneToOneField("self", null=True, blank=True, on_delete=models.PROTECT,
                                       related_name="reversal")
    details = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        ordering = ["-created_at", "-pk"]
        indexes = [models.Index(fields=["kind", "user", "expires_at"], name="moderation_active_user"),
                   models.Index(fields=["target_kind", "target_id"], name="moderation_target")]

    def save(self, *args, **kwargs):
        if not self._state.adding:
            raise ValueError(gettext('Modereringshistorikk kan ikke overskrives. Opprett en oppheving i stedet.'))
        return super().save(*args, **kwargs)
