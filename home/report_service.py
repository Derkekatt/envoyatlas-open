"""Access-checked reporting; an allegation never imposes a sanction."""
from django.utils.translation import gettext, gettext_lazy
from datetime import timedelta
import hashlib
import uuid

from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import F, Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone

from .models import MapTemplate, Party, PartyParticipant, StartSetup
from .profiles import public_profile
from .report_models import (ModerationReport, ReportAudit, ReportEvidence, ReportNote,
                            REPORT_CATEGORIES, REPORT_STATUSES)
from .social_service import _retry_busy_write


class ReportError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def may_review(user):
    return bool(user.is_authenticated and user.is_active and
                (user.is_superuser or (user.is_staff and user.has_perm("home.review_report"))))


def require_reviewer(user):
    if not may_review(user):
        raise PermissionDenied(gettext('Bare autoriserte moderatorer kan behandle rapporter.'))


@_retry_busy_write
def audit_access(actor, case_id, action):
    """Fail closed if the mandatory private-content read log cannot be saved."""
    require_reviewer(actor)
    with transaction.atomic():
        return ReportAudit.objects.create(case_id=case_id, actor=actor, action=action)


def reviewers():
    return get_user_model().objects.filter(is_active=True).filter(
        Q(is_superuser=True) | (Q(is_staff=True) & (Q(user_permissions__content_type__app_label="home", user_permissions__codename="review_report") |
        Q(groups__permissions__content_type__app_label="home", groups__permissions__codename="review_report")))).distinct().order_by("username")


def _person_snapshot(user, *, party=None, nation=None):
    profile = public_profile(user, party=party, nation=nation)
    return {"display_name": profile["display_name"], "avatar_url": profile.get("avatar_url", "")}


def target_for(user, kind, target_id, *, party_id=None):
    """Resolve every identifier again on POST; visibility isn't a client claim."""
    if not user.is_authenticated:
        raise PermissionDenied(gettext('Logg inn for å rapportere.'))
    try:
        if kind in {"map", "setup", "party"}:
            target_id = str(uuid.UUID(str(target_id)))
        elif kind in {"profile", "message"}:
            target_id = int(str(target_id))
            if target_id < 1:
                raise ValueError
        elif kind == "player":
            party_id = str(uuid.UUID(str(party_id)))
    except (ValueError, TypeError, AttributeError):
        raise Http404(gettext('Ugyldig rapportmål.'))
    base = {"kind": kind, "id": str(target_id), "user": None, "party": None, "url": "", "evidence": {}}
    if kind == "profile":
        other = get_object_or_404(get_user_model(), pk=target_id, is_active=True)
        base.update(user=other, label=_person_snapshot(other)["display_name"],
                    url=reverse("player_profile", args=[other.pk]), evidence={"profile": _person_snapshot(other)})
    elif kind == "player":
        from .chat_service import participant_for, ChatError
        party = get_object_or_404(Party, pk=party_id, is_test=False)
        try:
            participant_for(party, user)
        except ChatError as error:
            raise Http404(gettext('Spilleren er ikke tilgjengelig i et parti du deltar i.')) from error
        alias = str(target_id)
        if not alias.startswith("p") or not alias[1:].isdigit():
            raise Http404(gettext('Velg en spiller fra partiet.'))
        person = get_object_or_404(PartyParticipant.objects.select_related("user"), party=party, pk=alias[1:])
        profile = _person_snapshot(person.user, party=party, nation=person.nation)
        base.update(user=person.user, party=party, label=gettext("%(name)s i %(game)s") % {"name": profile["display_name"], "game": party.name},
                    evidence={"profile": profile, "nation": person.nation, "party_name": party.name})
    elif kind == "message":
        from .chat_models import ChatMessage
        from .chat_service import messages, _membership, _visible, participant_for, ChatError
        message = get_object_or_404(ChatMessage.objects.select_related("conversation__party", "sender"), pk=target_id, kind="message")
        party = message.conversation.party
        try:
            # Enforces membership window, retention, and current admission.
            messages(party.pk, message.conversation_id, user, message_id=message.pk)
            membership = _membership(party, message.conversation_id, participant_for(party, user))
        except ChatError as error:
            raise Http404(gettext('Meldingen er ikke i din tilgjengelige samtalehistorikk.')) from error
        visible = _visible(membership).select_related("sender")
        context = list(visible.filter(pk__lt=message.pk).order_by("-pk")[:2])
        context.reverse()
        context += [message] + list(visible.filter(pk__gt=message.pk).order_by("pk")[:2])
        snapshot = []
        for row in context:
            profile = _person_snapshot(row.sender, party=party, nation=row.sender_nation) if row.sender_id else {"display_name": gettext('Systemmelding')}
            snapshot.append({"id": row.pk, "sender": profile["display_name"], "nation": row.sender_nation,
                             "text": row.text[:4000], "sent_at": row.sent_at.isoformat(), "reported": row.pk == message.pk})
        base.update(user=message.sender, party=party, label=(gettext('Melding i %(name)s') % {'name': party.name}),
                    evidence={"party_name": party.name, "conversation_kind": message.conversation.kind,
                              "reported_message_id": message.pk, "messages": snapshot})
    elif kind in {"map", "setup"}:
        model = MapTemplate if kind == "map" else StartSetup
        item = get_object_or_404(model, pk=target_id, is_shared=True, archived_at__isnull=True)
        if item.owner_id == user.pk:
            raise Http404(gettext('Bare andre brukeres offentlig publiserte innhold kan rapporteres.'))
        from .catalog import published_setup
        snapshot = (item.published_data or {"name": item.name, "description": item.description}) if kind == "map" else published_setup(item)
        # The frozen public publication, not newer private draft details.
        label = snapshot.get("name", item.name)
        base.update(user=item.owner, label=label, url=reverse("catalog_detail", args=[kind, item.pk]),
                    evidence={"name": label, "description": snapshot.get("description", "")[:4000],
                              "version": snapshot.get("version"), "kind": kind})
    elif kind == "party":
        party = get_object_or_404(Party, pk=target_id, is_test=False, access="open")
        if party.owner_id == user.pk or not (party.public_spectators or party.status == "waiting"):
            raise Http404(gettext('Bare andre brukeres offentlig tilgjengelige partier kan rapporteres.'))
        url = reverse("party_lobby", args=[party.pk]) if party.status == "waiting" else reverse("spectator_detail", args=[party.pk])
        base.update(user=party.owner, party=party, label=party.name, url=url,
                    evidence={"name": party.name, "description": party.description[:4000], "status": party.status})
    else:
        raise Http404(gettext('Ukjent rapporttype.'))
    if base["user"] and base["user"].pk == user.pk:
        raise Http404(gettext('Du kan ikke rapportere deg selv. Bruk support hvis du trenger hjelp med eget innhold.'))
    return base


@_retry_busy_write
def submit_report(user, kind, target_id, category, description, *, party_id=None, now=None):
    category, description = str(category), str(description).strip()
    if category not in dict(REPORT_CATEGORIES):
        raise ReportError(gettext('Velg en rapportkategori.'))
    if not 10 <= len(description) <= 2000:
        raise ReportError(gettext('Beskriv saken med 10–2000 tegn.'))
    now = now or timezone.now()
    with transaction.atomic():
        # Acquire SQLite's writer before visibility reads; recheck permissions
        # in the same transaction. A no-op never changes another case.
        ModerationReport.objects.filter(reporter=user).update(updated_at=F("updated_at"))
        target = target_for(user, kind, target_id, party_id=party_id)
        fingerprint = hashlib.sha256(f"{kind}|{target['id']}|{category}|{' '.join(description.casefold().split())}".encode()).hexdigest()
        previous = ModerationReport.objects.filter(reporter=user, fingerprint=fingerprint).first()
        if previous:
            return previous, False
        reports = ModerationReport.objects.filter(reporter=user)
        if reports.filter(created_at__gt=now-timedelta(hours=1)).count() >= 5 or reports.filter(created_at__gt=now-timedelta(days=1)).count() >= 20:
            raise ReportError(gettext('Du har sendt mange rapporter. Vent litt før du sender flere. Du kan fortsatt kontakte support.'), 429)
        # One target/category per hour also limits rephrased duplicate spam.
        previous = reports.filter(target_kind=kind, target_id=target["id"], category=category,
                                  created_at__gt=now-timedelta(hours=1)).first()
        if previous:
            return previous, False
        report = ModerationReport.objects.create(reporter=user, reported_user=target["user"], party=target["party"],
            target_kind=kind, target_id=target["id"], target_label=target["label"][:200], target_url=target["url"],
            category=category, description=description, fingerprint=fingerprint, created_at=now)
        ReportEvidence.objects.create(report=report, snapshot=target["evidence"])
        ReportAudit.objects.create(case_id=report.pk, actor=user, action="submitted")
        return report, True


@_retry_busy_write
def update_report(actor, case_id, *, status, assignee="", decision="", note="", archived=False):
    require_reviewer(actor)
    if status not in dict(REPORT_STATUSES):
        raise ReportError(gettext('Velg en gyldig saksstatus.'))
    decision, note = str(decision).strip(), str(note).strip()
    if len(decision) > 3000 or len(note) > 3000:
        raise ReportError(gettext('Begrunnelse og notat kan hver ha høyst 3000 tegn.'))
    if status in {"resolved", "rejected"} and not decision:
        raise ReportError(gettext('Skriv begrunnelsen før saken avsluttes eller avvises.'))
    assigned = None
    if assignee:
        try:
            assignee = int(assignee)
        except (ValueError, TypeError):
            raise ReportError(gettext('Velg en gyldig ansvarlig administrator.')) from None
        assigned = get_object_or_404(reviewers(), pk=assignee)
    with transaction.atomic():
        ModerationReport.objects.filter(pk=case_id).update(updated_at=F("updated_at"))
        report = get_object_or_404(ModerationReport.objects.select_for_update(), pk=case_id)
        report.status, report.assigned_to, report.decision, report.archived = status, assigned, decision, archived
        report.closed_at = report.closed_at or timezone.now() if status in {"resolved", "rejected"} else None
        report.save()
        if note:
            ReportNote.objects.create(report=report, author=actor, text=note)
        ReportAudit.objects.create(case_id=case_id, actor=actor, action="updated")
        return report


@_retry_busy_write
def delete_report(actor, case_id):
    require_reviewer(actor)
    with transaction.atomic():
        ModerationReport.objects.filter(pk=case_id).update(updated_at=F("updated_at"))
        report = get_object_or_404(ModerationReport.objects.select_for_update(), pk=case_id)
        report.delete()  # cascades the separately stored evidence and notes
        # Purge older audit actors too: only deletion record remains.
        ReportAudit.objects.filter(case_id=case_id).delete()
        ReportAudit.objects.create(case_id=case_id, actor=actor, action="deleted")


def purge_closed_reports(*, now=None, retention_days=180):
    """Deliberate maintenance: archive isn't deletion; closed cases expire."""
    now = now or timezone.now()
    ids = list(ModerationReport.objects.filter(closed_at__lt=now-timedelta(days=retention_days)).values_list("pk", flat=True))
    for case_id in ids:
        with transaction.atomic():
            ModerationReport.objects.filter(pk=case_id).delete()
            ReportAudit.objects.filter(case_id=case_id).delete()
            ReportAudit.objects.create(case_id=case_id, actor=None, action="retention_deleted", created_at=now)
    # Minimal deletion/access history has a separate one-year maximum.
    ReportAudit.objects.filter(created_at__lt=now-timedelta(days=365)).delete()
    return len(ids)
