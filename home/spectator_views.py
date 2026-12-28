"""Anonymous, read-only public game viewing, separate from admission settings."""
import gzip
import hashlib
import json

from django.core.serializers.json import DjangoJSONEncoder
from django.http import Http404, HttpResponse, HttpResponseNotModified
from django.shortcuts import get_object_or_404, render
from django.utils.cache import patch_vary_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .spectator_service import public_parties, spectator_data


@require_GET
@never_cache
def spectator_list(request):
    from .party_catalog import party_catalog_context
    return render(request, "home/spectator_list.html", party_catalog_context(request, spectator_only=True))


def _selection(request, party):
    record = None
    if request.GET.get("record"):
        try:
            record_id = int(request.GET["record"])
        except (ValueError, TypeError):
            raise Http404
        record = get_object_or_404(party.phase_history, pk=record_id)
    stage = request.GET.get("stage", "after")
    if stage not in {"before", "after"}:
        raise Http404
    return record, stage


@require_GET
@never_cache
def spectator_detail(request, party_id):
    party = get_object_or_404(public_parties(), pk=party_id)
    record, stage = _selection(request, party)
    return render(request, "home/spectator_detail.html", {"party": party, "spectator_data": spectator_data(party, record=record, stage=stage)})


@require_GET
def spectator_json(request, party_id):
    """Public spectator data, polled every few seconds by every viewer.

    The payload contains only public information and is the same for every
    viewer, so it may be compressed. The browser revalidates with its ETag
    and gets 304 Not Modified until the public position actually changes.
    """
    party = get_object_or_404(public_parties(), pk=party_id)
    record, stage = _selection(request, party)
    body = json.dumps(spectator_data(party, record=record, stage=stage), cls=DjangoJSONEncoder,
                      ensure_ascii=False, separators=(",", ":")).encode()
    etag = '"' + hashlib.blake2b(body, digest_size=16).hexdigest() + '"'
    requested = {value.strip() for value in request.headers.get("If-None-Match", "").split(",") if value.strip()}
    if etag in requested:
        response = HttpResponseNotModified()
    elif "gzip" in request.headers.get("Accept-Encoding", "").lower() and len(body) > 1024:
        response = HttpResponse(gzip.compress(body, compresslevel=6), content_type="application/json")
        response["Content-Encoding"] = "gzip"
    else:
        response = HttpResponse(body, content_type="application/json")
    response["ETag"] = etag
    response["Cache-Control"] = "private, no-cache"
    patch_vary_headers(response, ("Accept-Encoding",))
    return response
