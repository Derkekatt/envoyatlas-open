"""Email verification, moderation and bounded shared account throttles."""
from django.utils.translation import gettext, gettext_lazy
from datetime import timedelta
import logging
import secrets

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import signing
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import F, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from .account_models import AccountRateLimit, AccountRestriction, AccountSecurity
from .social_service import _retry_busy_write

logger = logging.getLogger(__name__)
EMAIL_SALT = "diplomacy.account.email.v1"


@_retry_busy_write
def create_registered_user(*, username, password, terms_version=""):
    # Keep both writes atomic: an interrupted registration must never leave
    # a new account looking like a grandfathered account without security state.
    with transaction.atomic():
        if not consume_limit("registration:site", "site", limit=settings.REGISTRATIONS_PER_HOUR, seconds=3600):
            raise ValueError(gettext("Mange oppretter konto akkurat nå. Prøv igjen senere."))
        user = get_user_model().objects.create_user(username=username, password=password, email="")
        AccountSecurity.objects.create(user=user, requires_email_verification=True, terms_version=terms_version,
                                       terms_accepted_at=timezone.now() if terms_version else None)
    return user


def active_restriction(user):
    if not user or not user.is_authenticated:
        return None
    # Query every request: an old User instance must not cache a removed/added ban.
    return AccountRestriction.objects.filter(user_id=user.pk).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())
    ).first()


def needs_verification(user):
    return AccountSecurity.objects.filter(user_id=user.pk, requires_email_verification=True,
                                          email_verified_at__isnull=True).exists()


def _limit_key(scope, value):
    return salted_hmac("diplomacy.account-rate", f"{scope}:{str(value)[:500]}").hexdigest()


def limit_opens(scope, value):
    """When a used-up limit starts again, or None if nothing is counted now."""
    return AccountRateLimit.objects.filter(key=_limit_key(scope, value)).values_list("reset_at", flat=True).first()


@_retry_busy_write
def consume_limit(scope, value, *, limit, seconds):
    """Reserve the writer before reading; share limits across processes/threads."""
    now = timezone.now()
    key = _limit_key(scope, value)
    with transaction.atomic():
        # Expired counters are removed, not retained as an account activity log.
        AccountRateLimit.objects.filter(reset_at__lte=now).delete()
        row, _ = AccountRateLimit.objects.get_or_create(
            key=key, defaults={"attempts": 0, "reset_at": now + timedelta(seconds=seconds)}
        )
        row = AccountRateLimit.objects.select_for_update().get(key=key)
        if row.attempts >= limit:
            return False
        AccountRateLimit.objects.filter(key=key).update(attempts=F("attempts") + 1)
    return True


def request_limit(request, scope, *, limit=10, seconds=900, identity=""):
    # Never trust X-Forwarded-For from arbitrary clients. A production proxy
    # must provide a trusted REMOTE_ADDR configuration before shared hosting.
    address = request.META.get("REMOTE_ADDR", "unknown")
    ip_ok = consume_limit(scope + ":ip", address, limit=limit, seconds=seconds)
    identity_ok = True
    if identity:
        identity_ok = consume_limit(scope + ":identity", identity.strip().casefold(),
                                    limit=limit, seconds=seconds)
    return ip_ok and identity_ok


def _email_link(token):
    origin = getattr(settings, "ACCOUNT_SITE_URL", "http://127.0.0.1:8001").rstrip("/")
    # Deployment is trusted configuration, never an attacker-provided Host.
    return origin + reverse("account_confirm_email", kwargs={"token": token})


@_retry_busy_write
@sensitive_variables()
def prepare_verification(user, address, *, new_account=False, second_factor_proof=None,
                         bootstrap_password_proof=None):
    """Change only pending_email. The active email survives until confirmation."""
    address = address.strip().lower()
    now = timezone.now()
    with transaction.atomic():
        # Reserve the same account writer used by second-factor operations.
        get_user_model().objects.filter(pk=user.pk).update(is_active=F("is_active"))
        current = get_user_model().objects.select_for_update().get(pk=user.pk)
        from .email_factor import email_change_authorization
        authorization = email_change_authorization(current, second_factor_proof,
            bootstrap_password_proof=bootstrap_password_proof)
        AccountSecurity.objects.filter(user=user).update(verification_nonce=F("verification_nonce"))
        row, _ = AccountSecurity.objects.select_for_update().get_or_create(user=user)
        if row.verification_sent_at and row.verification_sent_at > now - timedelta(seconds=60):
            raise ValueError(gettext('Vent minst ett minutt før en ny bekreftelseslenke sendes.'))
        if new_account:
            row.requires_email_verification = True
        row.pending_email = address
        row.verification_nonce = secrets.token_urlsafe(32)
        row.verification_sent_at = now
        row.save()
        from .email_factor_models import SecondFactorEmailChange
        if authorization:
            SecondFactorEmailChange.objects.update_or_create(user=current,
                defaults={"verification_nonce": row.verification_nonce, **authorization})
        else:
            SecondFactorEmailChange.objects.filter(user=current).delete()
        token = signing.dumps({"uid": user.pk, "nonce": row.verification_nonce}, salt=EMAIL_SALT)
    return address, token


@sensitive_variables()
def send_verification(user, address, *, new_account=False, second_factor_proof=None,
                      bootstrap_password_proof=None):
    address, token = prepare_verification(user, address, new_account=new_account,
        second_factor_proof=second_factor_proof, bootstrap_password_proof=bootstrap_password_proof)
    try:
        from .site_email import email_configuration, send_system_mail
        send_system_mail(
            gettext('Bekreft e-postadressen din – ') + email_configuration().site_name,
            gettext('Bekreft e-postadressen ved å åpne denne lenken og trykke Bekreft:\n\n')
            + _email_link(token)
            + gettext('\n\nLenken utløper etter 24 timer og kan brukes én gang. Ignorer meldingen hvis du ikke ba om dette.'),
            [address], sensitive=True,
        )
    except Exception:
        # Neither destination nor bearer link is written to application logs.
        logger.error(gettext('Bekreftelsesmelding kunne ikke leveres av konfigurert e-posttjeneste.'))
        raise ValueError(gettext('Meldingen kunne ikke sendes nå. Kontoen er beholdt; prøv igjen om ett minutt.')) from None


@sensitive_variables()
def verification_row(token):
    try:
        value = signing.loads(token, salt=EMAIL_SALT,
                              max_age=getattr(settings, "ACCOUNT_CONFIRMATION_MAX_AGE", 86400))
        row = AccountSecurity.objects.select_related("user").get(user_id=value["uid"])
        if (not row.pending_email or not row.verification_nonce
                or not constant_time_compare(row.verification_nonce, value["nonce"])):
            raise ValueError
        if not row.user.is_active or active_restriction(row.user):
            raise ValueError
        return row
    except (signing.BadSignature, AccountSecurity.DoesNotExist, KeyError, TypeError, ValueError):
        raise ValueError(gettext('Lenken er ugyldig, utløpt eller allerede brukt. Be om en ny lenke.')) from None


@_retry_busy_write
@sensitive_variables()
def confirm_verification(token):
    with transaction.atomic():
        # Write reservation prevents two requests using the same nonce.
        try:
            value = signing.loads(token, salt=EMAIL_SALT,
                                  max_age=getattr(settings, "ACCOUNT_CONFIRMATION_MAX_AGE", 86400))
        except signing.BadSignature:
            raise ValueError(gettext('Lenken er ugyldig, utløpt eller allerede brukt. Be om en ny lenke.')) from None
        get_user_model().objects.filter(pk=value.get("uid")).update(is_active=F("is_active"))
        get_user_model().objects.select_for_update().filter(pk=value.get("uid")).first()
        AccountSecurity.objects.filter(user_id=value.get("uid")).update(verification_nonce=F("verification_nonce"))
        row = verification_row(token)
        from .email_factor import email_changed, validate_email_change
        validate_email_change(row)
        row.user.email = row.pending_email
        row.user.save(update_fields=["email"])
        row.pending_email = ""
        row.verification_nonce = ""
        row.email_verified_at = timezone.now()
        row.save()
        email_changed(row.user)
        return row.user


def validate_restriction(*, user, actor, kind, expires_at=None):
    if not actor.is_superuser:
        raise ValidationError(gettext('Bare en administrator med superbrukerrettigheter kan sperre kontoer.'))
    if user.pk == actor.pk:
        raise ValidationError(gettext('Du kan ikke sperre din egen administratorkonto.'))
    if kind not in (AccountRestriction.SUSPENDED, AccountRestriction.BANNED):
        raise ValidationError(gettext('Velg suspendert eller utestengt.'))
    if expires_at and expires_at <= timezone.now():
        raise ValidationError(gettext('Utløpsdatoen må ligge frem i tid. Opphev sperren ved å slette kontosperren.'))
    if user.is_superuser and user.is_active:
        others = get_user_model().objects.filter(is_superuser=True, is_staff=True, is_active=True).exclude(pk=user.pk)
        banned = AccountRestriction.objects.filter(Q(expires_at__isnull=True) | Q(expires_at__gt=timezone.now())).values("user_id")
        if not others.exclude(pk__in=banned).exists():
            raise ValidationError(gettext('Den siste aktive administratorkontoen kan ikke sperres.'))


@_retry_busy_write
def restrict_account(*, user, actor, kind, reason="", expires_at=None):
    with transaction.atomic():
        # Serialize moderation writers on SQLite as well as PostgreSQL.
        get_user_model().objects.filter(is_superuser=True).update(is_active=F("is_active"))
        validate_restriction(user=user, actor=actor, kind=kind, expires_at=expires_at)
        row, _ = AccountRestriction.objects.update_or_create(user=user, defaults={
            "kind": kind, "reason": reason, "expires_at": expires_at, "created_by": actor,
        })
        from .moderation_models import ModerationAction
        for previous in ModerationAction.objects.filter(user=user, kind__in=["suspended", "banned"],
                                                         reversal__isnull=True):
            ModerationAction.objects.create(actor=actor, user=user, kind="revoke", reversal_of=previous,
                                             reason=gettext('Erstattet av et nytt kontotiltak.'))
        ModerationAction.objects.create(actor=actor, user=user, kind=kind, reason=reason or gettext('Kontotiltak registrert av administrator.'),
                                         expires_at=expires_at)
    return row
