"""The temporary local exception must remain visible and cannot fake email delivery."""
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import override_settings
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse

from .account_models import AccountSecurity
from .email_factor_models import EmailSecondFactor, EmailSecondFactorChallenge
from .models import MapTemplate


@override_settings(
    LOCAL_ADMIN_2FA_BYPASS=True, DEBUG=True,
    ALLOWED_HOSTS=["localhost", "127.0.0.1", "[::1]"],
    ACCOUNT_SITE_URL="http://127.0.0.1:8001",
    EMAIL_BACKEND="django.core.mail.backends.console.EmailBackend",
    EMAIL_EXTERNAL_DELIVERY=False,
)
class LocalAdminUiTests(TestCase):
    local = {"HTTP_HOST": "127.0.0.1:8001", "REMOTE_ADDR": "127.0.0.1"}

    def setUp(self):
        self.admin = get_user_model().objects.create_superuser("local-admin", "", "local-ui-test-password")
        self.player = get_user_model().objects.create_user("ordinary-player", password="local-ui-test-password")
        self.client.force_login(self.admin)

    def get(self, route, **kwargs):
        return self.client.get(reverse(route, kwargs=kwargs), **self.local)

    def test_admin_profile_and_native_admin_show_explicit_local_notice(self):
        for route in ("account", "admin:index"):
            with self.subTest(route=route):
                response = self.get(route)
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, "local-admin-2fa-notice")
                self.assertContains(response, "Passord kreves fortsatt. Gjelder ikke offentlig drift.")
        self.assertContains(self.get("account"), "2FA-status: lokalt testunntak")
        self.assertFalse(EmailSecondFactor.objects.exists())

    def test_standalone_map_editor_also_shows_the_notice(self):
        source = MapTemplate.objects.create(owner=self.admin, name="Local UI map")
        self.assertContains(self.get("map_editor", map_id=source.pk), "local-admin-2fa-notice")

    def test_ordinary_players_see_neither_exception_nor_factor_settings(self):
        self.client.force_login(self.player)
        response = self.get("account")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "local-admin-2fa-notice")
        self.assertNotContains(response, reverse("account_email_two_factor"))

    @override_settings(LOCAL_ADMIN_2FA_BYPASS=False)
    def test_normal_admin_status_is_unchanged_when_exception_is_off(self):
        response = self.get("account_email_two_factor")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "local-admin-2fa-notice")
        self.assertContains(response, "Dette er obligatorisk.")
        self.assertContains(response, "E-postutsending er ikke tilgjengelig.")

    def test_local_status_does_not_claim_email_verification_or_offer_sending(self):
        response = self.get("account_email_two_factor")
        self.assertContains(response, "Det lokale testunntaket er aktivt")
        self.assertContains(response, "E-postbasert 2FA er ikke bekreftet")
        self.assertNotContains(response, "Send kode")
        self.assertNotContains(response, 'name="code"')
        self.assertNotContains(response, reverse("account_email_two_factor_verify"))

    @patch("home.email_factor.issue_challenge")
    def test_challenge_get_and_post_show_local_status_without_sending(self, issue):
        destination = reverse("account_email_two_factor")
        self.assertRedirects(self.get("account_email_two_factor_verify"), destination,
            fetch_redirect_response=False)
        response = self.client.post(reverse("account_email_two_factor_verify"),
            {"action": "send", "current_password": "local-ui-test-password"}, **self.local)
        self.assertRedirects(response, destination, fetch_redirect_response=False)
        issue.assert_not_called()
        self.assertFalse(EmailSecondFactorChallenge.objects.exists())

    @patch("home.account_views.send_verification")
    def test_email_settings_are_read_only_and_preserve_pending_address(self, send):
        security = AccountSecurity.objects.create(user=self.admin, pending_email="pending@example.invalid")
        response = self.get("account_email")
        self.assertContains(response, "E-postinnstillingene kan ikke endres mens det lokale testunntaket er aktivt.")
        self.assertNotContains(response, 'name="email"')
        self.assertNotContains(response, "Send bekreftelseslenke")
        response = self.client.post(reverse("account_email"),
            {"email": "changed@example.invalid", "current_password": "local-ui-test-password"}, **self.local)
        self.assertEqual(response.status_code, 403)
        send.assert_not_called()
        security.refresh_from_db()
        self.assertEqual(security.pending_email, "pending@example.invalid")
