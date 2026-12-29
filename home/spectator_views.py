"""Anonymous, read-only public game viewing, separate from admission settings."""
from collections import OrderedDict
import gzip
import hashlib
import json
import threading
import time

from django.core.serializers.json import DjangoJSONEncoder
from django.http import Http404, HttpResponse, HttpResponseNotModified
from django.shortcuts import get_object_or_404, render
from django.utils.cache import patch_vary_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

from .compression import compressed_page, pack
from .spectator_service import public_parties, spectator_data
from .stored_layout import current_language

# The answer to spectators is the same for all of them, so it is made once
# and kept: a popular game then costs no more than an unknown one. A new
# phase changes ``updated_at`` and is shown at once. What is stored elsewhere
# (a player's country pattern) may be this many seconds late.
ANSWER_SECONDS = 60
ANSWER_BYTES = 16_000_000
_ANSWERS = OrderedDict()
_ANSWERS_LOCK = threading.Lock()


@require_GET
@never_cache
@compressed_page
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
        record = get_object_or_404(party.phase_history.only("party"), pk=record_id)
    stage = request.GET.get("stage", "after")
    if stage not in {"before", "after"}:
        raise Http404
    return record, stage


@require_GET
@never_cache
def spectator_detail(request, party_id):
    """The page around the map. Its script asks for the map and the position
    (``spectator_json``), so they are made once and not once for each visitor."""
    party = get_object_or_404(public_parties().only("name", "owner"), pk=party_id)
    record, stage = _selection(request, party)
    return render(request, "home/spectator_detail.html", {"party": party, "record": record, "stage": stage})


def _answer(party, record, stage):
    """(ETag, compressed JSON) for everyone who watches this game now."""
    key = (party.pk, party.updated_at, record and record.pk, stage, current_language())
    now = time.monotonic()
    with _ANSWERS_LOCK:
        until, etag, packed = _ANSWERS.get(key, (0, "", b""))
        if until > now:
            _ANSWERS.move_to_end(key)
            return etag, packed
    whole = get_object_or_404(public_parties(), pk=party.pk)
    if record is not None:
        record = get_object_or_404(whole.phase_history, pk=record.pk)
    body = json.dumps(spectator_data(whole, record=record, stage=stage), cls=DjangoJSONEncoder,
                      ensure_ascii=False, separators=(",", ":")).encode()
    etag, packed = '"' + hashlib.blake2b(body, digest_size=16).hexdigest() + '"', pack(body)
    with _ANSWERS_LOCK:
        _ANSWERS[key] = (now + ANSWER_SECONDS, etag, packed)
        _ANSWERS.move_to_end(key)
        while len(_ANSWERS) > 1 and sum(len(row[2]) for row in _ANSWERS.values()) > ANSWER_BYTES:
            _ANSWERS.popitem(last=False)
    return etag, packed


@require_GET
def spectator_json(request, party_id):
    """Public spectator data, polled every few seconds by every viewer.

    The payload contains only public information and is the same for every
    viewer, so it may be compressed. The browser revalidates with its ETag
    and gets 304 Not Modified until the public position actually changes.
    """
    # Whether the game may be watched is asked every time, never remembered.
    party = get_object_or_404(public_parties().only("updated_at"), pk=party_id)
    record, stage = _selection(request, party)
    etag, packed = _answer(party, record, stage)
    requested = {value.strip() for value in request.headers.get("If-None-Match", "").split(",") if value.strip()}
    if etag in requested:
        response = HttpResponseNotModified()
    elif "gzip" in request.headers.get("Accept-Encoding", "").lower():
        response = HttpResponse(packed, content_type="application/json")
        response["Content-Encoding"] = "gzip"
    else:
        response = HttpResponse(gzip.decompress(packed), content_type="application/json")
    response["ETag"] = etag
    response["Cache-Control"] = "private, no-cache"
    patch_vary_headers(response, ("Accept-Encoding",))
    return response
