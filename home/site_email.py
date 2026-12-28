"""Shared mail identity; provider credentials remain environment configuration."""
from django.utils.translation import gettext, gettext_lazy
from email.utils import formataddr, parseaddr
from types import SimpleNamespace

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.mail import EmailMessage
from django.core.validators import validate_email
from django.views.decorators.debug import sensitive_variables

from .support_models import SiteEmailConfiguration


def email_configuration():
    row = SiteEmailConfiguration.objects.first()
    if row:
        return row
    name, address = parseaddr(settings.DEFAULT_FROM_EMAIL)
    return SimpleNamespace(site_name=getattr(settings, "SITE_NAME", "EnvoyAtlas"), public_support_email="",
        support_notification_email="", from_email=address, from_name=name,
        reply_to_email="", outbound_verified_at=None)


def delivery_mode():
    backend = settings.EMAIL_BACKEND
    if backend == "django.core.mail.backends.smtp.EmailBackend":
        ready = (bool(settings.EMAIL_HOST and settings.EMAIL_HOST_USER and settings.EMAIL_HOST_PASSWORD)
            and bool(getattr(settings, "EMAIL_EXTERNAL_DELIVERY", False))
            and type(settings.EMAIL_PORT) is int and 1 <= settings.EMAIL_PORT <= 65535
            and bool(settings.EMAIL_USE_TLS) != bool(settings.EMAIL_USE_SSL))
        return "provider" if ready else "not_configured"
    if backend in {"django.core.mail.backends.console.EmailBackend", "django.core.mail.backends.filebased.EmailBackend"}:
        return "local_log"
    if backend == "django.core.mail.backends.locmem.EmailBackend":
        return "test"
    if backend == "django.core.mail.backends.dummy.EmailBackend":
        return "not_configured"
    # A custom provider must be explicitly configured as an external sender.
    return "provider" if getattr(settings, "EMAIL_EXTERNAL_DELIVERY", False) else "not_configured"


def _addresses(values):
    if isinstance(values, str):
        values = [values]
    result = []
    for value in values:
        if not isinstance(value, str):
            raise ValueError(gettext('Oppgi en gyldig e-postadresse.'))
        value = value.strip()
        try:
            validate_email(value)
        except ValidationError:
            raise ValueError(gettext('Oppgi en gyldig e-postadresse.')) from None
        result.append(value)
    return result


@sensitive_variables()
def send_system_mail(subject, body, recipients, *, sensitive=False, reply_to=None):
    mode = delivery_mode()
    if mode == "not_configured":
        raise ValueError(gettext('Ekstern e-posttjeneste er ikke konfigurert.'))
    if sensitive and mode == "local_log":
        raise ValueError(gettext('E-postutsending er ikke tilgjengelig. Koder og bekreftelseslenker blir ikke skrevet til logger.'))
    config = email_configuration()
    default_reply = [config.reply_to_email] if config.reply_to_email else []
    replies = _addresses(default_reply if reply_to is None else reply_to)
    addresses = _addresses(recipients)
    if not addresses:
        raise ValueError(gettext('Oppgi en gyldig e-postadresse.'))
    from .account_security import consume_limit
    if (not consume_limit("mail:site", "site", limit=settings.SYSTEM_EMAILS_PER_HOUR, seconds=3600)
        or any(not consume_limit("mail:recipient", address.casefold(),
            limit=settings.SYSTEM_EMAILS_PER_RECIPIENT_HOUR, seconds=3600) for address in set(addresses))):
        raise ValueError(gettext("E-postgrensen er nådd. Vent litt før du ber om en ny melding."))
    message = EmailMessage(subject=subject, body=body,
        from_email=formataddr((config.from_name or config.site_name, config.from_email)) if config.from_email else settings.DEFAULT_FROM_EMAIL,
        to=addresses, reply_to=replies)
    try:
        sent = message.send(fail_silently=False)
    except Exception:
        # Provider exceptions may include authentication diagnostics. Only the
        # non-secret action result is exposed to callers and application logs.
        raise ValueError(gettext('E-posten kunne ikke sendes. Prøv igjen senere eller kontakt nettstedsansvarlig.')) from None
    if not sent:
        raise ValueError(gettext('E-posttjenesten godtok ikke meldingen for sending.'))
    return mode

