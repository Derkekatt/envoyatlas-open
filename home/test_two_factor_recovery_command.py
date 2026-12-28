"""Local last-resort recovery and safe failure responses, isolated from live users."""
from io import StringIO
from unittest.mock import patch

from django.contrib.admin.models import LogEntry
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError
from django.test import override_settings
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone

from .account_models import AccountSecurity
from .email_factor import factor_for
from .email_factor_models import EmailSecondFactor


class AdminRecoveryCommandTests(TestCase):
    password = "Local-admin-recovery!64398"

    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("administrator", "admin@example.invalid", self.password)
        self.player = get_user_model().objects.create_user("player", password=self.password)
        AccountSecurity.objects.create(user=self.admin, email_verified_at=timezone.now())
        self.factor = EmailSecondFactor.objects.create(user=self.admin, enabled_at=timezone.now())
        self.original = self.factor.version
        self.stdout = StringIO()

    def run_reset(self, password=None, confirmation=None, username=None):
        with patch("home.management.commands.reset_admin_2fa.getpass.getpass", return_value=password or self.password), \
                patch("builtins.input", return_value=confirmation or "NULLSTILL 2FA administrator"):
            call_command("reset_admin_2fa", username or self.admin.username, stdout=self.stdout)

    def test_reset_preserves_password_email_requirement_and_rights_and_audits(self):
        password_hash = self.admin.password
        self.run_reset()
        self.factor.refresh_from_db()
        self.admin.refresh_from_db()
        self.assertIsNotNone(self.factor.enabled_at)
        self.assertNotEqual(self.factor.version, self.original)
        self.assertEqual(self.admin.password, password_hash)
        self.assertEqual(self.admin.email, "admin@example.invalid")
        self.assertTrue(self.admin.is_staff and self.admin.is_superuser)
        self.assertEqual(LogEntry.objects.filter(user=self.admin).count(), 1)
        self.client.force_login(self.admin)
        self.assertRedirects(self.client.get(reverse("moderation_dashboard")), reverse("account_email_two_factor_verify"))

    def test_wrong_password_changes_nothing(self):
        with self.assertRaises(CommandError):
            self.run_reset(password="wrong password")
        self.assertEqual(factor_for(self.admin).version, self.original)
        self.assertFalse(LogEntry.objects.exists())

    def test_cancel_changes_nothing(self):
        self.run_reset(confirmation="no")
        self.assertEqual(factor_for(self.admin).version, self.original)
        self.assertFalse(LogEntry.objects.exists())

    def test_players_and_unknown_users_cannot_use_recovery(self):
        for username in (self.player.username, "missing"):
            with self.subTest(username=username), self.assertRaises(CommandError):
                self.run_reset(username=username)
        self.assertFalse(LogEntry.objects.exists())

    def test_refuses_terminal_that_would_echo_password(self):
        import getpass
        with patch("home.management.commands.reset_admin_2fa.getpass.getpass", side_effect=getpass.GetPassWarning), \
                self.assertRaises(CommandError):
            call_command("reset_admin_2fa", self.admin.username, stdout=self.stdout)
        self.assertEqual(factor_for(self.admin).version, self.original)

    def test_audit_failure_rolls_back_reset(self):
        with patch("home.management.commands.reset_admin_2fa.LogEntry.objects.log_actions", side_effect=OperationalError("busy")), \
                self.assertRaises(OperationalError):
            self.run_reset()
        self.assertEqual(factor_for(self.admin).version, self.original)
        self.assertIsNotNone(factor_for(self.admin).enabled_at)

    @override_settings(DEBUG=True)
    def test_busy_database_returns_safe_failure_instead_of_debug_page(self):
        self.client.post(reverse("login"), {"username": self.admin.username, "password": self.password})
        with patch("home.email_factor_views.email_factor.consume_challenge", side_effect=OperationalError("sensitive SQL details")):
            response = self.client.post(reverse("account_email_two_factor_verify"), {
                "action": "confirm", "current_password": self.password, "code": "456789",
            })
        self.assertEqual(response.status_code, 409)
        self.assertNotContains(response, "sensitive SQL", status_code=409)
        self.assertNotContains(response, "456789", status_code=409)
        self.assertIn("no-store", response["Cache-Control"])
        self.assertNotIn("admin_2fa_proof", self.client.session)

