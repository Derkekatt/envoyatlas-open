"""Explicit official status without replacing drafts or publication snapshots."""
from copy import deepcopy
import hashlib
import json

from django.core import signing
from django.db import transaction
from django.db.models import F, Q
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.translation import gettext

from .catalog import available_setups
from .map_access import available_maps
from .models import MapTemplate, StartSetup
from .moderation_service import guard_publication, require_administrator
from .social_service import _retry_busy_write


TOKEN_SALT = "catalog-official-confirmation-v1"


def accessible_official_item(request, kind, target_id):
    require_administrator(request.user)
    if kind == "map":
        query = available_maps(request)
    elif kind == "setup":
        query = available_setups(request.user)
    else:
        from django.http import Http404
        raise Http404(gettext("Ukjent katalogtype."))
    # Superuser status does not grant access to another creator's private work.
    return get_object_or_404(query.filter(Q(owner=request.user) | Q(is_shared=True) | Q(is_builtin=True)), pk=target_id)


def _source_fingerprint(item, kind):
    fields = ("name", "description", "published_data", "is_shared", "is_builtin", "owner_id", "archived_at")
    content = {name: getattr(item, name) for name in fields}
    if kind == "map":
        content.update(map_data=item.map_data, geometry_data=item.geometry_data,
                       approved=item.approved_versions.values_list("id", "fingerprint").first())
    else:
        content.update(map_rules=item.map_rules, map_geometry=item.map_geometry,
                       setup_data=item.setup_data, revision=item.revision, map_name=item.map_name)
    return hashlib.sha256(json.dumps(content, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()


def _publication(item, kind, *, newest=False):
    # Published content can have a newer private draft. Official status applies
    # to exactly the already-public snapshot, never silently republishes it.
    # ``newest`` is the owner's explicit choice on the confirmation page.
    if (item.is_shared or item.is_builtin) and item.published_data and not newest:
        return deepcopy(item.published_data)
    if kind == "map":
        from .map_symbols import render_geometry
        approved = item.approved_versions.first()
        data = {"name": approved.name if approved else item.name, "description": item.description,
                "map_data": deepcopy(approved.map_data if approved else item.map_data),
                "geometry_data": deepcopy(approved.geometry_data if approved else render_geometry(item)),
                "completed": bool(approved), "published_at": timezone.now().isoformat()}
        if approved:
            data["map_rules"] = deepcopy(approved.map_rules)
        return data
    return {"name": item.name, "description": item.description, "map_name": item.map_name,
            "map_rules": deepcopy(item.map_rules), "map_geometry": deepcopy(item.map_geometry),
            "setup_data": deepcopy(item.setup_data), "revision": item.revision,
            "published_at": timezone.now().isoformat()}


def _version(publication, kind):
    value = publication.get("map_data", {}).get("version", 1) if kind == "map" else publication.get("revision", 1)
    return value if type(value) is int else 1


def _newer_ready(request, item, kind):
    """The owner's newer finished version of already-published content, or None.

    A map that was official, then edited and finished, got its old picture back
    with «Gjør offisielt» because only the old publication was offered.
    """
    if item.is_builtin or item.owner_id != request.user.pk or not (item.is_shared and item.published_data):
        return None
    if kind == "map" and not item.approved_versions.exists():
        return None
    newest = _publication(item, kind, newest=True)
    if _version(newest, kind) <= _version(item.published_data, kind) or (kind == "setup" and _official_missing(newest)):
        return None
    return newest


def _official_missing(publication):
    """What the exact snapshot that would become official still lacks."""
    from .setup_service import publication_issues
    return publication_issues(publication.get("setup_data", {}), publication.get("map_rules", {}))


def official_confirmation(request, item, kind):
    newer = _newer_ready(request, item, kind)
    publication = newer or _publication(item, kind)
    enabled = not item.is_builtin
    payload = {"actor": request.user.pk, "kind": kind, "target": str(item.pk),
               "enabled": enabled, "source": _source_fingerprint(item, kind)}
    model = MapTemplate if kind == "map" else StartSetup
    # An administrator can swap an edited copy in for the current official item.
    replaceable = []
    if enabled:
        # Only the names: the publications themselves are megabytes each.
        from .catalog_facts import facts_of
        rows = list(model.objects.filter(is_builtin=True, archived_at__isnull=True).exclude(pk=item.pk).order_by("name", "pk")
                    .values_list("pk", "updated_at", "name")[:200])
        facts = facts_of(kind, [row[:2] for row in rows])
        replaceable = [{"id": str(pk), "name": facts.get(pk, {}).get("name") or name} for pk, _, name in rows]
    # The same check as change_official_status, shown before the button is pressed.
    missing = _official_missing(publication) if enabled and kind == "setup" else []
    from .setup_service import missing_overflow
    return {"item": item, "catalog_kind": kind, "official_enabled": enabled, "official_replaceable": replaceable,
            "official_missing": missing, "official_missing_more": missing_overflow(missing),
            "official_missing_published": bool((item.is_shared or item.is_builtin) and item.published_data),
            "official_can_edit": item.owner_id == request.user.pk and not item.is_builtin and item.archived_at is None,
            "official_name": publication.get("name", item.name),
            "official_version": (publication.get("map_data", {}).get("version", 1) if kind == "map"
                                 else publication.get("revision", item.revision)),
            "official_newer": newer is not None,
            "official_public_version": _version(item.published_data, kind) if newer else None,
            "official_private": not (item.is_shared or item.is_builtin),
            "official_revision": signing.dumps(payload, salt=TOKEN_SALT),
            "official_existing_snapshot": bool(item.published_data and (item.is_shared or item.is_builtin))}


@_retry_busy_write
def change_official_status(request, kind, target_id, *, enabled, revision, confirm_publication, replaces="", newest=False):
    item = accessible_official_item(request, kind, target_id)
    model = MapTemplate if kind == "map" else StartSetup
    with transaction.atomic():
        # Reserve the SQLite writer before re-reading; PostgreSQL also locks
        # this row until the unchanged snapshot and status are saved.
        model.objects.filter(pk=item.pk).update(updated_at=F("updated_at"))
        item = accessible_official_item(request, kind, target_id)
        try:
            payload = signing.loads(revision, salt=TOKEN_SALT, max_age=600)
        except (signing.BadSignature, TypeError, ValueError):
            raise ValueError(gettext("Bekreftelsen er utløpt eller ugyldig. Kontroller innholdet og prøv igjen.")) from None
        expected = {"actor": request.user.pk, "kind": kind, "target": str(item.pk),
                    "enabled": enabled, "source": _source_fingerprint(item, kind)}
        if payload != expected:
            raise ValueError(gettext("Innholdet er endret siden bekreftelsen ble åpnet. Kontroller versjonen og bekreft på nytt."))
        if enabled:
            guard_publication(kind, target_id)
        if not (item.is_shared or item.is_builtin) and not confirm_publication:
            raise ValueError(gettext("Bekreft at det private innholdet skal publiseres som offisielt."))
        publication = _publication(item, kind)
        if enabled and newest:
            publication = _newer_ready(request, item, kind)
            if publication is None:
                raise ValueError(gettext("Det finnes ingen nyere ferdig versjon å publisere. Kontroller versjonen og bekreft på nytt."))
        if enabled and kind == "setup" and _official_missing(publication):
            # The confirmation page lists everything that is missing.
            raise ValueError(gettext("Startoppsettet er ikke ferdig ennå. Se listen over hva som mangler."))
        replaced = None
        if enabled and replaces:
            replaced = model.objects.filter(pk=replaces, is_builtin=True, archived_at__isnull=True).exclude(pk=item.pk).first()
            if replaced is None:
                raise ValueError(gettext("Det valgte offisielle innholdet finnes ikke lenger. Velg på nytt."))
        item.is_builtin = enabled
        item.is_shared = True
        item.published_data = publication
        item.save(update_fields=["is_builtin", "is_shared", "published_data", "updated_at"])
        if replaced is not None:
            # The old version stays published and keeps its games; only the
            # official label moves to the new item.
            replaced.is_builtin = False
            replaced.is_shared = True
            replaced.save(update_fields=["is_builtin", "is_shared", "updated_at"])
        item.replaced_official = replaced
        item.official_version = _version(publication, kind)
        return item
