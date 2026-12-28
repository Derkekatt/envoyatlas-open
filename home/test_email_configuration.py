"""Configuration tests use fixture credentials and never contact SMTP."""
import json
import os
from pathlib import Path
import subprocess
import sys

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from config.email_settings import build_email_settings, DUMMY_BACKEND, SMTP_BACKEND


class EmailConfigurationTests(SimpleTestCase):
    fixture_password = "configuration-fixture-not-a-real-mailbox-password"

    def test_blank_mailbox_password_cannot_enable_delivery_or_email_factors(self):
        values = build_email_settings({}, {"EMAIL_EXTERNAL_DELIVERY": True, "EMAIL_TWO_FACTOR_ENABLED": True})
        self.assertEqual(values["EMAIL_BACKEND"], DUMMY_BACKEND)
        self.assertFalse(values["EMAIL_SMTP_READY"])
        self.assertFalse(values["EMAIL_EXTERNAL_DELIVERY"])
        self.assertFalse(values["EMAIL_TWO_FACTOR_ENABLED"])
        self.assertEqual(values["EMAIL_HOST"], "mail.example.com")
        self.assertEqual(values["EMAIL_PORT"], 587)
        self.assertTrue(values["EMAIL_USE_TLS"])
        self.assertFalse(values["EMAIL_USE_SSL"])

    def test_complete_private_mailbox_configuration_prepares_real_transport(self):
        values = build_email_settings({}, {"EMAIL_HOST_PASSWORD": self.fixture_password})
        self.assertEqual(values["EMAIL_BACKEND"], SMTP_BACKEND)
        self.assertTrue(values["EMAIL_SMTP_READY"])
        self.assertTrue(values["EMAIL_EXTERNAL_DELIVERY"])
        self.assertTrue(values["EMAIL_TWO_FACTOR_ENABLED"])
        self.assertEqual(values["EMAIL_HOST_USER"], "support@envoyatlas.site")
        self.assertEqual(values["DEFAULT_FROM_EMAIL"], "EnvoyAtlas <support@envoyatlas.site>")

    def test_environment_overrides_private_file_including_explicit_empty_password(self):
        private = {"EMAIL_HOST_PASSWORD": self.fixture_password, "EMAIL_HOST_USER": "local-fixture@example.invalid"}
        values = build_email_settings({"DJANGO_EMAIL_HOST_USER": "environment-fixture@example.invalid",
                                       "DJANGO_EMAIL_HOST_PASSWORD": ""}, private)
        self.assertEqual(values["EMAIL_HOST_USER"], "environment-fixture@example.invalid")
        self.assertEqual(values["EMAIL_HOST_PASSWORD"], "")
        self.assertEqual(values["EMAIL_BACKEND"], DUMMY_BACKEND)

    def test_explicit_delivery_disable_also_disables_email_factor_delivery(self):
        values = build_email_settings({"DJANGO_EMAIL_EXTERNAL_DELIVERY": "0"},
                                      {"EMAIL_HOST_PASSWORD": self.fixture_password})
        self.assertFalse(values["EMAIL_EXTERNAL_DELIVERY"])
        self.assertFalse(values["EMAIL_TWO_FACTOR_ENABLED"])

    def test_console_file_and_dummy_backends_cannot_claim_external_delivery(self):
        for backend in (DUMMY_BACKEND, "django.core.mail.backends.console.EmailBackend",
                        "django.core.mail.backends.filebased.EmailBackend",
                        "django.core.mail.backends.locmem.EmailBackend"):
            with self.subTest(backend=backend):
                values = build_email_settings({"DJANGO_EMAIL_BACKEND": backend,
                    "DJANGO_EMAIL_EXTERNAL_DELIVERY": "1", "DJANGO_EMAIL_TWO_FACTOR_ENABLED": "1"},
                    {"EMAIL_HOST_PASSWORD": self.fixture_password})
                self.assertFalse(values["EMAIL_EXTERNAL_DELIVERY"])
                self.assertFalse(values["EMAIL_TWO_FACTOR_ENABLED"])
                self.assertFalse(values["EMAIL_SMTP_READY"])

    def test_unencrypted_or_incomplete_transport_never_becomes_a_provider(self):
        for override in ({"EMAIL_HOST": ""}, {"EMAIL_HOST_USER": ""},
                         {"EMAIL_USE_TLS": False, "EMAIL_USE_SSL": False}):
            with self.subTest(override=override):
                values = build_email_settings({}, {"EMAIL_HOST_PASSWORD": self.fixture_password, **override})
                self.assertEqual(values["EMAIL_BACKEND"], DUMMY_BACKEND)
                self.assertFalse(values["EMAIL_EXTERNAL_DELIVERY"])
        with self.assertRaises(ImproperlyConfigured):
            build_email_settings({}, {"EMAIL_USE_TLS": True, "EMAIL_USE_SSL": True})


class DeploymentConfigurationTests(SimpleTestCase):
    """Import configuration in a subprocess without opening its real secret file."""

    def settings_process(self, **overrides):
        env = {key: value for key, value in os.environ.items() if not key.startswith("DJANGO_")}
        env.update(DJANGO_DEBUG="0", DJANGO_SECRET_KEY="Isolated-settings-fixture-only-" * 3,
                   DJANGO_EMAIL_HOST_PASSWORD="", DJANGO_PGHOST="postgres.example.invalid",
                   DJANGO_PGDATABASE="configuration_fixture", DJANGO_PGUSER="fixture",
                   DJANGO_PGPASSWORD="isolated-database-fixture-only")
        env.update(overrides)
        code = (
            "import json,sys,types; "
            "sys.modules['config.local_email_settings']=types.ModuleType('config.local_email_settings'); "
            "import config.settings as s; "
            "print(json.dumps({name:getattr(s,name) for name in "
            "('DEBUG','ALLOWED_HOSTS','CSRF_TRUSTED_ORIGINS','ACCOUNT_SITE_URL',"
            "'SESSION_COOKIE_SECURE','CSRF_COOKIE_SECURE','LANGUAGE_COOKIE_SECURE',"
            "'SECURE_SSL_REDIRECT','SECURE_PROXY_SSL_HEADER','USE_X_FORWARDED_HOST',"
            "'LOCAL_ADMIN_2FA_BYPASS')}))"
        )
        return subprocess.run([sys.executable, "-c", code], env=env,
                              cwd=Path(__file__).resolve().parent.parent,
                              text=True, capture_output=True, timeout=20)

    def test_production_domain_csrf_https_and_secure_cookies_without_proxy_trust(self):
        result = self.settings_process()
        self.assertEqual(result.returncode, 0, result.stderr)
        values = json.loads(result.stdout)
        self.assertEqual(values["ALLOWED_HOSTS"], ["envoyatlas.site", "www.envoyatlas.site"])
        self.assertEqual(values["CSRF_TRUSTED_ORIGINS"], ["https://envoyatlas.site", "https://www.envoyatlas.site"])
        self.assertEqual(values["ACCOUNT_SITE_URL"], "https://envoyatlas.site")
        for name in ("SESSION_COOKIE_SECURE", "CSRF_COOKIE_SECURE", "LANGUAGE_COOKIE_SECURE", "SECURE_SSL_REDIRECT"):
            self.assertTrue(values[name])
        self.assertIsNone(values["SECURE_PROXY_SSL_HEADER"])
        self.assertFalse(values["USE_X_FORWARDED_HOST"])
        self.assertFalse(values["LOCAL_ADMIN_2FA_BYPASS"])

    def test_localhost_keeps_http_and_local_cookie_behaviour(self):
        result = self.settings_process(DJANGO_DEBUG="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        values = json.loads(result.stdout)
        self.assertEqual(values["ACCOUNT_SITE_URL"], "http://127.0.0.1:8001")
        self.assertEqual(values["ALLOWED_HOSTS"], ["127.0.0.1", "localhost"])
        self.assertEqual(values["CSRF_TRUSTED_ORIGINS"], [])
        self.assertFalse(values["SESSION_COOKIE_SECURE"])
        self.assertFalse(values["SECURE_SSL_REDIRECT"])

    def test_production_never_accepts_temporary_local_admin_exception(self):
        result = self.settings_process(DJANGO_LOCAL_ADMIN_2FA_BYPASS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("DJANGO_LOCAL_ADMIN_2FA_BYPASS", result.stderr)

    def test_proxy_https_header_requires_explicit_operator_choice(self):
        result = self.settings_process(DJANGO_TRUST_X_FORWARDED_PROTO="1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["SECURE_PROXY_SSL_HEADER"], ["HTTP_X_FORWARDED_PROTO", "https"])
