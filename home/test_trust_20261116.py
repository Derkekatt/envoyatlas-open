"""Security headers, trust pages and machine-readable files (16 November 2026)."""
from datetime import datetime, timezone as dt_timezone
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, override_settings
from django.urls import reverse

from .account_models import AccountSecurity
from .testing_helpers import NorwegianTestCase as TestCase
from .trust_views import SECURITY_TXT_EXPIRES


@override_settings(ACCOUNT_SITE_URL="https://test.example.invalid")
class SecurityHeaderTests(TestCase):
    def test_every_page_forbids_foreign_and_inline_scripts_and_framing(self):
        for name in ("home", "info_privacy", "login"):
            response = self.client.get(reverse(name))
            policy = response["Content-Security-Policy"]
            self.assertIn("script-src 'self'", policy)
            self.assertNotRegex(policy, r"script-src[^;]*unsafe")
            self.assertIn("frame-ancestors 'none'", policy)
            self.assertIn("object-src 'none'", policy)
            self.assertIn("frame-src https://www.youtube-nocookie.com", policy)
            self.assertIn("report-uri /csp-report/", policy)
            self.assertIn("form-action 'self';", policy)
            self.assertIn("camera=()", response["Permissions-Policy"])
            self.assertEqual(response["X-Frame-Options"], "DENY")

    @override_settings(CSP_MODE="report-only")
    def test_report_only_mode_reports_without_blocking(self):
        response = self.client.get(reverse("home"))
        self.assertNotIn("Content-Security-Policy", response)
        self.assertIn("script-src 'self'", response["Content-Security-Policy-Report-Only"])

    @override_settings(CSP_MODE="off")
    def test_off_mode_sends_no_policy(self):
        response = self.client.get(reverse("home"))
        self.assertNotIn("Content-Security-Policy", response)
        self.assertNotIn("Content-Security-Policy-Report-Only", response)
        self.assertIn("Permissions-Policy", response)

    @override_settings(GOOGLE_LOGIN_ENABLED=True, GOOGLE_OAUTH_CLIENT_ID="client.apps.googleusercontent.com",
                       GOOGLE_OAUTH_CLIENT_SECRET="test-secret")
    def test_google_sign_in_page_is_an_allowed_form_target_only_when_configured(self):
        policy = self.client.get(reverse("login"))["Content-Security-Policy"]
        self.assertIn("form-action 'self' https://accounts.google.com", policy)

    def test_templates_contain_no_inline_scripts_or_event_handlers(self):
        root = Path(settings.BASE_DIR) / "home" / "templates"
        offenders = []
        for path in root.rglob("*.html"):
            text = path.read_text(encoding="utf-8")
            for tag in re.findall(r"<script\b[^>]*>", text):
                if "src=" not in tag and 'type="application/json"' not in tag:
                    offenders.append(f"{path.name}: {tag}")
            if re.search(r"\son(click|change|submit|input|load|error)\s*=", text):
                offenders.append(f"{path.name}: inline event handler")
        self.assertEqual(offenders, [])


@override_settings(ACCOUNT_SITE_URL="https://test.example.invalid")
class MachineReadableFileTests(TestCase):
    def test_robots_keeps_private_areas_out_and_points_to_the_sitemap(self):
        response = self.client.get("/robots.txt")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "text/plain; charset=utf-8")
        text = response.content.decode()
        for path in ("/accounts/", "/admin/", "/players/", "/media/", "/parties/", "/moderation/"):
            self.assertIn("Disallow: " + path + "\n", text)
        self.assertIn("Sitemap: https://test.example.invalid/sitemap.xml", text)
        self.assertNotIn("Disallow: /\n", text)

    @override_settings(ROBOTS_ALLOW_INDEXING=False)
    def test_a_hidden_environment_disallows_everything(self):
        self.assertEqual(self.client.get("/robots.txt").content.decode(), "User-agent: *\nDisallow: /\n")

    def test_sitemap_lists_only_public_pages_on_the_configured_origin(self):
        response = self.client.get("/sitemap.xml", HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 200)
        tree = ET.fromstring(response.content)
        urls = [element.text for element in tree.iter("{http://www.sitemaps.org/schemas/sitemap/0.9}loc")]
        self.assertIn("https://test.example.invalid/info/privacy/", urls)
        self.assertIn("https://test.example.invalid/", urls)
        self.assertTrue(all(url.startswith("https://test.example.invalid/") for url in urls))
        self.assertFalse(any("/accounts/" in url or "/parties/" in url for url in urls))

    def test_security_txt_follows_rfc_9116(self):
        response = self.client.get("/.well-known/security.txt")
        self.assertEqual(response.status_code, 200)
        text = response.content.decode()
        self.assertRegex(text, r"(?m)^Contact: mailto:\S+@\S+$")
        self.assertIn("Canonical: https://test.example.invalid/.well-known/security.txt", text)
        expires = datetime.strptime(SECURITY_TXT_EXPIRES, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt_timezone.utc)
        # Fails as a reminder: renew the expiry (and check the contact) in time.
        self.assertGreater(expires, datetime.now(dt_timezone.utc))

    def test_violation_reports_are_accepted_without_csrf_and_logged_briefly(self):
        client = Client(enforce_csrf_checks=True)
        report = {"csp-report": {"document-uri": "https://test.example.invalid/maps/abc/?secret=1",
                                 "violated-directive": "script-src-elem",
                                 "blocked-uri": "https://evil.example/path/x.js?token=2"}}
        with self.assertLogs("home.trust_views", level="WARNING") as logs:
            response = client.post("/csp-report/", json.dumps(report), content_type="application/csp-report")
        self.assertEqual(response.status_code, 204)
        line = logs.output[0]
        self.assertIn("https://evil.example", line)
        self.assertIn("/maps/abc/", line)
        self.assertNotIn("secret", line)
        self.assertNotIn("token", line)
        self.assertNotIn("x.js", line)
        self.assertEqual(client.post("/csp-report/", "not json", content_type="application/csp-report").status_code, 400)
        self.assertEqual(client.post("/csp-report/", "x" * 9000, content_type="application/csp-report").status_code, 413)
        self.assertEqual(client.get("/csp-report/").status_code, 405)

    @override_settings(ENFORCE_WRITE_LIMITS=True, WRITE_REQUESTS_PER_MINUTE=30)
    def test_reports_never_use_up_the_visitors_write_budget(self):
        user = get_user_model().objects.create_user("budget-player", password="Long-budget-password-37")
        self.client.force_login(user)
        for _ in range(40):
            self.client.post("/csp-report/", json.dumps({"csp-report": {}}), content_type="application/csp-report")
        response = self.client.post(reverse("account_theme"), {"dark_mode": "on"})
        self.assertNotEqual(response.status_code, 429)


class TrustPageTests(TestCase):
    def test_pages_exist_in_both_languages_and_the_footer_links_to_them(self):
        english = Client(HTTP_ACCEPT_LANGUAGE="en-gb")
        english.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        for name, nb, en in (("info_privacy", "Personvernerklæring", "Privacy policy"),
                             ("info_terms", "Brukervilkår", "Terms of use"),
                             ("info_about", "Om EnvoyAtlas", "About EnvoyAtlas")):
            self.assertContains(self.client.get(reverse(name)), nb)
            response = english.get(reverse(name))
            self.assertContains(response, en)
            self.assertNotContains(response, nb)
        home = self.client.get(reverse("home")).content.decode()
        footer = home[home.index('class="site-support-footer"'):]
        for name in ("info_about", "info_privacy", "info_terms", "info_donate"):
            self.assertIn('href="' + reverse(name) + '"', footer)

    def test_the_about_page_leads_to_the_code(self):
        english = Client(HTTP_ACCEPT_LANGUAGE="en-gb")
        for client, text in ((self.client, "Koden til EnvoyAtlas er åpen."), (english, "The code of EnvoyAtlas is open.")):
            page = client.get(reverse("info_about"))
            self.assertContains(page, text)
            self.assertContains(page, f'<a href="{settings.SOURCE_CODE_URL}" target="_blank" rel="noopener noreferrer">GitHub</a>.')
        # A copy without its own address, or with something that is no web page, shows nothing.
        for value in ("", "javascript:alert(1)", "http://example.invalid"):
            with self.subTest(value=value), override_settings(SOURCE_CODE_URL=value):
                self.assertNotContains(self.client.get(reverse("info_about")), "data-source-code")

    def test_privacy_page_states_the_real_retention_and_contact(self):
        response = self.client.get(reverse("info_privacy"))
        self.assertContains(response, "30 dager etter at partiet er ferdig")
        self.assertContains(response, "mailto:")
        self.assertContains(response, "datatilsynet.no")
        self.assertNotContains(response, "privatperson i Norge ()")

    @override_settings(SITE_OPERATOR_NAME="Ola Nordmann")
    def test_privacy_page_names_the_operator_when_configured(self):
        self.assertContains(self.client.get(reverse("info_privacy")), "drives av Ola Nordmann, en privatperson")

    def test_pages_stay_readable_while_the_email_is_unconfirmed(self):
        user = get_user_model().objects.create_user("unconfirmed-reader", password="Long-reader-password-41")
        AccountSecurity.objects.create(user=user, requires_email_verification=True)
        self.client.force_login(user)
        self.assertEqual(self.client.get(reverse("party_mine")).status_code, 302)
        for name in ("info_privacy", "info_terms", "info_about"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 200)
        self.assertEqual(self.client.get("/robots.txt").status_code, 200)


class RegistrationConsentTests(TestCase):
    def data(self, **extra):
        return {"username": "consenting-player", "email": "player@example.invalid", "password1": "Long-consent-password-58",
                "password2": "Long-consent-password-58", **extra}

    def test_terms_must_be_accepted_and_the_version_is_stored(self):
        response = self.client.post(reverse("register"), self.data())
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Du må godta brukervilkårene")
        self.assertFalse(get_user_model().objects.filter(username="consenting-player").exists())
        response = self.client.post(reverse("register"), self.data(accept_terms="on"))
        self.assertEqual(response.status_code, 302)
        security = AccountSecurity.objects.get(user__username="consenting-player")
        self.assertEqual(security.terms_version, settings.LEGAL_TERMS_VERSION)
        self.assertIsNotNone(security.terms_accepted_at)

    def test_the_register_page_links_to_the_terms_and_privacy_policy(self):
        response = self.client.get(reverse("register"))
        self.assertContains(response, 'href="' + reverse("info_terms") + '"')
        self.assertContains(response, 'href="' + reverse("info_privacy") + '"')
        self.assertContains(response, "minst 13 år")

    def test_deleted_account_names_are_reserved(self):
        response = self.client.post(reverse("register"), self.data(username="Deleted-abc", accept_terms="on"))
        self.assertContains(response, "reservert")
        self.assertFalse(get_user_model().objects.filter(username="Deleted-abc").exists())
