"""Signed-in catalogue access and explicit, idempotent personal reactions."""
from django.utils.translation import gettext, gettext_lazy
import json

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db import OperationalError, transaction
from django.db.models import F
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from django.views.decorators.cache import never_cache

from .catalog import (available_setups, catalog_queryset, decorate_catalog_item)
from .catalog_models import CatalogReaction
from .map_access import available_maps
from .compression import compressed_page
from .models import MapTemplate, StartSetup
from .moderation_views import administrator
from .access import login_for_action
from django.urls import reverse
from .social_service import _retry_busy_write


def _accessible(request, kind):
    if kind == "map":
        return available_maps(request)
    if kind == "setup":
        return available_setups(request.user)
    from django.http import Http404
    raise Http404(gettext('Ukjent katalogtype.'))


@never_cache
@login_required
@compressed_page
@require_GET
def catalog_detail(request, kind, target_id):
    if kind not in {"map", "setup"}:
        raise Http404(gettext('Ukjent katalogtype.'))
    item = get_object_or_404(catalog_queryset(request, kind, section_scope={"pk": target_id}))
    decorate_catalog_item(request, kind, item)
    if kind == "setup" and item.catalog_own and item.archived_at is None and not item.catalog_ready:
        # Show what is missing before «Publiser» is tried, not after.
        from .catalog import attach_missing
        attach_missing(item)
    return render(request, "home/catalog_detail.html", {"item": item, "catalog_kind": kind})


@never_cache
@login_required
@require_GET
def catalog_remove(request, kind, target_id):
    """«Slett kart»: says what will happen before anything is removed (27 December 2026).

    The buttons post to map_remove and setup_remove, which check everything
    again. A finished map or one with setups is archived, never deleted.
    """
    if kind not in {"map", "setup"}:
        raise Http404(gettext('Ukjent katalogtype.'))
    item = get_object_or_404(MapTemplate if kind == "map" else StartSetup, pk=target_id, owner=request.user, is_builtin=False)
    context = {"item": item, "catalog_kind": kind}
    if kind == "map":
        setups = StartSetup.objects.filter(map_template=item)
        context.update(finished_versions=item.approved_versions.exists(),
            own_setups=setups.filter(owner=request.user).only("id", "name", "archived_at"), other_setups=setups.exclude(owner=request.user).count())
        context["can_delete"] = not (context["finished_versions"] or setups.exists())
    else:
        from .setup_views import setup_in_use
        context["can_delete"] = not setup_in_use(item)
    return render(request, "home/catalog_remove.html", context)


@administrator
@require_http_methods(["GET", "POST"])
def catalog_official(request, kind, target_id):
    from .catalog_official import accessible_official_item, change_official_status, official_confirmation
    item = accessible_official_item(request, kind, target_id)
    error = ""
    if request.method == "POST":
        try:
            if request.POST.get("confirm") != "yes" or request.POST.get("official") not in {"yes", "no"}:
                raise ValueError(gettext("Bekreft endringen av offisiell status."))
            enabled = request.POST["official"] == "yes"
            changed = change_official_status(request, kind, target_id, enabled=enabled,
                                  revision=request.POST.get("revision", ""),
                                  confirm_publication=request.POST.get("confirm_publication") == "yes",
                                  replaces=request.POST.get("replaces", "") if enabled else "",
                                  newest=request.POST.get("snapshot") == "newest")
        except ValueError as failure:
            error = str(failure)
        except OperationalError:
            error = gettext("Endringen er ikke bekreftet. Prøv igjen om et øyeblikk.")
        else:
            messages.success(request, gettext("Innholdet er nå offisielt.") + " " +
                             gettext("Alle ser versjon %(version)s.") % {"version": changed.official_version} if enabled else
                             gettext("Offisiell status er fjernet. Innholdet er fortsatt publisert."))
            if enabled and kind == "map" and changed.owner_id == request.user.pk:
                from .map_access import warn_about_older_setups
                warn_about_older_setups(request, changed)
            if getattr(changed, "replaced_official", None) is not None:
                messages.info(request, gettext("«%(name)s» er ikke lenger offisielt, men er fortsatt publisert. Eksisterende partier er uendret.") % {
                    "name": (changed.replaced_official.published_data or {}).get("name", changed.replaced_official.name)})
            return redirect("catalog_detail", kind=kind, target_id=target_id)
        item = accessible_official_item(request, kind, target_id)
    context = official_confirmation(request, item, kind)
    context["official_error"] = error
    return render(request, "home/catalog_official_confirm.html", context, status=409 if error else 200)


@_retry_busy_write
def set_reaction(request, kind, target_id, action, enabled):
    # Check before a write, then recheck once the write lock is held. A bookmark
    # or an old publication never grants access after unpublishing.
    get_object_or_404(_accessible(request, kind), pk=target_id)
    model = MapTemplate if kind == "map" else StartSetup
    with transaction.atomic():
        # Reserve SQLite's writer before upgrading a read transaction. The
        # no-op changes neither publication nor update timestamps.
        model.objects.filter(pk=target_id).update(updated_at=F("updated_at"))
        # Access queries eagerly load the nullable map owner for display.
        # PostgreSQL cannot lock that side of a LEFT JOIN; only the catalogue
        # row needs a lock here, and no display relations are used below.
        get_object_or_404(_accessible(request, kind).select_related(None).select_for_update(), pk=target_id)
        reaction, _ = CatalogReaction.objects.get_or_create(user=request.user, kind=kind, target_id=target_id)
        field = "liked" if action == "like" else "favorite"
        if getattr(reaction, field) != enabled:
            setattr(reaction, field, enabled)
            reaction.save(update_fields=[field, "updated_at"])
        return {"liked": reaction.liked, "favorite": reaction.favorite,
                "likes": CatalogReaction.objects.filter(kind=kind, target_id=target_id, liked=True).count()}


@login_for_action(lambda request, kind, target_id: reverse("catalog_detail", kwargs={"kind": kind, "target_id": target_id}))
@require_POST
def catalog_reaction(request, kind, target_id):
    wants_json = (request.content_type == "application/json" or "application/json" in request.headers.get("Accept", "")
                  or request.headers.get("X-Requested-With") == "XMLHttpRequest")
    try:
        body = json.loads(request.body) if request.content_type == "application/json" else request.POST
        if not hasattr(body, "get"):
            raise ValueError(gettext('Forventet en handling.'))
        action = body.get("action")
        raw = body.get("enabled")
        if action not in {"like", "favorite"} or raw not in {"yes", "no", True, False}:
            raise ValueError(gettext('Velg likerklikk eller favoritt og ønsket tilstand.'))
        result = set_reaction(request, kind, target_id, action, raw in {"yes", True})
    except (ValueError, TypeError, UnicodeDecodeError) as error:
        return JsonResponse({"error": str(error)}, status=400)
    except OperationalError:
        return JsonResponse({"error": gettext('Markeringen er ikke bekreftet. Prøv igjen om et øyeblikk.')}, status=409)
    if wants_json:
        return JsonResponse(result)
    target = body.get("next", "")
    if not url_has_allowed_host_and_scheme(target, allowed_hosts={request.get_host()}, require_https=request.is_secure()):
        target = "/" if kind == "map" else "/setups/"
    messages.success(request, gettext('Markeringen er oppdatert.'))
    return redirect(target)
