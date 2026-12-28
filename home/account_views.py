"""Small account flow using Django's password and session handling."""
import unicodedata

from django.utils.translation import gettext, gettext_lazy

from django.contrib import messages
from django.contrib.auth import get_user_model, login as auth_login, logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import AuthenticationForm, PasswordResetForm, UserCreationForm
from django.contrib.auth.views import PasswordResetView
from django.core.exceptions import ValidationError
from django.db import IntegrityError
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters
from django import forms

from .profiles import public_profile, update_profile
from .social_models import Profile
from .account_models import AccountSecurity
from .account_security import (active_restriction, confirm_verification, create_registered_user, needs_verification,
                               request_limit, send_verification, verification_row)


class ProfileForm(forms.Form):
    display_name = forms.CharField(label=gettext_lazy('Offentlig visningsnavn'), max_length=80)
    avatar = forms.FileField(label=gettext_lazy('Nytt profilbilde (PNG/JPG, høyst 2 MB)'), required=False,
                             widget=forms.ClearableFileInput(attrs={"accept": "image/png,image/jpeg"}))
    remove_avatar = forms.BooleanField(label=gettext_lazy('Fjern profilbildet og bruk standardikon'), required=False)
    show_presence = forms.BooleanField(label=gettext_lazy('Vis når jeg nylig har vært aktiv'), required=False)


class RegistrationForm(UserCreationForm):
    email = forms.EmailField(label=gettext_lazy('E-postadresse (vises bare til deg)'), max_length=254,
                             widget=forms.EmailInput(attrs={"autocomplete": "email"}))
    accept_terms = forms.BooleanField(required=True, error_messages={
        "required": gettext_lazy('Du må godta brukervilkårene for å opprette konto.')})

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].label = gettext('Brukernavn')
        self.fields["username"].widget.attrs["autocomplete"] = "username"
        self.fields["password1"].label = gettext('Passord')
        self.fields["password2"].label = gettext('Gjenta passord')
        from django.conf import settings
        self.fields["accept_terms"].label = gettext(
            'Jeg er minst %(age)s år og godtar brukervilkårene. Jeg har lest personvernerklæringen.') % {
            "age": settings.ACCOUNT_MINIMUM_AGE}

    def clean_username(self):
        from .account_deletion import is_reserved_username
        username = super().clean_username()
        if is_reserved_username(username):
            raise ValidationError(gettext('Brukernavn som begynner med «deleted-», er reservert.'))
        return username


class AccountDeletionForm(forms.Form):
    confirm_username = forms.CharField(label=gettext_lazy('Skriv brukernavnet ditt for å bekrefte'), max_length=150,
                                       widget=forms.TextInput(attrs={"autocomplete": "off"}))
    current_password = forms.CharField(label=gettext_lazy('Passord'), strip=False,
                                       widget=forms.PasswordInput(attrs={"autocomplete": "current-password"}))

    def __init__(self, *args, has_password=True, **kwargs):
        super().__init__(*args, **kwargs)
        if not has_password:
            del self.fields["current_password"]


class LoginForm(AuthenticationForm):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["username"].label = gettext('Brukernavn')
        self.fields["password"].label = gettext('Passord')
        self.fields["username"].widget.attrs["autocomplete"] = "username"
        self.fields["password"].widget.attrs["autocomplete"] = "current-password"

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        restriction = active_restriction(user)
        if restriction:
            from django.utils import timezone
            until = (gettext(' Utløper ') + timezone.localtime(restriction.expires_at).strftime('%d.%m.%Y %H:%M') + ".") if restriction.expires_at else gettext(' Gjelder til administrator opphever sperren.')
            raise ValidationError(gettext('Kontoen er sperret. %(reason)s%(until)s Kontakt support via menyen eller /support/.'), code="restricted",
                                  params={"reason": restriction.reason or gettext('Kontotiltak registrert av administrator.'), "until": until})


class EmailForm(forms.Form):
    email = forms.EmailField(label=gettext_lazy('E-postadresse'), max_length=254,
                             widget=forms.EmailInput(attrs={"autocomplete": "email"}))


def _folded(address):
    """For comparing addresses: two that only look alike must not match (Unicode TR 36, as in Django)."""
    return unicodedata.normalize("NFKC", address).casefold()


class VerifiedPasswordResetForm(PasswordResetForm):
    def send_mail(self, subject_template_name, email_template_name, context, from_email, to_email, html_email_template_name=None):
        import logging
        from django.template.loader import render_to_string
        from .site_email import email_configuration, send_system_mail
        context = {**context, "site_name": email_configuration().site_name}
        subject = "".join(render_to_string(subject_template_name, context).splitlines())
        body = render_to_string(email_template_name, context)
        try:
            send_system_mail(subject, body, [to_email], sensitive=True)
        except Exception:
            # Preserve the same public response for unknown and known accounts.
            logging.getLogger(__name__).error(gettext('Passordmelding kunne ikke leveres av konfigurert e-posttjeneste.'))

    def get_users(self, email):
        """Everyone who has confirmed this address, also before the first password.

        Django leaves out accounts without a password, but an account made with
        Google or Discord gets its first password right here. An old unverified
        address must not silently become a recovery method, and a deleted
        account is neither active nor confirmed.
        """
        wanted = _folded(email)
        return (user for user in get_user_model().objects.filter(
                    email__iexact=email, is_active=True, account_security__email_verified_at__isnull=False)
                if _folded(user.email) == wanted)


class AccountPasswordResetView(PasswordResetView):
    template_name = "home/account_password_reset.html"
    email_template_name = "home/account_password_reset_email.txt"
    subject_template_name = "home/account_password_reset_subject.txt"
    form_class = VerifiedPasswordResetForm
    success_url = "/accounts/password/reset/sent/"

    def form_valid(self, form):
        if request_limit(self.request, "password-reset", limit=5, seconds=900,
                         identity=form.cleaned_data["email"]):
            # A configured origin prevents Host-header poisoning of reset links.
            from django.conf import settings
            from urllib.parse import urlsplit
            origin = urlsplit(getattr(settings, "ACCOUNT_SITE_URL", "http://127.0.0.1:8001"))
            form.save(use_https=origin.scheme == "https", domain_override=origin.netloc,
                      token_generator=self.token_generator,
                      from_email=self.from_email, email_template_name=self.email_template_name,
                      subject_template_name=self.subject_template_name, request=self.request,
                      html_email_template_name=self.html_email_template_name,
                      extra_email_context=self.extra_email_context)
        # Same response for unknown, limited, unverified and existing accounts.
        return redirect(self.get_success_url())


def _safe_next(request):
    destination = request.POST.get("next", request.GET.get("next", ""))
    if destination and url_has_allowed_host_and_scheme(
        destination,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return destination
    return reverse("party_mine")


@sensitive_post_parameters("password1", "password2", "email")
@never_cache
@require_http_methods(["GET", "POST"])
def register(request):
    destination = _safe_next(request)
    if request.user.is_authenticated:
        return redirect(destination)
    form = RegistrationForm(request.POST if request.method == "POST" else None)
    if request.method == "POST":
        if not request_limit(request, "registration", limit=5, seconds=900):
            form.add_error(None, gettext('For mange registreringsforsøk. Vent 15 minutter og prøv igjen.'))
        elif form.is_valid():
            from django.conf import settings
            try:
                user = create_registered_user(username=form.cleaned_data["username"],
                                              password=form.cleaned_data["password1"],
                                              terms_version=settings.LEGAL_TERMS_VERSION)
            except IntegrityError:
                form.add_error("username", gettext('Brukernavnet er allerede i bruk. Velg et annet.'))
                return render(request, "home/account_register.html", {"form": form, "next": destination})
            except ValueError as error:
                form.add_error(None, str(error))
                return render(request, "home/account_register.html", {"form": form, "next": destination}, status=429)
            try:
                send_verification(user, form.cleaned_data["email"], new_account=True)
            except ValueError as error:
                messages.warning(request, str(error))
            auth_login(request, user)
            request.session["account_return_to"] = destination
            messages.success(request, gettext('Kontoen er opprettet. Bekreft e-postadressen før du oppretter eller deltar i partier.'))
            return redirect("account_email")
    return render(request, "home/account_register.html", {"form": form, "next": destination})


@sensitive_post_parameters("password")
@never_cache
@require_http_methods(["GET", "POST"])
def login(request):
    destination = _safe_next(request)
    if request.user.is_authenticated:
        return redirect(destination)
    form = LoginForm(request, data=request.POST if request.method == "POST" else None)
    if request.method == "POST":
        if not request_limit(request, "login", limit=15, seconds=900, identity=request.POST.get("username", "")):
            form.add_error(None, gettext('For mange innloggingsforsøk. Vent 15 minutter og prøv igjen.'))
        elif form.is_valid():
            auth_login(request, form.get_user())
            request.session.pop("admin_2fa_proof", None)
            request.session.pop("email_2fa_proof", None)
            request.session.pop("email_2fa_attempts", None)
            from .email_factor import (local_admin_bypass, requires_email_factor,
                                       record_password_auth as email_password_auth)
            if requires_email_factor(request.user):
                if local_admin_bypass(request):
                    return redirect("account_email" if needs_verification(request.user) else destination)
                email_password_auth(request)
                request.session["email_2fa_next"] = destination
                return redirect("account_email_two_factor_verify")
            if needs_verification(form.get_user()):
                request.session["account_return_to"] = destination
            return redirect("account_email" if needs_verification(form.get_user()) else destination)
    return render(request, "home/account_login.html", {"form": form, "next": destination})


@require_POST
def logout(request):
    auth_logout(request)
    messages.success(request, gettext('Du er logget ut.'))
    return redirect("home")


@login_required
@require_http_methods(["GET", "POST"])
def account(request):
    profile, _ = Profile.objects.get_or_create(user=request.user)
    initial = {"display_name": profile.display_name or request.user.get_username(), "show_presence": profile.show_presence}
    form = ProfileForm(request.POST or None, request.FILES or None, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            update_profile(request.user, **form.cleaned_data)
        except ValueError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, gettext('Profilen er lagret. Brukernavnet for innlogging er uendret.'))
            return redirect("account")
    from .account_models import GoogleIdentity
    from .commitment import commitment_exempt, commitment_history, commitment_score
    from .cosmetics_views import account_context as cosmetics_context
    return render(request, "home/account_profile.html", {
        "form": form, "public": public_profile(request.user), "cosmetics": cosmetics_context(request.user),
        "commitment_exempt": commitment_exempt(request.user), "commitment_score": commitment_score(request.user),
        "commitment_history": commitment_history(request.user),
        "google_identity": GoogleIdentity.objects.filter(user=request.user).first(),
        "has_password": request.user.has_usable_password(),
        **_discord_context(request.user),
    }, status=400 if request.method == "POST" and form.errors else 200)


def _discord_context(user):
    from .discord_accounts import can_unlink
    from .discord_api import enabled, install_url
    from .discord_models import DiscordAccount
    account = DiscordAccount.objects.filter(user=user).first()
    return {"discord_account": account, "discord_available": enabled(),
            "discord_install_url": install_url() if enabled() else "",
            "discord_can_unlink": bool(account and can_unlink(user))}


@login_required
@sensitive_post_parameters("current_password")
@never_cache
@require_http_methods(["GET", "POST"])
def account_delete(request):
    from .account_deletion import delete_account, deletion_blockers
    from .google_login import google_login_available, recent_google_reauth
    user = request.user
    blockers = deletion_blockers(user)
    has_password = user.has_usable_password()
    form = AccountDeletionForm(request.POST if request.method == "POST" else None, has_password=has_password)
    if request.method == "POST" and not blockers:
        if not request_limit(request, "account-delete", limit=5, seconds=900, identity=str(user.pk)):
            form.add_error(None, gettext('For mange forsøk. Vent 15 minutter og prøv igjen.'))
        elif form.is_valid():
            if form.cleaned_data["confirm_username"].strip() != user.get_username():
                form.add_error("confirm_username", gettext('Brukernavnet stemmer ikke med kontoen.'))
            elif has_password and not user.check_password(form.cleaned_data["current_password"]):
                form.add_error("current_password", gettext('Passordet er feil.'))
            elif not has_password and not recent_google_reauth(request):
                form.add_error(None, gettext('Bekreft med Google før du sletter kontoen.'))
            else:
                try:
                    delete_account(user)
                except ValueError as error:
                    form.add_error(None, str(error))
                else:
                    auth_logout(request)
                    messages.success(request, gettext('Kontoen er slettet. Takk for at du spilte EnvoyAtlas.'))
                    return redirect("home")
    from .discord_models import DiscordAccount
    return render(request, "home/account_delete.html", {
        "form": form, "blockers": blockers, "has_password": has_password,
        "google_available": google_login_available(), "google_confirmed": recent_google_reauth(request),
        "discord_only": not has_password and DiscordAccount.objects.filter(user=user, created_from_discord=True).exists(),
    }, status=400 if request.method == "POST" and (blockers or form.errors) else 200)


@login_required
@sensitive_post_parameters("current_password", "email", "code")
@never_cache
@require_http_methods(["GET", "POST"])
def email_settings(request):
    from . import email_factor
    security = AccountSecurity.objects.filter(user=request.user).first()
    initial = {"email": (security.pending_email if security else "") or request.user.email}
    form = EmailForm(request.POST if request.method == "POST" else None, initial=initial)
    if request.method == "POST":
        if email_factor.local_admin_bypass(request):
            from django.http import HttpResponseForbidden
            return HttpResponseForbidden(
                gettext('E-postinnstillinger er skrivebeskyttet mens det midlertidige lokale 2FA-unntaket brukes.')
            )
        if not request_limit(request, "email-verification", limit=5, seconds=900,
                             identity=str(request.user.pk)):
            form.add_error(None, gettext('For mange e-postforsøk. Vent 15 minutter og prøv igjen.'))
        elif form.is_valid():
            # Changing recovery information requires the current password.
            # New accounts without an active address may resend without it.
            if ((request.user.email or email_factor.requires_email_factor(request.user))
                    and not request.user.check_password(request.POST.get("current_password", ""))):
                form.add_error(None, gettext('Skriv gjeldende passord for å bekrefte eller bytte e-postadresse.'))
            else:
                try:
                    if email_factor.requires_email_factor(request.user):
                        email_factor.record_password_auth(request)
                    send_verification(request.user, form.cleaned_data["email"],
                        second_factor_proof=request.session.get("email_2fa_proof"),
                        bootstrap_password_proof=request.session.get("email_2fa_password"))
                except ValueError as error:
                    form.add_error(None, str(error))
                else:
                    messages.success(request, gettext('Bekreftelseslenken er sendt til e-posttjenesten. Den aktive adressen endres først når du bekrefter.'))
                    return redirect("account_email")
    from django.conf import settings
    return render(request, "home/account_email.html", {
        "form": form, "security": security, "verification_required": needs_verification(request.user),
        "console_email": (not email_factor.requires_email_factor(request.user)
            and settings.EMAIL_BACKEND == "django.core.mail.backends.console.EmailBackend"),
        "app_second_factor": False,
        "email_second_factor": email_factor.requires_email_factor(request.user),
        "fresh_email_factor": email_factor.verified(request, fresh=True),
        "admin_email_bootstrap": email_factor.admin_email_bootstrap_allowed(request.user),
        "admin_delivery_ready": email_factor.delivery_ready(),
    })


@never_cache
@require_http_methods(["GET", "POST"])
def confirm_email(request, token):
    # GET is a confirmation screen; mail scanners cannot consume the token.
    try:
        row = verification_row(token)
        if request.method == "POST":
            user = confirm_verification(token)
            messages.success(request, gettext('E-postadressen er bekreftet. Du kan nå fortsette.'))
            if request.user.is_authenticated and request.user.pk == user.pk:
                destination = request.session.pop("account_return_to", "")
                if destination and url_has_allowed_host_and_scheme(destination, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
                    return redirect(destination)
                return redirect("account")
            return redirect("login")
    except ValueError as error:
        return render(request, "home/account_email_confirm.html", {"error": str(error)}, status=400)
    return render(request, "home/account_email_confirm.html", {"valid": True})
