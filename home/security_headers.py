"""Content Security Policy and Permissions-Policy on every response.

Scripts may only come from this site. Styles may be inline because templates
and the map editor use style attributes. The only frame source is YouTube's
privacy-enhanced player, which help-video.js loads after an explicit click.
Google's sign-in page is a form target only when Google login is configured.
"""
from django.conf import settings

PERMISSIONS_POLICY = ("accelerometer=(), camera=(), geolocation=(), gyroscope=(), magnetometer=(), "
                      "microphone=(), payment=(), usb=()")
CSP_HEADERS = {"enforce": "Content-Security-Policy", "report-only": "Content-Security-Policy-Report-Only"}


def content_security_policy(*, report_uri="", google_login=False):
    form_action = "form-action 'self'" + (" https://accounts.google.com" if google_login else "")
    directives = [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: blob:",
        "font-src 'self' data:",
        "connect-src 'self'",
        "media-src 'self' blob:",
        "frame-src https://www.youtube-nocookie.com",
        "object-src 'none'",
        "base-uri 'self'",
        form_action,
        "frame-ancestors 'none'",
    ]
    if report_uri:
        directives.append("report-uri " + report_uri)
    return "; ".join(directives)


class SecurityHeadersMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response
        mode = getattr(settings, "CSP_MODE", "enforce")
        self.csp_header = CSP_HEADERS.get(mode)
        from .google_login import google_login_available
        self.csp_value = content_security_policy(report_uri=getattr(settings, "CSP_REPORT_URI", ""),
                                                 google_login=google_login_available())

    def __call__(self, request):
        response = self.get_response(request)
        if self.csp_header and self.csp_header not in response:
            response[self.csp_header] = self.csp_value
        if "Permissions-Policy" not in response:
            response["Permissions-Policy"] = PERMISSIONS_POLICY
        return response
