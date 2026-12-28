"""Mandatory, session-bound email second factors for administrators only."""
from django.utils.translation import gettext, gettext_lazy
import logging
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import DisallowedHost
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from .account_models import AccountSecurity
from .account_security import active_restriction
from .email_factor_models import EmailSecondFactor, EmailSecondFactorChallenge, SecondFactorEmailChange
from .social_service import _retry_busy_write

logger = logging.getLogger(__name__)
CODE_AGE = timedelta(minutes=5)
PROOF_AGE = 12 * 3600
FRESH_AGE = 600
MAX_ATTEMPTS = 5
PURPOSES = {"login", "reauth"}


def local_admin_bypass(request):
    """Explicit local test access, never a stored second-factor confirmation."""
    if getattr(settings, "LOCAL_ADMIN_2FA_BYPASS", False) is not True:
        return False
    from config.local_admin_security import (is_loopback_address, is_loopback_authority,
                                             local_admin_settings_safe)
    if not local_admin_settings_safe(settings.DEBUG, settings.ALLOWED_HOSTS,
                                     settings.ACCOUNT_SITE_URL):
        return False
    user = request.user
    if not requires_email_factor(user) or not user.is_active:
        return False
    peer_meta = getattr(request, "META", {})
    if not is_loopback_address(peer_meta.get("REMOTE_ADDR", "")):
        return False
    # get_host() may honor a trusted proxy header in another deployment.
    # Require the unforwarded authority as well, so such a header cannot turn
    # a public request into an eligible local request.
    raw_authority = peer_meta.get("HTTP_HOST", peer_meta.get("SERVER_NAME", ""))
    if not is_loopback_authority(raw_authority):
        return False
    try:
        if not is_loopback_authority(request.get_host()):
            return False
    except (DisallowedHost, AttributeError):
        return False
    return not active_restriction(user)


def delivery_ready():
    # Never send login codes to console/file logs or a discarded mailbox,
    # even if an operator accidentally toggles the feature flag.
    from .site_email import delivery_mode
    return bool(getattr(settings, "EMAIL_TWO_FACTOR_ENABLED", False)
        and getattr(settings, "EMAIL_EXTERNAL_DELIVERY", False)
        and delivery_mode() == "provider"
        and settings.EMAIL_BACKEND not in {"django.core.mail.backends.dummy.EmailBackend",
            "django.core.mail.backends.locmem.EmailBackend", "django.core.mail.backends.console.EmailBackend",
            "django.core.mail.backends.filebased.EmailBackend"})


def factor_for(user):
    return EmailSecondFactor.objects.filter(user_id=user.pk).first() if user and user.is_authenticated else None


def requires_email_factor(user, factor=None):
    # This is a role requirement, never an opt-in setting. In particular an old
    # optional factor row must not impose a second factor on an ordinary player.
    return bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))


def admin_email_verified(user):
    return bool(requires_email_factor(user) and user.email and
        AccountSecurity.objects.filter(user_id=user.pk, email_verified_at__isnull=False).exists())


def admin_email_bootstrap_allowed(user):
    factor = factor_for(user)
    return bool(requires_email_factor(user) and not admin_email_verified(user)
        and not (factor and factor.enabled_at))


@sensitive_variables()
def _digest(scope, value):
    return salted_hmac("envoyatlas.email-factor." + scope, str(value), algorithm="sha256").hexdigest()


def _password_digest(user):
    return _digest("password", user.get_session_auth_hash())


def _eligible(user):
    if not requires_email_factor(user):
        raise ValueError(gettext('E-postbasert 2FA gjelder bare administratorkontoer. Vanlige spillere bruker passord.'))
    if not user.is_active or active_restriction(user):
        raise ValueError(gettext('Kontoen kan ikke bruke e-postbekreftelse nå.'))
    if not admin_email_verified(user):
        raise ValueError(gettext('Bekreft kontoens aktive e-postadresse før e-postkoder kan aktiveres.'))


def _locked_user(user):
    get_user_model().objects.filter(pk=user.pk).update(is_active=F("is_active"))
    current = get_user_model().objects.select_for_update().get(pk=user.pk)
    if not constant_time_compare(current.get_session_auth_hash(), user.get_session_auth_hash()):
        raise ValueError(gettext('Passordet er endret. Logg inn på nytt før du fortsetter.'))
    _eligible(current)
    return current


@_retry_busy_write
@sensitive_variables()
def _prepare_challenge(user, nonce, purpose):
    if purpose not in PURPOSES or not isinstance(nonce, str) or len(nonce) < 32:
        raise ValueError(gettext('Innloggingsforsøket har utløpt. Last siden på nytt.'))
    now = timezone.now()
    with transaction.atomic():
        current = _locked_user(user)
        factor, _ = EmailSecondFactor.objects.select_for_update().get_or_create(user=current)
        if purpose == "reauth" and not factor.enabled_at:
            raise ValueError(gettext('Bekreft først en innloggingskode fra e-posten.'))
        if factor.last_sent_at and factor.last_sent_at > now - timedelta(seconds=60):
            raise ValueError(gettext('Vent minst ett minutt før du ber om en ny e-postkode.'))
        EmailSecondFactorChallenge.objects.filter(expires_at__lt=now - timedelta(days=1)).delete()
        session_digest = _digest("session", nonce)
        EmailSecondFactorChallenge.objects.filter(user=current, purpose=purpose,
            session_digest=session_digest, used_at__isnull=True).update(used_at=now)
        challenge_id = uuid.uuid4()
        code = f"{secrets.randbelow(1_000_000):06d}"
        row = EmailSecondFactorChallenge.objects.create(id=challenge_id, user=current,
            email=current.email.strip().lower(), purpose=purpose, session_digest=session_digest,
            code_digest=_digest("code", f"{challenge_id}:{current.pk}:{current.email.strip().lower()}:{nonce}:{code}"),
            password_digest=_password_digest(current), factor_version=factor.version,
            sent_at=now, expires_at=now + CODE_AGE)
        factor.last_sent_at = now
        factor.save(update_fields=["last_sent_at"])
    return row, code


@sensitive_variables()
def issue_challenge(user, nonce, purpose):
    if not delivery_ready():
        raise ValueError(gettext('E-postkoder kan ikke sendes nå. Prøv igjen senere eller kontakt nettstedsansvarlig.'))
    row, code = _prepare_challenge(user, nonce, purpose)
    try:
        from .site_email import send_system_mail
        send_system_mail(gettext('Engangskode for EnvoyAtlas'),
            (gettext('Din engangskode er: %(code)s\n\nKoden gjelder i fem minutter og kan bare brukes én gang. Den gjelder bare forsøket i nettleseren der du ba om den. Ignorer meldingen hvis du ikke ba om en kode.') % {'code': code}), [row.email], sensitive=True)
    except Exception:
        # Invalidation is a separate transaction after the send failure. The
        # code never becomes a valid browser response, debug page or log entry.
        _invalidate_challenge(row.pk)
        logger.error(gettext('E-postkode kunne ikke leveres. Forsøket er avvist.'))
        raise ValueError(gettext('E-postkoden kunne ikke sendes. Tilgangen forblir sperret. Vent ett minutt og prøv igjen.')) from None
    return row.pk


@_retry_busy_write
def _invalidate_challenge(challenge_id):
    EmailSecondFactorChallenge.objects.filter(pk=challenge_id, used_at__isnull=True).update(used_at=timezone.now())


@_retry_busy_write
@sensitive_variables()
def consume_challenge(user, nonce, challenge_id, code, purpose):
    error, result = gettext('Koden er feil, utløpt eller allerede brukt.'), None
    with transaction.atomic():
        current = _locked_user(user)
        factor = EmailSecondFactor.objects.select_for_update().filter(user=current).first()
        try:
            challenge_id = uuid.UUID(str(challenge_id))
        except (ValueError, TypeError, AttributeError):
            challenge_id = None
        row = EmailSecondFactorChallenge.objects.select_for_update().filter(pk=challenge_id, user=current).first()
        now = timezone.now()
        if (row and factor and purpose in PURPOSES and row.purpose == purpose
                and row.used_at is None and row.sent_at <= now < row.expires_at
                and row.attempts < MAX_ATTEMPTS and row.factor_version == factor.version
                and (purpose == "login" or bool(factor.enabled_at))
                and constant_time_compare(row.session_digest, _digest("session", nonce))
                and constant_time_compare(row.password_digest, _password_digest(current))
                and row.email == current.email.strip().lower()):
            row.attempts += 1
            normal = str(code).strip().replace(" ", "")
            valid = (len(normal) == 6 and normal.isascii() and normal.isdecimal()
                and constant_time_compare(row.code_digest, _digest("code",
                    f"{row.pk}:{current.pk}:{row.email}:{nonce}:{normal}")))
            if valid or row.attempts >= MAX_ATTEMPTS:
                row.used_at = now
            row.save(update_fields=["attempts", "used_at"])
            if valid:
                if not factor.enabled_at:
                    # There is no optional enable/disable flow: the first
                    # successful admin login establishes the email factor.
                    factor.enabled_at = now
                    factor.version = uuid.uuid4()
                    factor.save(update_fields=["enabled_at", "version"])
                    EmailSecondFactorChallenge.objects.filter(user=current, used_at__isnull=True).update(used_at=now)
                    SecondFactorEmailChange.objects.filter(user=current).delete()
                    # Links issued before first login may not silently change
                    # the address that now receives mandatory login codes.
                    AccountSecurity.objects.filter(user=current).update(verification_nonce="")
                result = factor
    # Raising outside the atomic block preserves unsuccessful-attempt counters.
    if result is None:
        raise ValueError(error)
    return result


def record_password_auth(request):
    request.session["email_2fa_password"] = {"uid": str(request.user.pk),
        "hash": request.user.get_session_auth_hash(), "at": timezone.now().timestamp()}


def _valid_marker(user, marker, *, age):
    if not isinstance(marker, dict):
        return False
    try:
        return (marker.get("uid") == str(user.pk)
            and constant_time_compare(str(marker.get("hash", "")), user.get_session_auth_hash())
            and 0 <= timezone.now().timestamp() - float(marker.get("at", -1)) <= age)
    except (ValueError, TypeError, OverflowError):
        return False


def password_recent(request):
    return _valid_marker(request.user, request.session.get("email_2fa_password"), age=FRESH_AGE)


def mark_verified(request, factor):
    if (factor.user_id != request.user.pk or not requires_email_factor(request.user, factor)
            or not factor.enabled_at or not admin_email_verified(request.user)):
        raise ValueError(gettext('Bekreftelsen tilhører ikke denne kontoen.'))
    request.session.cycle_key()
    request.session["email_2fa_proof"] = {"uid": str(request.user.pk),
        "hash": request.user.get_session_auth_hash(), "at": timezone.now().timestamp(),
        "version": str(factor.version), "email": request.user.email.strip().lower()}


def proof_valid(user, marker, factor, *, age=PROOF_AGE):
    return bool(requires_email_factor(user) and admin_email_verified(user)
        and factor and factor.user_id == user.pk and factor.enabled_at
        and _valid_marker(user, marker, age=age)
        and constant_time_compare(str(marker.get("version", "")), str(factor.version))
        and marker.get("email") == user.email.strip().lower())


def verified(request, factor=None, *, fresh=False):
    if not requires_email_factor(request.user):
        return True
    if local_admin_bypass(request):
        return True
    factor = factor if factor is not None else factor_for(request.user)
    return proof_valid(request.user, request.session.get("email_2fa_proof"), factor,
        age=FRESH_AGE if fresh else PROOF_AGE)


def email_change_authorization(user, proof, *, bootstrap_password_proof=None):
    """Validate a fresh factor before creating an address-change bearer link."""
    if not requires_email_factor(user):
        return None
    if not user.is_active or active_restriction(user):
        raise ValueError(gettext('Kontoen kan ikke endre e-postadresse nå.'))
    if not delivery_ready():
        raise ValueError(gettext('Bekreftelseslenken kan ikke sendes nå. Prøv igjen senere eller kontakt nettstedsansvarlig.'))
    factor, _ = EmailSecondFactor.objects.select_for_update().get_or_create(user=user)
    method = "email"
    valid = proof_valid(user, proof, factor, age=FRESH_AGE)
    if not valid and admin_email_bootstrap_allowed(user):
        method = "initial"
        valid = _valid_marker(user, bootstrap_password_proof, age=FRESH_AGE)
    if not valid:
        raise ValueError(gettext('Bekreft identiteten med passord og en ny 2FA-kode før du bytter e-postadresse.'))
    return {"password_digest": _password_digest(user), "factor_version": factor.version,
        "method": method, "authorized_at": timezone.now()}


def validate_email_change(row):
    user = row.user
    if not requires_email_factor(user):
        return
    guard = SecondFactorEmailChange.objects.filter(user=user).first()
    factor = factor_for(user)
    initial = bool(guard and guard.method == "initial" and admin_email_bootstrap_allowed(user))
    if (not guard or not factor or (not initial and (not factor.enabled_at or guard.method != "email"))
        or guard.factor_version != factor.version
        or not constant_time_compare(guard.verification_nonce, row.verification_nonce)
        or not constant_time_compare(guard.password_digest, _password_digest(user))):
        raise ValueError(gettext('E-postbyttet krever ny identitetsbekreftelse. Logg inn og be om en ny bekreftelseslenke.'))


def email_changed(user):
    """Keep 2FA enabled; revoke existing sessions and challenges for old mail."""
    EmailSecondFactor.objects.filter(user=user, enabled_at__isnull=False).update(version=uuid.uuid4())
    EmailSecondFactorChallenge.objects.filter(user=user, used_at__isnull=True).update(used_at=timezone.now())
    SecondFactorEmailChange.objects.filter(user=user).delete()
    from .two_factor_models import AdminSecondFactor
    AdminSecondFactor.objects.filter(user=user, enabled_at__isnull=False).update(version=uuid.uuid4())


@_retry_busy_write
def reset_factor(user):
    """Revoke email proofs locally without removing mandatory admin 2FA."""
    with transaction.atomic():
        current = _locked_user(user)
        factor, _ = EmailSecondFactor.objects.select_for_update().get_or_create(user=current)
        factor.version = uuid.uuid4()
        factor.save(update_fields=["version"])
        EmailSecondFactorChallenge.objects.filter(user=current, used_at__isnull=True).update(used_at=timezone.now())
        SecondFactorEmailChange.objects.filter(user=current).delete()
        AccountSecurity.objects.filter(user=current).update(verification_nonce="")
    return factor
