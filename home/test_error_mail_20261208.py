"""Error e-mails, 8 December 2026: short, private and never a flood."""
import logging

from django.conf import settings
from django.core import mail
from django.test import RequestFactory, override_settings

from .error_mail import ThrottledAdminEmailHandler
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase


def failure(message="kaboom"):
    try:
        secret_local = "local-variable-secret"  # noqa: F841 - must never reach the e-mail
        raise RuntimeError(message)
    except RuntimeError:
        import sys
        return sys.exc_info()


@override_settings(ADMINS=[("EnvoyAtlas", "admin@example.test")],
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class ErrorMailTests(SimpleTestCase):
    def setUp(self):
        # A fresh handler configured like settings.LOGGING's mail_admins. The
        # tests never rely on the process's live logging handlers: the server
        # validation replaces every handler with a NullHandler.
        config = settings.LOGGING["handlers"]["mail_admins"]
        self.handler = ThrottledAdminEmailHandler()
        self.handler.setLevel(config["level"])
        mail.outbox = []

    def log(self, name, level, message, args=(), exc_info=None, request=None):
        extra = {"status_code": 500, "request": request} if request is not None else None
        record = logging.getLogger(name).makeRecord(name, level, __file__, 1, message, args, exc_info, extra=extra)
        self.handler.handle(record)

    def server_error(self, path="/parties/", message="kaboom"):
        request = RequestFactory().get(path, HTTP_COOKIE="envoyatlas_beta_session=private-session-cookie")
        self.log("django.request", logging.ERROR, "Internal Server Error: %s", (request.path,), failure(message), request)

    def test_settings_route_server_and_worker_errors_to_the_short_handler(self):
        self.assertEqual(settings.SERVER_EMAIL, "support@envoyatlas.site")
        self.assertEqual(settings.EMAIL_SUBJECT_PREFIX, "[EnvoyAtlas] ")
        self.assertEqual(settings.LOGGING["handlers"]["mail_admins"]["class"], "home.error_mail.ThrottledAdminEmailHandler")
        self.assertEqual(settings.LOGGING["handlers"]["mail_admins"]["level"], "ERROR")
        self.assertIn("mail_admins", settings.LOGGING["loggers"]["django"]["handlers"])
        self.assertEqual(settings.LOGGING["loggers"]["home"]["handlers"], ["mail_admins"])

    def test_a_server_error_mail_names_the_error_and_page_but_no_private_data(self):
        self.server_error()
        self.assertEqual(len(mail.outbox), 1)
        message = mail.outbox[0]
        self.assertEqual(message.to, ["admin@example.test"])
        self.assertTrue(message.subject.startswith("[EnvoyAtlas] ERROR: Internal Server Error: /parties/"))
        self.assertIn("Request: GET /parties/", message.body)
        self.assertIn("RuntimeError: kaboom", message.body)
        self.assertIn("test_error_mail_20261208.py", message.body)
        for private in ("private-session-cookie", "local-variable-secret", "COOKIES", "SECRET_KEY", "META"):
            self.assertNotIn(private, message.body)

    def test_secret_links_are_redacted(self):
        self.server_error("/accounts/password/reset/MQ/private-reset-token/")
        self.assertEqual(len(mail.outbox), 1)
        self.assertNotIn("private-reset-token", mail.outbox[0].subject + mail.outbox[0].body)
        self.assertIn("[REDACTED]", mail.outbox[0].body)

    def test_a_failed_phase_in_the_game_worker_is_reported_too(self):
        try:
            raise ValueError("GoDip svarte ikke")
        except ValueError:
            import sys
            self.log("home.gameplay", logging.ERROR, "Phase failed for %s", ("party-id",), sys.exc_info())
        self.assertEqual(len(mail.outbox), 1)
        self.assertIn("Phase failed for party-id", mail.outbox[0].subject)
        self.assertIn("Logger: home.gameplay", mail.outbox[0].body)
        self.assertIn("ValueError: GoDip svarte ikke", mail.outbox[0].body)

    def test_the_same_error_once_an_hour_and_at_most_five_mails(self):
        for _ in range(4):
            self.server_error()
        self.assertEqual(len(mail.outbox), 1)
        for number in range(10):
            self.server_error(f"/page-{number}/")
        self.assertEqual(len(mail.outbox), 5)
        self.log("home", logging.WARNING, "Bare en advarsel")
        self.assertEqual(len(mail.outbox), 5)

    def test_the_limit_resets_after_an_hour(self):
        record = logging.LogRecord("django.request", logging.ERROR, __file__, 1, "Feil %s", ("a",), None)
        self.assertTrue(self.handler.allow(record, now=1000))
        self.assertFalse(self.handler.allow(record, now=1000 + 3599))
        self.assertTrue(self.handler.allow(record, now=1000 + 3600))

    @override_settings(ADMINS=[])
    def test_no_recipients_no_mail(self):
        self.server_error()
        self.assertEqual(mail.outbox, [])
