"""Public trust pages and machine-readable files.

Privacy policy, terms of use and the about page, plus robots.txt, sitemap.xml,
/.well-known/security.txt and the endpoint that receives Content Security
Policy violation reports from browsers.
"""
from datetime import date
import json
import logging
from urllib.parse import urlsplit
from xml.sax.saxutils import escape

from django.conf import settings
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.translation import gettext
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

logger = logging.getLogger(__name__)

# Private, per-account or user-generated areas stay out of search engines.
ROBOTS_DISALLOW = ("/accounts/", "/admin/", "/moderation/", "/support/", "/report/", "/reports/",
                   "/players/", "/friends/", "/social/", "/media/", "/maps/", "/workshop/", "/setups/",
                   "/parties/", "/test-games/", "/watch/", "/catalog/", "/i18n/", "/csp-report/", "/healthz/")
SITEMAP_NAMES = ("home", "practice_home", "info_home", "info_getting_started", "info_situations", "info_guide", "info_workshop_guide", "info_workshop_tools", "info_reporting", "info_videos", "info_donate",
                 "info_about", "info_privacy", "info_terms")
# RFC 9116 requires an expiry. Renew it (and check the contact) before this date.
SECURITY_TXT_EXPIRES = "2027-11-01T00:00:00Z"
MAX_CSP_REPORT_BYTES = 8192


def public_paths():
    """The paths of the public pages listed in sitemap.xml (the ones that get a canonical link)."""
    return {reverse(name) for name in SITEMAP_NAMES}


def site_origin():
    # Trusted configuration, never the request's Host header.
    return getattr(settings, "ACCOUNT_SITE_URL", "http://127.0.0.1:8001").rstrip("/")


def public_contact_email():
    from .site_email import email_configuration
    config = email_configuration()
    return (getattr(config, "public_support_email", "") or getattr(config, "from_email", "")
            or "support@envoyatlas.site")


def legal_context():
    from .chat_service import _retention_days
    return {"legal_updated": date.fromisoformat(settings.LEGAL_TERMS_VERSION),
            "privacy_updated": date.fromisoformat(getattr(settings, "LEGAL_PRIVACY_UPDATED", settings.LEGAL_TERMS_VERSION)),
            "contact_email": public_contact_email(),
            "site_operator": getattr(settings, "SITE_OPERATOR_NAME", ""),
            "chat_retention_days": _retention_days(),
            "minimum_age": settings.ACCOUNT_MINIMUM_AGE}


@require_GET
def info_privacy(request):
    return render(request, "home/legal_privacy.html", legal_context())


@require_GET
def info_terms(request):
    return render(request, "home/legal_terms.html", legal_context())


def _web_address(value):
    """An address from the settings, or "" for anything that is not a plain web page."""
    return value if value.startswith("https://") else ""


@require_GET
def info_about(request):
    return render(request, "home/legal_about.html", {**legal_context(), "source_code_url": _web_address(settings.SOURCE_CODE_URL)})


def _text(lines):
    response = HttpResponse("\n".join(lines) + "\n", content_type="text/plain; charset=utf-8")
    response["Cache-Control"] = "public, max-age=3600"
    return response


@require_GET
def robots_txt(request):
    if not getattr(settings, "ROBOTS_ALLOW_INDEXING", True):
        return _text(["User-agent: *", "Disallow: /"])
    return _text(["User-agent: *", *("Disallow: " + path for path in ROBOTS_DISALLOW), "",
                  "Sitemap: " + site_origin() + reverse("sitemap_xml")])


@require_GET
def sitemap_xml(request):
    origin = site_origin()
    entries = "".join("<url><loc>" + escape(origin + reverse(name)) + "</loc></url>" for name in SITEMAP_NAMES)
    body = ('<?xml version="1.0" encoding="UTF-8"?>\n'
            '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' + entries + "</urlset>\n")
    response = HttpResponse(body, content_type="application/xml; charset=utf-8")
    response["Cache-Control"] = "public, max-age=3600"
    return response


@require_GET
def security_txt(request):
    origin = site_origin()
    return _text(["Contact: mailto:" + public_contact_email(),
                  "Expires: " + SECURITY_TXT_EXPIRES,
                  "Preferred-Languages: no, en",
                  "Canonical: " + origin + "/.well-known/security.txt",
                  "Policy: " + origin + reverse("info_about")])


def _short_source(value):
    """Keep only scheme and host (or a CSP keyword); never paths or queries."""
    value = str(value or "")[:500]
    if value in {"inline", "eval", "data", "blob", "self", "wasm-eval", "trusted-types-policy"}:
        return value
    parts = urlsplit(value)
    if parts.scheme and parts.netloc:
        return parts.scheme + "://" + parts.netloc
    return parts.scheme or "-"


def _short_page(value):
    return (urlsplit(str(value or "")[:500]).path or "-")[:120]


@csrf_exempt
@require_POST
def csp_report(request):
    """Browsers report blocked content here. Logged in short form, without user data."""
    from .account_security import request_limit
    try:
        declared = int(request.META.get("CONTENT_LENGTH") or 0)
    except ValueError:
        return HttpResponse(status=400)
    if declared > MAX_CSP_REPORT_BYTES:
        return HttpResponse(status=413)
    if not request_limit(request, "csp-report", limit=20, seconds=600):
        return HttpResponse(status=204)
    body = request.body
    if len(body) > MAX_CSP_REPORT_BYTES:
        return HttpResponse(status=413)
    try:
        report = json.loads(body.decode("utf-8")).get("csp-report", {})
    except (ValueError, UnicodeDecodeError, AttributeError):
        return HttpResponse(status=400)
    if not isinstance(report, dict):
        return HttpResponse(status=400)
    if not report:
        return HttpResponse(status=204)
    directive = str(report.get("effective-directive") or report.get("violated-directive") or "-")[:60]
    logger.warning(gettext("CSP-brudd: %(directive)s blokkerte %(blocked)s på %(page)s"), {
        "directive": directive, "blocked": _short_source(report.get("blocked-uri")),
        "page": _short_page(report.get("document-uri"))})
    return HttpResponse(status=204)
