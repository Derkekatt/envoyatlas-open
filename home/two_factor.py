"""Legacy app-device data helpers; current admin access uses email factors.

Old encrypted devices are retained without treating an app proof as current
authentication. Public app routes redirect to the mandatory email-code flow.
"""
from django.utils.translation import gettext, gettext_lazy
import base64
import secrets
import uuid
from datetime import timedelta

import pyotp
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.crypto import constant_time_compare, salted_hmac
from django.views.decorators.debug import sensitive_variables

from .social_service import _retry_busy_write
from .two_factor_models import AdminSecondFactor

SETUP_AGE = timedelta(minutes=10)
PASSWORD_AGE = 600
PROOF_AGE = 12 * 3600
RECOVERY_COUNT = 10


def requires_two_factor(user):
    return bool(user and user.is_authenticated and (user.is_staff or user.is_superuser))


def factor_for(user):
    return AdminSecondFactor.objects.filter(user_id=user.pk).first() if requires_two_factor(user) else None


@sensitive_variables()
def _cipher(user_id):
    # SECRET_KEY is already random, private configuration, not a user password.
    # Context separation and user binding prevent swapping encrypted devices.
    keys = [settings.SECRET_KEY, *getattr(settings, "SECRET_KEY_FALLBACKS", [])]
    ciphers = []
    for key in keys:
        material = HKDF(algorithm=hashes.SHA256(), length=32, salt=b"envoyatlas-2fa-v1",
            info=f"admin-device:{user_id}".encode()).derive(key.encode())
        ciphers.append(Fernet(base64.urlsafe_b64encode(material)))
    return MultiFernet(ciphers)


@sensitive_variables()
def _decrypt(user_id, ciphertext):
    try:
        return _cipher(user_id).decrypt(ciphertext.encode()).decode()
    except (InvalidToken, ValueError, TypeError, UnicodeError):
        raise ValueError(gettext('2FA-nøkkelen kunne ikke leses. Bruk en gjenopprettingskode eller lokal gjenoppretting.')) from None


def _locked_factor(user):
    # Reserve SQLite's writer before permission checks/device creation.
    get_user_model().objects.filter(pk=user.pk).update(is_active=F("is_active"))
    current = get_user_model().objects.select_for_update().get(pk=user.pk)
    from .account_security import active_restriction
    if not requires_two_factor(current) or not current.is_active or active_restriction(current):
        raise ValueError(gettext('2FA er bare tilgjengelig for aktive administratorkontoer uten kontosperre.'))
    factor, _ = AdminSecondFactor.objects.select_for_update().get_or_create(user=current)
    return factor


@sensitive_variables()
def _matching_counter(secret, code, *, after=-1):
    code = str(code).strip().replace(" ", "")
    if len(code) != 6 or not code.isascii() or not code.isdecimal():
        return None
    current = int(timezone.now().timestamp()) // 30
    totp = pyotp.TOTP(secret)
    for counter in (current + 1, current, current - 1):
        if counter >= 0 and counter > after and constant_time_compare(totp.at(counter * 30), code):
            return counter
    return None


@_retry_busy_write
@sensitive_variables()
def begin_setup(user):
    with transaction.atomic():
        factor = _locked_factor(user)
        if factor.enabled_at:
            raise ValueError(gettext('2FA er allerede aktivert. Bruk engangskode eller gjenopprettingskode.'))
        secret, nonce = pyotp.random_base32(), secrets.token_urlsafe(32)
        factor.pending_encrypted = _cipher(user.pk).encrypt(secret.encode()).decode()
        factor.pending_nonce, factor.pending_started_at = nonce, timezone.now()
        factor.save(update_fields=["pending_encrypted", "pending_nonce", "pending_started_at"])
    return factor, secret, nonce


@sensitive_variables()
def _pending_secret(factor, nonce):
    if (factor.enabled_at or not nonce or not factor.pending_nonce or not factor.pending_started_at
        or not constant_time_compare(factor.pending_nonce, str(nonce))
        or not timezone.now() - SETUP_AGE <= factor.pending_started_at <= timezone.now()):
        raise ValueError(gettext('Oppsettet er utløpt eller endret. Bekreft passordet og lag et nytt oppsett.'))
    return _decrypt(factor.user_id, factor.pending_encrypted)


@sensitive_variables()
def pending_setup(user, nonce):
    factor = factor_for(user)
    if factor is None:
        raise ValueError(gettext('Start 2FA-oppsettet først.'))
    return _pending_secret(factor, nonce)


def _normal_recovery(code):
    return str(code).strip().replace("-", "").replace(" ", "").lower()


@sensitive_variables()
def _recovery_digest(user_id, code, key=None):
    # Recovery secrets have 128 random bits. Keyed one-way hashes suffice;
    # no plaintext codes or low-entropy password guesses are stored.
    return salted_hmac("envoyatlas.admin-recovery.v1", f"{user_id}:{_normal_recovery(code)}",
        secret=key or settings.SECRET_KEY, algorithm="sha256").hexdigest()


@sensitive_variables()
def _new_recovery(factor):
    codes = []
    for _ in range(RECOVERY_COUNT):
        token = secrets.token_hex(16)
        codes.append("-".join(token[i:i+8] for i in range(0, 32, 8)))
    factor.recovery_hashes = [_recovery_digest(factor.user_id, code) for code in codes]
    return codes


@_retry_busy_write
@sensitive_variables()
def activate(user, nonce, code):
    with transaction.atomic():
        factor = _locked_factor(user)
        secret = _pending_secret(factor, nonce)
        counter = _matching_counter(secret, code)
        if counter is None:
            raise ValueError(gettext('Koden er ugyldig eller utløpt. Bruk en ny kode fra autentiseringsappen.'))
        factor.secret_encrypted = _cipher(user.pk).encrypt(secret.encode()).decode()
        factor.enabled_at, factor.last_counter, factor.version = timezone.now(), counter, uuid.uuid4()
        factor.pending_encrypted, factor.pending_nonce, factor.pending_started_at = "", "", None
        codes = _new_recovery(factor)
        factor.save()
    return factor, codes


@sensitive_variables()
def _consume_code(factor, code):
    if not factor.enabled_at:
        raise ValueError(gettext('Aktiver 2FA på kontoen først.'))
    normal = _normal_recovery(code)
    if len(normal) == 32 and all(char in "0123456789abcdef" for char in normal):
        digests = [_recovery_digest(factor.user_id, normal, key) for key in
            [settings.SECRET_KEY, *getattr(settings, "SECRET_KEY_FALLBACKS", [])]]
        match = next((stored for stored in factor.recovery_hashes if any(constant_time_compare(stored, digest) for digest in digests)), None)
        if match:
            factor.recovery_hashes = [stored for stored in factor.recovery_hashes if stored != match]
            return
    else:
        secret = _decrypt(factor.user_id, factor.secret_encrypted)
        counter = _matching_counter(secret, code, after=factor.last_counter)
        if counter is not None:
            factor.last_counter = counter
            return
    raise ValueError(gettext('Koden er ugyldig, utløpt eller allerede brukt. Vent på en ny kode, eller bruk en ubrukt gjenopprettingskode.'))


@_retry_busy_write
@sensitive_variables()
def verify_factor(user, code):
    with transaction.atomic():
        factor = _locked_factor(user)
        _consume_code(factor, code)
        factor.save(update_fields=["last_counter", "recovery_hashes"])
    return factor


@_retry_busy_write
@sensitive_variables()
def regenerate_recovery(user, code):
    with transaction.atomic():
        factor = _locked_factor(user)
        _consume_code(factor, code)
        codes = _new_recovery(factor)
        factor.version = uuid.uuid4()
        factor.save(update_fields=["last_counter", "recovery_hashes", "version"])
    return factor, codes


def record_password_auth(request):
    request.session["admin_2fa_password"] = {"uid": str(request.user.pk), "hash": request.user.get_session_auth_hash(),
        "at": timezone.now().timestamp()}


def _valid_marker(request, key, age):
    value = request.session.get(key)
    if not isinstance(value, dict):
        return False
    try:
        return (value.get("uid") == str(request.user.pk)
            and constant_time_compare(str(value.get("hash", "")), request.user.get_session_auth_hash())
            and 0 <= timezone.now().timestamp() - float(value.get("at", -1)) <= age)
    except (ValueError, TypeError, OverflowError):
        return False


def password_recent(request):
    return request.user.is_authenticated and _valid_marker(request, "admin_2fa_password", PASSWORD_AGE)


def mark_verified(request, factor):
    if factor.user_id != request.user.pk or not factor.enabled_at:
        raise ValueError(gettext('2FA-verifiseringen tilhører ikke denne kontoen.'))
    request.session.cycle_key()
    request.session["admin_2fa_proof"] = {"uid": str(request.user.pk), "hash": request.user.get_session_auth_hash(),
        "version": str(factor.version), "at": timezone.now().timestamp()}


def verified(request, factor=None):
    # Old app devices/proofs are retained as historical data only. They cannot
    # bypass the current requirement for a code sent to verified admin email.
    from .email_factor import verified as email_verified
    return email_verified(request)


@_retry_busy_write
def reset_factor(user):
    with transaction.atomic():
        factor = _locked_factor(user)
        factor.secret_encrypted = factor.pending_encrypted = factor.pending_nonce = ""
        factor.enabled_at = factor.pending_started_at = None
        factor.recovery_hashes, factor.last_counter, factor.version = [], -1, uuid.uuid4()
        factor.save()
    return factor
