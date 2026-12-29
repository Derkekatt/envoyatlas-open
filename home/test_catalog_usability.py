"""Reusable maps/setups remain separate from individual games."""
from copy import deepcopy
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.test import RequestFactory
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone, translation

from .catalog import catalog_context, published_setup
from .catalog_models import CatalogReaction
from .models import MapTemplate, Party, PartyDraft, StartSetup
from .social_models import Profile
from .test_parties import fixture_setup


class CatalogUsabilityTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("catalog-reader")
        self.creator = get_user_model().objects.create_user("catalog-maker", email="private-email@example.invalid")
        Profile.objects.create(user=self.creator, display_name="Fjordkart")
        self.board, self.setup = fixture_setup(self.owner, region_count=3, nation_count=2)
        self.shared_map, self.shared_setup = fixture_setup(self.creator, region_count=6, nation_count=3)
        self.shared_map.is_shared = True
        self.shared_map.save(update_fields=["is_shared"])
        self.shared_setup.is_shared = True
        self.shared_setup.published_data = published_setup(self.shared_setup)
        self.shared_setup.save(update_fields=["is_shared", "published_data"])
        self.official = MapTemplate.objects.create(owner=self.creator, name="Offisielt nordkart", is_builtin=True,
            map_data=deepcopy(self.board.map_data), geometry_data=deepcopy(self.board.geometry_data))
        self.client.force_login(self.owner)

    def context(self, kind="map", **query):
        request = RequestFactory().get("/", query)
        request.user = self.owner
        return catalog_context(request, kind)

    def test_single_search_matches_public_publisher_or_title_but_not_email(self):
        for kind, expected in (("map", self.shared_map), ("setup", self.shared_setup)):
            found = self.context(kind, q="fjordkart", category="published")
            self.assertEqual([item.pk for item in found["catalog_items"]], [expected.pk])
            self.assertEqual(self.context(kind, q="private-email@example.invalid")["catalog_total"], 0)
        self.assertEqual(self.context(q="nordkart", category="official")["catalog_items"][0].pk, self.official.pk)

    def test_categories_filter_independently_and_favorites_overlap_without_inflating_total(self):
        CatalogReaction.objects.create(user=self.owner, kind="map", target_id=self.shared_map.pk, favorite=True)
        all_items = self.context()
        self.assertEqual(all_items["catalog_total"], 3)
        self.assertEqual({row["key"]: row["count"] for row in all_items["catalog_sections"]},
            {"official": 1, "mine": 1, "favorites": 1, "published": 1})
        for category, expected in (("mine", self.board), ("official", self.official), ("published", self.shared_map), ("favorites", self.shared_map)):
            found = self.context(category=category)
            self.assertEqual([section["key"] for section in found["catalog_sections"]], [category])
            self.assertEqual([item.pk for item in found["catalog_items"]], [expected.pk])

    def test_the_chosen_filters_are_named_in_words_in_both_languages(self):
        for language, expected in (("nb", ["Utgiver: Fjord", "Status: Publiserte", "Mine favoritter: Ja", "Kategori: Offisielle kart"]),
                                   ("en-gb", ["Publisher: Fjord", "Status: Published", "My favourites: Yes", "Category: Official maps"])):
            with translation.override(language):
                chosen = self.context(creator="Fjord", status="published", favorite="yes", category="official")["catalog_active_filters"]
                archived = self.context("setup", status="archived")["catalog_active_filters"]
            self.assertEqual([f"{row['label']}: {row['value']}" for row in chosen], expected)
            self.assertNotEqual(archived[0]["value"], "archived")

    def test_favorite_does_not_expose_unpublished_or_archived_content(self):
        CatalogReaction.objects.create(user=self.owner, kind="setup", target_id=self.shared_setup.pk, favorite=True)
        self.assertEqual(self.context("setup", category="favorites")["catalog_total"], 1)
        self.shared_setup.is_shared = False
        self.shared_setup.save(update_fields=["is_shared"])
        self.assertEqual(self.context("setup", category="favorites")["catalog_total"], 0)

    def test_like_sort_counts_public_likes_separately_from_private_favorites(self):
        less_liked = MapTemplate.objects.create(owner=self.creator, name="A first alphabetically", is_shared=True,
            map_data=deepcopy(self.shared_map.map_data), geometry_data=deepcopy(self.shared_map.geometry_data))
        CatalogReaction.objects.create(user=self.creator, kind="map", target_id=less_liked.pk, liked=True)
        CatalogReaction.objects.create(user=self.owner, kind="map", target_id=self.shared_map.pk, liked=True)
        CatalogReaction.objects.create(user=self.creator, kind="map", target_id=self.shared_map.pk, liked=True)
        CatalogReaction.objects.create(user=self.owner, kind="map", target_id=self.board.pk, favorite=True)
        found = self.context(sort="likes")
        self.assertEqual(found["catalog_sort"], "likes")
        published = next(row for row in found["catalog_sections"] if row["key"] == "published")["items"]
        self.assertEqual([(item.pk, item.catalog_likes) for item in published], [(self.shared_map.pk, 2), (less_liked.pk, 1)])
        self.assertEqual(next(row for row in found["catalog_sections"] if row["key"] == "favorites")["items"][0].catalog_likes, 0)

    def test_region_range_is_inclusive_normalized_and_ignores_inaccessible_maps(self):
        secret = deepcopy(self.board.map_data)
        secret["regions"] = [{}] * 900
        MapTemplate.objects.create(owner=self.creator, name="Private huge map", map_data=secret)
        found = self.context(min_regions="6", max_regions="4")
        self.assertEqual((found["catalog_region_from"], found["catalog_region_to"], found["catalog_region_limit"]), (4, 6, 6))
        self.assertEqual([row.pk for row in found["catalog_items"]], [self.shared_map.pk])
        self.assertEqual(self.context(q="no match")["catalog_region_limit"], 6)
        self.assertEqual(self.context(min_regions="invalid", max_regions="999999999")["catalog_total"], 3)

    def test_search_form_has_one_name_field_slider_and_category_in_all_creation_pickers(self):
        draft = PartyDraft.objects.create(owner=self.owner, map_template=self.board, setup=self.setup)
        for url in (reverse("workshop"), reverse("setup_list"), reverse("setup_create"),
                    reverse("party_wizard", args=[draft.pk])):
            response = self.client.get(url)
            self.assertContains(response, 'name="q"', count=1)
            self.assertNotContains(response, 'name="creator"')
            self.assertNotContains(response, 'name="favorite"')
            self.assertContains(response, 'type="range"', count=2)
            self.assertContains(response, 'name="category"', count=1)
            self.assertContains(response, 'id="catalog-favorites"')

    def test_creation_menu_has_no_duplicate_setup_catalogue_or_game_templates(self):
        Party.objects.create(owner=self.owner, name="Already created game", map_name=self.board.name, setup_name=self.setup.name,
            registration_deadline=timezone.now() + timedelta(days=1), victory_sc=2)
        before = (MapTemplate.objects.count(), StartSetup.objects.count(), Party.objects.count(), PartyDraft.objects.count())
        page = self.client.get(reverse("party_menu"))
        self.assertContains(page, reverse("party_new"))
        self.assertContains(page, reverse("setup_list"))
        self.assertNotContains(page, "Partimaler")
        self.assertNotContains(page, "Bruk partimal")
        self.assertNotContains(page, 'name="q"')
        self.assertNotContains(page, "Already created game")
        self.assertIsNone(page.context.get("catalog_kind"))
        self.assertEqual((MapTemplate.objects.count(), StartSetup.objects.count(), Party.objects.count(), PartyDraft.objects.count()), before)

    def test_using_public_setup_uses_publication_directly_in_resumable_draft(self):
        frozen = deepcopy(self.shared_setup.published_data)
        self.shared_setup.setup_data["nations"][0]["name"] = "Private newer edit"
        self.shared_setup.save(update_fields=["setup_data"])
        listing = self.client.get(reverse("setup_list"), {"category": "published"})
        self.assertContains(listing, f'action="{reverse("setup_party", args=[self.shared_setup.pk])}"')
        self.assertNotContains(listing, "Bruk partimal")
        response = self.client.post(reverse("setup_party", args=[self.shared_setup.pk]))
        draft = PartyDraft.objects.get(owner=self.owner)
        self.assertRedirects(response, reverse("party_wizard", args=[draft.pk]))
        self.assertEqual(draft.step, 3)
        # No private copy: the draft points at the publication, and every view
        # of it shows the frozen published data, never the newer private edit.
        self.assertEqual(draft.setup_id, self.shared_setup.pk)
        self.assertFalse(StartSetup.objects.filter(owner=self.owner).exclude(pk=self.setup.pk).exists())
        from .catalog import published_setup_view
        view = published_setup_view(self.owner, draft.setup)
        self.assertEqual(view.setup_data, frozen["setup_data"])
        self.assertEqual(view.map_geometry, frozen["map_geometry"])
        wizard = self.client.get(reverse("party_wizard", args=[draft.pk]))
        self.assertNotContains(wizard, "Private newer edit")
        self.assertEqual(draft.settings_data, {})
        self.assertEqual(draft.password_hash, "")
        self.assertEqual(Party.objects.count(), 0)
        self.shared_setup.refresh_from_db()
        self.assertEqual(self.shared_setup.published_data, frozen)

    def test_own_setup_is_reused_and_private_setup_cannot_be_forged(self):
        self.client.post(reverse("setup_party", args=[self.setup.pk]))
        self.assertEqual(PartyDraft.objects.get(owner=self.owner).setup_id, self.setup.pk)
        self.shared_setup.is_shared = False
        self.shared_setup.save(update_fields=["is_shared"])
        before = StartSetup.objects.count(), PartyDraft.objects.count()
        self.assertEqual(self.client.post(reverse("setup_party", args=[self.shared_setup.pk])).status_code, 404)
        self.assertEqual((StartSetup.objects.count(), PartyDraft.objects.count()), before)

    def test_find_shows_active_games_instead_of_templates_and_can_find_finished_games(self):
        for status in ("waiting", "running", "finished"):
            Party.objects.create(owner=self.owner, name=f"Game {status}", status=status, map_name=self.board.name,
                setup_name=self.setup.name, registration_deadline=timezone.now() + timedelta(days=1), victory_sc=2, is_official=True)
        page = self.client.get(reverse("party_find"))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["catalog_total"], 2)
        self.assertNotContains(page, "Offisielle partier")
        self.assertContains(page, "Publiserte partier")
        self.assertNotContains(page, "Game finished")
        page = self.client.get(reverse("party_find"), {"status": "finished"})
        self.assertContains(page, "Game finished")
        self.assertEqual(page.context["catalog_total"], 1)

    def test_combined_game_search_never_reveals_anonymous_organizers(self):
        party = Party.objects.create(owner=self.creator, name="Public anonymous game", status="running", public_spectators=True,
            map_name=self.shared_map.name, setup_name=self.shared_setup.name, rules={"privacy": {"hide_identities": True}},
            registration_deadline=timezone.now() + timedelta(days=1), victory_sc=2)
        for query in ("Fjordkart", self.creator.username, self.creator.email):
            page = self.client.get(reverse("party_find"), {"q": query})
            self.assertNotContains(page, party.name)
        party.rules = {}
        party.save(update_fields=["rules"])
        self.assertContains(self.client.get(reverse("party_find"), {"q": "Fjordkart"}), party.name)

