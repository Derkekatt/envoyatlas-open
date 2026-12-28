from copy import deepcopy
import tempfile

import cv2
import numpy as np

from django.contrib.auth import get_user_model
from django.test import override_settings
from .testing_helpers import NorwegianTestCase as TestCase
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from .models import MapTemplate, MapImportDraft, PartyDraft
from .views import test_map_data


class OwnedMapTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("kart-eier")
        self.other = get_user_model().objects.create_user("kart-gjest")
        self.board = MapTemplate.objects.create(name="Privat", owner=self.owner, map_data=test_map_data("private"))
        self.legacy = MapTemplate.objects.create(name="Eldre lokalt", map_data=test_map_data("legacy"))

    def test_private_editor_and_all_mutation_routes_are_owner_only(self):
        self.client.force_login(self.other)
        for name in ("map_editor", "wizard_save", "map_connections", "godip_export", "geometry_preview", "image_import_preview"):
            with self.subTest(name=name):
                response = self.client.post(reverse(name, kwargs={"map_id": self.board.id}))
                self.assertEqual(response.status_code, 403)

    def test_legacy_maps_stay_local_and_are_not_shared_by_migration(self):
        self.client.force_login(self.other)
        response = self.client.get(reverse("workshop"), REMOTE_ADDR="192.0.2.10")
        self.assertNotContains(response, "Eldre lokalt")
        self.assertEqual(self.client.get(reverse("map_editor", kwargs={"map_id": self.legacy.id}), REMOTE_ADDR="192.0.2.10").status_code, 403)
        self.legacy.refresh_from_db()
        self.assertIsNone(self.legacy.owner_id)
        self.assertFalse(self.legacy.is_shared)

    def test_opt_in_share_allows_copy_without_editing_the_original(self):
        self.client.force_login(self.owner)
        self.client.post(reverse("map_share", kwargs={"map_id": self.board.id}), {"shared": "yes"})
        before = deepcopy(self.board.map_data)
        self.client.force_login(self.other)
        response = self.client.post(reverse("map_copy", kwargs={"map_id": self.board.id}))
        self.assertEqual(response.status_code, 302)
        copied = MapTemplate.objects.get(owner=self.other)
        self.assertFalse(copied.is_shared)
        self.assertNotEqual(copied.id, self.board.id)
        self.assertEqual(copied.map_data["id"], str(copied.id))
        self.assertEqual(self.client.post(reverse("map_share", kwargs={"map_id": self.board.id}), {"shared": "no"}).status_code, 404)
        self.assertEqual(self.client.get(reverse("map_editor", kwargs={"map_id": self.board.id})).status_code, 403)
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data, before)

    def test_authenticated_new_map_is_private_owned(self):
        self.client.force_login(self.owner)
        self.client.post(reverse("map_create"), {"name": "Mitt nye kart"})
        board = MapTemplate.objects.get(name="Mitt nye kart")
        self.assertEqual(board.owner, self.owner)
        self.assertFalse(board.is_shared)

    def test_import_in_original_keeps_copied_maps_original_helper_image(self):
        with tempfile.TemporaryDirectory(prefix="diplomacy-copy-source-") as media, override_settings(MEDIA_ROOT=media):
            self.client.force_login(self.owner)
            pixels = np.full((100, 100), 255, dtype=np.uint8)
            original = cv2.imencode(".png", pixels)[1].tobytes()
            self.board.source_image.save("original.png", ContentFile(original), save=True)
            self.client.post(reverse("map_copy", kwargs={"map_id": self.board.id}))
            copy = MapTemplate.objects.get(name="Privat – kopi")
            original_name = copy.source_image.name
            cv2.line(pixels, (50, 0), (50, 99), 0, 2)
            upload = SimpleUploadedFile("replacement.png", cv2.imencode(".png", pixels)[1].tobytes(), content_type="image/png")
            response = self.client.post(reverse("image_import_preview", kwargs={"map_id": self.board.id}),
                {"image": upload, "line_threshold": "90", "minimum_area": "10", "detail_tolerance": "0"})
            self.assertEqual(response.status_code, 302, response.content)
            draft = MapImportDraft.objects.get(map_template=self.board)
            response = self.client.post(reverse("accept_image_import", kwargs={"map_id": self.board.id, "draft_id": draft.id}), {"confirm_replace": "on"})
            self.assertEqual(response.status_code, 302, response.content)
            copy.refresh_from_db()
            self.assertEqual(copy.source_image.name, original_name)
            with copy.source_image.open("rb") as source:
                self.assertEqual(source.read(), original)

    def test_new_map_returns_to_owned_party_draft_without_losing_it(self):
        self.client.force_login(self.owner)
        draft = PartyDraft.objects.create(owner=self.owner, settings_data={"name": "Mitt utkast"})
        target = reverse("party_wizard", kwargs={"draft_id": draft.id})
        response = self.client.post(reverse("map_create"), {"name": "Kart til utkast", "return_to": target})
        board = MapTemplate.objects.get(name="Kart til utkast")
        self.assertEqual(board.editor_state["party_draft"], str(draft.id))
        self.assertContains(self.client.get(response.url), "Tilbake til partiutkast")
        draft.refresh_from_db()
        self.assertEqual(draft.settings_data["name"], "Mitt utkast")
        self.assertEqual(self.client.get(response.url + "?party_draft=not-a-uuid").status_code, 200)
