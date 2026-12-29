"""JSON-only chat routes; HTML rendering is deliberately left to safe DOM text."""
from django.utils.translation import gettext, gettext_lazy
from functools import wraps
import json

from django.core.exceptions import ValidationError
from django.db import IntegrityError, OperationalError
from django.http import JsonResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST

from . import chat_service


def chat_json(view):
    @wraps(view)
    @never_cache
    def protected(request, *args, **kwargs):
        if not request.user.is_authenticated:
            return JsonResponse({"error": gettext('Logg inn for å bruke partichatten.')}, status=403)
        try:
            response = view(request, *args, **kwargs)
        except chat_service.ChatError as error:
            response = JsonResponse({"error": str(error)}, status=error.status)
        except (ValidationError, ValueError, TypeError):
            response = JsonResponse({"error": gettext('Handlingen eller samtalen ble ikke gjenkjent. Last samtalen på nytt.')}, status=400)
        except (IntegrityError, OperationalError):
            response = JsonResponse({"error": gettext('En annen endring lagres. Prøv igjen om et øyeblikk.'), "retryable": True}, status=409)
        response["Cache-Control"] = "private, no-store"
        response["Vary"] = "Cookie"
        return response
    return protected


@chat_json
@require_GET
def chat_data(request, party_id):
    return JsonResponse(chat_service.overview(party_id, request.user, seen=request.GET.get("seen", "")))


@chat_json
@require_GET
def chat_messages(request, party_id, conversation_id):
    return JsonResponse(chat_service.messages(party_id, conversation_id, request.user,
        before=request.GET.get("before"), after=request.GET.get("after"), query=request.GET.get("q", "")))


@chat_json
@require_GET
def chat_message(request, party_id, conversation_id, message_id):
    return JsonResponse(chat_service.messages(party_id, conversation_id, request.user, message_id=message_id))


@chat_json
@require_POST
def chat_action(request, party_id):
    if len(request.body) > 65536:
        raise chat_service.ChatError(gettext('Chathandlingen er for stor.'))
    try:
        payload = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        raise chat_service.ChatError(gettext('Forespørselen kunne ikke leses. Prøv igjen.'))
    result = chat_service.act(party_id, request.user, payload)
    return JsonResponse({"ok": True, **result, "data": chat_service.overview(party_id, request.user)})
