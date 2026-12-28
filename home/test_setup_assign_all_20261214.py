"""Setup editor, 14 December 2026: one choice gives a region to one country.

«Alt på én gang» sets the territory and, on a supply centre, also the starting
centre and the home centre. The behaviour is exercised in Edge
(scripts/check_setup_assign_all_20261214.py); this checks the page offers it.
"""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import translation

from .test_parties import fixture_setup
from .testing_helpers import NorwegianTestCase as TestCase


class AssignEverythingTests(TestCase):
    def test_editor_offers_everything_at_once_in_both_languages(self):
        owner = get_user_model().objects.create_user("setup-all-owner")
        _, setup = fixture_setup(owner, region_count=4, nation_count=2)
        self.client.force_login(owner)
        url = reverse("setup_editor", kwargs={"setup_id": setup.id})
        for language, texts in (("nb", ["tildele alt: territorium, startsenter og hjemmesenter", "Alt på én gang"]),
                                ("en-gb", ["assign everything: territory, starting supply centre and home centre",
                                           "Everything at once"])):
            with self.subTest(language=language), translation.override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                page = self.client.get(url)
                self.assertContains(page, '<option value="all">')
                self.assertContains(page, 'id="region-all-owner" data-assignment="all"')
                for text in texts:
                    self.assertContains(page, text)
                # The three separate choices are still there.
                for field in ("territories", "supply_centers", "homes"):
                    self.assertContains(page, f'data-assignment="{field}"')
