"""Explicit authentication and language fixtures; production rules stay active."""
from pathlib import Path
from types import SimpleNamespace
from unittest import SkipTest
import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client
from django.test import SimpleTestCase as DjangoSimpleTestCase
from django.test import TestCase as DjangoTestCase
from django.test import TransactionTestCase as DjangoTransactionTestCase
from django.utils import translation


class _BoardLeftOut:
    def __init__(self, name):
        self.name = name

    def __getitem__(self, key):
        raise SkipTest(f"scripts/guide/{self.name} is not part of the open copy of the project.")


def classic_board(name):
    """One of the two maps of the classic board in scripts/guide.

    The project's licence does not cover them, so the open copy on GitHub
    leaves them out. A test that uses one is skipped there;
    test_example_map_20261228.py plays, exports and checks the example map,
    which is our own.
    """
    path = Path(settings.BASE_DIR) / "scripts" / "guide" / name
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else _BoardLeftOut(name)


def close_response(response):
    """Close a test response without closing the test's database connection.

    Closing a response sends request_finished, and Django's receiver then
    closes the connection when it looks unusable, which is always true inside a
    test transaction. SQLite's in-memory test database ignores that close;
    PostgreSQL does not, so every later query in the test class failed. The
    test client itself closes responses the same way (receiver disconnected).
    """
    from django.core.signals import request_finished
    from django.db import close_old_connections
    request_finished.disconnect(close_old_connections)
    try:
        response.close()
    finally:
        request_finished.connect(close_old_connections)


class NorwegianClient(Client):
    """Legacy Norwegian endpoint tests explicitly request Norwegian.

    Per-request headers and the application's saved language cookie retain
    precedence. This changes only test requests, never the production default.
    """

    def __init__(self, *args, **kwargs):
        kwargs.setdefault("HTTP_ACCEPT_LANGUAGE", "nb")
        super().__init__(*args, **kwargs)


class _NorwegianTestLanguage:
    client_class = NorwegianClient

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        # Pure domain assertions and RequestFactory calls also have an explicit
        # language. Each test class restores the previous translation state.
        cls.enterClassContext(translation.override("nb"))


class NorwegianSimpleTestCase(_NorwegianTestLanguage, DjangoSimpleTestCase):
    """Pure domain assertions whose established language is Norwegian."""


class NorwegianTestCase(_NorwegianTestLanguage, DjangoTestCase):
    """Database-backed tests whose established assertions are Norwegian."""


class NorwegianTransactionTestCase(_NorwegianTestLanguage, DjangoTransactionTestCase):
    """Concurrency tests with explicit Norwegian fixtures and real commits."""


class VerifiedAdminClient(NorwegianClient):
    """Force a complete password-and-email-code login for authorization tests.

    Like Django's force_login, this is a test fixture, not an application login
    path. Separate MFA tests use the ordinary authentication flow, with only
    their existing Norwegian language assumption made explicit.
    Existing endpoint tests still run all ordinary access and CSRF middleware.
    """

    def force_login(self, user, backend=None):
        super().force_login(user, backend=backend)
        if not (user.is_staff or user.is_superuser):
            return
        from .account_security import active_restriction
        if not user.is_active or active_restriction(user):
            # A restricted fixture must exercise the real refusal path; it
            # cannot legitimately obtain a new second-factor proof.
            return

        import re
        import secrets
        from unittest.mock import patch

        from django.utils import timezone

        from .account_models import AccountSecurity
        from .email_factor import (consume_challenge, issue_challenge, mark_verified,
                                   record_password_auth)

        # This helper provisions fixture-only email, never an existing user's
        # data. Dedicated authentication tests use the unmodified Client.
        if not user.email:
            user.email = f"admin-fixture-{user.pk}@example.invalid"
            user.save(update_fields=["email"])
        security, _ = AccountSecurity.objects.get_or_create(user=user)
        if not security.email_verified_at:
            security.email_verified_at = timezone.now()
            security.save(update_fields=["email_verified_at"])
        nonce = secrets.token_urlsafe(32)
        from .email_factor_models import EmailSecondFactor
        EmailSecondFactor.objects.filter(user=user).update(last_sent_at=None)
        with patch("home.email_factor.delivery_ready", return_value=True), \
                patch("home.site_email.send_system_mail") as send_mail:
            challenge = issue_challenge(user, nonce, "login")
        code = re.search(r"(?<!\d)\d{6}(?!\d)", send_mail.call_args.args[1]).group()
        factor = consume_challenge(user, nonce, challenge, code, "login")
        request = SimpleNamespace(user=user, session=self.session)
        record_password_auth(request)
        mark_verified(request, factor)
        request.session.save()
        self.cookies[settings.SESSION_COOKIE_NAME] = request.session.session_key


def login_local_editor(test):
    user, _ = get_user_model().objects.get_or_create(username="local-workshop-editor")
    test.client.force_login(user)
    return user
