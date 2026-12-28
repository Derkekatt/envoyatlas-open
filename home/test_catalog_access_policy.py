"""Discovery requires sign-in; private media and public game viewing stay scoped."""
from base64 import b64decode
from copy import deepcopy
from datetime import timedelta
from tempfile import TemporaryDirectory
from urllib.parse import parse_qs, urlsplit
import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.files.base import ContentFile
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone

from .catalog import available_setups, catalog_queryset
from .info_models import HelpVideo
from .map_access import available_maps, can_read_map, published_map_view
from .models import MapImportDraft, MapTemplate, Party
from .test_parties import fixture_setup
from .testing_helpers import NorwegianTestCase as TestCase


class CatalogAccessPolicyTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user("content-owner")
        cls.other = get_user_model().objects.create_user("content-member")
        cls.board, cls.setup = fixture_setup(cls.owner, region_count=2, nation_count=2)
        cls.board.name = "Published map sentinel"
        cls.board.is_shared = True
        cls.board.published_data = {"name": cls.board.name, "description": "Published description",
            "map_data": deepcopy(cls.board.map_data), "geometry_data": deepcopy(cls.board.geometry_data)}
        cls.board.save()
        cls.setup.is_shared = True
        cls.setup.published_data = {"name": "Published setup sentinel", "map_name": cls.board.name,
            "map_rules": deepcopy(cls.setup.map_rules), "map_geometry": deepcopy(cls.setup.map_geometry),
            "setup_data": deepcopy(cls.setup.setup_data), "revision": 1}
        cls.setup.save()
        cls.official_board, cls.official_setup = fixture_setup(cls.owner, region_count=2, nation_count=2)
        for obj in (cls.official_board, cls.official_setup):
            obj.is_builtin = True
            obj.save()
        cls.private_board, cls.private_setup = fixture_setup(cls.owner, region_count=2, nation_count=2)
        cls.legacy = MapTemplate.objects.create(name="Ownerless local sentinel")

    def request(self, user, path="/", **kwargs):
        request = RequestFactory().get(path, **kwargs)
        request.user = user
        return request

    @override_settings(DEBUG=True)
    def test_anonymous_helpers_exclude_public_official_private_and_local_content_without_queries(self):
        request = self.request(AnonymousUser(), REMOTE_ADDR="127.0.0.1")
        with self.assertNumQueries(0):
            self.assertEqual(list(available_maps(request)), [])
            self.assertEqual(list(available_setups(request.user)), [])
            for board in (self.board, self.official_board, self.private_board, self.legacy):
                self.assertFalse(can_read_map(request, board))
            for kind in ("map", "setup"):
                for query in ("", "?status=archived", "?status=published", "?category=official", "?q=sentinel"):
                    checked = self.request(AnonymousUser(), "/" + query)
                    self.assertEqual(list(catalog_queryset(checked, kind)), [])

    @override_settings(DEBUG=False)
    def test_logged_in_members_keep_public_official_visibility_and_owner_privacy(self):
        request = self.request(self.other)
        expected_maps = {self.board.pk, self.official_board.pk}
        expected_setups = {self.setup.pk, self.official_setup.pk}
        self.assertEqual(set(available_maps(request).values_list("pk", flat=True)), expected_maps)
        self.assertEqual(set(available_setups(self.other).values_list("pk", flat=True)), expected_setups)
        for kind, expected in (("map", expected_maps), ("setup", expected_setups)):
            self.assertEqual(set(catalog_queryset(request, kind).values_list("pk", flat=True)), expected)
        self.assertTrue(can_read_map(request, self.board))
        self.assertTrue(can_read_map(request, self.official_board))
        self.assertFalse(can_read_map(request, self.private_board))
        owner_request = self.request(self.owner)
        self.assertTrue(can_read_map(owner_request, self.private_board))
        self.assertIn(self.private_board.pk, available_maps(owner_request).values_list("pk", flat=True))
        self.assertIn(self.private_setup.pk, available_setups(self.owner).values_list("pk", flat=True))

    def test_signed_in_public_view_still_uses_frozen_snapshot_and_hides_private_draft(self):
        self.board.name = "Unpublished private map edit"
        self.board.map_data["regions"][0]["name"] = "Unpublished private region edit"
        self.board.save()
        public = published_map_view(self.request(self.other), self.board)
        self.assertEqual(public.name, "Published map sentinel")
        self.assertNotEqual(public.map_data["regions"][0]["name"], "Unpublished private region edit")
        self.assertTrue(public._catalog_publication)
        self.board.refresh_from_db()
        self.assertEqual(self.board.name, "Unpublished private map edit")

    def test_all_existing_editor_and_setup_data_routes_gate_anonymous_requests_before_reading_content(self):
        map_id = self.board.pk
        draft_id = uuid.uuid4()
        routes = [reverse(name, kwargs={"map_id": map_id}) for name in
            ("map_editor", "map_validation", "map_connections", "godip_export", "wizard_save",
             "geometry_preview", "image_import_preview")]
        routes += [reverse(name, kwargs={"map_id": map_id, "draft_id": draft_id}) for name in
            ("geometry_review", "geometry_update", "geometry_accept", "geometry_cancel",
             "image_import_review", "image_import_reanalyze", "accept_image_import", "cancel_image_import")]
        routes += [reverse(name, args=[self.setup.pk]) for name in ("setup_editor", "setup_export", "setup_save", "setup_5d", "setup_5d_download",
                                                                 "setup_diplomacygm", "setup_diplomacygm_download")]
        for url in routes:
            for method in ("get", "post"):
                with self.subTest(url=url, method=method):
                    response = getattr(self.client, method)(url, HTTP_ACCEPT="application/json")
                    self.assertEqual(response.status_code, 302)
                    self.assertEqual(urlsplit(response.url).path, reverse("login"))
                    self.assertTrue(parse_qs(urlsplit(response.url).query).get("next"))
                    self.assertNotContains(response, "Published map sentinel", status_code=302)
                    self.assertNotContains(response, "Published setup sentinel", status_code=302)
                    self.assertNotContains(response, "stable-region", status_code=302)

    def test_published_map_originals_and_import_images_remain_private_even_with_known_paths(self):
        raw = b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+ip1sAAAAASUVORK5CYII=")
        with TemporaryDirectory() as media, override_settings(MEDIA_ROOT=media):
            self.board.source_image.save("original.png", ContentFile(raw))
            draft = MapImportDraft(map_template=self.board)
            draft.source_image.save("import.png", ContentFile(raw))
            urls = ["/media/" + self.board.source_image.name, "/media/" + draft.source_image.name]
            for url in urls:
                for method in ("get", "head"):
                    with self.subTest(url=url, method=method):
                        self.assertEqual(getattr(self.client, method)(url).status_code, 404)
            self.client.force_login(self.other)
            for url in urls:
                self.assertEqual(self.client.get(url).status_code, 404)
            self.client.force_login(self.owner)
            for url in urls:
                response = self.client.get(url)
                self.assertEqual(response.status_code, 200)
                self.assertEqual(b"".join(response.streaming_content), raw)

    def test_public_spectator_snapshots_and_instruction_videos_do_not_depend_on_catalog_access(self):
        party = Party.objects.create(owner=self.owner, name="Public spectator sentinel", map_name=self.board.name,
            setup_name=self.setup.name, map_snapshot=self.setup.map_rules, geometry_snapshot=self.setup.map_geometry,
            setup_snapshot=self.setup.setup_data, setup_rules={}, public_spectators=True, access="open", status="running",
            registration_deadline=timezone.now() + timedelta(days=1), victory_sc=2,
            position_data={"phase": {"year": 1901, "season": "Spring", "type": "Movement"}, "units": {}, "supply_centers": {}})
        HelpVideo.objects.create(title="Public guide sentinel", external_url="https://youtu.be/aB3dE5gH7_-", published=True)
        self.assertContains(self.client.get(reverse("info_videos")), "Public guide sentinel")
        self.assertEqual(self.client.get(reverse("spectator_data", args=[party.pk])).status_code, 200)
        self.assertContains(self.client.get(reverse("spectator_detail", args=[party.pk])), "Public spectator sentinel")
        self.assertContains(self.client.get(reverse("spectator_list")), "Public spectator sentinel")
