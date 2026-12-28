"""The map workshop on the PC (9 December 2026).

``scripts/desktop_workshop.py`` starts the same site on the user's own PC with
``DJANGO_DESKTOP_WORKSHOP=1``. Settings only allow that with DEBUG, SQLite and
loopback addresses (config/settings.py). There is one local user, who is
logged in automatically for requests from the PC itself, so the program opens
straight into the workshop without a password.
"""
from django.conf import settings
from django.contrib.auth import get_user_model, login
from django.utils import timezone

from config.local_admin_security import is_loopback_address


def desktop_user():
    """The PC's own user: an ordinary account with a confirmed e-mail address."""
    from .account_models import AccountSecurity
    user, created = get_user_model().objects.get_or_create(username=settings.DESKTOP_WORKSHOP_USER)
    if created:
        user.set_unusable_password()
        user.save(update_fields=["password"])
    AccountSecurity.objects.get_or_create(user=user, defaults={
        "email_verified_at": timezone.now(), "terms_version": settings.LEGAL_TERMS_VERSION, "terms_accepted_at": timezone.now()})
    return user


class DesktopWorkshopMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if (settings.DESKTOP_WORKSHOP and not request.user.is_authenticated
                and is_loopback_address(request.META.get("REMOTE_ADDR", ""))):
            login(request, desktop_user(), backend="django.contrib.auth.backends.ModelBackend")
        return self.get_response(request)
