"""Only synthetic tokens are used; these tests never log real account URLs."""
from copy import deepcopy
import io
import logging

from django.conf import settings
from django.test import SimpleTestCase
from django.utils.log import DEFAULT_LOGGING

from .sensitive_logging import SensitiveURLFilter, redact_sensitive_urls


class SensitiveURLLoggingTests(SimpleTestCase):
    def test_runserver_request_line_hides_confirmation_token_but_keeps_diagnostics(self):
        record = logging.LogRecord("django.server", logging.INFO, "fixture.py", 1,
            '"%s" %s %s', ('GET /accounts/email/confirm/fixture-confirmation-secret/ HTTP/1.1', 200, 512), None)
        self.assertTrue(SensitiveURLFilter().filter(record))
        self.assertEqual(record.getMessage(), '"GET /accounts/email/confirm/[REDACTED]/ HTTP/1.1" 200 512')

    def test_password_reset_token_is_hidden_while_user_id_and_public_routes_remain(self):
        text = 'GET /accounts/password/reset/fixture-uid/fixture-reset-secret/ HTTP/1.1'
        self.assertEqual(redact_sensitive_urls(text), 'GET /accounts/password/reset/fixture-uid/[REDACTED]/ HTTP/1.1')
        for path in ('/accounts/password/reset/', '/accounts/password/reset/sent/',
                     '/accounts/password/reset/complete/', '/accounts/password/reset/fixture-uid/set-password/'):
            with self.subTest(path=path):
                self.assertEqual(redact_sensitive_urls(path), path)

    def test_encoded_confirmation_and_reset_links_in_next_are_also_redacted(self):
        for path, secret in (
            ('/accounts/login/?next=%2Faccounts%2Femail%2Fconfirm%2Ffixture-secret%2F', 'fixture-secret'),
            ('/accounts/login/?next=%2Faccounts%2Fpassword%2Freset%2Ffixture-uid%2Ffixture-reset%2F', 'fixture-reset'),
        ):
            with self.subTest(path=path):
                safe = redact_sensitive_urls(path)
                self.assertNotIn(secret, safe)
                self.assertIn('[REDACTED]', safe)
                self.assertIn('/accounts/login/?next=', safe)

    def test_sensitive_query_values_are_hidden_with_case_or_encoded_field_names(self):
        text = 'GET /accounts/?token=fixture-token&Code=123456&p%61ssword=fixture-password&q=map HTTP/1.1'
        self.assertEqual(redact_sensitive_urls(text),
            'GET /accounts/?token=[REDACTED]&Code=[REDACTED]&p%61ssword=[REDACTED]&q=map HTTP/1.1')

    def test_normal_logging_args_and_query_values_are_not_changed(self):
        args = ('GET /parties/?q=map&category=mine HTTP/1.1', 200, 42)
        record = logging.LogRecord("django.server", logging.INFO, "fixture.py", 1, '"%s" %s %s', args, None)
        original = record.getMessage()
        SensitiveURLFilter().filter(record)
        self.assertEqual(record.getMessage(), original)
        self.assertEqual(record.args, args)
        self.assertEqual(redact_sensitive_urls('ordinary error message'), 'ordinary error message')

    def test_real_handler_output_contains_no_secret_even_after_repeated_filtering(self):
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        handler.addFilter(SensitiveURLFilter())
        record = logging.LogRecord("django.server", logging.WARNING, "fixture.py", 1,
            'Not Found: %s', ('/accounts/email/confirm/fixture-secret/?token=fixture-query',), None)
        handler.handle(record)
        handler.handle(record)
        output = stream.getvalue()
        self.assertNotIn('fixture-secret', output)
        self.assertNotIn('fixture-query', output)
        self.assertEqual(output.count('Not Found:'), 2)

    def test_django_default_handlers_and_logger_propagation_are_preserved(self):
        # 8 December 2026: the project's own "home" loggers also send short
        # error e-mails; Django's loggers and their propagation are unchanged.
        expected_loggers = {**DEFAULT_LOGGING['loggers'], 'home': {'handlers': ['mail_admins']}}
        self.assertEqual(settings.LOGGING['loggers'], expected_loggers)
        self.assertEqual(set(settings.LOGGING['handlers']), set(DEFAULT_LOGGING['handlers']))
        for name in ('django.server', 'console', 'mail_admins'):
            expected = deepcopy(DEFAULT_LOGGING['handlers'][name])
            expected.setdefault('filters', []).insert(0, 'sensitive_account_urls')
            if name == 'mail_admins':
                # Short e-mails without cookies or settings, a few per hour.
                expected['class'] = 'home.error_mail.ThrottledAdminEmailHandler'
            self.assertEqual(settings.LOGGING['handlers'][name], expected)
            self.assertNotIn('sensitive_account_urls', DEFAULT_LOGGING['handlers'][name].get('filters', []))
