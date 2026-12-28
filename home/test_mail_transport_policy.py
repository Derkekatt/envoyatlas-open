"""Mail acceptance, validated support reply targets and secret-safe transport."""
from smtplib import SMTPAuthenticationError
from tempfile import TemporaryDirectory
from pathlib import Path
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings

from .site_email import delivery_mode, send_system_mail
from .support_models import SiteEmailConfiguration
from .support_service import create_case, notify_case
from .testing_helpers import NorwegianTestCase as TestCase


SMTP = {
    "EMAIL_BACKEND": "django.core.mail.backends.smtp.EmailBackend",
    "EMAIL_HOST": "smtp.example.invalid", "EMAIL_PORT": 587,
    "EMAIL_HOST_USER": "isolated-mailbox@example.invalid",
    "EMAIL_HOST_PASSWORD": "isolated-transport-fixture-only",
    "EMAIL_EXTERNAL_DELIVERY": True, "EMAIL_USE_TLS": True, "EMAIL_USE_SSL": False,
}


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class MailTransportPolicyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.user = get_user_model().objects.create_user("transport-owner")
        SiteEmailConfiguration.objects.create(site_name="EnvoyAtlas", from_name="EnvoyAtlas",
            from_email="support@envoyatlas.site", reply_to_email="support@envoyatlas.site",
            support_notification_email="operator@example.invalid")

    def test_support_uses_own_sender_and_syntax_validated_contact_as_reply_to(self):
        case, _ = create_case(self.user, subject="Private subject", category="account", message="Private content",
                             contact_email="contact@example.invalid")
        notify_case(case)
        message = mail.outbox[-1]
        self.assertEqual(message.from_email, "EnvoyAtlas <support@envoyatlas.site>")
        self.assertEqual(message.reply_to, ["contact@example.invalid"])
        self.assertEqual(message.to, ["operator@example.invalid"])
        self.assertNotIn(case.message, message.body)
        self.assertNotIn(case.contact_email, message.body)
        self.assertNotIn(case.subject, message.subject)

    def test_legacy_invalid_contact_cannot_inject_headers_or_break_case_notification(self):
        case, _ = create_case(self.user, subject="Help", category="account", message="Private content",
                             contact_email="contact@example.invalid\r\nBcc: other@example.invalid")
        notify_case(case)
        self.assertEqual(mail.outbox[-1].reply_to, ["support@envoyatlas.site"])
        self.assertEqual(mail.outbox[-1].to, ["operator@example.invalid"])
        self.assertEqual(case.email_status, "test")

    def test_invalid_explicit_reply_to_is_rejected_before_dispatch(self):
        with self.assertRaisesMessage(ValueError, "gyldig e-postadresse"):
            send_system_mail("Subject", "Body", ["recipient@example.invalid"], reply_to=["not an address"])
        self.assertFalse(mail.outbox)

    def test_sensitive_console_and_file_mail_never_print_or_write_tokens(self):
        for backend in ("console", "filebased"):
            with self.subTest(backend=backend), TemporaryDirectory() as directory:
                with override_settings(EMAIL_BACKEND=f"django.core.mail.backends.{backend}.EmailBackend", EMAIL_FILE_PATH=directory):
                    with patch("home.site_email.EmailMessage") as message, patch("sys.stdout") as output:
                        with self.assertRaisesMessage(ValueError, "ikke skrevet til logger"):
                            send_system_mail("Subject", "isolated-token-not-for-logs", ["recipient@example.invalid"], sensitive=True)
                    message.assert_not_called()
                    output.write.assert_not_called()
                    self.assertEqual(list(Path(directory).iterdir()), [])

    def test_locmem_is_available_for_isolated_secret_mail_tests_only(self):
        self.assertEqual(send_system_mail("Subject", "isolated-token", ["recipient@example.invalid"], sensitive=True), "test")
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].body, "isolated-token")

    @override_settings(**SMTP)
    def test_incomplete_or_unencrypted_smtp_cannot_dispatch(self):
        for changes in ({"EMAIL_HOST_PASSWORD": ""}, {"EMAIL_HOST_USER": ""}, {"EMAIL_HOST": ""},
                        {"EMAIL_EXTERNAL_DELIVERY": False}, {"EMAIL_USE_TLS": False, "EMAIL_USE_SSL": False},
                        {"EMAIL_USE_TLS": True, "EMAIL_USE_SSL": True}, {"EMAIL_PORT": 0}):
            with self.subTest(fields=tuple(changes)), override_settings(**changes):
                self.assertEqual(delivery_mode(), "not_configured")
                with patch("home.site_email.EmailMessage") as message:
                    with self.assertRaises(ValueError):
                        send_system_mail("Subject", "Body", ["recipient@example.invalid"])
                message.assert_not_called()

    @override_settings(**SMTP)
    def test_smtp_acceptance_does_not_set_human_receipt_confirmation(self):
        with patch("home.site_email.EmailMessage") as message:
            message.return_value.send.return_value = 1
            self.assertEqual(send_system_mail("Subject", "Body", ["recipient@example.invalid"]), "provider")
        self.assertIsNone(SiteEmailConfiguration.objects.get().outbound_verified_at)

    @override_settings(**SMTP)
    def test_transport_diagnostics_cannot_expose_credentials_to_caller(self):
        with patch("home.site_email.EmailMessage") as message:
            message.return_value.send.side_effect = SMTPAuthenticationError(535, b"ISOLATED-PRIVATE-PASSWORD")
            with self.assertRaisesMessage(ValueError, "kunne ikke sendes") as failure:
                send_system_mail("Subject", "ISOLATED-PRIVATE-CODE", ["recipient@example.invalid"], sensitive=True)
        self.assertNotIn("ISOLATED-PRIVATE", str(failure.exception))

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.dummy.EmailBackend", EMAIL_EXTERNAL_DELIVERY=True)
    def test_external_flag_never_turns_dummy_mail_into_real_delivery(self):
        self.assertEqual(delivery_mode(), "not_configured")
        with patch("home.site_email.EmailMessage") as message:
            with self.assertRaises(ValueError):
                send_system_mail("Subject", "Body", ["recipient@example.invalid"])
        message.assert_not_called()
