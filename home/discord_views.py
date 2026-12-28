"""Pages for the Discord bot (8 December 2026).

- /discord/interactions/ receives Discord's signed requests (no cookies, no
  CSRF token: the Ed25519 signature is the proof).
- /discord/link/ and /discord/login/ use the one-time codes from the bot. As
  with Django's password reset, the code is moved from the address into the
  session at once, so it is not kept in the browser history or sent onwards.
"""
import json
import logging

from django.contrib import messages
from django.contrib.auth import login as auth_login
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.utils.translation import gettext
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from . import discord_api as api
from .discord_accounts import find_code, link, login_allowed, problem_for, spend_code, unlink
from .discord_models import DiscordAccount

logger = logging.getLogger(__name__)
MAX_BODY = 64 * 1024
SESSION = {"link": "discord_link_code", "login": "discord_login_code"}


@csrf_exempt
@never_cache
def interactions(request):
    if request.method != "POST":
        return HttpResponse(status=405)
    if not api.enabled():
        return HttpResponse(status=404)
    if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_BODY:
        return HttpResponse(status=413)
    body = request.body
    if not api.verify(request.headers.get("X-Signature-Ed25519", ""), request.headers.get("X-Signature-Timestamp", ""), body):
        return HttpResponse("invalid request signature", status=401, content_type="text/plain")
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return HttpResponse(status=400)
    if not isinstance(payload, dict):
        return HttpResponse(status=400)
    from .discord_bot import handle
    return JsonResponse(handle(payload))


@never_cache
def code_entry(request, purpose, code):
    """Keep the code in the session and continue on a clean address."""
    if purpose in SESSION and isinstance(code, str) and len(code) <= 100:
        request.session[SESSION[purpose]] = code
    return redirect("discord_link" if purpose == "link" else "discord_login")


def _expired(request):
    return render(request, "home/discord_code.html", {"expired": True}, status=410)


@never_cache
@login_required
@require_http_methods(["GET", "POST"])
def discord_link(request):
    row = find_code(request.session.get(SESSION["link"], ""), "link")
    if row is None:
        return _expired(request)
    if request.method == "POST":
        try:
            link(request.user, row)
        except ValueError as error:
            messages.error(request, str(error))
        else:
            request.session.pop(SESSION["link"], None)
            messages.success(request, gettext("Discord er koblet til kontoen. Nå kan du spille og få varsler på Discord."))
        return redirect("account")
    return render(request, "home/discord_code.html", {"purpose": "link", "discord_name": row.username,
                                                      "existing": DiscordAccount.objects.filter(user=request.user).first()})


@never_cache
@require_http_methods(["GET", "POST"])
def discord_login(request):
    row = find_code(request.session.get(SESSION["login"], ""), "login")
    account = DiscordAccount.objects.select_related("user").filter(discord_id=row.discord_id).first() if row else None
    if account is None or not login_allowed(account.user) or problem_for(account.user):
        return _expired(request)
    if request.method == "POST":
        if not spend_code(row):
            return _expired(request)
        request.session.pop(SESSION["login"], None)
        auth_login(request, account.user, backend="django.contrib.auth.backends.ModelBackend")
        for key in ("admin_2fa_proof", "email_2fa_proof", "email_2fa_attempts"):
            request.session.pop(key, None)
        messages.success(request, gettext("Du er logget inn med Discord."))
        return redirect("party_mine")
    return render(request, "home/discord_code.html", {"purpose": "login", "discord_name": row.username,
                                                      "username": account.user.get_username()})


@login_required
@require_POST
def discord_unlink(request):
    try:
        unlink(request.user)
    except ValueError as error:
        messages.error(request, str(error))
    else:
        messages.success(request, gettext("Discord er koblet fra kontoen."))
    return redirect("account")
