"""Appearance persists on the account, independently of map and profile edits."""
from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianClient as Client, NorwegianTestCase as TestCase
from django.urls import reverse

from .social_models import Profile
from .profiles import update_profile


class AccountThemeTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("theme-owner")
        self.other = get_user_model().objects.create_user("other-player")
        self.client.force_login(self.user)

    def test_preference_persists_on_account_and_does_not_affect_other_player(self):
        self.assertRedirects(self.client.post(reverse("account_theme"), {"dark_mode": "on"}), reverse("account"))
        self.assertTrue(Profile.objects.get(user=self.user).dark_mode)
        self.client.logout()
        self.client.force_login(self.user)
        for url in (reverse("account"), reverse("home"), reverse("support_home"), reverse("party_mine")):
            with self.subTest(url=url):
                self.assertContains(self.client.get(url), '<html lang="nb" data-theme="dark">')
        self.client.force_login(self.other)
        self.assertContains(self.client.get(reverse("account")), 'data-theme="light"')

    def test_profile_edits_preserve_theme_and_theme_edits_preserve_profile(self):
        update_profile(self.user, display_name="My name", show_presence=False)
        self.client.post(reverse("account_theme"), {"dark_mode": "on"})
        update_profile(self.user, display_name="New name", show_presence=True)
        profile = Profile.objects.get(user=self.user)
        self.assertTrue(profile.dark_mode)
        self.client.post(reverse("account_theme"), {})
        profile.refresh_from_db()
        self.assertFalse(profile.dark_mode)
        self.assertEqual(profile.display_name, "New name")
        self.assertTrue(profile.show_presence)

    def test_requires_own_authenticated_post_and_csrf(self):
        self.assertEqual(self.client.get(reverse("account_theme")).status_code, 405)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        self.assertEqual(csrf_client.post(reverse("account_theme"), {"dark_mode": "on"}).status_code, 403)
        self.assertFalse(Profile.objects.filter(user=self.user, dark_mode=True).exists())
        self.client.logout()
        self.assertEqual(self.client.post(reverse("account_theme"), {"dark_mode": "on"}).status_code, 302)

    def test_django_administrator_uses_account_preference_without_browser_override(self):
        from .testing_helpers import VerifiedAdminClient
        admin = get_user_model().objects.create_superuser("theme-admin", "", "Test-theme-password!725")
        Profile.objects.create(user=admin, dark_mode=True)
        client = VerifiedAdminClient()
        client.force_login(admin)
        response = client.get(reverse("admin:index"))
        # A static script with the choice as data, never an inline script (CSP).
        self.assertContains(response, 'home/admin-theme.js" data-theme="dark"')
        self.assertNotContains(response, 'dataset.theme =')
        self.assertNotContains(response, 'admin/js/theme.js')
        self.assertContains(response, '#appearance-heading')

