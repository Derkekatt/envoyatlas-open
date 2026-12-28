"""Sign in with Google: OpenID Connect authorization code flow with PKCE.

The ID token comes straight from Google's token endpoint over TLS, in a
request authenticated with the client secret. Google's OpenID Connect guide
says such a token can be used without checking its signature locally; the
claims are still checked (issuer, audience, expiry and nonce).

Only Google's stable account ID ("sub") and the e-mail address are stored.
Access tokens, names and pictures are never requested or kept. Administrator
accounts keep password + e-mail code and cannot use Google.
"""
import base64
import binascii
import hashlib
import json
import secrets
import time
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = {"https://accounts.google.com", "accounts.google.com"}
FLOW_KEY = "google_oauth"
SIGNUP_KEY = "google_signup"
LINK_KEY = "google_link_ok"
REAUTH_KEY = "google_reauth"
FLOW_AGE = 600
SIGNUP_AGE = 1800
REAUTH_AGE = 600
INTENTS = {"login", "link", "reauth"}


class GoogleLoginError(Exception):
    pass


def google_login_available():
    return bool(getattr(settings, "GOOGLE_LOGIN_ENABLED", False)
                and getattr(settings, "GOOGLE_OAUTH_CLIENT_ID", "")
                and getattr(settings, "GOOGLE_OAUTH_CLIENT_SECRET", ""))


def redirect_uri():
    # Must match the address registered at Google exactly; never the Host header.
    return getattr(settings, "ACCOUNT_SITE_URL", "http://127.0.0.1:8001").rstrip("/") + reverse("google_login_callback")


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _failed():
    return GoogleLoginError(gettext("Innloggingen med Google kunne ikke bekreftes. Prøv igjen."))


def begin(session, *, intent, next_url):
    if intent not in INTENTS:
        raise _failed()
    state, nonce, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    session[FLOW_KEY] = {"state": state, "nonce": nonce, "verifier": verifier, "intent": intent,
                         "next": next_url, "at": time.time()}
    return AUTHORIZE_URL + "?" + urlencode({
        "client_id": settings.GOOGLE_OAUTH_CLIENT_ID, "redirect_uri": redirect_uri(), "response_type": "code",
        "scope": "openid email", "state": state, "nonce": nonce, "prompt": "select_account",
        "code_challenge": _b64(hashlib.sha256(verifier.encode("ascii")).digest()), "code_challenge_method": "S256"})


def take_flow(session, state):
    """One use only: the stored flow is removed whatever the outcome."""
    flow = session.pop(FLOW_KEY, None)
    if not isinstance(flow, dict) or not state or not constant_time_compare(str(flow.get("state", "")), str(state)):
        raise _failed()
    try:
        fresh = 0 <= time.time() - float(flow.get("at", -1)) <= FLOW_AGE
    except (TypeError, ValueError):
        fresh = False
    if not fresh or flow.get("intent") not in INTENTS:
        raise GoogleLoginError(gettext("Innloggingen med Google tok for lang tid. Prøv igjen."))
    return flow


def verify_claims(claims, flow, *, now=None):
    now = time.time() if now is None else now
    if not isinstance(claims, dict) or claims.get("iss") not in ISSUERS:
        raise _failed()
    if claims.get("aud") != settings.GOOGLE_OAUTH_CLIENT_ID:
        raise _failed()
    try:
        expires, issued = float(claims["exp"]), float(claims.get("iat", now))
    except (KeyError, TypeError, ValueError):
        raise _failed() from None
    if expires < now - 60 or issued > now + 300:
        raise _failed()
    if not constant_time_compare(str(claims.get("nonce", "")), str(flow.get("nonce", ""))):
        raise _failed()
    subject = str(claims.get("sub", ""))
    if not subject or len(subject) > 255:
        raise _failed()
    return {"subject": subject, "email": str(claims.get("email", "")).strip().lower()[:254],
            "email_verified": claims.get("email_verified") in (True, "true")}


def exchange_code(code, flow):
    body = urlencode({"code": code, "client_id": settings.GOOGLE_OAUTH_CLIENT_ID,
                      "client_secret": settings.GOOGLE_OAUTH_CLIENT_SECRET, "redirect_uri": redirect_uri(),
                      "grant_type": "authorization_code", "code_verifier": flow["verifier"]}).encode("ascii")
    request = Request(TOKEN_URL, data=body, method="POST", headers={
        "Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    try:
        with urlopen(request, timeout=10) as response:
            payload = json.loads(response.read(65536).decode("utf-8"))
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, UnicodeDecodeError):
        raise GoogleLoginError(gettext("Google svarte ikke som forventet. Prøv igjen om litt.")) from None
    token = payload.get("id_token") if isinstance(payload, dict) else None
    if not isinstance(token, str) or token.count(".") != 2:
        raise _failed()
    segment = token.split(".")[1]
    try:
        claims = json.loads(base64.urlsafe_b64decode((segment + "=" * (-len(segment) % 4)).encode("ascii")))
    except (ValueError, UnicodeDecodeError, binascii.Error):
        raise _failed() from None
    return verify_claims(claims, flow)


def identity_for(subject):
    from .account_models import GoogleIdentity
    return GoogleIdentity.objects.select_related("user").filter(subject=subject).first()


def email_in_use(email):
    return bool(email) and get_user_model().objects.filter(email__iexact=email).exists()


def login_problem(user):
    """Why this account may not sign in with Google, or None."""
    from .account_deletion import is_deleted_account
    from .account_security import active_restriction
    if not user.is_active or is_deleted_account(user):
        return gettext("Kontoen som var koblet til denne Google-kontoen, finnes ikke lenger.")
    if user.is_staff or user.is_superuser:
        return gettext("Administratorkontoer må logge inn med brukernavn, passord og e-postkode.")
    if active_restriction(user):
        return gettext("Kontoen er sperret. Kontakt support via menyen eller /support/.")
    return None


def _marker(user):
    return {"uid": str(user.pk), "at": time.time()}


def _marker_valid(user, marker, age):
    try:
        return (isinstance(marker, dict) and marker.get("uid") == str(user.pk)
                and 0 <= time.time() - float(marker.get("at", -1)) <= age)
    except (TypeError, ValueError):
        return False


def mark_reauth(request):
    request.session[REAUTH_KEY] = _marker(request.user)


def recent_google_reauth(request):
    return _marker_valid(request.user, request.session.get(REAUTH_KEY), REAUTH_AGE)


def allow_link(request):
    request.session[LINK_KEY] = _marker(request.user)


def take_link_permission(request):
    return _marker_valid(request.user, request.session.pop(LINK_KEY, None), FLOW_AGE)


def link_identity(user, claims):
    from .account_models import GoogleIdentity
    if user.is_staff or user.is_superuser:
        raise GoogleLoginError(gettext("Administratorkontoer kan ikke kobles til Google."))
    with transaction.atomic():
        # No-op write: the same per-account lock as the other account writers.
        get_user_model().objects.filter(pk=user.pk).update(is_active=F("is_active"))
        other = GoogleIdentity.objects.filter(subject=claims["subject"]).exclude(user=user).exists()
        if other:
            raise GoogleLoginError(gettext("Denne Google-kontoen er allerede koblet til en annen EnvoyAtlas-konto."))
        existing = GoogleIdentity.objects.filter(user=user).first()
        if existing and existing.subject != claims["subject"]:
            raise GoogleLoginError(gettext("Kontoen er allerede koblet til en annen Google-konto. Koble den fra først."))
        if not existing:
            GoogleIdentity.objects.create(user=user, subject=claims["subject"], email=claims["email"])


def record_login(identity, claims):
    from .account_models import GoogleIdentity
    GoogleIdentity.objects.filter(pk=identity.pk).update(email=claims["email"], last_login_at=timezone.now())


def create_google_user(*, username, subject, email, terms_version):
    from .account_models import AccountSecurity, GoogleIdentity
    from .account_security import consume_limit
    with transaction.atomic():
        if not consume_limit("registration:site", "site", limit=settings.REGISTRATIONS_PER_HOUR, seconds=3600):
            raise ValueError(gettext("Mange oppretter konto akkurat nå. Prøv igjen senere."))
        now = timezone.now()
        # No password: the account signs in with Google until the owner sets one
        # with "Reset password" (the verified address makes that possible).
        user = get_user_model().objects.create_user(username=username, password=None, email=email)
        AccountSecurity.objects.create(user=user, requires_email_verification=True, email_verified_at=now,
                                       terms_version=terms_version, terms_accepted_at=now)
        GoogleIdentity.objects.create(user=user, subject=subject, email=email, last_login_at=now)
    return user
