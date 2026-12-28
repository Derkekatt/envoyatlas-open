"""Catalogue login gates preserve deep links, privacy and language choice."""
from copy import deepcopy
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import Client
from django.urls import reverse

from .test_parties import fixture_setup
from .testing_helpers import NorwegianTestCase, VerifiedAdminClient


class CatalogLoginTests(NorwegianTestCase):
    password = "isolated-catalog-login-fixture-password"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.owner = users.objects.create_user("catalog-login-owner", password=cls.password)
        cls.player = users.objects.create_user("catalog-login-player", password=cls.password)
        cls.admin = users.objects.create_superuser("catalog-login-admin", "admin-fixture@example.invalid", cls.password)
        cls.board, cls.setup = fixture_setup(cls.owner, region_count=4, nation_count=2)
        owner_client = Client()
        owner_client.force_login(cls.owner)
        owner_client.post(reverse("map_share", args=[cls.board.pk]), {"shared": "yes"})
        owner_client.post(reverse("setup_share", args=[cls.setup.pk]), {"shared": "yes", "confirm_map_share": "yes"})
        cls.board.refresh_from_db()
        cls.setup.refresh_from_db()

    def paths(self):
        return [reverse("workshop"), reverse("setup_list"),
                reverse("catalog_detail", kwargs={"kind": "map", "target_id": self.board.pk}),
                reverse("catalog_detail", kwargs={"kind": "setup", "target_id": self.setup.pk})]

    def assert_private_cache(self, response):
        directives = response["Cache-Control"].split(", ")
        for directive in ("private", "no-store", "no-cache", "max-age=0"):
            self.assertIn(directive, directives)

    def test_all_catalogue_routes_require_login_without_exposing_names_or_vectors(self):
        for language in ("nb", "en-gb"):
            client = Client()
            client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            for path in self.paths():
                with self.subTest(language=language, path=path):
                    destination = path + "?q=Region&category=published&sort=likes&page_published=2"
                    response = client.get(destination)
                    self.assertEqual(response.status_code, 302)
                    location = urlsplit(response["Location"])
                    self.assertEqual(location.path, reverse("login"))
                    self.assertEqual(parse_qs(location.query)["next"], [destination])
                    self.assert_private_cache(response)
                    self.assertEqual(response["Content-Language"], language)
                    self.assertNotIn(self.board.name.encode(), response.content)
                    self.assertNotIn(self.setup.name.encode(), response.content)
                    self.assertNotIn(b'"regions"', response.content)
                    self.assertNotIn(b"catalog-card", response.content)

    def test_guest_list_requests_stop_before_catalogue_calculation(self):
        with patch("home.catalog.catalog_context", side_effect=AssertionError("Anonymous catalogue calculation")):
            for name in ("workshop", "setup_list"):
                self.assertEqual(self.client.get(reverse(name)).status_code, 302)
            self.assertEqual(self.client.get(reverse("home")).status_code, 200)
        with patch("home.catalog_views.catalog_queryset", side_effect=AssertionError("Anonymous detail calculation")):
            for kind, target in (("map", self.board.pk), ("setup", self.setup.pk)):
                self.assertEqual(self.client.get(reverse("catalog_detail", kwargs={"kind": kind, "target_id": target})).status_code, 302)

    def test_password_login_preserves_language_and_full_catalogue_destination_then_logout_blocks_it(self):
        for language, title in (("nb", "Kartverksted"), ("en-gb", "Map workshop")):
            client = Client()
            client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            target = reverse("workshop") + "?q=Editorgrunnkart&category=published&sort=likes"
            before = client.get(target)
            login = client.post(before["Location"], {"username": self.player.username,
                "password": self.password, "next": target})
            self.assertRedirects(login, target, fetch_redirect_response=False)
            page = client.get(target)
            self.assertContains(page, title)
            self.assertEqual(page["Content-Language"], language)
            self.assert_private_cache(page)
            for path in self.paths():
                response = client.get(path)
                self.assertEqual(response.status_code, 200)
                self.assert_private_cache(response)
            client.post(reverse("logout"))
            self.assertEqual(client.cookies[settings.LANGUAGE_COOKIE_NAME].value, language)
            for path in self.paths():
                response = client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assert_private_cache(response)

    def test_map_overview_keeps_filters_results_and_user_content_separate_from_landing(self):
        self.client.force_login(self.player)
        query = {"q": self.board.name, "category": "published", "sort": "likes", "min_regions": "2"}
        response = self.client.get(reverse("workshop"), query)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["catalog_query"], self.board.name)
        self.assertEqual(response.context["catalog_category"], "published")
        self.assertEqual(response.context["catalog_sort"], "likes")
        ids = {row.pk for section in response.context["catalog_sections"] for row in section["items"]}
        self.assertIn(self.board.pk, ids)
        landing = self.client.get(reverse("home"), query)
        self.assertTemplateUsed(landing, "home/landing.html")
        self.assertNotIn("catalog_sections", landing.context)
        self.assertNotContains(landing, 'class="catalog-card"')

    def test_private_content_is_still_owner_only_after_login(self):
        private, private_setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.client.force_login(self.player)
        for kind, target in (("map", private.pk), ("setup", private_setup.pk)):
            self.assertEqual(self.client.get(reverse("catalog_detail", kwargs={"kind": kind, "target_id": target})).status_code, 404)
        self.client.force_login(self.owner)
        for kind, target in (("map", private.pk), ("setup", private_setup.pk)):
            self.assertEqual(self.client.get(reverse("catalog_detail", kwargs={"kind": kind, "target_id": target})).status_code, 200)

    def test_signed_in_reader_sees_only_publication_after_new_private_edits(self):
        frozen = deepcopy((self.board.published_data, self.setup.published_data))
        self.board.name = "Secret new private map title"
        self.board.map_data["regions"][0]["name"] = "Secret new private region"
        self.board.save()
        self.setup.name = "Secret new private setup title"
        self.setup.setup_data["nations"][0]["name"] = "Secret new private power"
        self.setup.save()
        self.client.force_login(self.player)
        for kind, item, publication, private_name in (("map", self.board, frozen[0], self.board.name),
                                                   ("setup", self.setup, frozen[1], self.setup.name)):
            response = self.client.get(reverse("catalog_detail", kwargs={"kind": kind, "target_id": item.pk}))
            self.assertContains(response, publication["name"])
            self.assertNotContains(response, private_name)
        self.board.refresh_from_db()
        self.setup.refresh_from_db()
        self.assertEqual((self.board.published_data, self.setup.published_data), frozen)

    def test_public_account_and_info_navigation_has_no_catalogue_menu_or_duplicate(self):
        for language, login_label, account_label in (("nb", "Logg inn", "Opprett konto"),
                                                     ("en-gb", "Log in", "Create account")):
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            for name in ("login", "register", "info_home", "info_guide", "info_videos", "info_reporting"):
                response = self.client.get(reverse(name))
                self.assertEqual(response.status_code, 200)
                nav = response.content.decode().split('<nav class="party-main-nav"', 1)[1].split("</nav>", 1)[0]
                self.assertNotIn('href="' + reverse("workshop") + '"', nav)
                self.assertNotIn('href="' + reverse("setup_list") + '"', nav)
                self.assertNotIn("Publiserte kart", nav)
                self.assertNotIn("Published maps", nav)
                self.assertIn(login_label, nav)
                self.assertIn(account_label, nav)

    def test_signed_in_navigation_has_one_workshop_link_and_admin_still_needs_second_factor(self):
        self.client.force_login(self.player)
        response = self.client.get(reverse("info_home"))
        nav = response.content.decode().split('<nav class="party-main-nav"', 1)[1].split("</nav>", 1)[0]
        self.assertEqual(nav.count('href="' + reverse("workshop") + '"'), 1)
        self.assertEqual(nav.count('href="' + reverse("setup_list") + '"'), 1)
        admin_client = Client()
        admin_client.force_login(self.admin)
        for path in self.paths():
            self.assertRedirects(admin_client.get(path), reverse("account_email_two_factor_verify"), fetch_redirect_response=False)
        verified = VerifiedAdminClient()
        verified.force_login(self.admin)
        self.assertEqual(verified.get(reverse("workshop")).status_code, 200)
