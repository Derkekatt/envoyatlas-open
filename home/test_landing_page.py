"""The public front page is separate from private editing/discovery tools."""
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse

from .models import MapTemplate


class LandingPageTests(TestCase):
    password = "isolated-landing-fixture-password"

    @classmethod
    def setUpTestData(cls):
        cls.player = get_user_model().objects.create_user("landing-player", password=cls.password)
        cls.other = get_user_model().objects.create_user("landing-other", password=cls.password)
        cls.private_map = MapTemplate.objects.create(owner=cls.other, name="Not public on the landing page")

    def client_for_language(self, language):
        client = Client()
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
        return client

    def test_guest_home_is_public_bilingual_and_does_not_calculate_catalogues(self):
        for language, headline, create in (("nb", "Et godt trekk starter med en samtale.", "Opprett konto"),
                                          ("en-gb", "A good move starts with a conversation.", "Create account")):
            with self.subTest(language=language):
                client = self.client_for_language(language)
                with patch("home.catalog.catalog_context", side_effect=AssertionError("Unexpected private catalogue")):
                    response = client.get(reverse("home"))
                self.assertContains(response, headline)
                self.assertContains(response, create)
                self.assertTemplateUsed(response, "home/landing.html")
                self.assertNotContains(response, self.private_map.name)
                self.assertContains(response, 'href="' + reverse("party_find") + '"')
                self.assertContains(response, 'href="' + reverse("register") + '"')
                self.assertContains(response, 'class="brand" href="' + reverse("home") + '"')
                self.assertContains(response, 'home/landing-map.webp')
                self.assertEqual(response["Content-Language"], language)
                self.assertIn("no-store", response["Cache-Control"])

    def test_password_login_reload_and_logout_all_return_to_a_landing_page(self):
        client = self.client_for_language("nb")
        self.assertTrue(client.login(username=self.player.username, password=self.password))
        for _ in range(2):
            response = client.get(reverse("home"))
            self.assertTemplateUsed(response, "home/landing.html")
            self.assertContains(response, 'href="' + reverse("party_mine") + '"')
            self.assertContains(response, 'href="' + reverse("party_create") + '"')
            self.assertNotIn("catalog_sections", response.context)
        client.post(reverse("logout"))
        response = client.get(reverse("home"))
        self.assertTemplateUsed(response, "home/landing.html")
        self.assertContains(response, 'href="' + reverse("register") + '"')

    def test_private_tools_keep_login_required_and_root_does_not_accept_mutations(self):
        for route in ("workshop", "setup_list", "party_create"):
            response = self.client.get(reverse(route))
            self.assertEqual(response.status_code, 302)
            self.assertTrue(response["Location"].startswith(reverse("login")))
        before = MapTemplate.objects.count()
        self.assertEqual(self.client.post(reverse("home"), {"name": "not created"}).status_code, 405)
        self.assertEqual(MapTemplate.objects.count(), before)
