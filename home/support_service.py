"""Persist support first; notification delivery never controls case creation."""
from django.utils.translation import gettext, gettext_lazy
from datetime import timedelta
import logging

from django.db import transaction
from django.db.models import F
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.utils import timezone
from django.utils.crypto import salted_hmac

from .social_service import _retry_busy_write
from .site_email import delivery_mode, email_configuration, send_system_mail
from .support_models import SupportCase, SupportReply

logger = logging.getLogger(__name__)


@_retry_busy_write
def create_case(user, *, subject, category, message, contact_email="", guest_identity=""):
    if not user.is_authenticated and not guest_identity:
        raise ValueError(gettext('En gjestehenvendelse må være knyttet til en nettleserøkt.'))
    identity = str(user.pk) if user.is_authenticated else "guest:" + guest_identity
    key = salted_hmac("support-dedup", f"{timezone.localdate()}:{identity}:{subject.strip().casefold()}:{message.strip()}").hexdigest()
    with transaction.atomic():
        SupportCase.objects.filter(deduplication_key=key).update(status=F("status"))
        return SupportCase.objects.get_or_create(deduplication_key=key, defaults={
            "user": user if user.is_authenticated else None, "subject": subject.strip(), "category": category,
            "message": message.strip(), "contact_email": contact_email.strip()})


def notify_case(case):
    config = email_configuration()
    status = delivery_mode()
    if not config.support_notification_email:
        status = "not_configured"
    elif status != "not_configured":
        try:
            # The contact address is a reply target, never the sender and never
            # proof of identity. Older stored data is revalidated defensively.
            reply_to = None
            if case.contact_email:
                try:
                    validate_email(case.contact_email)
                except ValidationError:
                    pass
                else:
                    reply_to = [case.contact_email]
            # Deliberately exclude message, evidence and bearer links.
            status = send_system_mail((gettext('%(site_name)s: ny supportsak %(case_number)s') % {'site_name': config.site_name, 'case_number': case.case_number}),
                (gettext('En ny supportsak er lagret: %(case_number)s. Logg inn i administratoroversikten for å behandle saken.') % {'case_number': case.case_number}),
                [config.support_notification_email], reply_to=reply_to)
        except Exception:
            logger.error(gettext('Supportvarsel kunne ikke leveres; saken er lagret.'))
            status = "failed"
    SupportCase.objects.filter(pk=case.pk).update(email_status=status)
    case.email_status = status


@_retry_busy_write
def add_reply(case_id, *, author, body, internal=False, status=None, assign=False):
    with transaction.atomic():
        SupportCase.objects.filter(pk=case_id).update(updated_at=timezone.now())
        case = SupportCase.objects.select_for_update().get(pk=case_id)
        if body.strip():
            SupportReply.objects.create(case=case, author=author, body=body.strip(), internal=internal)
        if status in {"new", "working", "closed"}:
            case.status = status
        if assign:
            case.assigned_to = author
        case.save(update_fields=["status", "assigned_to", "updated_at"])
    return case

