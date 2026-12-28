"""Player reporting and a private, audited case workbench."""
from django.utils.translation import gettext, gettext_lazy
from functools import wraps

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import OperationalError
from django.db.models import Q
from django.http import Http404, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.dateparse import parse_date
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from .profiles import public_profile
from .report_models import ModerationReport, ReportAudit, REPORT_CATEGORIES, REPORT_STATUSES
from .report_service import (ReportError, audit_access, delete_report, require_reviewer, reviewers,
                             submit_report, target_for, update_report)


def reviewer_required(view):
    @login_required
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        require_reviewer(request.user)
        return view(request, *args, **kwargs)
    return wrapped


def _private(response):
    response["Cache-Control"] = 'no-store, private'
    response["X-Robots-Tag"] = 'noindex, nofollow'
    return response


@login_required
@require_GET
def player_profile(request, user_id):
    user = get_object_or_404(get_user_model(), pk=user_id, is_active=True)
    return _private(render(request, "home/report_profile.html", {"profile_user": user, "profile": public_profile(user)}))


@login_required
@require_http_methods(["GET", "POST"])
def report_create(request, kind, target_id):
    party_id = request.GET.get("party", "")
    # The context isn't trusted, including a hidden party field. Resolve IDs
    # to the actual message/party membership on every request.
    target = target_for(request.user, kind, target_id, party_id=party_id)
    errors, status = [], 200
    if request.method == "POST":
        try:
            report, created = submit_report(request.user, kind, target_id, request.POST.get("category", ""),
                request.POST.get("description", ""), party_id=party_id)
        except ReportError as error:
            errors, status = [str(error)], error.status
        except OperationalError:
            errors, status = [gettext('Databasen er opptatt. Rapporten er ikke bekreftet. Prøv igjen; samme sak opprettes ikke to ganger.')], 409
        else:
            messages.success(request, gettext('Rapporten er registrert.') if created else gettext('Denne rapporten er allerede registrert. Du får samme saksnummer.'))
            return redirect("report_received", case_id=report.pk)
    # Never include private evidence in the ordinary form or page source.
    return _private(render(request, "home/report_form.html", {"target": {"label": target["label"], "kind": kind},
        "categories": REPORT_CATEGORIES, "errors": errors, "values": request.POST}, status=status))


@login_required
@require_GET
def report_received(request, case_id):
    report = get_object_or_404(ModerationReport, pk=case_id, reporter=request.user)
    return _private(render(request, "home/report_received.html", {"report": report}))


@reviewer_required
@require_GET
def moderation_reports(request):
    reports = ModerationReport.objects.select_related("reported_user", "assigned_to")
    filters = {key: request.GET.get(key, "").strip()[:100] for key in
               ("status", "category", "user", "content", "from", "to", "archive")}
    reports = reports.filter(archived=filters["archive"] == "yes")
    if filters["status"] in dict(REPORT_STATUSES):
        reports = reports.filter(status=filters["status"])
    if filters["category"] in dict(REPORT_CATEGORIES):
        reports = reports.filter(category=filters["category"])
    if filters["user"]:
        reports = reports.filter(Q(reported_user__username__icontains=filters["user"]) |
                                  Q(reported_user__public_profile__display_name__icontains=filters["user"]))
    if filters["content"]:
        reports = reports.filter(target_label__icontains=filters["content"])
    for key, expression in (("from", "created_at__date__gte"), ("to", "created_at__date__lte")):
        try:
            date = parse_date(filters[key])
        except ValueError:
            date = None
        if date:
            reports = reports.filter(**{expression: date})
    page = Paginator(reports, 30).get_page(request.GET.get("page"))
    return _private(render(request, "home/report_list.html", {"cases": page, "filters": filters,
        "statuses": REPORT_STATUSES, "categories": REPORT_CATEGORIES}))


@reviewer_required
@require_http_methods(["GET", "POST"])
def moderation_report(request, case_id):
    report = get_object_or_404(ModerationReport.objects.select_related("reported_user", "reporter", "assigned_to", "party"), pk=case_id)
    errors, status = [], 200
    if request.method == "POST":
        try:
            update_report(request.user, report.pk, status=request.POST.get("status", ""),
                assignee=request.POST.get("assigned_to", ""), decision=request.POST.get("decision", ""),
                note=request.POST.get("note", ""), archived=request.POST.get("archived") == "yes")
        except ReportError as error:
            errors, status = [str(error)], error.status
        except OperationalError:
            errors, status = [gettext('Databasen er opptatt. Last saken på nytt og prøv igjen.')], 409
        else:
            messages.success(request, gettext('Saken er oppdatert. Ingen kontoreaksjon utføres automatisk.'))
            return redirect("moderation_report", case_id=report.pk)
    # The allegation itself can quote private material: audit case reads too.
    try:
        audit_access(request.user, report.pk, "case_view")
    except OperationalError:
        return _private(HttpResponse(gettext('Tilgangen kunne ikke loggføres fordi databasen er opptatt. Last siden på nytt.'), status=409))
    return _private(render(request, "home/report_detail.html", {"report": report, "errors": errors,
        "statuses": REPORT_STATUSES, "reviewers": reviewers(),
        "notes": report.notes.select_related("author").order_by("created_at"),
        "audit": ReportAudit.objects.filter(case_id=report.pk).select_related("actor")[:30]}, status=status))


@reviewer_required
@require_GET
def moderation_report_evidence(request, case_id):
    report = get_object_or_404(ModerationReport, pk=case_id)
    try:
        audit_access(request.user, report.pk, "evidence_view")
    except OperationalError:
        return _private(HttpResponse(gettext('Rapportbevis vises først når tilgangen kan loggføres. Databasen er opptatt; prøv igjen.'), status=409))
    # The endpoint has no conversation-ID or message-ID parameters. A case is
    # the only path to its fixed, admission-limited evidence snapshot.
    return _private(render(request, "home/report_evidence.html", {"report": report, "evidence": report.evidence.snapshot,
        "captured_at": report.evidence.captured_at}))


@reviewer_required
@require_POST
def moderation_report_delete(request, case_id):
    if request.POST.get("confirm") != "yes":
        messages.error(request, gettext('Bekreft sletting av både sak, notater og separat rapportbevis.'))
        return redirect("moderation_report", case_id=case_id)
    try:
        delete_report(request.user, case_id)
    except OperationalError:
        messages.error(request, gettext('Databasen er opptatt. Sletting er ikke bekreftet. Last saken på nytt og prøv igjen.'))
        return redirect("moderation_report", case_id=case_id)
    messages.success(request, gettext('Rapporten og beviskopien er slettet. Bare saksnummer, administrator og slettetid står i sletteloggen.'))
    return redirect("moderation_reports")
