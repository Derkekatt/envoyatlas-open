"""Original-image references, bounded reads and backend-independent storage."""
from copy import deepcopy
from io import BytesIO
from pathlib import Path
import struct
import tempfile
from unittest.mock import patch

import cv2
import numpy as np
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile, File
from django.core.files.storage import FileSystemStorage, Storage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.test import override_settings
from django.urls import reverse

from .map_source_storage import remove_unused_source_after_commit
from .models import MapImportDraft, MapTemplate
from .testing_helpers import NorwegianTestCase as TestCase, close_response


class _CountingStream(BytesIO):
    def __init__(self, content, storage):
        super().__init__(content)
        self.storage = storage

    def read(self, *args):
        content = super().read(*args)
        self.storage.bytes_read += len(content)
        return content


class CountingObjectStorage(Storage):
    """A remote-style fixture: no local path, atomic new-object names only."""
    def __init__(self):
        self.objects = {}
        self.bytes_read = self.bytes_written = self.opens = 0
        self.deleted = []

    def _save(self, name, content):
        data = b"".join(content.chunks())
        self.objects[name] = data
        self.bytes_written += len(data)
        return name

    def _open(self, name, mode="rb"):
        self.opens += 1
        if name not in self.objects:
            raise FileNotFoundError(name)
        return File(_CountingStream(self.objects[name], self), name=name)

    def exists(self, name):
        return name in self.objects

    def size(self, name):
        if name not in self.objects:
            raise FileNotFoundError(name)
        return len(self.objects[name])

    def delete(self, name):
        self.deleted.append(name)
        self.objects.pop(name, None)

    def url(self, name):
        return "/media/" + name


@override_settings(DEBUG=False)
class MapSourceStorageTests(TestCase):
    def setUp(self):
        self.storage = CountingObjectStorage()
        for model in (MapTemplate, MapImportDraft):
            replacement = patch.object(model._meta.get_field("source_image"), "storage", self.storage)
            replacement.start()
            self.addCleanup(replacement.stop)
        self.owner = get_user_model().objects.create_user("image-owner")
        self.other = get_user_model().objects.create_user("image-other")
        self.board = MapTemplate.objects.create(name="Immutable original", owner=self.owner,
            map_data={"id": "test", "version": 1, "regions": [], "connections": []},
            editor_state={"step": 1, "import_accepted": False})
        image = np.full((60, 80), 255, np.uint8)
        cv2.line(image, (40, 0), (40, 59), 0, 3)
        self.raw = cv2.imencode(".png", image)[1].tobytes()
        self.client.force_login(self.owner)

    def preview(self):
        response = self.client.post(reverse("image_import_preview", args=[self.board.id]),
            {"image": SimpleUploadedFile("original.png", self.raw, content_type="image/png"),
             "line_threshold": "90", "minimum_area": "5", "detail_tolerance": "0"})
        self.assertEqual(response.status_code, 302)
        return MapImportDraft.objects.get(map_template=self.board)

    def approve(self, draft, *, execute=True):
        with self.captureOnCommitCallbacks(execute=execute):
            response = self.client.post(reverse("accept_image_import", args=[self.board.id, draft.id]),
                {"confirm_replace": "on"})
        self.assertEqual(response.status_code, 302)
        self.board.refresh_from_db()
        return response

    def test_approval_reuses_original_object_without_image_read_copy_or_delete(self):
        draft = self.preview()
        name = draft.source_image.name
        original_objects = deepcopy(self.storage.objects)
        counters = self.storage.bytes_read, self.storage.bytes_written, self.storage.opens
        self.approve(draft)
        self.assertEqual(self.board.source_image.name, name)
        self.assertEqual(self.storage.objects, original_objects)
        self.assertEqual((self.storage.bytes_read, self.storage.bytes_written, self.storage.opens), counters)
        self.assertEqual(self.storage.deleted, [])
        self.assertFalse(MapImportDraft.objects.filter(pk=draft.id).exists())
        response = self.client.get("/media/" + name)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.storage.bytes_read - counters[0], 24)
        self.assertEqual(b"".join(response.streaming_content), self.raw)
        close_response(response)
        self.assertEqual(response["Cache-Control"], "private, no-store")
        self.assertEqual(response["Content-Type"], "image/png")

    def test_shared_original_survives_reimport_then_is_removed_only_after_final_reference(self):
        self.board.source_image.save("first.png", ContentFile(self.raw))
        old_name = self.board.source_image.name
        self.client.post(reverse("map_copy", args=[self.board.id]))
        copied = MapTemplate.objects.get(name="Immutable original – kopi")
        self.approve(self.preview())
        self.assertIn(old_name, self.storage.objects)
        self.assertEqual(copied.source_image.name, old_name)
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("map_remove", args=[copied.id]), {"action": "delete", "confirm": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn(old_name, self.storage.objects)
        self.assertEqual(self.storage.objects[self.board.source_image.name], self.raw)

    def test_delete_original_preserves_owned_copy_and_cleans_cascaded_drafts(self):
        self.board.source_image.save("shared.png", ContentFile(self.raw))
        name = self.board.source_image.name
        self.client.post(reverse("map_copy", args=[self.board.id]))
        copied = MapTemplate.objects.get(name="Immutable original – kopi")
        draft = self.preview()
        draft_name = draft.source_image.name
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("map_remove", args=[self.board.id]), {"action": "delete", "confirm": "yes"})
        self.assertEqual(response.status_code, 302)
        self.assertIn(name, self.storage.objects)
        self.assertNotIn(draft_name, self.storage.objects)
        copied.refresh_from_db()
        response = self.client.get("/media/" + name)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), self.raw)
        close_response(response)

    def test_cancel_deletes_unused_draft_only_after_commit(self):
        draft = self.preview()
        name = draft.source_image.name
        with self.captureOnCommitCallbacks(execute=False) as callbacks:
            response = self.client.post(reverse("cancel_image_import", args=[self.board.id, draft.id]))
        self.assertEqual(response.status_code, 302)
        self.assertIn(name, self.storage.objects)
        self.assertFalse(MapImportDraft.objects.filter(pk=draft.id).exists())
        for callback in callbacks:
            callback()
        self.assertNotIn(name, self.storage.objects)

    def test_rollback_never_removes_the_existing_or_import_image(self):
        self.board.source_image.save("before.png", ContentFile(self.raw))
        before_name = self.board.source_image.name
        draft = self.preview()
        draft_name = draft.source_image.name
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                with transaction.atomic():
                    self.client.post(reverse("accept_image_import", args=[self.board.id, draft.id]), {"confirm_replace": "on"})
                    raise RuntimeError("rollback")
        self.assertEqual(callbacks, [])
        self.board.refresh_from_db()
        self.assertEqual(self.board.source_image.name, before_name)
        self.assertTrue(MapImportDraft.objects.filter(pk=draft.id).exists())
        self.assertEqual(set(self.storage.objects), {before_name, draft_name})

    def test_cancel_rollback_preserves_the_draft_and_original(self):
        draft = self.preview()
        name = draft.source_image.name
        with self.captureOnCommitCallbacks(execute=True) as callbacks:
            with self.assertRaisesRegex(RuntimeError, "rollback"):
                with transaction.atomic():
                    self.client.post(reverse("cancel_image_import", args=[self.board.id, draft.id]))
                    raise RuntimeError("rollback")
        self.assertEqual(callbacks, [])
        self.assertTrue(MapImportDraft.objects.filter(pk=draft.id).exists())
        self.assertEqual(self.storage.objects[name], self.raw)

    def test_cleanup_rechecks_map_and_draft_references_at_commit(self):
        self.board.source_image.save("shared.png", ContentFile(self.raw))
        name = self.board.source_image.name
        self.board.source_image = ""
        self.board.save(update_fields=["source_image"])
        with self.captureOnCommitCallbacks(execute=True):
            remove_unused_source_after_commit(self.storage, name)
            MapImportDraft.objects.create(map_template=self.board, source_image=name)
        self.assertIn(name, self.storage.objects)
        self.assertEqual(self.storage.deleted, [])

    def test_accepted_draft_path_remains_private_even_when_vectors_are_published(self):
        draft = self.preview()
        name = draft.source_image.name
        self.approve(draft)
        self.board.is_shared = True
        self.board.save(update_fields=["is_shared"])
        self.client.logout()
        self.assertEqual(self.client.get("/media/" + name).status_code, 404)
        self.client.force_login(self.other)
        self.assertEqual(self.client.get("/media/" + name).status_code, 404)
        self.client.post(reverse("map_copy", args=[self.board.id]))
        copied = MapTemplate.objects.get(owner=self.other)
        self.assertFalse(copied.source_image)
        self.assertEqual(self.client.get("/media/" + name).status_code, 404)

    def test_copy_only_locks_an_owned_source_after_access_is_checked(self):
        self.client.force_login(self.other)
        with patch("home.map_access.lock_source_map", side_effect=AssertionError("No image reference can be inherited")):
            self.assertEqual(self.client.post(reverse("map_copy", args=[self.board.id])).status_code, 404)
            self.board.is_shared = True
            self.board.save(update_fields=["is_shared"])
            self.assertEqual(self.client.post(reverse("map_copy", args=[self.board.id])).status_code, 302)
        self.assertFalse(MapTemplate.objects.get(owner=self.other).source_image)

    def test_multiple_draft_owners_are_checked_instead_of_only_the_first(self):
        self.board.source_image.save("shared.png", ContentFile(self.raw))
        name = self.board.source_image.name
        other_board = MapTemplate.objects.create(owner=self.other, name="Other draft")
        MapImportDraft.objects.create(map_template=self.board, source_image=name)
        MapImportDraft.objects.create(map_template=other_board, source_image=name)
        self.client.force_login(self.other)
        response = self.client.get("/media/" + name)
        self.assertEqual(response.status_code, 200)
        close_response(response)

    def test_header_limit_rejects_oversized_and_non_raster_objects_without_reading_them(self):
        for data in (b"<svg/>" * 30, self.raw + bytes(8 * 1024 * 1024)):
            self.board.source_image.save("invalid.png", ContentFile(data))
            before = self.storage.bytes_read
            response = self.client.get("/media/" + self.board.source_image.name)
            self.assertEqual(response.status_code, 404)
            self.assertLessEqual(self.storage.bytes_read - before, 24)

    def test_local_storage_rejects_a_path_resolving_outside_its_root(self):
        with tempfile.TemporaryDirectory() as directory:
            storage = FileSystemStorage(location=Path(directory) / "private-media")
            with patch.object(MapTemplate._meta.get_field("source_image"), "storage", storage):
                board = MapTemplate.objects.get(pk=self.board.pk)
                board.source_image.save("contained.png", ContentFile(self.raw))
                with patch.object(storage, "path", return_value=str(Path(directory) / "outside.png")), \
                        patch.object(storage, "open", side_effect=AssertionError("External path must not be opened")):
                    response = self.client.get("/media/" + board.source_image.name)
                self.assertEqual(response.status_code, 404)

    def test_jpeg_large_exif_header_is_streamed_without_losing_original(self):
        image = np.full((25, 25), 255, np.uint8)
        jpeg = cv2.imencode(".jpg", image)[1].tobytes()
        # Two valid APP1 segments before the original JPEG dimensions.
        metadata = b"x" * 50000
        data = jpeg[:2] + (b"\xff\xe1" + struct.pack(">H", len(metadata) + 2) + metadata) * 2 + jpeg[2:]
        self.board.source_image.save("exif.jpg", ContentFile(data))
        response = self.client.get("/media/" + self.board.source_image.name)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "image/jpeg")
        self.assertEqual(b"".join(response.streaming_content), data)
        close_response(response)

    def test_cleanup_failure_leaves_original_and_does_not_undo_committed_work(self):
        name = self.storage.save("map_sources/left.png", ContentFile(self.raw))
        with patch.object(self.storage, "delete", side_effect=RuntimeError("fixture remote storage unavailable")), \
                self.assertLogs("home.map_source_storage", level="WARNING"), self.captureOnCommitCallbacks(execute=True):
            remove_unused_source_after_commit(self.storage, name)
        self.assertIn(name, self.storage.objects)

    def test_failed_reference_recheck_preserves_original_after_commit(self):
        from django.db import OperationalError
        name = self.storage.save("map_sources/keep.png", ContentFile(self.raw))
        with patch("home.map_source_storage.source_is_referenced", side_effect=OperationalError("fixture database busy")), \
                self.assertLogs("home.map_source_storage", level="WARNING"), self.captureOnCommitCallbacks(execute=True):
            remove_unused_source_after_commit(self.storage, name)
        self.assertIn(name, self.storage.objects)
        self.assertEqual(self.storage.deleted, [])
