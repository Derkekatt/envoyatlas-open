"""Trust only the configured local proxy, and attribute upload quotas per user."""
from ipaddress import ip_address, ip_network

from django.conf import settings
from django.http import HttpResponse, HttpResponseBadRequest, JsonResponse
from django.utils.deprecation import MiddlewareMixin
from django.utils.translation import gettext

from .resource_limits import MediaQuotaExceeded, media_owner


class TrustedProxyMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        self.networks = [ip_network(value) for value in settings.TRUSTED_PROXY_CIDRS]

    def __call__(self, request):
        try:
            peer = ip_address(request.META.get("REMOTE_ADDR", ""))
            trusted = any(peer in network for network in self.networks)
        except ValueError:
            trusted = False
        if trusted:
            try:
                # Nginx replaces this header; never read a client-controlled XFF chain.
                address = str(ip_address(request.META["HTTP_X_REAL_IP"]))
            except (KeyError, ValueError):
                return HttpResponseBadRequest()
            request.META["ENVOYATLAS_PROXY_ADDR"] = str(peer)
            request.META["REMOTE_ADDR"] = address
        return self.get_response(request)


class UploadBudgetMiddleware(MiddlewareMixin):
    def __call__(self, request):
        user_id = request.user.pk if request.user.is_authenticated else None
        with media_owner(user_id):
            return super().__call__(request)

    def process_exception(self, request, exception):
        if isinstance(exception, MediaQuotaExceeded):
            # This is a user-correctable limit, not a traceback with upload data.
            return HttpResponseBadRequest(str(exception), content_type="text/plain; charset=utf-8")


class BoundedWriteMiddleware(MiddlewareMixin):
    def process_view(self, request, view, args, kwargs):
        if not settings.ENFORCE_WRITE_LIMITS or request.method not in {"POST", "PUT", "PATCH", "DELETE"}:
            return None
        if request.path == settings.CSP_REPORT_URI:
            # Browsers send these on their own; they must never use up the
            # visitor's budget for real changes. The view has its own limit.
            return None
        if request.path == "/discord/interactions/":
            # Every Discord user's clicks come from Discord's own servers, so a
            # limit per address would stop everyone at once. The view checks
            # Discord's signature and limits each Discord user instead.
            return None
        from .account_security import consume_limit
        limit = settings.WRITE_REQUESTS_PER_MINUTE
        allowed = consume_limit("writes:ip", request.META.get("REMOTE_ADDR", "unknown"), limit=3 * limit, seconds=60)
        if request.user.is_authenticated:
            allowed = consume_limit("writes:user", request.user.pk, limit=limit, seconds=60) and allowed
        if allowed:
            return None
        message = gettext("Du sender endringer for raskt. Vent ett minutt og prøv igjen; lagret arbeid er beholdt.")
        if "application/json" in request.headers.get("Accept", "") or request.content_type == "application/json":
            response = JsonResponse({"error": message}, status=429)
        else:
            response = HttpResponse(message, status=429, content_type="text/plain; charset=utf-8")
        response["Retry-After"] = "60"
        response["Cache-Control"] = "no-store"
        return response
