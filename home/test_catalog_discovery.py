"""SQL discovery, real usage, bounded previews and private personal reactions."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from threading import Barrier
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import IntegrityError, close_old_connections, connection, transaction
from django.test import RequestFactory
from .testing_helpers import NorwegianTestCase as TestCase, NorwegianTransactionTestCase as TransactionTestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from .catalog import catalog_context, catalog_queryset, copy_attribution
from .catalog_models import CatalogReaction
from .models import MapTemplate, Party, StartSetup
from .test_parties import fixture_setup


class CatalogDiscoveryTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("discovery-owner")
        self.other = get_user_model().objects.create_user("discovery-other")
        self.board, self.setup = fixture_setup(self.owner, region_count=3, nation_count=2)
        self.factory = RequestFactory()
        self.client.force_login(self.owner)

    def request(self, query=None, user=None):
        request = self.factory.get("/setups/", query or {})
        request.user = user or self.owner
        return request

    def publish(self):
        self.client.force_login(self.owner)
        self.client.post(reverse("map_share", args=[self.board.id]), {"shared": "yes"})
        self.client.post(reverse("setup_share", args=[self.setup.id]), {"shared": "yes", "confirm_map_share": "yes"})
        self.board.refresh_from_db()
        self.setup.refresh_from_db()

    def party(self, *, test=False, started=True, map_id=None, setup_id=None):
        return Party.objects.create(owner=self.owner, name="Et faktisk parti", map_name=self.board.name, setup_name=self.setup.name,
            map_snapshot={"id": str(map_id or self.board.id)}, setup_rules={"id": str(setup_id or self.setup.id)},
            registration_deadline=timezone.now() + timedelta(days=1), victory_sc=2, status="running" if started else "waiting",
            started_at=timezone.now() if started else None, is_test=test)

    def test_usage_counts_only_distinct_started_normal_parties_and_never_page_views(self):
        self.party()
        self.party()
        self.party(test=True)
        self.party(started=False)
        self.party(map_id="62bc82b8-7680-43c0-830a-732597c231e6", setup_id="428807e2-b0c8-43e2-a6b1-259d19b6553a")
        for kind in ("map", "setup"):
            for _ in range(2):
                context = catalog_context(self.request(), kind)
                item = next(row for row in context["catalog_items"] if row.pk == (self.board.pk if kind == "map" else self.setup.pk))
                self.assertEqual(item.catalog_usage, 2)
                self.assertEqual(context["catalog_popular"][0].catalog_usage, 2)
                self.assertEqual(item.catalog_likes, 0)

    def test_private_content_cannot_leak_through_popularity_search_or_creator_filter(self):
        self.party()
        for kind in ("map", "setup"):
            context = catalog_context(self.request({"q": "Editor", "creator": "discovery-owner"}, user=self.other), kind)
            self.assertEqual(context["catalog_total"], 0)
            self.assertEqual(context["catalog_popular"], [])

    def test_four_sections_have_bounded_sql_pages_and_no_invented_official_status(self):
        rules, geometry = deepcopy(self.board.map_data), deepcopy(self.board.geometry_data)
        for index in range(20):
            MapTemplate.objects.create(owner=self.owner, name=f"Mine {index:02}", map_data=rules, geometry_data=geometry)
            MapTemplate.objects.create(owner=self.other, name=f"Andre {index:02}", map_data=rules, geometry_data=geometry, is_shared=True)
        for index in range(9):
            MapTemplate.objects.create(owner=self.other, name=f"Offisiell {index:02}", map_data=rules, geometry_data=geometry, is_builtin=True)
        with patch("home.map_symbols.geometry_analysis", wraps=__import__("home.map_symbols", fromlist=["geometry_analysis"]).geometry_analysis) as geometry_calls:
            with CaptureQueriesContext(connection) as captured:
                context = catalog_context(self.request(), "map")
            self.assertEqual(geometry_calls.call_count, 18)
        self.assertEqual(context["catalog_total"], 50)
        self.assertEqual([row["count"] for row in context["catalog_sections"]], [9, 21, 0, 20])
        self.assertEqual([len(row["items"]) for row in context["catalog_sections"]], [6, 6, 0, 6])
        self.assertTrue(all(row["more_url"] for row in context["catalog_sections"] if row["count"] > 6))
        self.assertGreaterEqual(sum("LIMIT 6" in row["sql"].upper() for row in captured), 3)
        page = catalog_context(self.request({"page_mine": "2", "q": "Mine", "sort": "name"}), "map")
        mine = next(section for section in page["catalog_sections"] if section["key"] == "mine")
        self.assertEqual(mine["page"].number, 2)
        self.assertEqual(len(mine["items"]), 8)
        self.assertIn("q=Mine", mine["previous_url"])
        self.assertIn("sort=name", mine["previous_url"])

    def test_published_search_filters_and_sort_use_frozen_names_counts_and_times(self):
        self.publish()
        frozen_name = self.board.name
        self.board.name = "Unpublished private title"
        self.board.map_data["regions"].append({"id": "secret", "name": "Hidden", "terrain": "land"})
        self.board.save()
        request = self.request({"q": frozen_name, "creator": "discovery-owner", "min_regions": "3", "max_regions": "3", "sort": "regions_desc"}, user=self.other)
        context = catalog_context(request, "map")
        self.assertEqual(context["catalog_total"], 1)
        item = next(row for row in context["catalog_sections"] if row["key"] == "published")["items"][0]
        self.assertEqual(item.catalog_name, frozen_name)
        self.assertEqual(item.region_count, 3)
        self.assertEqual(item.catalog_updated_at, item.catalog_published_at)
        self.assertEqual(catalog_context(self.request({"q": "Unpublished"}, user=self.other), "map")["catalog_total"], 0)

    def test_player_filter_applies_only_to_setups_and_map_has_no_invented_player_count(self):
        context = catalog_context(self.request({"players": "2", "sort": "players_desc"}), "setup")
        self.assertEqual(context["catalog_total"], 1)
        self.assertEqual(context["catalog_items"][0].player_count, 2)
        self.assertEqual(catalog_context(self.request({"players": "3"}), "setup")["catalog_total"], 0)
        map_context = catalog_context(self.request({"players": "3", "sort": "players_desc"}), "map")
        self.assertEqual(map_context["catalog_total"], 1)
        self.assertFalse(hasattr(map_context["catalog_items"][0], "player_count"))
        self.assertNotIn("players_desc", {row["value"] for row in map_context["catalog_sort_options"]})

    def test_combined_favorites_status_search_and_reset_keep_selector_draft(self):
        CatalogReaction.objects.create(user=self.owner, kind="setup", target_id=self.setup.id, favorite=True)
        context = catalog_context(self.request({"q": "Oppsett", "status": "private", "favorite": "yes", "players": "2", "next": "/parties/drafts/keep/"}),
                                  "setup", selector={"field_name": "setup"}, section_scope={"map_template_id": self.board.id})
        self.assertEqual(context["catalog_total"], 1)
        self.assertTrue(context["catalog_favorite"])
        self.assertEqual(len(context["catalog_active_filters"]), 4)
        self.assertIn("next=", context["catalog_clear_url"])
        self.assertNotIn("players=", context["catalog_clear_url"])
        self.assertEqual(context["catalog_selector"], {"field_name": "setup"})

    def test_creator_attribution_contains_only_known_public_name(self):
        attribution = copy_attribution(self.board)
        self.assertEqual(attribution["creator"], "discovery-owner")
        self.assertEqual(attribution["source_id"], str(self.board.id))
        self.assertNotIn("email", attribution)
        self.board.attribution = {"creator": "Original creator", "source_id": "known-source"}
        self.assertEqual(copy_attribution(self.board), self.board.attribution)
        self.assertIsNot(copy_attribution(self.board), self.board.attribution)

    def test_public_detail_shows_frozen_preview_and_never_private_edits_or_email(self):
        self.owner.email = "never-public@example.test"
        self.owner.save()
        self.publish()
        self.board.name = "Secret private map name"
        self.board.map_data["regions"][0]["name"] = "Secret private region"
        self.board.save()
        self.setup.name = "Secret private setup name"
        self.setup.setup_data["nations"][0]["name"] = "Secret private nation"
        self.setup.save()
        self.client.force_login(self.other)
        for kind, target, secret in (("map", self.board, "Secret private map name"), ("setup", self.setup, "Secret private setup name")):
            response = self.client.get(reverse("catalog_detail", kwargs={"kind": kind, "target_id": target.id}))
            self.assertEqual(response.status_code, 200)
            self.assertNotContains(response, secret)
            self.assertNotContains(response, "never-public@example.test")
            self.assertIsNotNone(response.context["item"].catalog_preview)
        self.client.force_login(self.owner)
        self.client.post(reverse("map_share", args=[self.board.id]), {"shared": "no"})
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(reverse("catalog_detail", kwargs={"kind": "map", "target_id": self.board.id})).status_code, 404)


class CatalogReactionTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("reaction-owner")
        self.other = get_user_model().objects.create_user("reaction-other")
        self.board, self.setup = fixture_setup(self.owner, region_count=2, nation_count=2)
        self.client.force_login(self.owner)

    def react(self, *, action="like", enabled="yes", kind="map", target=None):
        return self.client.post(reverse("catalog_reaction", kwargs={"kind": kind, "target_id": target or self.board.id}),
            json.dumps({"action": action, "enabled": enabled}), content_type="application/json")

    def test_likes_and_favorites_are_separate_idempotent_desired_states(self):
        self.assertEqual(self.react().json(), {"liked": True, "favorite": False, "likes": 1})
        self.assertEqual(self.react().json()["likes"], 1)
        self.assertEqual(self.react(action="favorite").json(), {"liked": True, "favorite": True, "likes": 1})
        self.assertEqual(self.react(enabled="no").json(), {"liked": False, "favorite": True, "likes": 0})
        self.assertEqual(self.react(enabled="no").json()["likes"], 0)
        self.assertEqual(CatalogReaction.objects.count(), 1)

    def test_unique_constraint_and_public_likes_never_expose_favorite_count(self):
        self.react()
        with transaction.atomic(), self.assertRaises(IntegrityError):
            CatalogReaction.objects.create(user=self.owner, kind="map", target_id=self.board.id)
        self.client.post(reverse("map_share", args=[self.board.id]), {"shared": "yes"})
        self.client.force_login(self.other)
        result = self.react(action="favorite").json()
        self.assertEqual(result, {"liked": False, "favorite": True, "likes": 1})
        self.assertNotIn("favorites", result)

    def test_authentication_and_access_rechecked_before_every_write(self):
        self.client.logout()
        self.assertEqual(self.react().status_code, 302)
        self.assertEqual(CatalogReaction.objects.count(), 0)
        self.client.force_login(self.other)
        self.assertEqual(self.react().status_code, 404)
        self.assertEqual(CatalogReaction.objects.count(), 0)
        self.client.force_login(self.owner)
        self.client.post(reverse("map_share", args=[self.board.id]), {"shared": "yes"})
        self.client.force_login(self.other)
        self.assertEqual(self.react(action="favorite").status_code, 200)
        self.client.force_login(self.owner)
        self.client.post(reverse("map_share", args=[self.board.id]), {"shared": "no"})
        self.client.force_login(self.other)
        self.assertEqual(self.react().status_code, 404)
        request = RequestFactory().get("/", {"favorite": "yes"})
        request.user = self.other
        self.assertEqual(catalog_context(request, "map")["catalog_total"], 0)

    def test_reactions_do_not_touch_map_or_setup_revisions_timestamps_and_snapshots(self):
        before = deepcopy((self.board.map_data, self.board.geometry_data, self.board.updated_at,
                           self.setup.setup_data, self.setup.revision, self.setup.updated_at))
        self.react()
        self.react(kind="setup", target=self.setup.id, action="favorite")
        self.board.refresh_from_db()
        self.setup.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data, self.board.updated_at,
                          self.setup.setup_data, self.setup.revision, self.setup.updated_at), before)

    def test_invalid_toggle_and_kind_are_rejected_without_mutation(self):
        self.assertEqual(self.react(enabled="toggle").status_code, 400)
        self.assertEqual(self.react(kind="party").status_code, 404)
        self.assertEqual(CatalogReaction.objects.count(), 0)

    def test_busy_database_returns_understandable_retry_without_false_success(self):
        from django.db import OperationalError
        with patch("home.catalog_views.set_reaction", side_effect=OperationalError("database is locked")):
            response = self.react()
        self.assertEqual(response.status_code, 409)
        self.assertIn("ikke bekreftet", response.json()["error"])
        self.assertEqual(CatalogReaction.objects.count(), 0)


class CatalogReactionConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("concurrent-catalog-user")
        self.board, _ = fixture_setup(self.user, region_count=2, nation_count=2)

    def concurrent_actions(self, actions):
        barrier = Barrier(len(actions))
        def invoke(action):
            from .catalog_views import set_reaction
            close_old_connections()
            try:
                request = RequestFactory().post("/")
                request.user = get_user_model().objects.get(pk=self.user.pk)
                barrier.wait(timeout=5)
                return set_reaction(request, "map", self.board.id, action, True)
            finally:
                close_old_connections()
        with ThreadPoolExecutor(max_workers=len(actions)) as executor:
            return list(executor.map(invoke, actions))

    def test_simultaneous_duplicate_like_creates_one_row_and_one_like(self):
        results = self.concurrent_actions(["like", "like"])
        self.assertTrue(all(result["liked"] for result in results))
        self.assertEqual(CatalogReaction.objects.count(), 1)
        self.assertEqual(CatalogReaction.objects.filter(liked=True).count(), 1)

    def test_simultaneous_like_and_favorite_preserve_both_independent_fields(self):
        self.concurrent_actions(["like", "favorite"])
        reaction = CatalogReaction.objects.get()
        self.assertTrue(reaction.liked)
        self.assertTrue(reaction.favorite)
