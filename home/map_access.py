"""Keep account-owned maps private and legacy maps in the local workshop."""
from django.utils.translation import gettext, gettext_lazy
from copy import deepcopy
from functools import wraps
import uuid

from django.contrib import messages
from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.db.models import F, Q
from django.http import HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST
from django.utils import timezone
from django.urls import reverse

from .models import MapImportDraft, MapTemplate, StartSetup
from .map_source_storage import lock_source_map, remove_unused_source_after_commit
from .access import limits_new_content, login_for_action


def local_workshop(request):
    return request.user.is_authenticated and settings.DEBUG and request.META.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}


def available_maps(request):
    if not request.user.is_authenticated:
        return MapTemplate.objects.none()
    from .moderation_service import public_content_queryset
    public = public_content_queryset(MapTemplate.objects.filter(Q(is_shared=True) | Q(is_builtin=True)), "map")
    choices = Q(pk__in=public.values("pk"))
    if request.user.is_authenticated:
        choices |= Q(owner=request.user)
    if local_workshop(request):
        choices |= Q(owner__isnull=True)
    return MapTemplate.objects.filter(choices, archived_at__isnull=True).select_related("owner")


def can_read_map(request, map_template):
    if not request.user.is_authenticated:
        return False
    from .moderation_service import content_quarantined
    public = (map_template.is_shared or map_template.is_builtin) and not content_quarantined("map", map_template.pk)
    return bool(map_template.archived_at is None and (public or
                (request.user.is_authenticated and map_template.owner_id == request.user.id) or
                (map_template.owner_id is None and local_workshop(request))))


def can_edit_map(request, map_template):
    return bool(not map_template.is_builtin and map_template.archived_at is None and
                ((map_template.owner_id is None and local_workshop(request)) or
                (request.user.is_authenticated and map_template.owner_id == request.user.id)))


def published_map_view(request, board):
    """Apply a publication to an in-memory instance; never save this view."""
    if (board.is_shared or board.is_builtin) and board.published_data and (
            board.is_builtin or not request.user.is_authenticated or board.owner_id != request.user.id):
        public = board.published_data
        board.name = public["name"]
        board.description = public.get("description", "")
        board.map_data = deepcopy(public["map_data"])
        board.geometry_data = deepcopy(public["geometry_data"])
        board.source_image = ""
        board._catalog_publication = True
    return board


def editor_access(view):
    @login_for_action(lambda request, map_id, **kwargs: reverse("map_editor", kwargs={"map_id": map_id}))
    @wraps(view)
    def protected(request, map_id, *args, **kwargs):
        board = get_object_or_404(MapTemplate, id=map_id)
        if not can_edit_map(request, board):
            if board.is_builtin:
                return HttpResponseForbidden(gettext('Offisielle kart er skrivebeskyttet. Lag en egen kopi for å redigere.'))
            return HttpResponseForbidden(gettext('Dette kartet kan bare redigeres av eieren. Lag en egen kopi av et delt kart.'))
        return view(request, map_id, *args, **kwargs)
    return protected


@login_for_action(lambda request, map_id: reverse("catalog_detail", kwargs={"kind": "map", "target_id": map_id}))
@require_POST
@limits_new_content("workshop")
def map_copy(request, map_id):
    source = get_object_or_404(available_maps(request), id=map_id)
    with transaction.atomic():
        own = source.owner_id == request.user.id and not source.is_builtin
        if own:
            # Only owned copies inherit an original-image reference. Check
            # access before locking, then reread after any concurrent import.
            lock_source_map(map_id)
            source = get_object_or_404(available_maps(request), id=map_id)
            own = source.owner_id == request.user.id and not source.is_builtin
        new_id = uuid.uuid4()
        published = source.published_data if not own else {}
        rules = deepcopy(published.get("map_data", source.map_data))
        rules["id"] = str(new_id)
        rules["version"] = 1
        # Source file is read-only and reused; copies never edit its bytes.
        # A shared publication contains frozen vectors, never the private helper image.
        copy = MapTemplate.objects.create(id=new_id, owner=request.user, name=(published.get("name", source.name) + gettext(' – kopi'))[:100],
            description=published.get("description", source.description), map_data=rules,
            geometry_data=deepcopy(published.get("geometry_data", source.geometry_data)),
            editor_state=deepcopy(source.editor_state) if own else {"step": 2, "import_accepted": True},
            source_image=source.source_image.name if own else "")
        copy.editor_state.pop("party_draft", None)
        copy.save(update_fields=["editor_state"])
        # Copying an approved map must not turn it back into an unfinished
        # draft. Only the exact copied content inherits approval: a newer
        # private draft and an explicitly unfinished publication still need
        # the normal completion checks.
        from .map_completion import map_fingerprint
        from .map_symbols import render_geometry
        from .models import MapVersion
        approved = source.approved_versions.first()
        inherit_approval = bool(published.get("completed")) if published else bool(
            approved and approved.fingerprint == map_fingerprint(
                source.map_data, render_geometry(source), source.name))
        if inherit_approval:
            from .godip_export import export_map
            exported = deepcopy(published.get("map_rules") if published else approved.map_rules)
            if not exported:
                # Older publications contain the approved resolved graph in
                # map_data, before map_rules was stored separately.
                exported = export_map(rules)
            exported.update(id=str(copy.id), version=1)
            geometry = render_geometry(copy)
            MapVersion.objects.create(map_template=copy, version=1, name=copy.name,
                map_data=deepcopy(rules), map_rules=exported, geometry_data=deepcopy(geometry),
                fingerprint=map_fingerprint(rules, geometry, copy.name),
                validation=deepcopy(approved.validation) if not published else
                    {"valid": True, "copied_publication": True})
    messages.success(request, gettext('Din private kartkopi er opprettet. Originalen er uendret.'))
    return redirect("map_editor", map_id=copy.id)


@login_required
@require_POST
@transaction.atomic
def map_share(request, map_id):
    MapTemplate.objects.filter(pk=map_id).update(updated_at=F("updated_at"))
    board = get_object_or_404(MapTemplate, id=map_id, owner=request.user, is_builtin=False, archived_at__isnull=True)
    from .moderation_service import guard_publication
    try:
        guard_publication("map", map_id)
    except ValueError as error:
        messages.error(request, str(error))
        return redirect("home")
    board.is_shared = request.POST.get("shared") == "yes"
    board.description = request.POST.get("description", board.description).strip()[:2000]
    approved = board.approved_versions.first() if board.is_shared else None
    if board.is_shared:
        from .map_symbols import render_geometry
        board.published_data = {"name": approved.name if approved else board.name, "description": board.description,
            "map_data": deepcopy(approved.map_data if approved else board.map_data),
            "geometry_data": deepcopy(approved.geometry_data if approved else render_geometry(board)),
            "completed": bool(approved), "published_at": timezone.now().isoformat()}
        if approved:
            board.published_data["map_rules"] = deepcopy(approved.map_rules)
    else:
        board.published_data = {}
    board.save(update_fields=["is_shared", "description", "published_data", "updated_at"])
    if not board.is_shared:
        messages.success(request, gettext('Kartet er avpublisert. Eksisterende kopier, oppsett og partier er bevart.'))
        return redirect("catalog_detail", kind="map", target_id=board.pk)
    version = board.published_data["map_data"].get("version", 1)
    messages.success(request, gettext('Versjon %(version)s av kartet er publisert for kopiering. Originalbildet forblir privat. Nye redigeringer deles først når du publiserer på nytt.') % {"version": version})
    if approved and board.map_data.get("version", 1) > approved.version:
        messages.warning(request, gettext('Du har endret kartet etter versjon %(version)s. Endringene er ikke med. Trykk «Fullfør kart» i steg 6, og publiser på nytt.') % {"version": version})
    warn_about_older_setups(request, board)
    # The detail page shows which version other people see now.
    return redirect("catalog_detail", kind="map", target_id=board.pk)


def warn_about_older_setups(request, board):
    """A starting setup keeps its own map version until it is moved (27 December 2026)."""
    public = (board.published_data or {}).get("map_data", {}).get("version")
    if type(public) is not int or not (board.published_data or {}).get("completed"):
        return
    from django.db.models.fields.json import KeyTextTransform
    rows = (StartSetup.objects.filter(map_template=board, owner=request.user, archived_at__isnull=True)
            .annotate(_map_version=KeyTextTransform("version", "map_rules")).order_by("name")
            .values_list("name", "is_builtin", "_map_version"))
    older = [(name, official) for name, official, version in rows if str(version or "").isdigit() and int(version) < public]
    if not older:
        return
    text = gettext('Disse startoppsettene bruker fortsatt en eldre versjon av kartet: %(names)s. Åpne oppsettet, velg «Bytt kartversjon», og publiser det på nytt.') % {
        "names": ", ".join(gettext('«%(name)s»') % {"name": name} for name, _ in older[:10])}
    if any(official for _, official in older):
        text += " " + gettext('Er oppsettet offisielt, må du velge «Fjern offisiellstatus» før du kan endre det.')
    messages.warning(request, text)


@login_required
@require_POST
def map_remove(request, map_id):
    from django.db.models.deletion import ProtectedError
    board = get_object_or_404(MapTemplate, id=map_id, owner=request.user, is_builtin=False)
    if request.POST.get("confirm") != "yes":
        messages.error(request, gettext('Bekreft sletting eller arkivering av kartet.'))
        return redirect(reverse("workshop") + "?category=mine")
    if request.POST.get("action") == "delete":
        try:
            with transaction.atomic():
                lock_source_map(map_id)
                board = get_object_or_404(MapTemplate.objects.select_for_update(), id=map_id, owner=request.user, is_builtin=False)
                storage = board.source_image.storage
                image_names = {board.source_image.name, *MapImportDraft.objects.filter(map_template=board).values_list("source_image", flat=True)}
                board.delete()
                for image_name in image_names:
                    remove_unused_source_after_commit(storage, image_name)
        except ProtectedError:
            pass
        else:
            messages.success(request, gettext('Kartet er slettet. Ingen låste oppsett eller kartversjoner brukte det.'))
            return redirect(reverse("workshop") + "?category=mine")
    board.archived_at, board.is_shared, board.published_data = timezone.now(), False, {}
    board.save(update_fields=["archived_at", "is_shared", "published_data", "updated_at"])
    messages.success(request, gettext('Kartet er arkivert og avpublisert. Låste kartversjoner, startoppsett og partier beholdes.'))
    return redirect(reverse("workshop") + "?category=mine")


@login_required
@require_POST
def map_restore(request, map_id):
    board = get_object_or_404(MapTemplate, id=map_id, owner=request.user, is_builtin=False)
    board.archived_at = None
    board.save(update_fields=["archived_at", "updated_at"])
    messages.success(request, gettext('Kartet er tilbake som privat innhold. Det er ikke publisert på nytt.'))
    return redirect(reverse("workshop") + "?category=mine")
