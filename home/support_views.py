"""Private support for players, guests and restricted accounts."""
from django.utils.translation import gettext, gettext_lazy
from datetime import timedelta
import hashlib
import secrets

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables

from .account_security import request_limit
from .site_email import delivery_mode, email_configuration, send_system_mail
from .support_models import SiteEmailConfiguration, SupportCase
from .support_service import add_reply, create_case, notify_case

CATEGORIES = [("account", gettext_lazy('Konto og innlogging')), ("game", gettext_lazy('Parti eller spillfeil')),
              ("appeal", gettext_lazy('Klage på moderering')), ("technical", gettext_lazy('Teknisk problem')), ("other", gettext_lazy('Annet'))]
MAIL_STATUS = {"not_configured": gettext_lazy('Saken er lagret. E-postvarsling er ikke konfigurert.'),
    "local_log": gettext_lazy('Saken er lagret. Et lokalt varsel er skrevet til serverloggen; ingen e-post er levert til en innboks.'),
    "test": gettext_lazy('Saken er lagret. Varsel er sendt til testens e-postbackend, ikke en ekte innboks.'),
    "provider": gettext_lazy('Saken er lagret. E-posttjenesten har tatt imot varselet; levering til innboks er ikke bekreftet.'),
    "failed": gettext_lazy('Saken er lagret, men e-postvarslingen feilet. Administrator kan likevel se og behandle den.')}


def support_permission(user):
    return user.is_active and user.is_staff and (user.is_superuser or user.has_perm("home.handle_support"))


class SupportForm(forms.Form):
    subject = forms.CharField(label=gettext_lazy('Emne'), max_length=160)
    category = forms.ChoiceField(label=gettext_lazy('Kategori'), choices=CATEGORIES)
    message = forms.CharField(label=gettext_lazy('Melding'), max_length=4000, widget=forms.Textarea(attrs={"rows": 6}))
    email = forms.EmailField(label=gettext_lazy('Kontaktadresse (privat)'), required=False, max_length=254)
    website = forms.CharField(required=False, widget=forms.HiddenInput)


class ReplyForm(forms.Form):
    body = forms.CharField(label=gettext_lazy('Svar'), max_length=4000, widget=forms.Textarea(attrs={"rows": 5}))


@never_cache
@require_http_methods(["GET", "POST"])
def support_home(request):
    form = SupportForm(request.POST if request.method == "POST" else None,
        initial={"email": request.user.email if request.user.is_authenticated else ""})
    form.fields["email"].required = not request.user.is_authenticated
    if request.method == "POST" and form.is_valid():
        if form.cleaned_data["website"]:
            form.add_error(None, gettext('Henvendelsen kunne ikke registreres. Prøv igjen uten autofyll.'))
        elif not request_limit(request, "support", limit=5, seconds=3600,
                               identity=str(request.user.pk) if request.user.is_authenticated else form.cleaned_data["email"]):
            form.add_error(None, gettext('For mange henvendelser. Vent én time før du prøver igjen.'))
        else:
            if not request.user.is_authenticated and not request.session.get("support_guest_identity"):
                request.session["support_guest_identity"] = secrets.token_urlsafe(32)
            case, created = create_case(request.user, subject=form.cleaned_data["subject"], category=form.cleaned_data["category"],
                message=form.cleaned_data["message"], contact_email=form.cleaned_data["email"],
                guest_identity=request.session.get("support_guest_identity", ""))
            if not request.user.is_authenticated:
                owned = request.session.get("support_guest_cases", [])
                request.session["support_guest_cases"] = list(dict.fromkeys(owned + [str(case.pk)]))[-20:]
            if created:
                notify_case(case)
            messages.success(request, (gettext('Henvendelsen er registrert. Saksnummer: %(case_number)s.') % {'case_number': case.case_number}))
            return redirect("support_case", case_id=case.pk)
    cases = SupportCase.objects.filter(user=request.user) if request.user.is_authenticated else SupportCase.objects.filter(
        pk__in=request.session.get("support_guest_cases", []), user__isnull=True)
    page = Paginator(cases, 12).get_page(request.GET.get("page"))
    return render(request, "home/support_home.html", {"form": form, "case_page": page,
        "public_support_email": email_configuration().public_support_email}, status=400 if request.method == "POST" and form.errors else 200)


@never_cache
@require_http_methods(["GET", "POST"])
def support_case(request, case_id):
    if request.user.is_authenticated:
        case = get_object_or_404(SupportCase, pk=case_id, user=request.user)
    else:
        if str(case_id) not in request.session.get("support_guest_cases", []):
            raise Http404
        case = get_object_or_404(SupportCase, pk=case_id, user__isnull=True)
    form = ReplyForm(request.POST if request.method == "POST" else None)
    if request.method == "POST" and form.is_valid():
        if not request_limit(request, "support-reply", limit=12, seconds=3600, identity=str(case.pk)):
            form.add_error(None, gettext('For mange svar. Vent en stund og prøv igjen.'))
        else:
            add_reply(case.pk, author=request.user if request.user.is_authenticated else None,
                body=form.cleaned_data["body"], status="working" if case.status == "closed" else None)
            return redirect("support_case", case_id=case.pk)
    return render(request, "home/support_case.html", {"case": case, "replies": case.replies.filter(internal=False).select_related("author"),
        "form": form, "mail_status": MAIL_STATUS.get(case.email_status, MAIL_STATUS["not_configured"])},
        status=400 if request.method == "POST" and form.errors else 200)


@login_required
@never_cache
def support_admin(request):
    if not support_permission(request.user):
        raise PermissionDenied
    query = request.GET.get("q", "").strip()[:100]
    cases = SupportCase.objects.select_related("user", "assigned_to")
    if query:
        cases = cases.filter(Q(subject__icontains=query) | Q(contact_email__icontains=query) | Q(user__username__icontains=query))
    if request.GET.get("status") in {"new", "working", "closed"}:
        cases = cases.filter(status=request.GET["status"])
    return render(request, "home/support_admin.html", {"case_page": Paginator(cases, 25).get_page(request.GET.get("page")), "query": query})


class AdminReplyForm(ReplyForm):
    body = forms.CharField(label=gettext_lazy('Svar eller internt notat'), max_length=4000, required=False, widget=forms.Textarea(attrs={"rows": 5}))
    internal = forms.BooleanField(label=gettext_lazy('Internt notat – vises ikke til brukeren'), required=False)
    status = forms.ChoiceField(label=gettext_lazy('Status'), choices=SupportCase._meta.get_field("status").choices)
    assign = forms.BooleanField(label=gettext_lazy('Ta ansvar for saken'), required=False)


@login_required
@never_cache
@require_http_methods(["GET", "POST"])
def support_admin_case(request, case_id):
    if not support_permission(request.user):
        raise PermissionDenied
    case = get_object_or_404(SupportCase, pk=case_id)
    form = AdminReplyForm(request.POST if request.method == "POST" else None, initial={"status": case.status})
    if request.method == "POST" and form.is_valid():
        add_reply(case.pk, author=request.user, **form.cleaned_data)
        messages.success(request, gettext('Saken er oppdatert. Brukeren kan lese svaret i supportsaken.'))
        return redirect("support_admin_case", case_id=case.pk)
    return render(request, "home/support_admin_case.html", {"case": case, "replies": case.replies.select_related("author"), "form": form},
        status=400 if request.method == "POST" and form.errors else 200)


class EmailSettingsForm(forms.ModelForm):
    class Meta:
        model = SiteEmailConfiguration
        fields = ("site_name", "public_support_email", "support_notification_email", "from_email", "from_name", "reply_to_email")


@login_required
@never_cache
@sensitive_post_parameters("receipt_code")
@sensitive_variables("code")
@require_http_methods(["GET", "POST"])
def site_email_settings(request):
    if not (request.user.is_active and request.user.is_superuser):
        raise PermissionDenied
    config = SiteEmailConfiguration.objects.first() or SiteEmailConfiguration()
    action = request.POST.get("action", "save")
    form = EmailSettingsForm(request.POST if request.method == "POST" and action == "save" else None, instance=config)
    if request.method == "POST":
        if action == "save" and form.is_valid():
            row = form.save(commit=False)
            row.updated_by, row.outbound_verified_at, row.test_digest, row.test_sent_at = request.user, None, "", None
            row.save()
            messages.success(request, gettext('Adressene er lagret. Dette oppretter ingen postkasse og bekrefter ikke levering.'))
            return redirect("site_email_settings")
        if action == "test":
            try:
                recipient = forms.EmailField().clean(request.POST.get("test_recipient", ""))
            except ValidationError:
                messages.error(request, gettext('Oppgi en gyldig testmottaker.'))
                return redirect("site_email_settings")
            if not config.pk or not SiteEmailConfiguration.objects.exists() or not config.from_email or not recipient:
                messages.error(request, gettext('Lagre en avsenderadresse og oppgi en gyldig testmottaker først.'))
            elif not request_limit(request, "site-mail-test", limit=3, seconds=3600, identity=str(request.user.pk)):
                messages.error(request, gettext('Høyst tre testmeldinger per time.'))
            elif delivery_mode() != "provider":
                messages.error(request, gettext('Ekte utsending er ikke konfigurert. Lokal logg/test kan ikke bekrefte levering til innboks.'))
            else:
                code = secrets.token_urlsafe(16)
                try:
                    send_system_mail((gettext('%(site_name)s: test av e-postlevering') % {'site_name': config.site_name}), gettext('Åpne nettstedets e-postinnstillinger og skriv inn denne mottakskoden:\n\n') + code,
                        [recipient], sensitive=True)
                except Exception:
                    messages.error(request, gettext('E-posttesten feilet. Ingen levering er bekreftet.'))
                else:
                    updated = SiteEmailConfiguration.objects.filter(pk=1, updated_at=config.updated_at).update(
                        test_digest=hashlib.sha256(code.encode()).hexdigest(), test_sent_at=timezone.now(),
                        test_recipient=recipient, outbound_verified_at=None)
                    if updated:
                        messages.success(request, gettext('E-posttjenesten tok imot testen. Bekreft koden fra mottakerens innboks for å registrere mottak.'))
                    else:
                        messages.error(request, gettext('Innstillingene ble endret under utsendingen. Send en ny test; ingen levering er bekreftet.'))
            return redirect("site_email_settings")
        if action == "confirm":
            if not request_limit(request, "site-mail-confirm", limit=12, seconds=900, identity=str(request.user.pk)):
                messages.error(request, gettext('For mange bekreftelsesforsøk. Vent 15 minutter.'))
                return redirect("site_email_settings")
            code = request.POST.get("receipt_code", "")[:200]
            valid = (delivery_mode() == "provider" and config.test_digest and config.test_sent_at
                and config.test_sent_at > timezone.now() - timedelta(minutes=30)
                and constant_time_compare(config.test_digest, hashlib.sha256(code.encode()).hexdigest()))
            if valid:
                # Consume by compare-and-set: concurrent confirmation and an
                # intervening settings edit cannot re-use an old receipt.
                valid = SiteEmailConfiguration.objects.filter(pk=1, test_digest=config.test_digest,
                    test_sent_at=config.test_sent_at).update(outbound_verified_at=timezone.now(), test_digest="")
            if valid:
                messages.success(request, gettext('Mottak av testmeldingen er bekreftet. Innkommende post til supportadressen må testes separat hos leverandøren.'))
            else:
                messages.error(request, gettext('Koden er ugyldig, utløpt eller allerede brukt. Ingen levering er bekreftet.'))
            return redirect("site_email_settings")
    return render(request, "home/site_email_settings.html", {"form": form, "email_config": config, "delivery_mode": delivery_mode()},
        status=400 if request.method == "POST" and form.errors else 200)

