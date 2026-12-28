"""Superuser decisions using the normal account, chat and phase pipelines."""
from django.utils.translation import gettext, gettext_lazy, gettext_noop
from copy import deepcopy

from django.contrib.auth import get_user_model
from django.db import transaction
from django.db.models import F, Q
from django.utils import timezone

from .account_models import AccountRestriction
from .moderation_models import ModerationAction
from .social_service import _retry_busy_write


def require_administrator(actor):
    if not actor or not actor.is_authenticated or not actor.is_active or not actor.is_superuser:
        raise PermissionError(gettext('Bare administratorer med superbrukerrettigheter kan utføre dette inngrepet.'))


def _reason(value):
    value = str(value or "").strip()
    if not value or len(value) > 1000:
        raise ValueError(gettext('Skriv en begrunnelse på 1–1000 tegn.'))
    return value


def active_actions(*, kind=None, user=None, now=None):
    query = ModerationAction.objects.filter(reversal__isnull=True).filter(
        Q(expires_at__isnull=True) | Q(expires_at__gt=now or timezone.now()))
    if kind:
        query = query.filter(kind=kind)
    if user is not None:
        query = query.filter(user=user)
    return query.exclude(kind="revoke")


def active_chat_timeout(user, party=None):
    query = active_actions(kind="chat_timeout", user=user)
    return query.filter(Q(party__isnull=True) | Q(party=party)).first() if party else query.filter(party__isnull=True).first()


def public_content_queryset(query, kind):
    """Apply to public access predicates; owners can still edit quarantined work."""
    hidden = active_actions(kind="quarantine").filter(target_kind=kind).values("target_id")
    return query.exclude(pk__in=hidden)


def content_quarantined(kind, target_id):
    return active_actions(kind="quarantine").filter(target_kind=kind, target_id=target_id).exists()


def guard_publication(kind, target_id):
    if content_quarantined(kind, target_id):
        raise ValueError(gettext('Publiseringen er satt i karantene av administrator. Kontakt support før innholdet publiseres igjen.'))


@_retry_busy_write
def revoke_account_restriction(*, actor, restriction, reason):
    """The familiar Django admin also preserves historical/legacy decisions."""
    require_administrator(actor)
    with transaction.atomic():
        AccountRestriction.objects.filter(pk=restriction.pk).update(updated_at=F("updated_at"))
        action = ModerationAction.objects.filter(user=restriction.user,
            kind__in=["suspended", "banned"], reversal__isnull=True).first()
        if action is None:
            action = ModerationAction.objects.create(actor=restriction.created_by, user=restriction.user,
                kind=restriction.kind, reason=restriction.reason or gettext('Tidligere registrert kontosperre.'),
                expires_at=restriction.expires_at, created_at=restriction.updated_at)
        return revoke_action(actor=actor, action_id=action.pk, reason=reason)


@_retry_busy_write
def issue_action(*, actor, user, kind, reason, expires_at=None, party=None):
    require_administrator(actor)
    reason = _reason(reason)
    if kind not in {"warning", "chat_timeout", "suspended", "banned", "avatar_removed", "name_change"}:
        raise ValueError(gettext('Velg et gyldig modereringstiltak.'))
    if user.pk == actor.pk or user.is_superuser:
        raise ValueError(gettext('Din egen eller en annen administratorkonto kan ikke endres med disse tiltakene.'))
    if kind in {"chat_timeout", "suspended"} and (not expires_at or expires_at <= timezone.now()):
        raise ValueError(gettext('Et midlertidig tiltak må ha en sluttdato frem i tid.'))
    if kind not in {"chat_timeout", "suspended"}:
        expires_at = None
    if kind != "chat_timeout" and party is not None:
        raise ValueError(gettext('Bare chat-timeout kan avgrenses til ett parti.'))
    with transaction.atomic():
        if kind not in {"suspended", "banned"}:
            get_user_model().objects.filter(pk=user.pk).update(is_active=F("is_active"))
        if party and not party.participants.filter(user=user).exists():
            raise ValueError(gettext('Brukeren er ikke deltaker i det valgte partiet.'))
        if kind in {"suspended", "banned"}:
            from .account_security import restrict_account
            restrict_account(user=user, actor=actor, kind=kind, reason=reason[:500], expires_at=expires_at)
            return ModerationAction.objects.filter(user=user, kind=kind).first()
        if kind == "avatar_removed":
            from .social_models import Profile
            profile, _ = Profile.objects.select_for_update().get_or_create(user=user)
            old_name, storage = profile.avatar.name, profile.avatar.storage
            profile.avatar = ""
            profile.save(update_fields=["avatar"])
            if old_name:
                transaction.on_commit(lambda: storage.delete(old_name))
        if kind == "name_change":
            from .social_models import Profile
            profile, _ = Profile.objects.select_for_update().get_or_create(user=user)
            # Remove the offending public name immediately; keep the login intact.
            profile.display_name = f"Spiller {user.pk}"
            profile.save(update_fields=["display_name"])
        return ModerationAction.objects.create(actor=actor, user=user, party=party,
            kind=kind, reason=reason, expires_at=expires_at)


@_retry_busy_write
def revoke_action(*, actor, action_id, reason, restore_publication=True):
    require_administrator(actor)
    reason = _reason(reason)
    with transaction.atomic():
        ModerationAction.objects.filter(pk=action_id).update(id=F("id"))
        action = ModerationAction.objects.select_for_update().get(pk=action_id)
        if action.kind not in {"warning", "chat_timeout", "suspended", "banned", "quarantine", "name_change"}:
            raise ValueError(gettext('Dette inngrepet kan ikke oppheves. Historikken beholdes.'))
        if ModerationAction.objects.filter(reversal_of=action).exists():
            raise ValueError(gettext('Tiltaket er allerede opphevet.'))
        if action.kind in {"suspended", "banned"}:
            # Never clear a newer replacement restriction through an older decision.
            latest = ModerationAction.objects.filter(user=action.user, kind__in=["suspended", "banned"]).first()
            if latest and latest.pk == action.pk:
                AccountRestriction.objects.filter(user=action.user).delete()
        if action.kind == "quarantine" and restore_publication:
            from .models import MapTemplate, StartSetup
            model = MapTemplate if action.target_kind == "map" else StartSetup
            target = model.objects.select_for_update().filter(pk=action.target_id).first()
            if target and target.archived_at is None and (action.details.get("was_shared") or
                    (target.is_builtin and action.details.get("was_builtin"))):
                publication = action.details.get("publication")
                if not publication:
                    raise ValueError(gettext('Den opprinnelige publiseringen mangler. Gjenopprett den kontrollerte versjonen før karantenen oppheves.'))
                target.is_shared = bool(action.details.get("was_shared"))
                # Owner may have edited, archived and restored the private draft
                # while moderation was underway. Restore only the reviewed publication.
                target.published_data = deepcopy(publication)
                target.save(update_fields=["is_shared", "published_data", "updated_at"])
        return ModerationAction.objects.create(actor=actor, user=action.user, party=action.party,
            target_kind=action.target_kind, target_id=action.target_id, kind="revoke", reason=reason,
            reversal_of=action, details={"restore_publication": bool(restore_publication)})


@_retry_busy_write
def quarantine_content(*, actor, kind, target_id, reason):
    require_administrator(actor)
    reason = _reason(reason)
    from .models import MapTemplate, StartSetup
    model = {"map": MapTemplate, "setup": StartSetup}.get(kind)
    if model is None:
        raise ValueError(gettext('Velg kart eller startoppsett.'))
    with transaction.atomic():
        model.objects.filter(pk=target_id).update(is_shared=F("is_shared"))
        target = model.objects.select_for_update().filter(pk=target_id).first()
        if target is None:
            raise ValueError(gettext('Innholdet finnes ikke lenger. Ingen publisering ble endret.'))
        if content_quarantined(kind, target_id):
            raise ValueError(gettext('Innholdet er allerede i karantene.'))
        if not target.is_shared and not target.is_builtin:
            raise ValueError(gettext('Bare offentlig publisert innhold kan settes i karantene her.'))
        publication = deepcopy(target.published_data)
        if not publication:
            if kind == "map":
                from .map_symbols import render_geometry
                publication = {"name": target.name, "description": target.description,
                    "map_data": deepcopy(target.map_data), "geometry_data": deepcopy(render_geometry(target)),
                    "completed": target.approved_versions.exists(), "published_at": timezone.now().isoformat()}
            else:
                from .catalog import published_setup
                publication = published_setup(target)
        action = ModerationAction.objects.create(actor=actor, user=target.owner, kind="quarantine",
            target_kind=kind, target_id=target.pk, reason=reason,
            details={"name": target.name, "was_shared": target.is_shared,
                     "was_builtin": target.is_builtin, "publication": publication})
        target.is_shared = False
        target.save(update_fields=["is_shared", "updated_at"])
        return action


def _participant_event(party, text):
    from .models import PartyEvent
    PartyEvent.objects.create(party=party, kind="moderation", message=text)
    from .chat_service import _system
    from .chat_models import ChatConversation
    common = ChatConversation.objects.filter(party=party, kind="common").first()
    if common:
        _system(common, text, now=timezone.now())


@_retry_busy_write
def administer_party(*, actor, party_id, action, reason, expected_phase, expected_status, participant_id=None):
    """One write lock shared with the worker, no order exposure or alternative engine.

    "surrender" takes one active player out of the game with the same rules
    as the player's own surrender (party_service.apply_surrender).
    """
    require_administrator(actor)
    reason = _reason(reason)
    from .gameplay import lock_party, phase_key, process_phase
    from .party_rules import evaluate_victory
    with transaction.atomic():
        party = lock_party(party_id)
        if party.status != expected_status or phase_key(party) != expected_phase:
            raise ValueError(gettext('Partiet eller fasen er endret. Kontroller den nye fasen før du bekrefter igjen.'))
        if party.status not in {"waiting", "running"}:
            raise ValueError(gettext('Et avsluttet eller avbrutt parti kan ikke behandles på nytt.'))
        before_phase = deepcopy(party.position_data.get("phase", {}))
        if action == "cancel":
            party.status, party.phase_deadline = "cancelled", None
            party.result = {**party.result, "cancelled_at": timezone.now().isoformat(), "cancellation_reason": reason}
            # Open countries close, and so do their Discord posts (home/substitutes.py).
            from .substitutes import refresh
            refresh(party)
            party.save(update_fields=["status", "phase_deadline", "result", "phase_meta", "updated_at"])
            from .social_service import expire_party_invitations
            expire_party_invitations(party)
            from .chat_service import update_chat_lifecycle
            update_chat_lifecycle(party)
            message = gettext_noop('Administrator avbrøt partiet. Begrunnelse: ') + reason
            details = {"cancelled": True}
        elif action == "phase":
            if party.status != "running":
                raise ValueError(gettext('Bare et startet parti kan få fasen behandlet.'))
            if not process_phase(party.pk, force=True, moderator=actor, expected_phase=expected_phase):
                raise ValueError(gettext('Fasen er allerede behandlet. Ingen ny behandling ble utført.'))
            party.refresh_from_db()
            details = {"before": before_phase, "after": party.position_data.get("phase", {})}
            message = gettext_noop('Administrator behandlet fasen med vanlig regelmotor og vanlige standardordre. Begrunnelse: ') + reason
        elif action == "victory":
            if party.status != "running":
                raise ValueError(gettext('Seierskontroll krever et startet parti.'))
            # Ordinary victory waits for retreats. Never finish while a retreat is outstanding.
            pending_retreat = before_phase.get("type") == "Retreat"
            won = False if pending_retreat else evaluate_victory(party, check_sc=True,
                check_territories=True, check_limit=True, check_surrender=True)
            details = {"won": bool(won), "pending_retreat": pending_retreat,
                       "condition": party.result.get("condition", ""), "winners": party.result.get("winners", [])}
            from .substitutes import refresh
            refresh(party)
            party.save(update_fields=["status", "phase_deadline", "result", "phase_meta", "updated_at"])
            message = (gettext_noop('Administrator kontrollerte de valgte seiersreglene: ') +
                (gettext_noop('seiersbetingelsen er oppfylt, partiet er avsluttet.') if won else
                 gettext_noop('retretten må fullføres først.') if pending_retreat else gettext_noop('ingen seiersbetingelse er oppfylt.')) +
                " Begrunnelse: " + reason)
        elif action == "surrender":
            if party.status != "running" or party.is_test:
                raise ValueError(gettext('Bare en spiller i et startet, vanlig parti kan tvinges til å overgi seg.'))
            target = (party.participants.filter(pk=participant_id, surrendered_at__isnull=True).exclude(nation=None)
                      .select_related("user").first() if str(participant_id or "").isdigit() else None)
            if not target:
                raise ValueError(gettext('Velg en spiller som fortsatt er med i partiet.'))
            from .party_service import SURRENDER_FIELDS, apply_surrender
            apply_surrender(party, target, now=timezone.now(), cause="administrator")
            party.save(update_fields=SURRENDER_FIELDS)
            names = {row["id"]: row.get("name", row["id"]) for row in party.setup_snapshot.get("nations", [])}
            details = {"nation": target.nation, "participant": target.pk, "finished": party.status == "finished"}
            message = gettext_noop('Administrator tvang %(nation)s til å overgi seg. Begrunnelse: %(reason)s') % {
                "nation": names.get(target.nation, target.nation), "reason": reason}
        else:
            raise ValueError(gettext('Velg et gyldig partiinngrep.'))
        decision = ModerationAction.objects.create(actor=actor, party=party,
            user=target.user if action == "surrender" else None,
            kind="party_" + action, reason=reason, details=details)
        _participant_event(party, message)
        return decision
