"""«Tidligere versjoner» in the map workshop on the PC (16 December 2026).

The list of saved versions of one map, a button that keeps the map as it is
now under a name, and a button that brings an older version back. The routes
sit under ``maps/<id>/`` and get the editor's access rule (home/urls.py); on
the website they do not exist (404). See home/desktop_versions.py.
"""
from django.contrib import messages
from django.db import transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import formats, timezone
from django.utils.translation import gettext, gettext_lazy
from django.views.decorators.http import require_POST

from . import desktop_versions
from .models import MapTemplate

KIND_NAMES = {
    "first": gettext_lazy("Før første endring"),
    "auto": gettext_lazy("Automatisk"),
    "manual": gettext_lazy("Lagret av deg"),
    "before_edit": gettext_lazy("Før regionredigering"),
    "before_import": gettext_lazy("Før bildeimport"),
    "before_restore": gettext_lazy("Før gjenoppretting"),
}


def _pc_only():
    if not desktop_versions.enabled():
        raise Http404


def _moment(value):
    return formats.date_format(timezone.localtime(value), "DATETIME_FORMAT")


def map_versions(request, map_id):
    _pc_only()
    map_template = get_object_or_404(MapTemplate, id=map_id)
    items = desktop_versions.listing(map_template.id)
    current = desktop_versions.content_hash(map_template)
    now = timezone.now()
    for item in items:
        item["kind_name"] = KIND_NAMES.get(item["kind"], item["kind"])
        # The version that is the same map as now has nothing to restore.
        item["current"] = item["hash"] == current
        item["recent"] = (now - item["saved_at"]).total_seconds() < 60
    return render(request, "home/map_versions.html", {
        "map_template": map_template, "versions": items,
        "current_version": map_template.map_data.get("version", 1),
        "current_regions": len(map_template.map_data.get("regions", [])),
        "label_length": desktop_versions.LABEL_LENGTH,
        "keep_automatic": desktop_versions.KEEP_AUTOMATIC,
        "interval_minutes": desktop_versions.AUTO_INTERVAL_SECONDS // 60,
    })


@require_POST
def map_version_create(request, map_id):
    _pc_only()
    label = request.POST.get("label", "").strip()[:desktop_versions.LABEL_LENGTH]
    with transaction.atomic():
        map_template = get_object_or_404(MapTemplate.objects.select_for_update(), id=map_id)
        try:
            desktop_versions.remember(map_template, "manual", label=label, strict=True)
        except OSError:
            messages.error(request, gettext('Versjonen kunne ikke lagres på PC-en. Sjekk at det er ledig plass på disken.'))
            return redirect("map_versions", map_id=map_id)
    if label:
        messages.success(request, gettext('Kartet er lagret som versjonen «%(label)s».') % {"label": label})
    else:
        messages.success(request, gettext('Kartet er lagret som en egen versjon.'))
    return redirect("map_versions", map_id=map_id)


@require_POST
def map_version_restore(request, map_id, version_id):
    _pc_only()
    with transaction.atomic():
        map_template = get_object_or_404(MapTemplate.objects.select_for_update(), id=map_id)
        try:
            desktop_versions.restore(map_template, version_id)
        except desktop_versions.VersionError:
            messages.error(request, gettext('Denne versjonen finnes ikke lenger eller kan ikke leses. Kartet er ikke endret.'))
            return redirect("map_versions", map_id=map_id)
        except OSError:
            messages.error(request, gettext('Kartet slik det er nå, kunne ikke tas vare på først, så det er ikke endret. Sjekk at det er ledig plass på disken.'))
            return redirect("map_versions", map_id=map_id)
    messages.success(request, gettext('Kartet er satt tilbake til versjonen fra %(time)s. Kartet slik det var rett før, er tatt vare på blant versjonene.')
                     % {"time": _moment(desktop_versions.saved_at(version_id))})
    return redirect("map_editor", map_id=map_id)
