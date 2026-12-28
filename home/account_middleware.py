"""Enforce moderation and new-account email checks on every HTTP/API request."""
from django.utils.translation import gettext, gettext_lazy
from django.contrib.auth import logout
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.urls import reverse

from .account_security import active_restriction, needs_verification

# Privacy policy, terms and about page stay readable during every security step.
LEGAL_PATHS = {"/info/about/", "/info/privacy/", "/info/terms/"}


class AccountAccessMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        request.local_admin_2fa_bypass = False
        public_landing = request.method in {"GET", "HEAD"} and request.path == reverse("home")
        # Language choice is public even while an account must complete a
        # security step. These exact endpoints expose no private account data.
        # The app manifest and the service worker carry no account data either.
        if request.path in {"/i18n/setlang/", "/i18n/javascript/", "/robots.txt", "/sitemap.xml",
                            "/.well-known/security.txt", "/csp-report/", "/manifest.webmanifest", "/sw.js",
                            "/discord/interactions/"}:
            return self.get_response(request)
        legal_page = request.method in {"GET", "HEAD"} and request.path in LEGAL_PATHS
        if request.user.is_authenticated:
            restriction = active_restriction(request.user)
            if restriction:
                request.account_restriction = restriction
                if public_landing:
                    logout(request)
                    return self.get_response(request)
                if request.path == "/support/" or request.path.startswith("/support/"):
                    # Appeals remain possible, but a password alone must not
                    # expose private cases through this moderation exception.
                    from . import email_factor
                    pending_factor = (email_factor.requires_email_factor(request.user)
                        and not email_factor.verified(request))
                    if pending_factor:
                        logout(request)
                    return self.get_response(request)
                logout(request)
                text = gettext('Kontoen er suspendert.') if restriction.kind == "suspended" else gettext('Kontoen er utestengt.')
                if (request.headers.get("Accept", "").find("application/json") >= 0
                        or request.path.startswith(("/chat/", "/social/", "/test-games/"))
                        or request.path.endswith(("/data/", "/action/"))):
                    return JsonResponse({"error": text, "account_restricted": True,
                                         "reason": restriction.reason,
                                         "expires_at": restriction.expires_at.isoformat() if restriction.expires_at else None,
                                         "support_url": reverse("support_home")}, status=403)
                return render(request, "home/account_restricted.html", {"restriction": restriction, "restriction_message": text}, status=403)
            from .email_factor import (factor_for as email_factor_for, local_admin_bypass,
                                       requires_email_factor, verified as email_verified)
            request.local_admin_2fa_bypass = local_admin_bypass(request)
            email_factor = email_factor_for(request.user) if requires_email_factor(request.user) else None
            if requires_email_factor(request.user, email_factor) and not email_verified(request, email_factor):
                request.email_two_factor_required = request.two_factor_required = True
                request.two_factor_verified = False
                target = reverse("account_email_two_factor_verify")
                public_help = public_landing or legal_page or request.method in {"GET", "HEAD"} and request.path in {
                    "/info/", "/info/reporting/", "/info/guide/", "/info/videos/", "/info/support/",
                }
                allowed = (request.path.startswith(("/accounts/email-2fa/", "/accounts/2fa/",
                        "/accounts/email/"))
                    or request.path == reverse("logout") or request.path.startswith("/static/")
                    or public_help)
                if allowed:
                    return self.get_response(request)
                is_api = ("application/json" in request.headers.get("Accept", "")
                    or request.content_type == "application/json"
                    or request.headers.get("X-Requested-With") == "XMLHttpRequest"
                    or request.path.startswith(("/chat/", "/social/", "/test-games/"))
                    or request.path.endswith(("/data/", "/action/")))
                if is_api:
                    return JsonResponse({"error": gettext('Bekreft e-postkoden før du fortsetter.'),
                        "two_factor_required": True, "next_url": target}, status=403)
                if request.method == "GET" and not request.path.startswith("/accounts/"):
                    request.session["email_2fa_next"] = request.get_full_path()
                return redirect(target)
            if requires_email_factor(request.user):
                request.two_factor_verified = True
            if needs_verification(request.user):
                request.email_verification_required = True
                # Only account confirmation/recovery/logout remains available.
                if not public_landing and not legal_page and not request.path.startswith((reverse("account"), "/static/", "/support/")):
                    if "application/json" in request.headers.get("Accept", ""):
                        return JsonResponse({"error": gettext('Bekreft e-postadressen før du fortsetter.'),
                                             "verification_required": True}, status=403)
                    return redirect("account_email")
            from .moderation_service import active_actions
            request.has_moderation_notice = active_actions(user=request.user).filter(kind__in=["warning", "chat_timeout"]).exists()
            if active_actions(kind="name_change", user=request.user).exists():
                request.name_change_required = True
                if not public_landing and not legal_page and not request.path.startswith((reverse("account"), "/support/", "/static/")):
                    if "application/json" in request.headers.get("Accept", ""):
                        return JsonResponse({"error": gettext('Velg et nytt visningsnavn på kontosiden før du fortsetter.'),
                                             "name_change_required": True}, status=403)
                    return redirect("account")
        return self.get_response(request)
