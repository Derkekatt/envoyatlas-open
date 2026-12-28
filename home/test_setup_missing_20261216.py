"""What a starting setup lacks is shown before «Publiser» and «Gjør offisielt» (16 December 2026).

The user's «ROMAN EMPIER in 125 AD» had no home centres for Roma. Both buttons
refused it, but the reason only appeared after a click and was easy to miss.
"""
from copy import deepcopy

from django.contrib.auth import get_user_model
from django.urls import reverse

from .test_parties import fixture_setup
from .testing_helpers import NorwegianTestCase, VerifiedAdminClient


def drop_homes(setup, *nations):
    data = deepcopy(setup.setup_data)
    data["homes"] = {region: owner for region, owner in data["homes"].items() if owner not in nations}
    setup.setup_data = data
    setup.save()


class SetupMissingTests(NorwegianTestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model()
        self.admin = users.objects.create_superuser("setup-missing-admin", "admin@example.invalid", "isolated-fixture-password")
        self.board, self.setup = fixture_setup(self.admin, region_count=4, nation_count=2)
        self.client.force_login(self.admin)

    def detail(self, setup=None):
        return self.client.get(reverse("catalog_detail", kwargs={"kind": "setup", "target_id": (setup or self.setup).pk}))

    def official_url(self, setup=None):
        return reverse("catalog_official", kwargs={"kind": "setup", "target_id": (setup or self.setup).pk})

    def publish_button(self, setup=None):
        return 'value="yes" disabled aria-describedby="catalog-missing-%s"' % (setup or self.setup).pk

    def test_detail_page_lists_what_is_missing_and_greys_out_publish(self):
        drop_homes(self.setup, "country1")
        page = self.detail()
        self.assertContains(page, 'id="catalog-missing-%s"' % self.setup.pk)
        self.assertContains(page, "Startoppsettet er ikke ferdig, så det kan ikke publiseres ennå.")
        self.assertContains(page, "<li>Land 1 mangler hjemmesenter.</li>", html=False)
        self.assertNotContains(page, "Land 0 mangler")
        self.assertContains(page, self.publish_button())
        self.assertContains(page, reverse("setup_editor", args=[self.setup.pk]))
        self.assertContains(page, "Rett i startoppsettet →")

    def test_catalogue_list_links_to_the_list_instead_of_loading_every_setup(self):
        drop_homes(self.setup, "country1")
        page = self.client.get(reverse("setup_list"))
        link = reverse("catalog_detail", kwargs={"kind": "setup", "target_id": self.setup.pk}) + "#catalog-missing-%s" % self.setup.pk
        self.assertContains(page, 'href="%s"' % link)
        self.assertContains(page, "Se hva som mangler")
        self.assertContains(page, self.publish_button())
        # The heavy setup JSON stays deferred on list pages: the reasons are on the detail page.
        self.assertNotContains(page, "Land 1 mangler hjemmesenter.")

    def test_a_finished_setup_has_no_box_and_can_be_published(self):
        page = self.detail()
        self.assertNotContains(page, "catalog-missing-%s" % self.setup.pk)
        self.assertNotContains(page, "disabled aria-describedby")
        official = self.client.get(self.official_url())
        self.assertNotContains(official, 'id="official-missing"')
        self.assertNotContains(official, "disabled")

    def test_publishing_an_unfinished_setup_leads_to_the_list(self):
        drop_homes(self.setup, "country1")
        response = self.client.post(reverse("setup_share", args=[self.setup.pk]), {"shared": "yes", "confirm_map_share": "yes"})
        target = reverse("catalog_detail", kwargs={"kind": "setup", "target_id": self.setup.pk}) + "#catalog-missing-%s" % self.setup.pk
        self.assertRedirects(response, target, fetch_redirect_response=False)
        page = self.detail()
        self.assertContains(page, "Startoppsettet er ikke ferdig ennå. Se listen over hva som mangler.")
        self.assertContains(page, "Land 1 mangler hjemmesenter.")
        self.setup.refresh_from_db()
        self.assertFalse(self.setup.is_shared)
        self.assertEqual(self.setup.published_data, {})

    def test_make_official_page_lists_what_is_missing_and_greys_out_the_button(self):
        drop_homes(self.setup, "country1")
        page = self.client.get(self.official_url())
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'id="official-missing"')
        self.assertContains(page, "Startoppsettet kan ikke gjøres offisielt før det er ferdig.")
        self.assertContains(page, "Land 1 mangler hjemmesenter.")
        self.assertContains(page, "Rett startoppsettet og lagre. Prøv deretter igjen.")
        self.assertContains(page, 'disabled aria-describedby="official-missing"')
        self.assertContains(page, reverse("setup_editor", args=[self.setup.pk]))
        # An old page or a script can still post: the server refuses with the same list.
        response = self.client.post(self.official_url(), {"official": "yes", "confirm": "yes", "confirm_publication": "yes",
                                                          "revision": page.context["official_revision"]})
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "Startoppsettet er ikke ferdig ennå. Se listen over hva som mangler.", status_code=409)
        self.assertContains(response, "Land 1 mangler hjemmesenter.", status_code=409)
        self.setup.refresh_from_db()
        self.assertFalse(self.setup.is_builtin or self.setup.is_shared)

    def test_a_published_snapshot_is_what_counts_and_only_the_owner_can_fix_it(self):
        # A snapshot published before the check existed, or imported, can lack a home centre.
        snapshot = deepcopy(self.setup.setup_data)
        snapshot["homes"] = {region: owner for region, owner in snapshot["homes"].items() if owner != "country0"}
        self.setup.is_shared = True
        self.setup.published_data = {"name": self.setup.name, "description": "", "map_name": self.setup.map_name,
                                     "map_rules": deepcopy(self.setup.map_rules), "map_geometry": deepcopy(self.setup.map_geometry),
                                     "setup_data": snapshot, "revision": self.setup.revision, "published_at": "2026-12-01T12:00:00+00:00"}
        self.setup.save()
        page = self.client.get(self.official_url())
        self.assertContains(page, "Land 0 mangler hjemmesenter.")
        self.assertContains(page, "Det er den publiserte versjonen som blir offisiell.")
        curator = get_user_model().objects.create_superuser("setup-missing-curator", "curator@example.invalid", "isolated-fixture-password")
        self.client.force_login(curator)
        page = self.client.get(self.official_url())
        self.assertContains(page, "Land 0 mangler hjemmesenter.")
        self.assertContains(page, "Bare eieren kan rette startoppsettet.")
        self.assertNotContains(page, reverse("setup_editor", args=[self.setup.pk]))

    def test_an_unfinished_draft_of_a_published_setup_keeps_the_published_version(self):
        response = self.client.post(reverse("setup_share", args=[self.setup.pk]), {"shared": "yes", "confirm_map_share": "yes"})
        self.assertEqual(response.status_code, 302)
        self.setup.refresh_from_db()
        drop_homes(self.setup, "country1")
        page = self.detail()
        self.assertContains(page, "Utkastet er ikke ferdig, så det kan ikke publiseres ennå. Den publiserte versjonen er uendret.")
        self.assertContains(page, self.publish_button())
        self.assertContains(page, 'name="shared" value="no">Avpubliser')
        self.setup.refresh_from_db()
        self.assertTrue(self.setup.is_shared)
        self.assertIn("country1", self.setup.published_data["setup_data"]["homes"].values())

    def test_a_long_list_shows_the_first_ten(self):
        board, setup = fixture_setup(self.admin, region_count=13, nation_count=13)
        drop_homes(setup, *[f"country{i}" for i in range(13)])
        page = self.detail(setup)
        for i in range(10):
            self.assertContains(page, "Land %s mangler hjemmesenter." % i)
        for i in range(10, 13):
            self.assertNotContains(page, "Land %s mangler hjemmesenter." % i)
        self.assertContains(page, "… og 3 til. Hele listen står under «Kontroll av oppsettet» i startoppsettet.")

    def test_both_languages(self):
        drop_homes(self.setup, "country1")
        self.client.cookies["envoyatlas_language"] = "en-gb"
        page = self.detail()
        self.assertContains(page, "The starting setup is not finished, so it cannot be published yet.")
        self.assertContains(page, "What is missing:")
        self.assertContains(page, "Land 1 is missing")
        self.assertContains(page, "Fix it in the starting setup →")
        self.assertNotContains(page, "mangler hjemmesenter")
        listing = self.client.get(reverse("setup_list"))
        self.assertContains(listing, "See what is missing")
        official = self.client.get(self.official_url())
        self.assertContains(official, "The starting setup cannot be made official until it is finished.")
        self.assertContains(official, "Fix the starting setup and save it. Then try again.")
        self.client.cookies["envoyatlas_language"] = "nb"
        self.assertContains(self.detail(), "Dette mangler:")
