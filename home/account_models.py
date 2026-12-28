"""Private account security state, separate from public profiles and game history."""
from django.utils.translation import gettext, gettext_lazy
from django.conf import settings
from django.db import models
from django.utils import timezone


class AccountSecurity(models.Model):
    user = models.OneToOneField(settings.AUTH_USER_MODEL, primary_key=True, on_delete=models.CASCADE,
                                related_name="account_security")
    # Only registrations through the new flow require verification before play.
    # Missing rows / False deliberately grandfather existing local accounts.
    requires_email_verification = models.BooleanField(default=False)
    email_verified_at = models.DateTimeField(null=True, blank=True)
    pending_email = models.EmailField(blank=True)
    verification_nonce = models.CharField(max_length=64, blank=True)
    verification_sent_at = models.DateTimeField(null=True, blank=True)
    # Version (date) of the terms and privacy policy accepted at registration.
    terms_version = models.CharField(max_length=20, blank=True)
    terms_accepted_at = models.DateTimeField(null=True, blank=True)
    # Set when the owner deleted the account; the row keeps no other personal data.
    deleted_at = models.DateTimeField(null=True, blank=True)


class GoogleIdentity(models.Model):
    """Google's stable account ID ("sub") linked to one local account.

    No Google tokens, names or pictures are stored."""
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="google_identity")
    subject = models.CharField(max_length=255, unique=True)
    email = models.EmailField(blank=True)
    linked_at = models.DateTimeField(auto_now_add=True)
    last_login_at = models.DateTimeField(null=True, blank=True)


class AccountRestriction(models.Model):
    SUSPENDED = "suspended"
    BANNED = "banned"
    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                related_name="account_restriction", verbose_name=gettext_lazy("konto"))
    kind = models.CharField(gettext_lazy("tiltak"), max_length=12, choices=[(SUSPENDED, gettext_lazy('Suspendert')), (BANNED, gettext_lazy('Utestengt'))])
    reason = models.CharField(gettext_lazy('begrunnelse (vises til kontoen)'), max_length=500, blank=True)
    expires_at = models.DateTimeField(gettext_lazy('utløper (tomt betyr inntil opphevet)'), null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="account_moderation_actions", editable=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = gettext_lazy("kontosperre")
        verbose_name_plural = gettext_lazy("kontosperrer")

    @property
    def active(self):
        return self.expires_at is None or self.expires_at > timezone.now()

    def __str__(self):
        return f"{self.user.get_username()}: {self.get_kind_display()}"


class AccountRateLimit(models.Model):
    """Short-lived counters: keyed digests, never raw IPs, email or activity logs."""
    key = models.CharField(max_length=64, primary_key=True)
    attempts = models.PositiveIntegerField(default=0)
    reset_at = models.DateTimeField(db_index=True)
