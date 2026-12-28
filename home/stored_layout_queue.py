"""Huge maps are drawn by the map worker, never in a web request (15 December 2026).

The web side: a middleware lets stored_layout defer a huge map in web
requests, and turns a LayoutPending that no page handled into «Kartet tegnes …»
(a page that checks again, or JSON with status 202). Pages with a map show the
same message in place of the map (party_map_preview.html), and the play screen
asks again by itself (play-screen.js). The map worker side: claim the oldest
waiting picture, let a child process draw it (run_map_layout_child), retry a
failed one a few times, and after a restart queue the huge maps of current
parties first. None of this changes the stored pictures, so this module is
not part of their version (stored_layout.layout_modules).
"""
from datetime import timedelta
import gc
import logging
import time

from django.conf import settings
from django.db.models import F, Q
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.translation import gettext_lazy
from django.views.decorators.http import require_GET

from .stored_layout import (LayoutPending, compute_layout, defer_heavy, layout_fingerprint, layout_version, pack,
                            queue_layout, site_languages, store_layout, unpack, _row_filter)
from .stored_layout_models import StoredMapLayout as Row

PENDING_TEXT = gettext_lazy("Kartet tegnes … Store kart tar litt tid første gang, og kartet kommer av seg selv.")
FAILED_TEXT = gettext_lazy("Kartet kunne ikke tegnes akkurat nå. Prøv igjen litt senere.")
MAX_ATTEMPTS = 3
RETRY_FAILED_AFTER = timedelta(hours=6)
UNUSED_AFTER = timedelta(days=45)
TIDY_SECONDS = 60
_last_tidy = None
logger = logging.getLogger(__name__)


def background_enabled():
    """True where a map worker runs: the server, not tests or the PC program."""
    value = getattr(settings, "MAP_LAYOUT_BACKGROUND", None)
    if value is None:
        value = (getattr(settings, "MAP_JOBS_ENABLED", not settings.DEBUG)
                 and not getattr(settings, "DESKTOP_WORKSHOP", False))
    return bool(value)


def layout_timeout():
    return max(30, int(getattr(settings, "MAP_LAYOUT_TIMEOUT_SECONDS", 300)))


def pending_info(request, pending):
    """What a page shows instead of a huge map that is still being drawn."""
    return {"pending": True, "failed": pending.state == Row.FAILED,
            "status_url": reverse("map_layout_status", kwargs={"fingerprint": pending.fingerprint,
                                                               "language": pending.language}),
            # Only a page fetched with GET may load itself again.
            "reload": request.method == "GET"}


def pending_response(request, pending):
    info = pending_info(request, pending)
    if "text/html" in request.headers.get("Accept", ""):
        response = render(request, "home/map_layout_pending.html", {"map_pending": info})
    else:
        response = JsonResponse({"ok": False, "pending": not info["failed"], "failed": info["failed"],
                                 "status_url": info["status_url"],
                                 "error": str(FAILED_TEXT if info["failed"] else PENDING_TEXT)},
                                status=503 if info["failed"] else 202)
    response["Cache-Control"] = "no-store"
    response["Retry-After"] = "3"
    return response


class MapLayoutMiddleware:
    """Web requests leave huge maps to the map worker (stored_layout.py)."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        token = defer_heavy.set(background_enabled())
        try:
            return self.get_response(request)
        finally:
            defer_heavy.reset(token)

    def process_exception(self, request, exception):
        if isinstance(exception, LayoutPending):
            return pending_response(request, exception)
        return None


@require_GET
def map_layout_status(request, fingerprint, language):
    """Is the picture ready? Public: the key is a hash of the map content only."""
    if (language not in site_languages() or len(fingerprint) != 32
            or any(character not in "0123456789abcdef" for character in fingerprint)):
        raise Http404
    state = _row_filter(fingerprint, language, layout_version(language)).values_list("state", flat=True).first()
    response = JsonResponse({"state": state or "missing"})
    response["Cache-Control"] = "no-store"
    return response


def claim_layout():
    """Mark the oldest waiting picture as being drawn; its id, or None."""
    now = timezone.now()
    for pk in Row.objects.filter(state=Row.PENDING).order_by("created_at").values_list("pk", flat=True)[:5]:
        if Row.objects.filter(pk=pk, state=Row.PENDING).update(state=Row.RUNNING, attempts=F("attempts") + 1, updated_at=now):
            return pk
    return None


def finish_layout_attempt(pk, error=None):
    """After the child: a picture still marked as being drawn failed."""
    now = timezone.now()
    changes = {"updated_at": now, **({"error": error[:200]} if error else {})}
    if Row.objects.filter(pk=pk, state=Row.RUNNING, attempts__gte=MAX_ATTEMPTS).update(state=Row.FAILED, **changes):
        logger.error("A huge map could not be drawn after %s attempts (stored layout %s).", MAX_ATTEMPTS, pk)
        return
    Row.objects.filter(pk=pk, state=Row.RUNNING).update(state=Row.PENDING, **changes)


def draw_claimed_layout(pk):
    """In the child: draw the picture in every site language and store it."""
    from .heavy_maps import is_heavy
    row = Row.objects.filter(pk=pk, state=Row.RUNNING).values_list("fingerprint", "language", "version", "source").first()
    if row is None:
        return
    fingerprint, language, version, source = row
    if version != layout_version(language) or not source:
        # Asked for by another release; a page asks again if it needs it.
        Row.objects.filter(pk=pk).delete()
        return
    board, geometry = unpack(bytes(source))
    if layout_fingerprint(board, geometry) != fingerprint:
        Row.objects.filter(pk=pk).update(state=Row.FAILED, error="fingerprint", updated_at=timezone.now())
        return
    heavy = is_heavy(geometry)
    for code in [language, *(item for item in site_languages() if item != language)]:
        code_version = layout_version(code)
        if code != language and _row_filter(fingerprint, code, code_version).filter(state=Row.READY).exists():
            continue
        # The second language mostly reuses the caches of the first.
        with translation.override(code):
            packed = pack(compute_layout(board, geometry))
        store_layout(fingerprint, code, code_version, packed, heavy=heavy)


def tidy_layouts(*, force=False):
    """Retry interrupted and failed pictures; forget old and unused ones."""
    global _last_tidy
    if not force and _last_tidy is not None and time.monotonic() - _last_tidy < TIDY_SECONDS:
        return
    _last_tidy = time.monotonic()
    now = timezone.now()
    stale = Row.objects.filter(state=Row.RUNNING, updated_at__lt=now - timedelta(seconds=layout_timeout() + 60))
    stale.filter(attempts__gte=MAX_ATTEMPTS).update(state=Row.FAILED, error="interrupted", updated_at=now)
    stale.update(state=Row.PENDING, updated_at=now)
    Row.objects.filter(state=Row.FAILED, updated_at__lt=now - RETRY_FAILED_AFTER).update(
        state=Row.PENDING, attempts=0, updated_at=now)
    for code in site_languages():
        Row.objects.filter(language=code).exclude(version=layout_version(code)).delete()
    Row.objects.exclude(language__in=site_languages()).filter(used_at__lt=now - timedelta(days=1)).delete()
    Row.objects.filter(used_at__lt=now - UNUSED_AFTER).delete()


def queue_active_layouts():
    """After a restart (often a new release), queue huge maps of current parties.

    The pictures are then drawn before anyone asks, one party at a time; the
    child draws every language. Returns how many were queued.
    """
    from .heavy_maps import is_heavy
    from .models import Party
    language = settings.LANGUAGE_CODE.lower()
    version = layout_version(language)
    recent = timezone.now() - timedelta(days=30)
    queued = 0
    ids = (Party.objects.exclude(status="cancelled")
           .filter(Q(status__in=("waiting", "running")) | Q(updated_at__gte=recent)).values_list("pk", flat=True))
    for pk in list(ids):
        party = Party.objects.filter(pk=pk).only("map_snapshot", "geometry_snapshot").first()
        if party is None or not is_heavy(party.geometry_snapshot):
            continue
        fingerprint = layout_fingerprint(party.map_snapshot, party.geometry_snapshot)
        if not _row_filter(fingerprint, language, version).exists():
            queued += queue_layout(fingerprint, language, version, party.map_snapshot, party.geometry_snapshot)
        del party
    gc.collect()
    return queued
