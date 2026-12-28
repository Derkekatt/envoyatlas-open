"""Mandatory email challenges for administrator accounts only."""
from django.utils.translation import gettext, gettext_lazy
import secrets
from functools import wraps

from django import forms
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError, OperationalError
from django.http import HttpResponse, HttpResponseForbidden
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods

from . import email_factor
from .account_models import AccountSecurity
from .account_security import request_limit
from .two_factor import requires_two_factor


class EmailCodeForm(forms.Form):
    code = forms.CharField(
        label=gettext_lazy('Sekssifret kode fra e-posten'), max_length=12,
        widget=forms.PasswordInput(attrs={"autocomplete": "one-time-code", "inputmode": "numeric"}),
    )


def _private(view):
    @wraps(view)
    @sensitive_variables()
    def wrapped(request, *args, **kwargs):
        if not requires_two_factor(request.user):
            return HttpResponseForbidden(gettext('E-postbasert 2FA er bare for administratorkontoer. Vanlige spillere logger inn med passord.'))
        try:
            response = view(request, *args, **kwargs)
        except (OperationalError, IntegrityError):
            response = HttpResponse(gettext('Bekreftelsen kunne ikke lagres nå. Vent litt og prøv igjen.'), status=409)
        except ValueError:
            response = HttpResponse(gettext('Bekreftelsen er utløpt eller endret. Last siden på nytt.'), status=400)
        response["Referrer-Policy"] = "same-origin"
        response["X-Robots-Tag"] = gettext('noindex, nofollow, noarchive')
        return response
    return login_required(never_cache(wrapped))


def _attempt(request, purpose):
    attempts = request.session.get("email_2fa_attempts", {})
    attempt = attempts.get(purpose, {})
    if not isinstance(attempt, dict) or attempt.get("uid") != str(request.user.pk):
        attempt = {"uid": str(request.user.pk), "nonce": secrets.token_urlsafe(32)}
    return attempt


def _store_attempt(request, purpose, attempt):
    attempts = request.session.get("email_2fa_attempts", {})
    attempts[purpose] = attempt
    request.session["email_2fa_attempts"] = attempts


@sensitive_variables()
def _send(request, purpose):
    if not request_limit(request, "email-2fa-send", limit=5, seconds=900, identity=str(request.user.pk)):
        raise ValueError(gettext('For mange utsendinger. Vent 15 minutter og prøv igjen.'))
    attempt = _attempt(request, purpose)
    # Save only the attempt identifier, never the email code, in the session.
    _store_attempt(request, purpose, attempt)
    challenge = email_factor.issue_challenge(request.user, attempt["nonce"], purpose)
    attempt["challenge"] = str(challenge)
    _store_attempt(request, purpose, attempt)


@sensitive_variables()
def _consume(request, purpose, code):
    attempt = _attempt(request, purpose)
    factor = email_factor.consume_challenge(request.user, attempt["nonce"], attempt.get("challenge"), code, purpose)
    attempts = request.session.get("email_2fa_attempts", {})
    attempts.pop(purpose, None)
    request.session["email_2fa_attempts"] = attempts
    return factor


@sensitive_variables()
def _check_password(request):
    if not request.user.check_password(request.POST.get("current_password", "")):
        raise ValueError(gettext('Gjeldende passord stemmer ikke.'))
    email_factor.record_password_auth(request)


def _destination(request):
    destination = request.session.pop("email_2fa_next", "")
    # Preserve a previously requested page across the migration from app 2FA.
    destination = destination or request.session.pop("admin_2fa_next", "")
    if destination and not destination.startswith(("/accounts/2fa/", "/accounts/email-2fa/")) and url_has_allowed_host_and_scheme(
        destination, allowed_hosts={request.get_host()}, require_https=request.is_secure(),
    ):
        return destination
    return reverse("account")


@_private
@sensitive_post_parameters("current_password", "code")
@require_http_methods(["GET", "POST"])
def settings_view(request):
    # This is a status page, not an optional on/off setting. Administrators
    # cannot turn the requirement off, including through legacy form posts.
    security = AccountSecurity.objects.filter(user=request.user).first()
    return render(request, "home/email_factor_settings.html", {
        "factor": email_factor.factor_for(request.user),
        "delivery_ready": email_factor.delivery_ready(),
        "email_confirmed": email_factor.admin_email_verified(request.user),
        "verified": email_factor.verified(request),
        "security": security,
        "error": gettext('E-postbasert 2FA er obligatorisk for administratorer og kan ikke slås av.') if request.method == "POST" else "",
    }, status=400 if request.method == "POST" else 200)


@_private
@sensitive_post_parameters("current_password", "code")
@sensitive_variables()
@require_http_methods(["GET", "POST"])
def challenge(request):
    if email_factor.local_admin_bypass(request):
        # Never send or consume an email code while the explicit local test
        # exception applies. Its status page explains the temporary policy.
        return redirect("account_email_two_factor")
    if not email_factor.admin_email_verified(request.user):
        return redirect("account_email_two_factor")
    factor = email_factor.factor_for(request.user)
    purpose = "reauth" if request.GET.get("purpose") == "reauth" else "login"
    # First-time administrators complete login before reauthenticating.
    if purpose == "reauth" and not (factor and factor.enabled_at):
        purpose = "login"
    if purpose == "login" and email_factor.verified(request, factor):
        return redirect(_destination(request))
    error, notice, form = "", "", EmailCodeForm()
    require_password = purpose == "reauth" or not email_factor.password_recent(request)
    if request.method == "POST":
        if not request_limit(request, "email-2fa-challenge", limit=10, seconds=900, identity=str(request.user.pk)):
            error = gettext('For mange kodeforsøk. Vent 15 minutter og prøv igjen.')
        else:
            try:
                if request.POST.get("action") == "send":
                    if require_password:
                        _check_password(request)
                    _send(request, purpose)
                    notice = gettext('Koden er sendt til den bekreftede e-postadressen. Den gjelder i fem minutter.')
                elif request.POST.get("action") == "confirm":
                    form = EmailCodeForm(request.POST)
                    if not email_factor.password_recent(request):
                        raise ValueError(gettext('Bekreft passordet og be om en ny kode før du fortsetter.'))
                    if form.is_valid():
                        factor = _consume(request, purpose, form.cleaned_data["code"])
                        email_factor.mark_verified(request, factor)
                        return redirect("account_email" if purpose == "reauth" else _destination(request))
                else:
                    raise ValueError(gettext('Velg «Send kode» eller «Bekreft kode».'))
            except ValueError as exc:
                error = str(exc)
    return render(request, "home/email_factor_challenge.html", {
        "error": error, "notice": notice, "form": form, "purpose": purpose,
        "require_password": require_password, "delivery_ready": email_factor.delivery_ready(),
        "has_challenge": bool(_attempt(request, purpose).get("challenge")),
    })
