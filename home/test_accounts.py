from django.contrib.auth import get_user_model
from django.test import override_settings
from .testing_helpers import NorwegianClient as Client, NorwegianTestCase as TestCase
from django.urls import reverse


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AccountFlowTests(TestCase):
    password = "A-long-local-password!483"

    def test_registration_logs_in_and_hashes_password(self):
        response = self.client.post(reverse("register"), {
            "username": "nyspiller", "email": "nyspiller@example.invalid", "password1": self.password,
            "password2": self.password, "accept_terms": "on", "next": reverse("party_find"),
        })
        self.assertRedirects(response, reverse("account_email"), fetch_redirect_response=False)
        user = get_user_model().objects.get(username="nyspiller")
        self.assertTrue(user.check_password(self.password))
        self.assertNotEqual(user.password, self.password)
        self.assertEqual(int(self.client.session["_auth_user_id"]), user.pk)

    def test_registration_rejects_duplicate_name_and_weak_password(self):
        get_user_model().objects.create_user("opptatt", password=self.password)
        response = self.client.post(reverse("register"), {
            "username": "opptatt", "password1": "123", "password2": "123",
        })
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_login_handles_wrong_password_then_valid_local_next(self):
        user = get_user_model().objects.create_user("spiller", password=self.password)
        response = self.client.post(reverse("login"), {"username": user.username, "password": "feil"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.context["form"].errors)
        self.assertNotIn("_auth_user_id", self.client.session)
        response = self.client.post(reverse("login"), {
            "username": user.username, "password": self.password,
            "next": reverse("party_find"),
        })
        self.assertRedirects(response, reverse("party_find"), fetch_redirect_response=False)

    def test_authentication_rejects_external_redirects(self):
        user = get_user_model().objects.create_user("spiller", password=self.password)
        for destination in ("https://example.invalid/", "//example.invalid/", "javascript:alert(1)"):
            with self.subTest(destination=destination):
                self.client.logout()
                response = self.client.post(reverse("login"), {
                    "username": user.username, "password": self.password,
                    "next": destination,
                })
                self.assertRedirects(response, reverse("party_mine"), fetch_redirect_response=False)
        self.client.logout()
        response = self.client.post(reverse("register"), {
            "username": "annen", "email": "annen@example.invalid", "password1": self.password,
            "password2": self.password, "accept_terms": "on", "next": "https://example.invalid/",
        })
        self.assertRedirects(response, reverse("account_email"), fetch_redirect_response=False)

    def test_account_requires_login_and_logout_requires_post_and_csrf(self):
        account_response = self.client.get(reverse("account"))
        self.assertEqual(account_response.status_code, 302)
        self.assertIn(reverse("login"), account_response.url)
        user = get_user_model().objects.create_user("spiller", password=self.password)
        client = Client(enforce_csrf_checks=True)
        client.force_login(user)
        self.assertEqual(client.get(reverse("logout")).status_code, 405)
        self.assertEqual(client.post(reverse("logout")).status_code, 403)
        profile = client.get(reverse("account"))
        self.assertContains(profile, "Logg ut")
        token = client.cookies["csrftoken"].value
        response = client.post(reverse("logout"), {"csrfmiddlewaretoken": token})
        self.assertRedirects(response, reverse("home"), fetch_redirect_response=False)
        self.assertNotIn("_auth_user_id", client.session)
