"""The local setup command must never silently reset or expose credentials."""
import io
import secrets
import warnings
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import CommandError
from .testing_helpers import NorwegianTestCase as TestCase

from .account_models import AccountSecurity
from .account_security import needs_verification
from .social_models import Profile


class LocalAdminSetupTests(TestCase):
    def run_setup(self, *, answers=None, passwords=None, **options):
        output = io.StringIO()
        with patch("builtins.input", side_effect=answers or []), patch(
            "home.management.commands.setup_site_admin.getpass.getpass", side_effect=passwords or []
        ):
            call_command("setup_site_admin", stdout=output, stderr=output, **options)
        return output.getvalue()

    def test_creates_operator_with_hidden_validated_password_and_no_fabricated_recovery(self):
        password = secrets.token_urlsafe(32)
        output = self.run_setup(answers=["OPPRETT SiteAdmin", ""], passwords=[password, password])
        user = get_user_model().objects.get(username="SiteAdmin")
        self.assertTrue(user.is_active and user.is_staff and user.is_superuser)
        self.assertTrue(user.check_password(password))
        self.assertEqual(user.public_profile.display_name, "Administrator")
        self.assertEqual(user.email, "")
        self.assertIsNone(user.account_security.email_verified_at)
        self.assertFalse(needs_verification(user))
        self.assertNotIn(password, output)

    def test_optional_address_stays_pending_and_does_not_enable_reset_or_send_email(self):
        password = secrets.token_urlsafe(32)
        with patch("django.core.mail.send_mail") as send:
            self.run_setup(answers=["OPPRETT SiteAdmin", "owner@example.invalid"], passwords=[password, password])
        user = get_user_model().objects.get(username="SiteAdmin")
        self.assertEqual(user.email, "")
        self.assertEqual(user.account_security.pending_email, "owner@example.invalid")
        self.assertIsNone(user.account_security.email_verified_at)
        self.assertEqual(user.account_security.verification_nonce, "")
        send.assert_not_called()

    def test_existing_administrator_is_preserved_including_case_variants(self):
        user = get_user_model().objects.create_superuser("siteadmin", "", secrets.token_urlsafe(32))
        Profile.objects.create(user=user, display_name="Existing name")
        before = (user.password, user.email, user.public_profile.display_name)
        self.run_setup(interactive=False)
        user.refresh_from_db()
        self.assertEqual((user.password, user.email, user.public_profile.display_name), before)
        self.assertFalse(AccountSecurity.objects.filter(user=user).exists())

    def test_existing_regular_or_inactive_account_is_never_promoted_or_reactivated(self):
        user = get_user_model().objects.create_user("SiteAdmin", password=secrets.token_urlsafe(32))
        before = user.password
        with self.assertRaisesMessage(CommandError, "eksisterende konto"):
            self.run_setup()
        user.refresh_from_db()
        self.assertEqual(user.password, before)
        self.assertFalse(user.is_superuser or user.is_staff)
        self.assertFalse(AccountSecurity.objects.exists())
        get_user_model().objects.filter(pk=user.pk).update(is_superuser=True, is_staff=True, is_active=False)
        with self.assertRaisesMessage(CommandError, "eksisterende konto"):
            self.run_setup()
        user.refresh_from_db()
        self.assertFalse(user.is_active)

    def test_existing_other_administrator_keeps_credentials_and_profile(self):
        old = get_user_model().objects.create_superuser("ExistingOperator", "", secrets.token_urlsafe(32))
        before = old.password
        password = secrets.token_urlsafe(32)
        self.run_setup(answers=["OPPRETT SiteAdmin", ""], passwords=[password, password])
        old.refresh_from_db()
        self.assertEqual(old.password, before)
        self.assertTrue(old.is_superuser)
        self.assertEqual(get_user_model().objects.count(), 2)

    def test_invalid_or_mismatching_password_leaves_no_partial_account(self):
        values = [("tiny", "tiny"), (secrets.token_urlsafe(32), "different")]
        for first, second in values:
            with self.assertRaises(CommandError):
                self.run_setup(answers=["OPPRETT SiteAdmin", ""], passwords=[first, second])
            self.assertFalse(get_user_model().objects.exists())
            self.assertFalse(Profile.objects.exists())
            self.assertFalse(AccountSecurity.objects.exists())

    def test_django_password_validators_are_enforced_without_bypass(self):
        with self.assertRaisesMessage(CommandError, "Passordet ble avvist"):
            self.run_setup(answers=["OPPRETT SiteAdmin", ""], passwords=["9" * 20, "9" * 20])
        self.assertFalse(get_user_model().objects.exists())

    def test_explicit_confirmation_and_interactive_terminal_are_required(self):
        self.run_setup(answers=["yes"])
        self.assertFalse(get_user_model().objects.exists())
        with self.assertRaisesMessage(CommandError, "lokal terminal"):
            self.run_setup(interactive=False)
        self.assertFalse(get_user_model().objects.exists())

    def test_echoing_password_fallback_is_rejected(self):
        with patch("builtins.input", side_effect=["OPPRETT SiteAdmin", ""]), patch(
            "home.management.commands.setup_site_admin.getpass.getpass"
        ) as prompt:
            prompt.side_effect = lambda *args: warnings.warn("No hidden input", category=__import__("getpass").GetPassWarning)
            with self.assertRaisesMessage(CommandError, "kan ikke skjule"):
                call_command("setup_site_admin", stdout=io.StringIO(), stderr=io.StringIO())
        self.assertFalse(get_user_model().objects.exists())

    def test_invalid_email_and_interruption_create_no_account(self):
        with self.assertRaisesMessage(CommandError, "Ugyldig e-post"):
            self.run_setup(answers=["OPPRETT SiteAdmin", "invalid"])
        with self.assertRaisesMessage(CommandError, "Avbrutt"):
            self.run_setup(answers=["OPPRETT SiteAdmin", ""], passwords=[KeyboardInterrupt])
        self.assertFalse(get_user_model().objects.exists())

    def test_profile_failure_rolls_back_user_and_security_state(self):
        password = secrets.token_urlsafe(32)
        with patch("home.management.commands.setup_site_admin.Profile.objects.create", side_effect=RuntimeError("test failure")):
            with self.assertRaises(RuntimeError):
                self.run_setup(answers=["OPPRETT SiteAdmin", ""], passwords=[password, password])
        self.assertFalse(get_user_model().objects.exists())
        self.assertFalse(AccountSecurity.objects.exists())
