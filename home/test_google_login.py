"""Sign in with Google, with Google's token endpoint replaced by a fake (16 November 2026)."""
import base64
import json
import time
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import override_settings
from django.urls import reverse

from .account_models import AccountSecurity, GoogleIdentity
from .testing_helpers import NorwegianTestCase as TestCase

CLIENT_ID = "envoy-test.apps.googleusercontent.com"
GOOGLE = {"GOOGLE_LOGIN_ENABLED": True, "GOOGLE_OAUTH_CLIENT_ID": CLIENT_ID, "GOOGLE_OAUTH_CLIENT_SECRET": "fake-secret",
          "ACCOUNT_SITE_URL": "https://test.example.invalid"}
PASSWORD = "Long-google-password-73"


def _segment(data):
    return base64.urlsafe_b64encode(json.dumps(data).encode()).rstrip(b"=").decode()


class FakeTokenEndpoint:
    """Stands in for https://oauth2.googleapis.com/token."""

    def __init__(self, claims):
        self.claims, self.requests = claims, []

    def __call__(self, request, timeout):
        self.requests.append(request)
        token = ".".join([_segment({"alg": "RS256"}), _segment(self.claims), "signature"])
        body = json.dumps({"id_token": token, "access_token": "not-stored"}).encode()

        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, size=-1):
                return body
        return Response()


@override_settings(**GOOGLE)
class GoogleLoginTests(TestCase):
    def start(self, query=""):
        response = self.client.get(reverse("google_login_start") + query)
        self.assertEqual(response.status_code, 302)
        target = urlsplit(response["Location"])
        self.assertEqual((target.scheme, target.netloc), ("https", "accounts.google.com"))
        return {key: values[0] for key, values in parse_qs(target.query).items()}

    def callback(self, params, claims, **extra_claims):
        claims = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "exp": time.time() + 300,
                  "iat": time.time(), "nonce": params["nonce"], **claims, **extra_claims}
        endpoint = FakeTokenEndpoint(claims)
        with patch("home.google_login.urlopen", endpoint):
            response = self.client.get(reverse("google_login_callback"), {"state": params["state"], "code": "auth-code"})
        return response, endpoint

    def test_start_uses_pkce_state_nonce_and_only_openid_email(self):
        params = self.start("?next=/parties/mine/")
        self.assertEqual(params["client_id"], CLIENT_ID)
        self.assertEqual(params["redirect_uri"], "https://test.example.invalid/accounts/google/callback/")
        self.assertEqual(params["scope"], "openid email")
        self.assertEqual(params["code_challenge_method"], "S256")
        self.assertGreaterEqual(len(params["state"]), 32)
        self.assertGreaterEqual(len(params["nonce"]), 32)
        self.assertIn("Logg inn med Google", self.client.get(reverse("login")).content.decode())

    def test_new_player_chooses_a_username_and_gets_a_verified_account_without_password(self):
        params = self.start()
        response, endpoint = self.callback(params, {"sub": "1001", "email": "New.Player@Example.invalid", "email_verified": True})
        self.assertRedirects(response, reverse("google_login_finish"))
        sent = parse_qs(endpoint.requests[0].data.decode())
        self.assertGreaterEqual(len(sent["code_verifier"][0]), 43)
        self.assertEqual(sent["grant_type"][0], "authorization_code")
        self.assertEqual(sent["redirect_uri"][0], "https://test.example.invalid/accounts/google/callback/")
        page = self.client.get(reverse("google_login_finish"))
        self.assertContains(page, "new.player@example.invalid")
        refused = self.client.post(reverse("google_login_finish"), {"username": "deleted-me", "accept_terms": "on"})
        self.assertContains(refused, "reservert", status_code=400)
        missing_terms = self.client.post(reverse("google_login_finish"), {"username": "google-player"})
        self.assertContains(missing_terms, "Du må godta brukervilkårene", status_code=400)
        response = self.client.post(reverse("google_login_finish"), {"username": "google-player", "accept_terms": "on"})
        self.assertRedirects(response, reverse("party_mine"), fetch_redirect_response=False)
        user = get_user_model().objects.get(username="google-player")
        self.assertFalse(user.has_usable_password())
        self.assertEqual(user.email, "new.player@example.invalid")
        security = AccountSecurity.objects.get(user=user)
        self.assertIsNotNone(security.email_verified_at)
        self.assertEqual(security.terms_version, settings.LEGAL_TERMS_VERSION)
        self.assertEqual(GoogleIdentity.objects.get(user=user).subject, "1001")
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)

    def test_linked_player_signs_in_directly_and_admins_are_refused(self):
        user = get_user_model().objects.create_user("linked-player", password=PASSWORD)
        GoogleIdentity.objects.create(user=user, subject="2002", email="linked@example.invalid")
        response, _ = self.callback(self.start("?next=/parties/mine/"), {"sub": "2002", "email": "linked@example.invalid",
                                                                         "email_verified": True})
        self.assertRedirects(response, "/parties/mine/", fetch_redirect_response=False)
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)
        self.client.logout()
        user.is_staff = True
        user.save()
        response, _ = self.callback(self.start(), {"sub": "2002", "email": "linked@example.invalid", "email_verified": True})
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_an_existing_email_is_never_linked_automatically(self):
        get_user_model().objects.create_user("password-player", email="same@example.invalid", password=PASSWORD)
        response, _ = self.callback(self.start(), {"sub": "3003", "email": "same@example.invalid", "email_verified": True})
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertFalse(GoogleIdentity.objects.exists())
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_forged_or_stale_answers_are_rejected(self):
        for claims in ({"aud": "another-client"}, {"iss": "https://evil.example"}, {"exp": time.time() - 3600},
                       {"nonce": "wrong-nonce"}, {"sub": ""}):
            params = self.start()
            response, _ = self.callback(params, {"sub": "4004", "email": "x@example.invalid", "email_verified": True, **claims})
            self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertFalse(get_user_model().objects.filter(email="x@example.invalid").exists())
        self.assertNotIn("google_signup", self.client.session)
        # Wrong state: Google is never asked to exchange the code.
        params = self.start()
        params["state"] = "not-the-state"
        response, endpoint = self.callback(params, {"sub": "4004"})
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertEqual(endpoint.requests, [])
        # An unverified Google address cannot create an account.
        response, _ = self.callback(self.start(), {"sub": "4005", "email": "y@example.invalid", "email_verified": False})
        self.assertRedirects(response, reverse("login"), fetch_redirect_response=False)
        self.assertNotIn("google_signup", self.client.session)

    def test_linking_needs_the_password_and_a_google_account_links_only_once(self):
        user = get_user_model().objects.create_user("linking-player", password=PASSWORD)
        self.client.force_login(user)
        self.assertContains(self.client.get(reverse("account")), "Koble til Google")
        wrong = self.client.post(reverse("google_login_link"), {"current_password": "wrong"})
        self.assertRedirects(wrong, reverse("account"), fetch_redirect_response=False)
        # Without the password step the link flow does not even reach Google.
        self.assertRedirects(self.client.get(reverse("google_login_start") + "?intent=link"), reverse("account"),
                             fetch_redirect_response=False)
        self.assertFalse(GoogleIdentity.objects.exists())
        response = self.client.post(reverse("google_login_link"), {"current_password": PASSWORD})
        self.assertRedirects(response, reverse("google_login_start") + "?intent=link", fetch_redirect_response=False)
        params = self.start("?intent=link")
        response, _ = self.callback(params, {"sub": "5005", "email": "linking@example.invalid", "email_verified": True})
        self.assertRedirects(response, reverse("account"), fetch_redirect_response=False)
        self.assertEqual(GoogleIdentity.objects.get(user=user).subject, "5005")
        # A second account cannot take the same Google account.
        other = get_user_model().objects.create_user("second-player", password=PASSWORD)
        self.client.force_login(other)
        self.client.post(reverse("google_login_link"), {"current_password": PASSWORD})
        response, _ = self.callback(self.start("?intent=link"), {"sub": "5005", "email": "linking@example.invalid",
                                                                 "email_verified": True})
        self.assertFalse(GoogleIdentity.objects.filter(user=other).exists())
        # Disconnecting needs the password too.
        self.client.force_login(user)
        self.client.post(reverse("google_login_unlink"), {"current_password": "wrong"})
        self.assertTrue(GoogleIdentity.objects.filter(user=user).exists())
        self.client.post(reverse("google_login_unlink"), {"current_password": PASSWORD})
        self.assertFalse(GoogleIdentity.objects.filter(user=user).exists())

    def test_a_google_only_account_confirms_with_google_before_deletion(self):
        user = get_user_model().objects.create_user("google-deleter", email="gd@example.invalid", password=None)
        GoogleIdentity.objects.create(user=user, subject="6006", email="gd@example.invalid")
        self.client.force_login(user)
        self.assertContains(self.client.get(reverse("account_delete")), "Bekreft med Google")
        # A different Google account does not count.
        response, _ = self.callback(self.start("?intent=reauth"), {"sub": "9999", "email": "z@example.invalid", "email_verified": True})
        self.assertRedirects(response, reverse("account_delete"), fetch_redirect_response=False)
        self.assertNotIn("google_reauth", self.client.session)
        response, _ = self.callback(self.start("?intent=reauth"), {"sub": "6006", "email": "gd@example.invalid", "email_verified": True})
        self.assertRedirects(response, reverse("account_delete"), fetch_redirect_response=False)
        self.assertContains(self.client.get(reverse("account_delete")), 'id="account-delete-form"')
        response = self.client.post(reverse("account_delete"), {"confirm_username": "google-deleter"})
        self.assertRedirects(response, reverse("home"))
        user.refresh_from_db()
        self.assertFalse(user.is_active)


class GoogleLoginDisabledTests(TestCase):
    def test_everything_is_hidden_until_configured(self):
        self.assertNotContains(self.client.get(reverse("login")), "Logg inn med Google")
        for name in ("google_login_start", "google_login_callback", "google_login_finish"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 404)
        self.assertNotIn("accounts.google.com", self.client.get(reverse("login"))["Content-Security-Policy"])
