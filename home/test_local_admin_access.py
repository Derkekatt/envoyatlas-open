"""Explicit temporary local administrator access never changes stored MFA state."""
import json
import os
import subprocess
import sys
from pathlib import Path

from django.contrib.auth import get_user_model
from django.test import RequestFactory, override_settings
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianClient as Client, NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone

from config.local_admin_security import local_admin_settings_safe
from . import email_factor
from .account_models import AccountRestriction, AccountSecurity
from .email_factor_models import EmailSecondFactor, EmailSecondFactorChallenge


LOCAL_SETTINGS = {
    "LOCAL_ADMIN_2FA_BYPASS": True,
    "DEBUG": True,
    "ALLOWED_HOSTS": ["127.0.0.1", "localhost", "[::1]"],
    "ACCOUNT_SITE_URL": "http://127.0.0.1:8001",
}
LOCAL_REQUEST = {"HTTP_HOST": "127.0.0.1:8001", "REMOTE_ADDR": "127.0.0.1"}


@override_settings(**LOCAL_SETTINGS)
class LocalAdminAccessTests(TestCase):
    password = "Temporary-local-admin-password-7613!"

    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("administrator", "", self.password)
        self.player = get_user_model().objects.create_user("ordinary", password=self.password)

    def login(self, user=None, password=None, **request_options):
        return self.client.post(reverse("login"), {"username": (user or self.admin).username,
            "password": password or self.password}, **{**LOCAL_REQUEST, **request_options})

    def request_for(self, user=None, **request_options):
        request = RequestFactory().get("/accounts/", **{**LOCAL_REQUEST, **request_options})
        request.user, request.session = user or self.admin, Client().session
        return request

    def test_local_password_login_opens_admin_and_private_pages_without_code(self):
        response = self.login()
        self.assertRedirects(response, reverse("party_mine"), fetch_redirect_response=False)
        for route in ("account", "moderation_dashboard", "admin:index"):
            with self.subTest(route=route):
                self.assertEqual(self.client.get(reverse(route), **LOCAL_REQUEST).status_code, 200)
        self.assertNotIn("email_2fa_proof", self.client.session)
        self.assertNotIn("admin_2fa_proof", self.client.session)
        self.assertFalse(EmailSecondFactorChallenge.objects.exists())

    def test_wrong_password_and_anonymous_access_are_still_rejected(self):
        response = self.login(password="WRONG-PASSWORD")
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("_auth_user_id", self.client.session)
        for route in ("moderation_dashboard", "admin:index"):
            self.assertEqual(self.client.get(reverse(route), **LOCAL_REQUEST).status_code, 302)

    @override_settings(LOCAL_ADMIN_2FA_BYPASS=False)
    def test_default_policy_requires_admin_email_code(self):
        self.assertRedirects(self.login(), reverse("account_email_two_factor_verify"), fetch_redirect_response=False)
        self.assertRedirects(self.client.get(reverse("moderation_dashboard"), **LOCAL_REQUEST),
            reverse("account_email_two_factor_verify"), fetch_redirect_response=False)
        self.assertFalse(email_factor.local_admin_bypass(self.request_for()))

    def test_turning_bypass_off_immediately_gates_existing_local_session(self):
        self.login()
        self.assertEqual(self.client.get(reverse("moderation_dashboard"), **LOCAL_REQUEST).status_code, 200)
        with override_settings(LOCAL_ADMIN_2FA_BYPASS=False):
            self.assertRedirects(self.client.get(reverse("moderation_dashboard"), **LOCAL_REQUEST),
                reverse("account_email_two_factor_verify"), fetch_redirect_response=False)
            response = self.client.get(reverse("account"), HTTP_ACCEPT="application/json", **LOCAL_REQUEST)
            self.assertEqual(response.status_code, 403)
            self.assertTrue(response.json()["two_factor_required"])

    def test_remote_client_cannot_bypass_even_with_spoofed_forwarded_address(self):
        response = self.login(REMOTE_ADDR="203.0.113.8", HTTP_X_FORWARDED_FOR="127.0.0.1")
        self.assertRedirects(response, reverse("account_email_two_factor_verify"), fetch_redirect_response=False)
        request = self.request_for(REMOTE_ADDR="203.0.113.8", HTTP_X_FORWARDED_FOR="127.0.0.1")
        self.assertFalse(email_factor.local_admin_bypass(request))
        self.assertEqual(self.client.get(reverse("account"), REMOTE_ADDR="203.0.113.8",
            HTTP_ACCEPT="application/json", HTTP_HOST="localhost:8001").status_code, 403)

    def test_missing_or_malformed_peer_address_never_uses_a_forwarded_fallback(self):
        for peer in ("", "localhost", "0.0.0.0", "::", "127.0.0.1,203.0.113.8", "::1%0"):
            with self.subTest(peer=peer):
                request = self.request_for(REMOTE_ADDR=peer, HTTP_X_FORWARDED_FOR="127.0.0.1")
                self.assertFalse(email_factor.local_admin_bypass(request))
        request = self.request_for(HTTP_X_FORWARDED_FOR="127.0.0.1")
        request.META.pop("REMOTE_ADDR", None)
        self.assertFalse(email_factor.local_admin_bypass(request))

    @override_settings(USE_X_FORWARDED_HOST=True)
    def test_forwarded_localhost_cannot_hide_a_public_raw_host(self):
        request = self.request_for(HTTP_HOST="envoyatlas.com", HTTP_X_FORWARDED_HOST="localhost:8001")
        self.assertFalse(email_factor.local_admin_bypass(request))

    def test_public_or_spoofed_host_cannot_bypass(self):
        for host in ("envoyatlas.com", "127.0.0.1.evil.invalid", "localhost.evil.invalid", "0.0.0.0", "[::]"):
            with self.subTest(host=host), override_settings(ALLOWED_HOSTS=[host, "localhost"]):
                self.assertFalse(email_factor.local_admin_bypass(self.request_for(HTTP_HOST=host)))

    def test_production_and_unsafe_runtime_config_never_bypass(self):
        for config in ({"DEBUG": False}, {"ALLOWED_HOSTS": ["*"]},
                       {"ALLOWED_HOSTS": ["localhost", "envoyatlas.com"]},
                       {"ACCOUNT_SITE_URL": "https://envoyatlas.com"}):
            with self.subTest(config=config), override_settings(**config):
                self.assertFalse(email_factor.local_admin_bypass(self.request_for()))
                self.assertFalse(email_factor.verified(self.request_for()))

    def test_bypass_never_forges_verified_email_or_changes_existing_factor(self):
        security = AccountSecurity.objects.create(user=self.admin, pending_email="private-pending@example.invalid",
            verification_nonce="retained-nonce")
        factor = EmailSecondFactor.objects.create(user=self.admin, enabled_at=timezone.now())
        account_before = AccountSecurity.objects.filter(pk=security.pk).values().get()
        factor_before = EmailSecondFactor.objects.filter(pk=factor.pk).values().get()
        password_hash = self.admin.password
        self.login()
        self.assertEqual(self.client.get(reverse("moderation_dashboard"), **LOCAL_REQUEST).status_code, 200)
        self.assertEqual(AccountSecurity.objects.filter(pk=security.pk).values().get(), account_before)
        self.assertEqual(EmailSecondFactor.objects.filter(pk=factor.pk).values().get(), factor_before)
        self.admin.refresh_from_db()
        self.assertEqual(self.admin.password, password_hash)
        self.assertEqual(self.admin.email, "")
        self.assertTrue(self.admin.is_staff and self.admin.is_superuser)
        self.assertFalse(email_factor.admin_email_verified(self.admin))
        self.assertNotIn("email_2fa_proof", self.client.session)

    def test_bypass_does_not_create_factor_or_account_security_state(self):
        self.login()
        self.client.get(reverse("account"), **LOCAL_REQUEST)
        self.assertFalse(AccountSecurity.objects.filter(user=self.admin).exists())
        self.assertFalse(EmailSecondFactor.objects.filter(user=self.admin).exists())

    def test_ordinary_player_still_uses_password_without_admin_access(self):
        self.assertRedirects(self.login(user=self.player), reverse("party_mine"), fetch_redirect_response=False)
        self.assertEqual(self.client.get(reverse("account"), **LOCAL_REQUEST).status_code, 200)
        self.assertEqual(self.client.get(reverse("moderation_dashboard"), **LOCAL_REQUEST).status_code, 403)
        self.assertFalse(email_factor.local_admin_bypass(self.request_for(user=self.player)))
        self.assertFalse(EmailSecondFactorChallenge.objects.exists())

    def test_bypass_cannot_override_suspension_or_inactive_account(self):
        AccountRestriction.objects.create(user=self.admin, kind="suspended", reason="Security restriction")
        self.assertFalse(email_factor.local_admin_bypass(self.request_for()))
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("moderation_dashboard"), **LOCAL_REQUEST).status_code, 403)
        self.assertNotIn("_auth_user_id", self.client.session)
        AccountRestriction.objects.filter(user=self.admin).delete()
        self.admin.is_active = False
        self.admin.save(update_fields=["is_active"])
        self.assertFalse(email_factor.local_admin_bypass(self.request_for()))
        self.login()
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_only_actual_admin_roles_can_use_helper_and_local_ipv6_is_supported(self):
        fake = get_user_model().objects.create_user("Site(Admin)")
        self.assertFalse(email_factor.local_admin_bypass(self.request_for(user=fake)))
        self.assertTrue(email_factor.local_admin_bypass(self.request_for(HTTP_HOST="[::1]:8001", REMOTE_ADDR="::1")))
        for flag in ("is_staff", "is_superuser"):
            role = get_user_model().objects.create_user("role-" + flag, **{flag: True})
            self.assertTrue(email_factor.local_admin_bypass(self.request_for(user=role)))


class LocalAdminConfigurationTests(SimpleTestCase):
    def test_pure_configuration_check_rejects_public_wildcard_and_non_loopback_values(self):
        for config in (
            (False, ["localhost"], "http://localhost:8001"),
            (True, ["*"], "http://localhost:8001"),
            (True, [".localhost"], "http://localhost:8001"),
            (True, ["localhost", "envoyatlas.com"], "http://localhost:8001"),
            (True, ["0.0.0.0"], "http://localhost:8001"),
            (True, ["localhost"], "https://envoyatlas.com"),
            (True, ["localhost"], "http://localhost.evil.invalid"),
            (True, ["localhost"], "http://user:password@localhost:8001"),
        ):
            with self.subTest(config=config):
                self.assertFalse(local_admin_settings_safe(*config))
        self.assertTrue(local_admin_settings_safe(True, ["localhost", "127.0.0.1", "[::1]"], "http://127.0.0.1:8001"))

    def load_settings(self, **changes):
        # Fresh interpreter exercises real import-time validation, without a
        # database connection, a live user, or real secret/SMTP configuration.
        env = {key: value for key, value in os.environ.items() if not key.startswith("DJANGO_")}
        env.update({"DJANGO_SECRET_KEY": "isolated-test-settings-secret-" * 3,
            "DJANGO_DEBUG": "1", "DJANGO_ALLOWED_HOSTS": "127.0.0.1,localhost,[::1]",
            "DJANGO_ACCOUNT_SITE_URL": "http://127.0.0.1:8001", "PYTHONUTF8": "1"})
        env.update(changes)
        script = "import json; from config import settings; print(json.dumps({'enabled': settings.LOCAL_ADMIN_2FA_BYPASS}))"
        return subprocess.run([sys.executable, "-c", script], cwd=Path(__file__).resolve().parent.parent,
            env=env, capture_output=True, encoding="utf-8", timeout=15, check=False)

    def test_actual_setting_defaults_off_and_only_literal_one_enables_it(self):
        for value in (None, "0", "true", "yes", ""):
            changes = {} if value is None else {"DJANGO_LOCAL_ADMIN_2FA_BYPASS": value}
            with self.subTest(value=value):
                result = self.load_settings(**changes)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(json.loads(result.stdout)["enabled"])
        result = self.load_settings(DJANGO_LOCAL_ADMIN_2FA_BYPASS="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["enabled"])

    def test_enabled_bypass_rejects_public_and_production_settings_at_startup(self):
        for changes in ({"DJANGO_DEBUG": "0", "DJANGO_ACCOUNT_SITE_URL": "https://localhost"},
                        {"DJANGO_ALLOWED_HOSTS": "*"}, {"DJANGO_ALLOWED_HOSTS": "localhost,envoyatlas.com"},
                        {"DJANGO_ACCOUNT_SITE_URL": "https://envoyatlas.com"},
                        {"DJANGO_ACCOUNT_SITE_URL": "http://localhost.evil.invalid"}):
            with self.subTest(changes=changes):
                result = self.load_settings(DJANGO_LOCAL_ADMIN_2FA_BYPASS="1", **changes)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ImproperlyConfigured", result.stderr)
