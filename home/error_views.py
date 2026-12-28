"""The page shown when a form is too old (CSRF), 9 December 2026.

Django's own page has no links. In the installed app, which has no browser
buttons, that was a dead end, for example when logging in failed because the
login page had been open for a long time. This page says what happened and
has «Prøv igjen», which fetches the page the form came from again, with a
fresh form. Requests from scripts get a short JSON answer instead.
"""
from django.http import JsonResponse
from django.middleware.csrf import REASON_NO_CSRF_COOKIE
from django.shortcuts import render
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext


def _wants_json(request):
    return ("application/json" in request.headers.get("Accept", "")
            or request.content_type == "application/json"
            or request.headers.get("X-Requested-With") == "XMLHttpRequest")


def _retry_url(request):
    # The page the form was on, if it is on this site; otherwise the front page.
    referer = request.headers.get("Referer", "")
    if referer and url_has_allowed_host_and_scheme(referer, allowed_hosts={request.get_host()},
                                                   require_https=request.is_secure()):
        return referer
    return "/"


def csrf_failure(request, reason=""):
    if _wants_json(request):
        return JsonResponse({"ok": False, "error": gettext(
            'Siden er for gammel, så ingenting ble lagret. Last inn siden på nytt og prøv igjen.')}, status=403)
    return render(request, "403_csrf.html", {
        "retry_url": _retry_url(request),
        "cookie_missing": reason == REASON_NO_CSRF_COOKIE,
    }, status=403)
