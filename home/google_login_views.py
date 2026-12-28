"""Pages for Sign in with Google (home/google_login.py has the protocol)."""
import time

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login as auth_login
from django.contrib.auth.decorators import login_required
from django.db import IntegrityError
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import google_login as google
from .account_security import request_limit


class GoogleSignupForm(forms.Form):
    username = forms.CharField(label=gettext_lazy("Brukernavn"), max_length=150,
                               validators=[get_user_model().username_validator],
                               widget=forms.TextInput(attrs={"autocomplete": "username"}))
    accept_terms = forms.BooleanField(required=True, error_messages={
        "required": gettext_lazy("Du må godta brukervilkårene for å opprette konto.")})

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].help_text = gettext(
            "Brukes til innlogging og vises til andre til du velger et visningsnavn. Google-navnet ditt brukes ikke.")
        self.fields["accept_terms"].label = gettext(
            "Jeg er minst %(age)s år og godtar brukervilkårene. Jeg har lest personvernerklæringen.") % {
            "age": settings.ACCOUNT_MINIMUM_AGE}

    def clean_username(self):
        from .account_deletion import is_reserved_username
        username = self.cleaned_data["username"].strip()
        if is_reserved_username(username):
            raise forms.ValidationError(gettext("Brukernavn som begynner med «deleted-», er reservert."))
        if get_user_model().objects.filter(username__iexact=username).exists():
            raise forms.ValidationError(gettext("Brukernavnet er allerede i bruk. Velg et annet."))
        return username


def _available():
    if not google.google_login_available():
        raise Http404


def _safe_next(request):
    from .account_views import _safe_next as account_next
    return account_next(request)


@never_cache
@require_GET
def google_start(request):
    _available()
    intent = request.GET.get("intent", "login")
    if intent not in google.INTENTS:
        raise Http404
    next_url = _safe_next(request)
    if intent == "login" and request.user.is_authenticated:
        return redirect(next_url)
    if intent in {"link", "reauth"} and not request.user.is_authenticated:
        return redirect("login")
    if intent == "link" and not google.take_link_permission(request):
        messages.error(request, gettext("Bekreft passordet før du kobler til Google."))
        return redirect("account")
    if intent == "link":
        # The permission is single use; renew it for the callback only.
        google.allow_link(request)
    if not request_limit(request, "google-start", limit=20, seconds=900):
        messages.error(request, gettext("For mange forsøk. Vent 15 minutter og prøv igjen."))
        return redirect("account" if request.user.is_authenticated else "login")
    if intent == "reauth":
        next_url = reverse("account_delete")
    return redirect(google.begin(request.session, intent=intent, next_url=next_url))


def _back(intent):
    return {"link": "account", "reauth": "account_delete"}.get(intent, "login")


@never_cache
@require_GET
def google_callback(request):
    _available()
    try:
        flow = google.take_flow(request.session, request.GET.get("state", ""))
    except google.GoogleLoginError as error:
        messages.error(request, str(error))
        return redirect("account" if request.user.is_authenticated else "login")
    intent = flow["intent"]
    if request.GET.get("error"):
        messages.info(request, gettext("Innloggingen med Google ble avbrutt."))
        return redirect(_back(intent))
    code = request.GET.get("code", "")
    if not code or len(code) > 2048 or not request_limit(request, "google-callback", limit=30, seconds=900):
        messages.error(request, gettext("Innloggingen med Google kunne ikke bekreftes. Prøv igjen."))
        return redirect(_back(intent))
    try:
        claims = google.exchange_code(code, flow)
    except google.GoogleLoginError as error:
        messages.error(request, str(error))
        return redirect(_back(intent))
    if intent == "link":
        return _finish_link(request, claims)
    if intent == "reauth":
        return _finish_reauth(request, claims)
    return _finish_login(request, claims, flow.get("next") or reverse("party_mine"))


def _finish_login(request, claims, next_url):
    identity = google.identity_for(claims["subject"])
    if identity:
        problem = google.login_problem(identity.user)
        if problem:
            messages.error(request, problem)
            return redirect("login")
        auth_login(request, identity.user, backend="django.contrib.auth.backends.ModelBackend")
        for key in ("admin_2fa_proof", "email_2fa_proof", "email_2fa_attempts"):
            request.session.pop(key, None)
        google.record_login(identity, claims)
        google.mark_reauth(request)
        return redirect(next_url)
    if request.user.is_authenticated:
        return redirect("account")
    if not claims["email"] or not claims["email_verified"]:
        messages.error(request, gettext("Google-kontoen må ha en bekreftet e-postadresse."))
        return redirect("login")
    if google.email_in_use(claims["email"]):
        messages.error(request, gettext("Det finnes allerede en konto med denne e-postadressen. Logg inn med brukernavn og passord, og koble til Google fra kontosiden."))
        return redirect("login")
    request.session[google.SIGNUP_KEY] = {"subject": claims["subject"], "email": claims["email"],
                                          "at": time.time(), "next": next_url}
    return redirect("google_login_finish")


def _pending_signup(request):
    pending = request.session.get(google.SIGNUP_KEY)
    try:
        if isinstance(pending, dict) and 0 <= time.time() - float(pending.get("at", -1)) <= google.SIGNUP_AGE:
            return pending
    except (TypeError, ValueError):
        pass
    request.session.pop(google.SIGNUP_KEY, None)
    return None


@never_cache
@require_http_methods(["GET", "POST"])
def google_finish(request):
    _available()
    pending = _pending_signup(request)
    if request.user.is_authenticated:
        return redirect("account")
    if not pending:
        messages.error(request, gettext("Innloggingen med Google tok for lang tid. Prøv igjen."))
        return redirect("register")
    form = GoogleSignupForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        if not request_limit(request, "registration", limit=5, seconds=900):
            form.add_error(None, gettext("For mange registreringsforsøk. Vent 15 minutter og prøv igjen."))
        elif form.is_valid():
            if google.identity_for(pending["subject"]) or google.email_in_use(pending["email"]):
                request.session.pop(google.SIGNUP_KEY, None)
                messages.error(request, gettext("Det finnes allerede en konto med denne e-postadressen. Logg inn med brukernavn og passord, og koble til Google fra kontosiden."))
                return redirect("login")
            try:
                user = google.create_google_user(username=form.cleaned_data["username"], subject=pending["subject"],
                                                 email=pending["email"], terms_version=settings.LEGAL_TERMS_VERSION)
            except IntegrityError:
                form.add_error("username", gettext("Brukernavnet er allerede i bruk. Velg et annet."))
            except ValueError as error:
                form.add_error(None, str(error))
            else:
                request.session.pop(google.SIGNUP_KEY, None)
                auth_login(request, user, backend="django.contrib.auth.backends.ModelBackend")
                google.mark_reauth(request)
                messages.success(request, gettext("Kontoen er opprettet med Google. Velkommen!"))
                return redirect(pending.get("next") or "party_mine")
    return render(request, "home/account_google_finish.html", {"form": form, "google_email": pending["email"]},
                  status=400 if request.method == "POST" and form.errors else 200)


def _finish_link(request, claims):
    if not request.user.is_authenticated:
        return redirect("login")
    if not google.take_link_permission(request):
        messages.error(request, gettext("Bekreft passordet før du kobler til Google."))
        return redirect("account")
    try:
        google.link_identity(request.user, claims)
    except google.GoogleLoginError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, gettext("Google-kontoen er koblet til. Nå kan du også logge inn med Google."))
    return redirect("account")


def _finish_reauth(request, claims):
    if not request.user.is_authenticated:
        return redirect("login")
    identity = google.identity_for(claims["subject"])
    if not identity or identity.user_id != request.user.pk:
        messages.error(request, gettext("Det var ikke Google-kontoen som er koblet til denne kontoen."))
        return redirect("account_delete")
    google.mark_reauth(request)
    messages.success(request, gettext("Bekreftet med Google."))
    return redirect("account_delete")


@login_required
@sensitive_post_parameters("current_password")
@never_cache
@require_POST
def google_link(request):
    _available()
    if request.user.is_staff or request.user.is_superuser:
        messages.error(request, gettext("Administratorkontoer kan ikke kobles til Google."))
        return redirect("account")
    if not request_limit(request, "google-link", limit=5, seconds=900, identity=str(request.user.pk)):
        messages.error(request, gettext("For mange forsøk. Vent 15 minutter og prøv igjen."))
        return redirect("account")
    if not request.user.check_password(request.POST.get("current_password", "")):
        messages.error(request, gettext("Passordet er feil."))
        return redirect("account")
    google.allow_link(request)
    return redirect(reverse("google_login_start") + "?intent=link")


@login_required
@sensitive_post_parameters("current_password")
@never_cache
@require_POST
def google_unlink(request):
    from .account_models import GoogleIdentity
    identity = GoogleIdentity.objects.filter(user=request.user).first()
    if not identity:
        return redirect("account")
    if not request.user.has_usable_password():
        messages.error(request, gettext("Lag et passord med «Tilbakestill passord» før du kobler fra Google. Ellers kan du ikke logge inn."))
        return redirect("account")
    if not request_limit(request, "google-link", limit=5, seconds=900, identity=str(request.user.pk)):
        messages.error(request, gettext("For mange forsøk. Vent 15 minutter og prøv igjen."))
        return redirect("account")
    if not request.user.check_password(request.POST.get("current_password", "")):
        messages.error(request, gettext("Passordet er feil."))
        return redirect("account")
    identity.delete()
    messages.success(request, gettext("Google-kontoen er koblet fra."))
    return redirect("account")
