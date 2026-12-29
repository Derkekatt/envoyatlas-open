"""Explicit confirmation screens for administrative interventions."""
from django.utils.translation import gettext, gettext_lazy
from datetime import timedelta
from functools import wraps

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db import OperationalError
from django.db.models import Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_http_methods

from .moderation_models import ModerationAction
from .moderation_service import (active_actions, administer_party, issue_action,
                                  quarantine_content, revoke_action)
from .models import MapTemplate, Party, StartSetup

# What a list of actions never shows of the games in it; megabytes for each.
PARTY_CONTENT = tuple(f"party__{field.name}" for field in Party._meta.fields if field.get_internal_type() == "JSONField")


def administrator(view):
    @login_required
    @wraps(view)
    def protected(request, *args, **kwargs):
        if not request.user.is_active or not request.user.is_superuser:
            return HttpResponseForbidden(gettext('Bare administratorer med superbrukerrettigheter har tilgang.'))
        return view(request, *args, **kwargs)
    return protected


@administrator
@require_GET
def site_statistics(request):
    """Administrasjon → Statistikk: sums only, never who did what."""
    from .site_stats import overview
    return render(request, "home/moderation_statistics.html", {"stats": overview()})


@login_required
@require_GET
def dashboard(request):
    reviewer = request.user.is_staff and (request.user.has_perm("home.review_report") or request.user.has_perm("home.handle_support"))
    if not request.user.is_superuser and not reviewer:
        return HttpResponseForbidden(gettext('Du har ikke modereringsrettigheter.'))
    return render(request, "home/moderation_dashboard.html", {"may_administer": request.user.is_superuser,
        "may_review_reports": request.user.is_superuser or request.user.has_perm("home.review_report"),
        "may_handle_support": request.user.is_superuser or request.user.has_perm("home.handle_support")})


class ActionForm(forms.Form):
    kind = forms.ChoiceField(label=gettext_lazy('Tiltak'), choices=[choice for choice in ModerationAction.KINDS
        if choice[0] in {"warning", "chat_timeout", "suspended", "banned", "avatar_removed", "name_change"}])
    reason = forms.CharField(label=gettext_lazy('Begrunnelse (synlig for brukeren)'), max_length=1000, widget=forms.Textarea(attrs={"rows": 3}))
    duration_hours = forms.DecimalField(label=gettext_lazy('Varighet i timer (kun midlertidige tiltak)'), min_value=0.0167,
                                       max_value=87600, required=False, decimal_places=4)
    party = forms.ModelChoiceField(label=gettext_lazy('Avgrens chat-timeout til parti (tomt betyr hele nettsiden)'),
        queryset=Party.objects.none(), required=False)
    confirm = forms.BooleanField(label=gettext_lazy('Jeg har kontrollert brukeren og konsekvensene og bekrefter inngrepet.'))

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["party"].queryset = Party.objects.filter(participants__user=user, is_test=False).only("name").distinct()

    def clean(self):
        values = super().clean()
        if values.get("kind") in {"chat_timeout", "suspended"} and not values.get("duration_hours"):
            self.add_error("duration_hours", gettext('Oppgi varighet for et midlertidig tiltak.'))
        if values.get("party") and values.get("kind") != "chat_timeout":
            self.add_error("party", gettext('Bare chat-timeout kan avgrenses til ett parti.'))
        return values


@administrator
@require_GET
def sanctions(request):
    query = ModerationAction.objects.select_related("user", "actor", "party", "reversal").defer(*PARTY_CONTENT).exclude(kind="revoke")
    q = request.GET.get("q", "").strip()[:100]
    if q:
        query = query.filter(Q(user__username__icontains=q) | Q(user__public_profile__display_name__icontains=q) |
                             Q(reason__icontains=q) | Q(party__name__icontains=q))
    state = request.GET.get("state", "active")
    if state == "active":
        query = query.filter(pk__in=active_actions().filter(kind__in=["chat_timeout", "suspended", "banned", "quarantine", "name_change"]).values("pk"))
    elif state == "past":
        query = query.filter(Q(reversal__isnull=False) | Q(expires_at__lte=timezone.now()))
    users = get_user_model().objects.none()
    if q:
        users = get_user_model().objects.filter(Q(username__icontains=q) | Q(public_profile__display_name__icontains=q)).order_by("username")[:20]
    return render(request, "home/moderation_sanctions.html", {"actions_page": Paginator(query, 30).get_page(request.GET.get("page")),
        "q": q, "state": state, "found_users": users})


@administrator
@require_http_methods(["GET", "POST"])
def user_action(request, user_id):
    target = get_object_or_404(get_user_model(), pk=user_id)
    form = ActionForm(request.POST or None, user=target)
    if request.method == "POST" and form.is_valid():
        try:
            values = form.cleaned_data
            hours = values.get("duration_hours")
            issue_action(actor=request.user, user=target, kind=values["kind"], reason=values["reason"],
                expires_at=timezone.now() + timedelta(hours=float(hours)) if hours else None, party=values["party"])
        except (ValueError, ValidationError, OperationalError) as error:
            form.add_error(None, gettext('Databasen er opptatt. Prøv igjen.') if isinstance(error, OperationalError) else error)
        else:
            messages.success(request, gettext('Tiltaket er registrert. Spillhistorikk og enheter er bevart.'))
            return redirect("moderation_sanctions")
    return render(request, "home/moderation_user.html", {"target_user": target, "form": form,
        "history": target.moderation_history.select_related("actor", "party", "reversal").defer(*PARTY_CONTENT)[:30]})


class ConfirmationForm(forms.Form):
    reason = forms.CharField(label=gettext_lazy('Begrunnelse'), max_length=1000, widget=forms.Textarea(attrs={"rows": 3}))
    confirm = forms.BooleanField(label=gettext_lazy('Jeg bekrefter inngrepet etter å ha lest konsekvensene.'))


@administrator
@require_http_methods(["GET", "POST"])
def revoke(request, action_id):
    action = get_object_or_404(ModerationAction, pk=action_id)
    form = ConfirmationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            revoke_action(actor=request.user, action_id=action.pk, reason=form.cleaned_data["reason"])
        except (ValueError, OperationalError) as error:
            form.add_error(None, gettext('Databasen er opptatt. Prøv igjen.') if isinstance(error, OperationalError) else error)
        else:
            messages.success(request, gettext('Tiltaket er opphevet. Beslutningen og begrunnelsen er beholdt i historikken.'))
            return redirect("moderation_sanctions")
    return render(request, "home/moderation_confirm.html", {"heading": gettext('Opphev reaksjon'), "action_record": action,
        "explanation": gettext('Brukeren får tilbake tilgangen tiltaket begrenset. Et nyere kontotiltak oppheves ikke av denne handlingen. Ved karantene gjenopprettes tidligere publisering hvis innholdet fortsatt finnes og ikke er arkivert.'), "form": form})


@administrator
@require_http_methods(["GET", "POST"])
def quarantine(request, kind, target_id):
    model = {"map": MapTemplate, "setup": StartSetup}.get(kind)
    if not model:
        return HttpResponseForbidden(gettext('Ukjent innholdstype.'))
    target = get_object_or_404(model, pk=target_id)
    form = ConfirmationForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            quarantine_content(actor=request.user, kind=kind, target_id=target_id, reason=form.cleaned_data["reason"])
        except (ValueError, OperationalError) as error:
            form.add_error(None, gettext('Databasen er opptatt. Prøv igjen.') if isinstance(error, OperationalError) else error)
        else:
            messages.success(request, gettext('Publiseringen er satt i karantene. Låste kart og oppsett i eksisterende partier er bevart.'))
            return redirect("moderation_sanctions")
    return render(request, "home/moderation_confirm.html", {"heading": gettext('Sett publisering i karantene: ') + target.name,
        "explanation": gettext('Innholdet fjernes fra offentlig søk og kopiering. Eieren beholder sitt utkast, men kan ikke publisere igjen før karantenen oppheves. Eksisterende partier og låste versjoner beholdes.'), "form": form})


@administrator
@require_GET
def parties(request):
    query = Party.objects.filter(status__in=["waiting", "running"]).only("name", "status", "is_test", "position_data").order_by("name")
    q = request.GET.get("q", "").strip()[:100]
    if q:
        query = query.filter(name__icontains=q)
    return render(request, "home/moderation_parties.html", {"parties_page": Paginator(query, 30).get_page(request.GET.get("page")), "q": q})


class PartyActionForm(ConfirmationForm):
    expected_phase = forms.CharField(widget=forms.HiddenInput)
    expected_status = forms.CharField(widget=forms.HiddenInput)


class PartySurrenderForm(PartyActionForm):
    """Choose the player first; the reason is shown to everyone in the party."""
    participant = forms.ChoiceField(label=gettext_lazy('Spiller som skal overgi seg'))
    field_order = ["participant", "reason", "confirm"]

    def __init__(self, *args, party, **kwargs):
        super().__init__(*args, **kwargs)
        from .profiles import public_profile
        names = {row["id"]: row.get("name", row["id"]) for row in party.setup_snapshot.get("nations", [])}
        active = party.participants.filter(surrendered_at__isnull=True).exclude(nation=None).select_related("user").order_by("nation")
        self.fields["participant"].choices = [("", gettext_lazy('Velg en spiller'))] + [
            (str(row.pk), names.get(row.nation, row.nation) + " – " + public_profile(row.user, party=party, nation=row.nation)["display_name"])
            for row in active]
        self.fields["reason"].help_text = gettext_lazy('Begrunnelsen vises for alle i partiet, i felles partichat.')


@administrator
@require_http_methods(["GET", "POST"])
def party_action(request, party_id, action):
    if action not in {"cancel", "phase", "victory", "surrender"}:
        return HttpResponseForbidden(gettext('Ukjent partiinngrep.'))
    party = get_object_or_404(Party, pk=party_id)
    from .gameplay import phase_key
    from .party_rules import victory_description
    initial = {"expected_phase": phase_key(party), "expected_status": party.status}
    form = (PartySurrenderForm(request.POST or None, initial=initial, party=party) if action == "surrender"
            else PartyActionForm(request.POST or None, initial=initial))
    decision = None
    if request.method == "POST" and form.is_valid():
        try:
            decision = administer_party(actor=request.user, party_id=party.pk, action=action,
                reason=form.cleaned_data["reason"], expected_phase=form.cleaned_data["expected_phase"],
                expected_status=form.cleaned_data["expected_status"], participant_id=form.cleaned_data.get("participant"))
        except (ValueError, OperationalError, OSError) as error:
            form.add_error(None, gettext('Databasen er opptatt. Ingen inngrep er bekreftet; kontroller partiet og prøv igjen.') if isinstance(error, OperationalError) else error)
        else:
            party.refresh_from_db()
            messages.success(request, gettext('Inngrepet er registrert og deltakerne får en systemmelding.'))
    labels = {"cancel": gettext('Avbryt parti'), "phase": gettext('Behandle gjeldende fase'), "victory": gettext('Kontroller seiersreglene'),
              "surrender": gettext('Tving en spiller til å overgi seg')}
    return render(request, "home/moderation_party.html", {"party": party, "heading": labels[action],
        "action_kind": action, "form": form, "decision": decision, "victory_rules": victory_description(party)})


@login_required
@require_GET
def my_notices(request):
    return render(request, "home/moderation_notices.html", {"actions_page": Paginator(
        ModerationAction.objects.filter(user=request.user, kind__in=["warning", "chat_timeout", "suspended", "banned", "name_change", "avatar_removed", "quarantine", "revoke", "party_surrender"]).select_related("party", "reversal"),
        30).get_page(request.GET.get("page"))})
