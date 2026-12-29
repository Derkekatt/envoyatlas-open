"""Authenticated visual orders reuse the same transactional services as forms.

The play screen loads the static map once from ``play_map`` (cacheable,
compressed) and polls ``play_data?format=state``: a compact state with an
ETag, answered with 304 Not Modified when nothing changed since the last poll.
Requests without ``format=state`` keep the original full response.
"""
from django.utils.translation import gettext, gettext_lazy
import hashlib
import json

from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import OperationalError
from django.http import HttpResponse, HttpResponseNotModified, JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import battles
from .gameplay import authorize_nation, delete_order, phase_key, save_order, set_ready
from .models import Party
from .play_screen import legal_options, screen_data, static_map_key, static_map_payload
from .practice import ComputerBusy, play_round


def _state_etag(data):
    """Hash of the state without the server clock, so idle polls match."""
    stable = dict(data)
    for key in ("phase", "current_phase"):
        if isinstance(stable.get(key), dict):
            stable[key] = {name: value for name, value in stable[key].items() if name != "server_now"}
    raw = json.dumps(stable, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return '"' + hashlib.blake2b(raw.encode(), digest_size=16).hexdigest() + '"'


def _if_none_match(request):
    return {value.strip() for value in request.headers.get("If-None-Match", "").split(",") if value.strip()}


def _access(request, party_id, *, is_test=False, practice=False, requested_nation=""):
    # Without the drawn map: it is most of what a game weighs, only play_map
    # and the full format use it, and Django then reads it by itself.
    games = Party.objects.defer("geometry_snapshot")
    if practice:
        # A game against the computer belongs to one person; for anyone else,
        # administrators included, it does not exist.
        party = get_object_or_404(games.select_related("practice"), pk=party_id, is_test=True, practice__user=request.user)
        if party.practice.solo and requested_nation in {item["id"] for item in party.setup_snapshot.get("nations", [])}:
            return party, requested_nation
        return party, party.participants.values_list("nation", flat=True).first()
    party = get_object_or_404(games, pk=party_id, is_test=is_test, practice__isnull=True)
    if is_test:
        if not (request.user.is_staff and request.user.is_active):
            raise PermissionDenied(gettext('Bare administrator kan bruke testpartier.'))
        nations = [item["id"] for item in party.setup_snapshot.get("nations", [])]
        if requested_nation and requested_nation not in nations:
            raise PermissionDenied(gettext('Landet finnes ikke i dette testpartiet.'))
        nation = requested_nation if requested_nation in nations else nations[0] if nations else None
    else:
        participant = party.participants.filter(user=request.user).first()
        if not participant and party.owner_id != request.user.pk:
            raise PermissionDenied(gettext('Bare deltakere og arrangøren kan lese dette partiet.'))
        nation = participant.nation if participant and not participant.surrendered_at else None
        if requested_nation and requested_nation != nation:
            raise PermissionDenied(gettext('Du kan bare lese dine egne hemmelige ordre.'))
    return party, nation


def _full_view(party, user, nation, *, is_test=False):
    """The game master leads without a country and sees through the fog."""
    from .game_master import is_game_master
    return not is_test and nation is None and is_game_master(party, user)


def _assert_edit(party, user, nation, *, is_test=False):
    authorize_nation(party, user, nation, test_admin=is_test)
    if party.status != "running" or not party.phase_deadline or party.phase_deadline <= timezone.now():
        raise ValueError(gettext('Fasen er låst eller ordrefristen er utløpt. Last inn gjeldende fase.'))


@login_required
@never_cache
@require_GET
def play_data(request, party_id, *, is_test=False, practice=False):
    party, nation = _access(request, party_id, is_test=is_test, practice=practice, requested_nation=request.GET.get("nation", ""))
    try:
        if request.GET.get("options"):
            _assert_edit(party, request.user, nation, is_test=is_test)
            return JsonResponse(legal_options(party, nation, request.GET.get("from", ""), request.GET.get("kind", ""),
                                              supported_from=request.GET.get("supported_from", ""), unit_type=request.GET.get("unit_type", "")))
        record = None
        if request.GET.get("record"):
            try:
                record_id = int(request.GET["record"])
            except (ValueError, TypeError):
                raise ValueError(gettext('Velg en gyldig historisk fase.')) from None
            record = get_object_or_404(party.phase_history, pk=record_id)
        stage = request.GET.get("stage", "after")
        if stage not in {"before", "orders", "after"}:
            raise ValueError(gettext('Velg før, ordre eller etter fasebehandlingen.'))
        compact = request.GET.get("format") == "state"
        data = screen_data(party, nation, is_test=is_test, record=record, stage=stage, compact=compact,
                           full_view=_full_view(party, request.user, nation, is_test=is_test))
        if not compact:
            return JsonResponse(data)
        etag = _state_etag(data)
        if etag in _if_none_match(request):
            response = HttpResponseNotModified()
        else:
            response = JsonResponse(data)
        response["ETag"] = etag
        return response
    except PermissionError as error:
        return JsonResponse({"ok": False, "error": str(error)}, status=403)
    except (ValueError, OSError) as error:
        return JsonResponse({"ok": False, "error": str(error)}, status=400)


@login_required
@require_GET
def play_map(request, party_id, *, is_test=False, practice=False):
    """Static locked map for players and the organiser; never game state.

    The bootstrap URL carries the content key and language (``v``), so the
    browser may keep that exact response; any other request must revalidate
    with the ETag. A huge map that the map worker has not drawn yet gives
    status 202 and «Kartet tegnes …» (stored_layout_queue.py); the play
    screen then asks again.
    """
    party, _nation = _access(request, party_id, is_test=is_test, practice=practice, requested_nation=request.GET.get("nation", ""))
    entry = static_map_payload(party)
    etag = '"' + entry["key"] + '"'
    cache_control = ("private, max-age=31536000, immutable" if request.GET.get("v") == entry["key"]
                     else "private, no-cache")
    if etag in _if_none_match(request):
        response = HttpResponseNotModified()
    elif "gzip" in request.headers.get("Accept-Encoding", "").lower():
        response = HttpResponse(entry["gzip"], content_type="application/json")
        response["Content-Encoding"] = "gzip"
    else:
        response = HttpResponse(entry["body"], content_type="application/json")
    response["ETag"] = etag
    response["Cache-Control"] = cache_control
    patch_vary_headers(response, ("Accept-Encoding", "Cookie"))
    return response


def play_map_url(party, *, is_test=False, practice=False, nation=""):
    from django.urls import reverse
    from urllib.parse import urlencode
    query = {"v": static_map_key(party)}
    if is_test and nation:
        query["nation"] = nation
    return reverse("practice_map" if practice else "test_play_map" if is_test else "play_map", kwargs={"party_id": party.pk}) + "?" + urlencode(query)


@login_required
@never_cache
@require_POST
def play_action(request, party_id, *, is_test=False, practice=False):
    try:
        if len(request.body) > 100_000:
            raise ValueError(gettext('Forespørselen er for stor.'))
        body = json.loads(request.body)
        if not isinstance(body, dict):
            raise ValueError(gettext('Forventet en ordreforespørsel.'))
        party, nation = _access(request, party_id, is_test=is_test, practice=practice, requested_nation=body.get("nation", ""))
        action, message = body.get("action"), ""
        if not isinstance(body.get("phase_key"), str) or body["phase_key"] != phase_key(party):
            return JsonResponse({"ok": False, "error": gettext('Fasen har endret seg. Last inn gjeldende fase før du fortsetter.')}, status=409)
        if action == "save":
            save_order(party.id, request.user, nation, body.get("order"), body["phase_key"], test_admin=is_test)
        elif action == "delete":
            if not isinstance(body.get("province"), str):
                raise ValueError(gettext('Velg ordren som skal fjernes.'))
            delete_order(party.id, request.user, nation, body["province"], body["phase_key"], test_admin=is_test)
        elif action == "ready" and practice:
            # «Klar» against the computer: it answers and the phase is processed now.
            message = battles.locked_message(play_round(party.id, request.user, body["phase_key"]))
        elif action == "ready":
            if type(body.get("ready")) is not bool:
                raise ValueError(gettext('Velg klar eller ikke klar.'))
            set_ready(party.id, request.user, nation, body["phase_key"], ready=body["ready"], test_admin=is_test)
        elif action == "start_units":
            from .party_service import submit_start_units
            # submit_start_units locks/revalidates the actual phase and deadline.
            submit_start_units(party.id, request.user, nation, body.get("units"), allow_test_admin=is_test, expected_phase=body["phase_key"])
        elif action == "battles":
            message = battles.decide(party.id, request.user, body.get("choices"), expected_phase=body["phase_key"],
                                     expected_stamp=body.get("stamp"), step=body.get("step"))
        else:
            raise ValueError(gettext('Ukjent spillhandling.'))
        party.refresh_from_db()
        compact = body.get("format") == "state"
        return JsonResponse({"ok": True, "message": message, "data": screen_data(
            party, nation, is_test=is_test, compact=compact, full_view=_full_view(party, request.user, nation, is_test=is_test))})
    except ComputerBusy as error:
        # play-screen.js asks again by itself. Not a 5xx: those are e-mailed to the administrator.
        return JsonResponse({"ok": False, "busy": True, "error": str(error)}, status=409)
    except (ValueError, TypeError, KeyError, UnicodeDecodeError) as error:
        return JsonResponse({"ok": False, "error": str(error)}, status=400)
    except PermissionError as error:
        return JsonResponse({"ok": False, "error": str(error)}, status=403)
    except OperationalError:
        return JsonResponse({"ok": False, "error": gettext('Partiet oppdateres samtidig. Ingen endringer ble bekreftet; prøv igjen.')}, status=409)

