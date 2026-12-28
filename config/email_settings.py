"""Build mail settings from explicit environment values and a private local file.

This module never connects to a provider and never writes configuration values
to logs. Keeping the builder independent makes precedence and fail-closed
behaviour testable without reading or replacing a real mailbox password.
"""
from django.core.exceptions import ImproperlyConfigured


SMTP_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
DUMMY_BACKEND = "django.core.mail.backends.dummy.EmailBackend"


def build_email_settings(environment, local=None):
    local = local or {}

    def value(name, default):
        return environment.get("DJANGO_" + name, local.get(name, default))

    def enabled(name, default=False):
        raw = value(name, default)
        return raw if isinstance(raw, bool) else str(raw).lower() in {"1", "true", "yes"}

    try:
        port = int(value("EMAIL_PORT", 587))
        timeout = int(value("EMAIL_TIMEOUT", 15))
    except (TypeError, ValueError) as error:
        raise ImproperlyConfigured("EMAIL_PORT og EMAIL_TIMEOUT må være heltall.") from None
    if not 1 <= port <= 65535 or not 1 <= timeout <= 120:
        raise ImproperlyConfigured("Velg gyldig EMAIL_PORT og EMAIL_TIMEOUT mellom 1 og 120 sekunder.")

    settings = {
        "EMAIL_HOST": value("EMAIL_HOST", "mail.example.com"),
        "EMAIL_PORT": port,
        "EMAIL_HOST_USER": value("EMAIL_HOST_USER", "support@envoyatlas.site"),
        "EMAIL_HOST_PASSWORD": value("EMAIL_HOST_PASSWORD", ""),
        "EMAIL_USE_TLS": enabled("EMAIL_USE_TLS", True),
        "EMAIL_USE_SSL": enabled("EMAIL_USE_SSL", False),
        "EMAIL_TIMEOUT": timeout,
        "DEFAULT_FROM_EMAIL": value("DEFAULT_FROM_EMAIL", "EnvoyAtlas <support@envoyatlas.site>"),
    }
    if settings["EMAIL_USE_TLS"] and settings["EMAIL_USE_SSL"]:
        raise ImproperlyConfigured("Velg enten EMAIL_USE_TLS eller EMAIL_USE_SSL etter e-postleverandørens oppsett.")

    smtp_ready = bool(settings["EMAIL_HOST"] and settings["EMAIL_HOST_USER"]
                      and settings["EMAIL_HOST_PASSWORD"]
                      and (settings["EMAIL_USE_TLS"] or settings["EMAIL_USE_SSL"]))
    requested_backend = value("EMAIL_BACKEND", SMTP_BACKEND)
    # A missing mailbox password must not trigger unauthenticated SMTP or a
    # console fallback that might print password-reset or login secrets.
    backend = DUMMY_BACKEND if requested_backend == SMTP_BACKEND and not smtp_ready else requested_backend
    provider_ready = backend == SMTP_BACKEND and smtp_ready
    external = enabled("EMAIL_EXTERNAL_DELIVERY", provider_ready)
    two_factor = enabled("EMAIL_TWO_FACTOR_ENABLED", provider_ready)
    if backend == SMTP_BACKEND:
        external = external and smtp_ready
        two_factor = two_factor and external
    elif backend in {DUMMY_BACKEND, "django.core.mail.backends.console.EmailBackend",
                     "django.core.mail.backends.filebased.EmailBackend",
                     "django.core.mail.backends.locmem.EmailBackend"}:
        external = False
        two_factor = False
    settings.update(EMAIL_BACKEND=backend, EMAIL_SMTP_READY=provider_ready,
                    EMAIL_EXTERNAL_DELIVERY=external, EMAIL_TWO_FACTOR_ENABLED=two_factor)
    return settings
