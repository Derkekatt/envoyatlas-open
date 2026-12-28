"""Official catalogue status keeps public snapshots and private drafts apart."""
from copy import deepcopy
import time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import signing
from django.test import Client, RequestFactory
from django.urls import reverse

from .catalog_official import accessible_official_item
from .models import MapTemplate, PartyDraft, StartSetup
from .moderation_models import ModerationAction
from .test_parties import fixture_setup
from .testing_helpers import NorwegianTestCase, VerifiedAdminClient


class OfficialCatalogTests(NorwegianTestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model()
        self.admin = users.objects.create_superuser("catalog-curator", "curator@example.invalid", "isolated-fixture-password")
        self.other = users.objects.create_user("catalog-creator")
        self.board, self.setup = fixture_setup(self.admin, region_count=4, nation_count=2)
        self.client.force_login(self.admin)

    def url(self, item, kind="map"):
        return reverse("catalog_official", kwargs={"kind": kind, "target_id": item.pk})

    def confirm(self, item, kind="map", *, client=None, **changes):
        client = client or self.client
        page = client.get(self.url(item, kind))
        self.assertEqual(page.status_code, 200)
        data = {"official": "yes" if page.context["official_enabled"] else "no", "confirm": "yes",
                "confirm_publication": "yes", "revision": page.context["official_revision"]}
        data.update(changes)
        return client.post(self.url(item, kind), data)

    def publish(self, item, kind):
        response = self.client.post(reverse("map_share" if kind == "map" else "setup_share", args=[item.pk]),
                                    {"shared": "yes", "confirm_map_share": "yes"})
        self.assertEqual(response.status_code, 302)
        item.refresh_from_db()

    def test_get_confirmation_has_no_side_effects_and_private_publication_is_explicit(self):
        before = deepcopy((self.board.map_data, self.board.geometry_data, self.board.editor_state))
        page = self.client.get(self.url(self.board))
        self.assertContains(page, "Privat innhold")
        self.assertContains(page, 'name="confirm_publication"')
        self.board.refresh_from_db()
        self.assertFalse(self.board.is_builtin or self.board.is_shared)
        self.assertEqual(self.board.published_data, {})
        self.assertEqual((self.board.map_data, self.board.geometry_data, self.board.editor_state), before)
        self.assertEqual(self.confirm(self.board, confirm_publication="").status_code, 409)
        self.assertEqual(self.confirm(self.board, confirm="").status_code, 409)
        self.board.refresh_from_db()
        self.assertFalse(self.board.is_shared)

    def test_private_map_uses_approved_version_and_preserves_data_ids_and_references(self):
        from .map_completion import complete_map
        self.board, _, _, _ = complete_map(self.board.pk, self.board.map_data["version"])
        approved = self.board.approved_versions.first()
        self.assertIsNotNone(approved)
        approved_before = deepcopy((approved.map_data, approved.map_rules, approved.geometry_data))
        self.board.name = "Private draft after approval"
        self.board.map_data["version"] = 53
        self.board.map_data["regions"][0]["name"] = "Private new region name"
        self.board.source_image = "map_sources/private-original.png"
        self.board.save()
        draft = PartyDraft.objects.create(owner=self.admin, map_template=self.board, setup=self.setup)
        before = deepcopy((self.board.map_data, self.board.geometry_data, self.setup.map_rules, self.setup.setup_data))
        self.assertEqual(self.confirm(self.board).status_code, 302)
        self.board.refresh_from_db()
        self.setup.refresh_from_db()
        approved.refresh_from_db()
        draft.refresh_from_db()
        self.assertTrue(self.board.is_builtin and self.board.is_shared)
        self.assertEqual(self.board.owner_id, self.admin.pk)
        self.assertEqual(self.board.published_data["map_data"], approved_before[0])
        self.assertEqual(self.board.published_data["map_rules"], approved_before[1])
        self.assertNotIn("source_image", self.board.published_data)
        self.assertEqual(self.board.source_image.name, "map_sources/private-original.png")
        self.assertEqual((self.board.map_data, self.board.geometry_data, self.setup.map_rules, self.setup.setup_data), before)
        self.assertEqual((approved.map_data, approved.map_rules, approved.geometry_data), approved_before)
        self.assertEqual(draft.map_template_id, self.board.pk)
        self.assertEqual(draft.setup_id, self.setup.pk)
        self.assertEqual(self.board.approved_versions.count(), 1)

    def test_public_map_promote_demote_keeps_older_publication_and_newer_private_draft(self):
        self.publish(self.board, "map")
        public = deepcopy(self.board.published_data)
        self.board.name = "Never publish this private draft"
        self.board.map_data["version"] = 53
        self.board.map_data["regions"][0]["name"] = "Secret newer name"
        self.board.save()
        private = deepcopy((self.board.name, self.board.map_data, self.board.geometry_data))
        page = self.client.get(self.url(self.board))
        self.assertContains(page, public["name"])
        self.assertNotContains(page, self.board.name)
        self.assertEqual(self.confirm(self.board).status_code, 302)
        self.board.refresh_from_db()
        self.assertEqual(self.board.published_data, public)
        self.assertEqual(self.confirm(self.board).status_code, 302)
        self.board.refresh_from_db()
        self.assertFalse(self.board.is_builtin)
        self.assertTrue(self.board.is_shared)
        self.assertEqual(self.board.published_data, public)
        self.assertEqual((self.board.name, self.board.map_data, self.board.geometry_data), private)

    def test_public_setup_keeps_revision_two_while_private_revision_three_is_unchanged(self):
        self.setup.revision = 2
        self.setup.save()
        self.publish(self.setup, "setup")
        public = deepcopy(self.setup.published_data)
        self.setup.revision = 3
        self.setup.name = "Private revision three"
        self.setup.setup_data["nations"][0]["name"] = "Private new power name"
        self.setup.save()
        private = deepcopy((self.setup.name, self.setup.revision, self.setup.setup_data, self.setup.map_rules))
        self.assertEqual(self.confirm(self.setup, "setup").status_code, 302)
        self.setup.refresh_from_db()
        self.assertTrue(self.setup.is_builtin)
        self.assertEqual(self.setup.published_data, public)
        self.assertEqual(self.confirm(self.setup, "setup").status_code, 302)
        self.setup.refresh_from_db()
        self.assertFalse(self.setup.is_builtin)
        self.assertTrue(self.setup.is_shared)
        self.assertEqual(self.setup.published_data, public)
        self.assertEqual((self.setup.name, self.setup.revision, self.setup.setup_data, self.setup.map_rules), private)

    def test_official_map_owner_copies_and_creates_setup_from_public_fifty_not_private_fifty_three(self):
        from .map_completion import complete_map
        self.board.map_data["version"] = 50
        self.board.save()
        self.board, _, _, _ = complete_map(self.board.pk, 50)
        self.publish(self.board, "map")
        public = deepcopy(self.board.published_data)
        self.board.map_data["version"] = 53
        self.board.name = "Private map version 53"
        self.board.map_data["regions"][0]["name"] = "Private region version 53"
        self.board.source_image = "map_sources/private-original.png"
        self.board.save()
        self.board, _, _, _ = complete_map(self.board.pk, 53)
        private = deepcopy((self.board.map_data, self.board.geometry_data))
        self.assertEqual(self.confirm(self.board).status_code, 302)
        page = self.client.get(reverse("setup_create") + "?map=" + str(self.board.pk))
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page.context["selected_version"], "50")
        self.assertEqual(page.context["selected_board"].map_data, public["map_data"])
        self.assertNotContains(page, "data-catalog-official")
        self.assertNotContains(page, "Private region version 53")
        result = self.client.post(reverse("setup_create"), {"map_id": str(self.board.pk),
                                  "name": "From official public fifty", "action": "create"})
        self.assertEqual(result.status_code, 302)
        setup = StartSetup.objects.get(name="From official public fifty")
        self.assertEqual(setup.map_rules, public["map_rules"])
        self.assertEqual(setup.map_rules["version"], 50)
        self.assertEqual(self.client.post(reverse("map_copy", args=[self.board.pk])).status_code, 302)
        copied = MapTemplate.objects.exclude(pk=self.board.pk).get(owner=self.admin)
        self.assertEqual(copied.map_data["regions"], public["map_data"]["regions"])
        self.assertEqual(copied.geometry_data, public["geometry_data"])
        self.assertFalse(copied.source_image)
        self.assertEqual(copied.approved_versions.get().map_rules["regions"], public["map_rules"]["regions"])
        for language, message in (("nb", "Offisielle kart er skrivebeskyttet."),
                                  ("en-gb", "Official maps are read-only.")):
            self.client.cookies["envoyatlas_language"] = language
            self.assertContains(self.client.get(reverse("map_editor", args=[self.board.pk])), message, status_code=403)
        self.client.cookies["envoyatlas_language"] = "nb"
        self.assertEqual(self.client.get(reverse("map_connections", args=[self.board.pk])).status_code, 403)
        self.assertEqual(self.client.get(reverse("godip_export", args=[self.board.pk])).status_code, 403)
        detail = self.client.get(reverse("catalog_detail", kwargs={"kind": "map", "target_id": self.board.pk}))
        self.assertContains(detail, public["name"])
        self.assertNotContains(detail, "Private region version 53")
        self.board.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data), private)
        self.assertEqual(self.board.published_data, public)

    def test_private_setup_is_validated_and_publishes_only_its_locked_map(self):
        self.setup.setup_data["nations"] = []
        self.setup.save()
        self.assertEqual(self.confirm(self.setup, "setup").status_code, 409)
        self.setup.refresh_from_db()
        self.assertFalse(self.setup.is_builtin or self.setup.is_shared)
        _, valid = fixture_setup(self.admin, region_count=4, nation_count=2)
        before = deepcopy((valid.map_rules, valid.map_geometry, valid.setup_data))
        self.assertEqual(self.confirm(valid, "setup").status_code, 302)
        valid.refresh_from_db()
        valid.map_template.refresh_from_db()
        self.assertTrue(valid.is_builtin and valid.is_shared)
        self.assertFalse(valid.map_template.is_shared or valid.map_template.is_builtin)
        self.assertEqual((valid.map_rules, valid.map_geometry, valid.setup_data), before)
        self.assertEqual(valid.published_data["map_rules"], before[0])

    def test_admin_can_promote_other_published_work_but_cannot_access_private_work(self):
        self.publish(self.board, "map")
        self.board.owner = self.other
        self.board.save()
        self.assertEqual(self.confirm(self.board).status_code, 302)
        self.board.refresh_from_db()
        self.assertEqual(self.board.owner_id, self.other.pk)
        other_board, other_setup = fixture_setup(self.other, region_count=4, nation_count=2)
        for item, kind in ((other_board, "map"), (other_setup, "setup")):
            self.assertEqual(self.client.get(self.url(item, kind)).status_code, 404)
            self.assertEqual(self.client.post(self.url(item, kind), {"confirm": "yes"}).status_code, 404)

    def test_regular_staff_anonymous_and_inactive_accounts_cannot_curate(self):
        for user in (self.other, get_user_model().objects.create_user("catalog-staff", is_staff=True)):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url(self.board)).status_code, 403)
            self.assertEqual(self.client.post(self.url(self.board), {"confirm": "yes"}).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.url(self.board)).status_code, 302)
        request = RequestFactory().get(self.url(self.board))
        self.admin.is_active = False
        request.user = self.admin
        with self.assertRaises(PermissionError):
            accessible_official_item(request, "map", self.board.pk)

    def test_normal_second_factor_middleware_is_not_bypassed(self):
        client = Client(HTTP_ACCEPT_LANGUAGE="nb")
        client.force_login(self.admin)
        response = client.get(self.url(self.board))
        self.assertRedirects(response, reverse("account_email_two_factor_verify"), fetch_redirect_response=False)
        self.board.refresh_from_db()
        self.assertFalse(self.board.is_builtin)

    def test_csrf_and_unsupported_methods_are_rejected(self):
        client = VerifiedAdminClient(enforce_csrf_checks=True)
        client.force_login(self.admin)
        page = client.get(self.url(self.board))
        self.assertEqual(page.status_code, 200)
        data = {"official": "yes", "confirm": "yes", "confirm_publication": "yes",
                "revision": page.context["official_revision"]}
        self.assertEqual(client.post(self.url(self.board), data).status_code, 403)
        self.assertEqual(self.client.put(self.url(self.board)).status_code, 405)
        self.board.refresh_from_db()
        self.assertFalse(self.board.is_builtin or self.board.is_shared)

    def test_stale_tampered_or_expired_confirmation_cannot_publish(self):
        page = self.client.get(self.url(self.board))
        token = page.context["official_revision"]
        self.board.description = "Changed after opening confirmation"
        self.board.save()
        data = {"official": "yes", "confirm": "yes", "confirm_publication": "yes", "revision": token}
        self.assertEqual(self.client.post(self.url(self.board), data).status_code, 409)
        data["revision"] = "not-a-valid-signature"
        self.assertEqual(self.client.post(self.url(self.board), data).status_code, 409)
        with patch("django.core.signing.TimestampSigner.timestamp", return_value=signing.b62_encode(int(time.time()) - 601)):
            page = self.client.get(self.url(self.board))
        data["revision"] = page.context["official_revision"]
        self.assertEqual(self.client.post(self.url(self.board), data).status_code, 409)
        self.board.refresh_from_db()
        self.assertFalse(self.board.is_builtin or self.board.is_shared)

    def test_quarantine_and_archival_remain_effective(self):
        ModerationAction.objects.create(actor=self.admin, kind="quarantine", target_kind="map",
            target_id=self.board.pk, reason="Fixture moderation")
        response = self.confirm(self.board)
        self.assertEqual(response.status_code, 409)
        self.assertContains(response, "karantene", status_code=409)
        self.board.refresh_from_db()
        self.assertFalse(self.board.is_builtin or self.board.is_shared)
        from django.utils import timezone
        self.board.archived_at = timezone.now()
        self.board.save()
        self.assertEqual(self.client.get(self.url(self.board)).status_code, 404)

    def test_normal_catalogue_shows_admin_action_and_official_category_in_both_languages(self):
        self.publish(self.board, "map")
        self.publish(self.setup, "setup")
        for language, label in (("nb", "Gjør offisielt"), ("en-gb", "Make official")):
            self.client.cookies["envoyatlas_language"] = language
            for name in ("workshop", "setup_list"):
                self.assertContains(self.client.get(reverse(name)), label)
            self.assertContains(self.client.get(self.url(self.board)), label)
        self.assertEqual(self.confirm(self.board).status_code, 302)
        listing = self.client.get(reverse("workshop") + "?category=official")
        ids = {item.pk for section in listing.context["catalog_sections"] for item in section["items"]}
        self.assertIn(self.board.pk, ids)
        self.client.force_login(self.other)
        self.assertNotContains(self.client.get(reverse("workshop")), "data-catalog-official")
        self.assertNotContains(self.client.get(reverse("setup_list")), "data-catalog-official")
