"""Privacy, publication snapshots and non-destructive catalog actions."""
from copy import deepcopy
import json

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianTestCase as TestCase
from django.test import override_settings
from django.urls import reverse

from .map_snapshots import snapshot_map
from .models import MapTemplate, MapVersion, PartyDraft, StartSetup
from .test_parties import fixture_setup


class CatalogTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("catalog-owner")
        self.other = get_user_model().objects.create_user("catalog-other")
        self.board, self.setup = fixture_setup(self.owner, region_count=2, nation_count=2)
        self.client.force_login(self.owner)

    def publish_setup(self, **changes):
        data = {"shared": "yes", "confirm_map_share": "yes", "description": "To spillere på et låst kart"}
        data.update(changes)
        return self.client.post(reverse("setup_share", args=[self.setup.id]), data)

    def test_defaults_private_no_implicit_official_status_and_four_sections(self):
        self.assertFalse(self.board.is_shared or self.board.is_builtin or self.setup.is_shared or self.setup.is_builtin)
        for name in ("workshop", "setup_list"):
            response = self.client.get(reverse(name))
            for text in ("Offisielle", "Mine", "Publiserte"):
                self.assertContains(response, text)
            sections = {section["key"]: section for section in response.context["catalog_sections"]}
            self.assertEqual(sections["official"]["count"], 0)
            self.assertEqual(sections["published"]["count"], 0)
            self.assertEqual(sections["mine"]["count"], 1)
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(reverse("workshop") + "?tab=published"), self.board.name)
        response = self.client.get(reverse("setup_list") + "?tab=published")
        self.assertEqual(next(section for section in response.context["catalog_sections"] if section["key"] == "published")["count"], 0)

    def test_setup_publish_requires_explicit_map_confirmation(self):
        self.publish_setup(confirm_map_share="")
        self.setup.refresh_from_db()
        self.board.refresh_from_db()
        self.assertFalse(self.setup.is_shared)
        self.assertEqual(self.setup.published_data, {})
        self.assertFalse(self.board.is_shared)

    def test_setup_publication_freezes_map_and_data_without_publishing_source(self):
        source_before = deepcopy((self.board.map_data, self.board.geometry_data))
        self.assertEqual(self.publish_setup().status_code, 302)
        self.setup.refresh_from_db()
        frozen = deepcopy(self.setup.published_data)
        self.assertTrue(self.setup.is_shared)
        self.assertNotIn("source_image", frozen)
        self.setup.name = "Privat nytt utkast"
        self.setup.setup_data["nations"][0]["name"] = "Hemmelig nytt landnavn"
        self.setup.save()
        self.client.force_login(self.other)
        page = self.client.get(reverse("setup_list") + "?tab=published")
        self.assertContains(page, frozen["name"])
        self.assertNotContains(page, self.setup.name)
        self.assertNotContains(page, "Hemmelig nytt landnavn")
        self.assertEqual(self.client.get(reverse("setup_editor", args=[self.setup.id])).status_code, 404)
        maps_before = MapTemplate.objects.count()
        self.client.post(reverse("setup_copy", args=[self.setup.id]))
        copied = StartSetup.objects.get(owner=self.other)
        self.assertEqual(copied.setup_data, frozen["setup_data"])
        self.assertEqual(copied.map_geometry, frozen["map_geometry"])
        self.assertEqual(copied.map_rules, frozen["map_rules"])
        # An explicit setup copy no longer adds a map copy to the user's maps.
        self.assertEqual(MapTemplate.objects.count(), maps_before)
        self.assertFalse(MapTemplate.objects.filter(owner=self.other).exists())
        self.assertEqual(copied.map_template_id, self.board.id)
        self.assertFalse(copied.is_shared)
        self.board.refresh_from_db()
        self.assertFalse(self.board.is_shared)
        self.assertEqual((self.board.map_data, self.board.geometry_data), source_before)

    def test_unpublish_blocks_new_copies_but_preserves_existing_copy(self):
        self.publish_setup()
        self.client.force_login(self.other)
        self.client.post(reverse("setup_copy", args=[self.setup.id]))
        copied = StartSetup.objects.get(owner=self.other)
        before = deepcopy((copied.setup_data, copied.map_rules, copied.map_geometry))
        self.client.force_login(self.owner)
        self.publish_setup(shared="no")
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(reverse("setup_copy", args=[self.setup.id])).status_code, 404)
        copied.refresh_from_db()
        self.assertEqual((copied.setup_data, copied.map_rules, copied.map_geometry), before)

    def test_map_published_copy_uses_frozen_vectors_not_new_private_draft(self):
        self.client.post(reverse("map_share", args=[self.board.id]), {"shared": "yes", "description": "Delt vektorversjon"})
        self.board.refresh_from_db()
        frozen = deepcopy(self.board.published_data)
        self.board.name = "Hemmelig nytt kartnavn"
        self.board.map_data["regions"][0]["name"] = "Hemmelig ny region"
        self.board.save()
        self.client.force_login(self.other)
        listing = self.client.get(reverse("workshop") + "?tab=published")
        self.assertContains(listing, frozen["name"])
        self.assertNotContains(listing, self.board.name)
        self.client.post(reverse("map_copy", args=[self.board.id]))
        copied = MapTemplate.objects.get(owner=self.other)
        self.assertEqual(copied.map_data["regions"], frozen["map_data"]["regions"])
        self.assertEqual(copied.geometry_data, frozen["geometry_data"])
        self.assertFalse(copied.source_image)

    def test_protected_map_delete_archives_and_can_restore_private(self):
        before = deepcopy((self.setup.map_rules, self.setup.map_geometry, self.setup.setup_data))
        self.client.post(reverse("map_remove", args=[self.board.id]), {"action": "delete", "confirm": "yes"})
        self.board.refresh_from_db()
        self.setup.refresh_from_db()
        self.assertIsNotNone(self.board.archived_at)
        self.assertEqual((self.setup.map_rules, self.setup.map_geometry, self.setup.setup_data), before)
        self.assertNotContains(self.client.get(reverse("workshop")), self.board.name)
        self.assertContains(self.client.get(reverse("workshop") + "?tab=mine&status=archived"), self.board.name)
        self.assertEqual(self.client.get(reverse("map_editor", args=[self.board.id])).status_code, 403)
        self.client.post(reverse("map_restore", args=[self.board.id]))
        self.board.refresh_from_db()
        self.assertIsNone(self.board.archived_at)
        self.assertFalse(self.board.is_shared)

    def test_setup_referenced_by_draft_archives_without_breaking_reference(self):
        draft = PartyDraft.objects.create(owner=self.owner, map_template=self.board, setup=self.setup,
                                          settings_data={"name": "Behold mitt utkast"}, step=3)
        self.client.post(reverse("setup_remove", args=[self.setup.id]), {"action": "delete", "confirm": "yes"})
        self.setup.refresh_from_db()
        draft.refresh_from_db()
        self.assertIsNotNone(self.setup.archived_at)
        self.assertEqual(draft.setup_id, self.setup.id)
        self.assertEqual(draft.settings_data["name"], "Behold mitt utkast")
        self.assertEqual(self.client.get(reverse("setup_editor", args=[self.setup.id])).status_code, 404)
        self.client.post(reverse("setup_restore", args=[self.setup.id]))
        self.assertEqual(self.client.get(reverse("setup_editor", args=[self.setup.id])).status_code, 200)

    def test_unreferenced_setup_deletes_and_confirmation_is_required(self):
        url = reverse("setup_remove", args=[self.setup.id])
        self.client.post(url, {"action": "delete"})
        self.assertTrue(StartSetup.objects.filter(id=self.setup.id).exists())
        self.client.post(url, {"action": "delete", "confirm": "yes"})
        self.assertFalse(StartSetup.objects.filter(id=self.setup.id).exists())

    def test_other_user_cannot_edit_original_and_uses_published_setup_without_copy(self):
        self.publish_setup()
        self.client.force_login(self.other)
        for name, object_id in (("map_share", self.board.id), ("map_remove", self.board.id), ("map_restore", self.board.id),
             ("setup_share", self.setup.id), ("setup_remove", self.setup.id), ("setup_restore", self.setup.id)):
            with self.subTest(name=name):
                self.assertEqual(self.client.post(reverse(name, args=[object_id]), {"confirm": "yes", "shared": "yes"}).status_code, 404)
        original = deepcopy(self.setup.setup_data)
        setups_before, maps_before = StartSetup.objects.count(), MapTemplate.objects.count()
        self.assertEqual(self.client.post(reverse("setup_party", args=[self.setup.id])).status_code, 302)
        draft = PartyDraft.objects.get(owner=self.other)
        # The published setup is used directly: nothing is copied to the user.
        self.assertEqual(draft.setup_id, self.setup.pk)
        self.assertEqual((StartSetup.objects.count(), MapTemplate.objects.count()), (setups_before, maps_before))
        self.assertFalse(StartSetup.objects.filter(owner=self.other).exists())
        self.setup.refresh_from_db()
        self.assertEqual(self.setup.setup_data, original)
        self.assertEqual(self.setup.owner_id, self.owner.pk)

    def test_builtin_requires_copy_even_when_owned_by_current_user(self):
        self.board.is_builtin = self.setup.is_builtin = True
        self.board.save()
        self.setup.save()
        self.assertContains(self.client.get(reverse("workshop") + "?tab=builtin"), self.board.name)
        self.assertContains(self.client.get(reverse("setup_list") + "?tab=builtin"), self.setup.name)
        self.assertEqual(self.client.get(reverse("map_editor", args=[self.board.id])).status_code, 403)
        self.assertEqual(self.client.get(reverse("setup_editor", args=[self.setup.id])).status_code, 404)
        self.assertEqual(self.client.post(reverse("setup_copy", args=[self.setup.id])).status_code, 302)
        self.assertEqual(StartSetup.objects.filter(owner=self.owner, is_builtin=False).count(), 1)

    def test_search_status_and_player_filters_do_not_cross_section_ownership(self):
        self.publish_setup()
        self.assertContains(self.client.get(reverse("setup_list") + "?q=To+spillere&players=2"), self.setup.name)
        self.assertNotContains(self.client.get(reverse("setup_list") + "?players=3"), self.setup.name)
        self.assertNotContains(self.client.get(reverse("setup_list") + "?status=private"), self.setup.name)
        own_page = self.client.get(reverse("setup_list"))
        self.assertEqual(next(section for section in own_page.context["catalog_sections"] if section["key"] == "published")["count"], 0)
        self.client.force_login(self.other)
        other_page = self.client.get(reverse("setup_list") + "?creator=catalog-owner&players=2")
        self.assertContains(other_page, self.setup.name)
        self.assertEqual(next(section for section in other_page.context["catalog_sections"] if section["key"] == "mine")["count"], 0)

    def test_next_step_makes_resumable_draft_without_starting_party(self):
        self.assertEqual(self.client.post(reverse("setup_party", args=[self.setup.id])).status_code, 302)
        draft = PartyDraft.objects.get(owner=self.owner)
        self.assertEqual((draft.setup_id, draft.map_template_id, draft.step), (self.setup.id, self.board.id, 3))
        self.assertEqual(self.client.get(reverse("party_wizard", args=[draft.id])).status_code, 200)

    def test_archived_or_builtin_setup_cannot_be_saved_or_published(self):
        self.client.post(reverse("setup_remove", args=[self.setup.id]), {"action": "archive", "confirm": "yes"})
        response = self.client.post(reverse("setup_save", args=[self.setup.id]), json.dumps({"revision": 1,
            "name": "Skjult endring", "setup_data": self.setup.setup_data}), content_type="application/json")
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.publish_setup().status_code, 404)

    @override_settings(DEBUG=False)
    def test_production_loopback_does_not_grant_legacy_map_access(self):
        from .views import test_map_data
        legacy = MapTemplate.objects.create(name="Privat eldre kart", map_data=test_map_data("legacy-production"))
        self.client.logout()
        response = self.client.get(reverse("workshop"), REMOTE_ADDR="127.0.0.1")
        self.assertEqual(response.status_code, 302)
        self.assertNotIn(legacy.name, response.content.decode())
        self.assertEqual(self.client.get(reverse("map_editor", args=[legacy.id]), REMOTE_ADDR="127.0.0.1").status_code, 302)
        self.assertEqual(self.client.post(reverse("map_create"), {"name": "Uautorisert"}, REMOTE_ADDR="127.0.0.1").status_code, 302)
        self.assertFalse(MapTemplate.objects.filter(name="Uautorisert").exists())

    def test_published_approved_map_snapshot_hides_new_private_version_in_setup_creation(self):
        from .map_completion import complete_map
        self.board, _, _, _ = complete_map(self.board.id, self.board.map_data["version"])
        self.client.post(reverse("map_share", args=[self.board.id]), {"shared": "yes"})
        self.board.refresh_from_db()
        frozen = deepcopy(self.board.published_data)
        self.board.name = "Upublisert kartnavn"
        self.board.map_data["version"] += 1
        self.board.map_data["regions"][0]["name"] = "Upublisert regionsnavn"
        self.board.save()
        self.client.force_login(self.other)
        response = self.client.get(reverse("setup_create") + "?map=" + str(self.board.id))
        self.assertContains(response, frozen["name"])
        self.assertNotContains(response, "Upublisert kartnavn")
        self.assertNotContains(response, "Upublisert regionsnavn")
        result = self.client.post(reverse("setup_create"), {"map_id": str(self.board.id),
            "map_version": frozen["map_data"]["version"], "name": "Eget oppsett fra publisert kart"})
        self.assertEqual(result.status_code, 302, result.content)
        copied = StartSetup.objects.get(owner=self.other)
        self.assertEqual(copied.map_rules["regions"], self.setup.map_rules["regions"])
        self.assertEqual(copied.map_rules, frozen["map_rules"])
        # The setup references the published map directly; no private map copy.
        self.assertEqual(copied.map_template_id, self.board.id)
        self.assertFalse(MapTemplate.objects.filter(owner=self.other).exists())
        self.assertNotIn("Upublisert regionsnavn", str(copied.map_rules))
        self.assertEqual(copied.attribution.get("source_id"), str(self.board.id))

    def test_published_setup_unpublish_and_delete_preserve_party_frozen_snapshots(self):
        from unittest.mock import patch
        from .party_service import open_registration
        from .test_parties import fixture_draft
        draft = fixture_draft(self.owner, self.board, self.setup)
        with patch("home.engine_runtime.initialize_position", return_value={}):
            party = open_registration(draft.id, self.owner)
        before = deepcopy((party.map_snapshot, party.geometry_snapshot, party.setup_snapshot, party.setup_rules))
        self.publish_setup()
        self.publish_setup(shared="no")
        self.client.post(reverse("setup_remove", args=[self.setup.id]), {"action": "delete", "confirm": "yes"})
        self.client.post(reverse("map_remove", args=[self.board.id]), {"action": "delete", "confirm": "yes"})
        party.refresh_from_db()
        self.assertEqual((party.map_snapshot, party.geometry_snapshot, party.setup_snapshot, party.setup_rules), before)
        self.setup.refresh_from_db()
        self.assertIsNotNone(self.setup.archived_at)

    @override_settings(DEBUG=False)
    def test_reaction_row_lock_has_no_nullable_owner_join_and_preserves_access(self):
        from unittest.mock import patch
        from django.db.models import QuerySet
        from .catalog_models import CatalogReaction
        self.publish_setup()
        MapTemplate.objects.filter(pk=self.board.pk).update(owner=None, is_shared=True)
        self.client.force_login(self.other)
        locked = []
        original = QuerySet.select_for_update

        def inspect_lock(query, *args, **kwargs):
            if query.model in {MapTemplate, StartSetup}:
                # SQLite ignores FOR UPDATE, so assert the queryset contract
                # which prevents PostgreSQL's nullable-side lock failure.
                locked.append(query.model)
                self.assertFalse(query.query.select_related)
                self.assertNotIn('JOIN "auth_user"', str(query.query))
            return original(query, *args, **kwargs)

        with patch.object(QuerySet, "select_for_update", inspect_lock):
            for kind, item in (("map", self.board), ("setup", self.setup)):
                for action in ("like", "favorite"):
                    response = self.client.post(reverse("catalog_reaction", args=[kind, item.pk]),
                        json.dumps({"action": action, "enabled": "yes"}), content_type="application/json")
                    self.assertEqual(response.status_code, 200)
                reaction = CatalogReaction.objects.get(user=self.other, kind=kind, target_id=item.pk)
                self.assertTrue(reaction.liked and reaction.favorite)
        self.assertEqual(locked, [MapTemplate, MapTemplate, StartSetup, StartSetup])
        MapTemplate.objects.filter(pk=self.board.pk).update(is_shared=False)
        response = self.client.post(reverse("catalog_reaction", args=["map", self.board.pk]),
            json.dumps({"action": "like", "enabled": "no"}), content_type="application/json")
        self.assertEqual(response.status_code, 404)
        self.assertTrue(CatalogReaction.objects.get(user=self.other, kind="map", target_id=self.board.pk).liked)
