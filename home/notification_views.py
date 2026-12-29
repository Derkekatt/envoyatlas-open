"""Notification settings, devices for push, and the files that make the site an app."""
import json

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse, RawPostDataException
from django.shortcuts import redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext
from django.views.decorators.cache import cache_control
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from . import notifications
from .notification_models import PushSubscription
from .web_push import allowed_endpoint, b64url_decode, enabled as push_enabled

MAX_DEVICES = 10


def device_label(user_agent):
    """A short, recognisable name for a device, never the whole browser string."""
    text = user_agent or ""
    browser = next((name for marker, name in (("Edg/", "Edge"), ("Firefox/", "Firefox"), ("OPR/", "Opera"),
                                               ("Chrome/", "Chrome"), ("Safari/", "Safari")) if marker in text), "")
    system = next((name for marker, name in (("Android", "Android"), ("iPhone", "iPhone"), ("iPad", "iPad"),
                                              ("Windows", "Windows"), ("Mac OS", "Mac"), ("Linux", "Linux")) if marker in text), "")
    if browser and system:
        return gettext('%(browser)s på %(system)s') % {"browser": browser, "system": system}
    return browser or system or gettext('Ukjent enhet')


@login_required
@require_http_methods(["GET", "POST"])
def account_notifications(request):
    notifications.remember_language(request.user, request.LANGUAGE_CODE)
    from .discord_models import DiscordAccount
    discord = DiscordAccount.objects.filter(user=request.user).first()
    # The Discord column is shown only for an account linked to Discord.
    channels = notifications.CHANNELS if discord else ("email", "push")
    if request.method == "POST":
        values = {kind: {channel: request.POST.get(f"{kind}-{channel}") == "on" for channel in channels}
                  for kind in notifications.KINDS}
        notifications.save_choices(request.user, values, language=request.LANGUAGE_CODE, channels=channels)
        messages.success(request, gettext('Varslene er lagret.'))
        return redirect("account_notifications")
    choices = notifications.choices_for(request.user)
    rows = [{"kind": kind, "label": label, **choices[kind]} for kind, (label, _email, _push) in notifications.KINDS.items()]
    return render(request, "home/account_notifications.html", {
        "rows": rows, "devices": request.user.push_subscriptions.order_by("-created_at"),
        "push_available": push_enabled(), "vapid_public_key": settings.WEBPUSH_PUBLIC_KEY,
        "has_email": bool(request.user.email), "discord": discord})


def _json_body(request):
    try:
        payload = json.loads(request.body or b"{}")
    except (ValueError, RawPostDataException):  # not JSON, or an ordinary form that is already read
        return None
    return payload if isinstance(payload, dict) else None


@login_required
@require_POST
def push_subscribe(request):
    if not push_enabled():
        return JsonResponse({"error": gettext('Varsler på telefonen er ikke slått på for nettstedet ennå.')}, status=503)
    payload = _json_body(request)
    keys = (payload or {}).get("keys") if isinstance((payload or {}).get("keys"), dict) else {}
    endpoint, p256dh, auth = (payload or {}).get("endpoint"), keys.get("p256dh"), keys.get("auth")
    try:
        valid = (isinstance(endpoint, str) and len(endpoint) <= 1000 and allowed_endpoint(endpoint)
                 and isinstance(p256dh, str) and len(b64url_decode(p256dh)) == 65
                 and isinstance(auth, str) and len(b64url_decode(auth)) == 16)
    except (ValueError, TypeError):
        valid = False
    if not valid:
        return JsonResponse({"error": gettext('Nettleseren ga en ugyldig påmelding. Prøv igjen.')}, status=400)
    row, created = PushSubscription.objects.update_or_create(endpoint=endpoint, defaults={
        "user": request.user, "p256dh": p256dh, "auth": auth, "failures": 0,
        "label": device_label(request.META.get("HTTP_USER_AGENT", ""))[:80]})
    for old in request.user.push_subscriptions.order_by("-created_at")[MAX_DEVICES:]:
        old.delete()
    notifications.remember_language(request.user, request.LANGUAGE_CODE)
    return JsonResponse({"ok": True, "id": row.pk, "label": row.label, "created": created})


@login_required
@require_POST
def push_remove(request):
    payload = _json_body(request) or {}
    rows = request.user.push_subscriptions.all()
    if "endpoint" in payload:
        rows = rows.filter(endpoint=str(payload["endpoint"])[:1000])
    elif str(request.POST.get("device", "")).isdigit():
        rows = rows.filter(pk=int(request.POST["device"]))
    else:
        rows = rows.none()
    removed = rows.delete()[0]
    if request.content_type == "application/json":
        return JsonResponse({"ok": True, "removed": removed})
    messages.success(request, gettext('Enheten får ikke lenger varsler.'))
    return redirect("account_notifications")


@login_required
@require_POST
def push_test(request):
    from .account_security import consume_limit
    if not request.user.push_subscriptions.exists():
        return JsonResponse({"error": gettext('Slå på varsler på denne enheten først.')}, status=400)
    if not consume_limit("push:test", request.user.pk, limit=5, seconds=3600):
        return JsonResponse({"error": gettext('Du har sendt mange prøver. Vent litt.')}, status=429)
    notifications.remember_language(request.user, request.LANGUAGE_CODE)
    now = timezone.now()
    row = notifications.enqueue(request.user, "test", f"test:{request.user.pk}:{now.timestamp()}")
    if row is None:
        return JsonResponse({"error": gettext('Du har sendt mange prøver. Vent litt.')}, status=429)
    # Sent at once, so the person sees the result while the page is open.
    _deliver_one(row, now)
    row.refresh_from_db()
    if row.push_status != "sent":
        return JsonResponse({"error": gettext('Prøven kom ikke fram til push-tjenesten. Slå varslene av og på igjen på denne enheten.')}, status=502)
    return JsonResponse({"ok": True})


def _deliver_one(row, now):
    from django.utils import translation
    from .notification_models import Notification
    Notification.objects.filter(pk=row.pk).update(processed_at=now)
    with translation.override(notifications._language(translation.get_language())):
        title, text, path = notifications.render(row)
    status = notifications.send_push(row.user, {"title": title, "body": text, "url": path, "tag": "test"}, now=now)
    Notification.objects.filter(pk=row.pk).update(push_status=status, email_status="off")


@require_GET
@cache_control(max_age=3600)
def manifest(request):
    data = {
        "name": "EnvoyAtlas", "short_name": "EnvoyAtlas",
        "description": gettext('Spill Diplomacy på nett med venner og nye motspillere.'),
        "lang": "en-GB" if request.LANGUAGE_CODE.startswith("en") else "nb",
        "start_url": "/?source=app", "scope": "/", "display": "standalone",
        "background_color": "#011c2a", "theme_color": "#023047",
        "icons": [
            {"src": static("home/app-icon-192.png"), "sizes": "192x192", "type": "image/png"},
            {"src": static("home/app-icon-512.png"), "sizes": "512x512", "type": "image/png"},
            {"src": static("home/app-icon-maskable-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
        ],
    }
    return HttpResponse(json.dumps(data, ensure_ascii=False), content_type="application/manifest+json")


@require_GET
def service_worker(request):
    response = render(request, "home/service_worker.js", {}, content_type="application/javascript")
    # Browsers check for a new service worker on every visit.
    response["Cache-Control"] = "no-cache"
    return response
