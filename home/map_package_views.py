"""Downloading and uploading map packages (9 December 2026, see map_package.py).

Anyone who may edit a map can download it as a package. Uploading a package
is for administrators on the site at first, and always allowed in the map
workshop on the PC, where the only user is the PC's owner.
"""
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.utils.http import content_disposition_header
from django.utils.translation import gettext, ngettext
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from .map_package import (MAX_PACKAGE_BYTES, MapPackageError, build_package, create_map, create_setups, package_filename,
                          read_package)
from .models import MapTemplate


def may_upload_map_packages(user):
    return bool(user.is_authenticated and (user.is_superuser or getattr(settings, "DESKTOP_WORKSHOP", False)))


@require_GET
@never_cache
def map_package_export(request, map_id):
    # The URL list wraps every map route in editor_access: only those who may edit the map.
    board = get_object_or_404(MapTemplate, id=map_id)
    # The person's own starting setups for the map go with it (never anyone else's).
    response = HttpResponse(build_package(board, setups_of=request.user), content_type="application/zip")
    response["Content-Disposition"] = content_disposition_header(as_attachment=True, filename=package_filename(board))
    return response


@login_required
@require_POST
def map_package_import(request):
    if not may_upload_map_packages(request.user):
        raise PermissionDenied(gettext('Foreløpig kan bare administratorer laste opp kartpakker.'))
    upload = request.FILES.get("package")
    if upload is None:
        messages.error(request, gettext('Velg en kartpakke først.'))
        return redirect("workshop")
    if upload.size > MAX_PACKAGE_BYTES:
        messages.error(request, gettext('Kartpakken er for stor. Største størrelse er 50 MB.'))
        return redirect("workshop")
    from .resource_limits import MediaQuotaExceeded
    try:
        package = read_package(upload)
        board, approved = create_map(request.user, package)
    except (MapPackageError, MediaQuotaExceeded) as error:
        messages.error(request, " ".join(getattr(error, "messages", None) or [str(error)]))
        return redirect("workshop")
    created, skipped = create_setups(request.user, board, package)
    if approved:
        messages.success(request, gettext('Kartet «%(name)s» er lastet opp og godkjent. Det kan brukes i startoppsett med en gang.') % {"name": board.name})
    else:
        messages.success(request, gettext('Kartet «%(name)s» er lastet opp som utkast. Kontroller og fullfør det her før det brukes i et startoppsett.') % {"name": board.name})
    if created:
        messages.success(request, ngettext('%(count)s startoppsett fulgte med kartet. Du finner det under Startoppsett.',
                                           '%(count)s startoppsett fulgte med kartet. Du finner dem under Startoppsett.',
                                           len(created)) % {"count": len(created)})
    if skipped:
        messages.warning(request, gettext('Disse startoppsettene i pakken passet ikke til kartet slik det ble godkjent her, og ble ikke lagt til: %(names)s.')
                         % {"names": ", ".join(skipped)})
    return redirect("map_editor", map_id=board.id)
