"""Real queued computations preserve maps; admission, CAS and cleanup stay short."""
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
import uuid

import cv2
import numpy as np
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone

from .map_job_models import MapJob
from .map_job_operations import compute_job, execute_claimed_job
from .map_jobs import enqueue_job, cancel_job, claim_next_job, cleanup_jobs, result_url
from .models import GeometryRepairDraft, MapImportDraft, MapTemplate
from .test_parties import fixture_setup
from .testing_helpers import NorwegianTransactionTestCase as TestCase


@override_settings(MAP_JOBS_ENABLED=True, MAP_JOB_MAX_WAITING=8, MAP_JOB_MAX_PER_USER=2)
class MapJobQueueTests(TestCase):
    def setUp(self):
        self.media = TemporaryDirectory()
        self.addCleanup(self.media.cleanup)
        override = override_settings(MEDIA_ROOT=self.media.name)
        override.enable()
        self.addCleanup(override.disable)
        self.owner = get_user_model().objects.create_user("job-owner")
        self.other = get_user_model().objects.create_user("job-other")
        self.board, self.setup = fixture_setup(self.owner, region_count=2, nation_count=2)
        self.request = RequestFactory().post("/")
        self.request.user = self.owner
        self.client.force_login(self.owner)
        image = np.full((40, 80), 255, np.uint8)
        cv2.rectangle(image, (0, 0), (79, 39), 0, 2)
        cv2.line(image, (40, 0), (40, 39), 0, 2)
        self.image = cv2.imencode(".png", image)[1].tobytes()

    def import_job(self, board=None):
        return enqueue_job(self.request, board or self.board, "import",
            {"threshold": 90, "minimum_area": 5, "detail_tolerance": 0, "border_limit": 32, "playable_boundary": None},
            image_bytes=self.image, filename="private-original.png")

    def execute(self, job):
        claimed = claim_next_job()
        self.assertEqual(claimed.pk, job.pk)
        execute_claimed_job(claimed.pk, claimed.claim_token)
        job.refresh_from_db()
        return job

    def another_board(self):
        mid = uuid.uuid4()
        return MapTemplate.objects.create(id=mid, owner=self.owner, name="Another map",
            map_data={**deepcopy(self.board.map_data), "id": str(mid)}, geometry_data=deepcopy(self.board.geometry_data))

    def test_web_import_queues_without_decoding_image_or_recomputing_geometry(self):
        before = deepcopy((self.board.map_data, self.board.geometry_data))
        with patch("home.views.analyze_image", side_effect=AssertionError("web decoded an image")), \
                patch("home.geometry_views.geometry_analysis", side_effect=AssertionError("web decoded geometry")):
            response = self.client.post(reverse("image_import_preview", args=[self.board.pk]),
                {"image": SimpleUploadedFile("original.png", self.image), "line_threshold": 90, "minimum_area": 5},
                HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 202)
        job = MapJob.objects.get()
        self.assertEqual(response.json()["redirect_url"], reverse("map_job_status", args=[self.board.pk, job.pk]))
        self.assertEqual(job.status, "queued")
        self.assertFalse(MapImportDraft.objects.exists())
        self.board.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data), before)
        self.assertEqual(self.client.get("/media/" + job.input_image.name).status_code, 404)

    def test_import_computes_outside_transaction_and_keeps_original_until_manual_accept(self):
        job = self.import_job()
        input_name = job.input_image.name
        before = deepcopy((self.board.map_data, self.board.geometry_data, self.board.source_image.name))
        original_compute = compute_job
        def checked_compute(*args):
            self.assertFalse(connection.in_atomic_block)
            return original_compute(*args)
        with patch("home.map_job_operations.compute_job", side_effect=checked_compute):
            self.execute(job)
        self.assertEqual(job.status, "succeeded", job.error_code)
        draft = MapImportDraft.objects.get(pk=job.result_id)
        self.assertEqual(draft.source_image.name, input_name)
        self.assertEqual(Path(draft.source_image.path).read_bytes(), self.image)
        self.assertFalse(job.input_image)
        self.assertIn("import/preview/", result_url(job))
        self.board.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data, self.board.source_image.name), before)
        response = self.client.get("/media/" + input_name)
        self.assertEqual(response.status_code, 200)
        response.close()

    def test_cancel_queued_input_releases_file_but_cannot_cancel_running_job(self):
        job = self.import_job()
        path = Path(job.input_image.path)
        self.assertFalse(cancel_job(job, self.other))
        self.assertTrue(cancel_job(job, self.owner))
        self.assertFalse(path.exists())
        job.refresh_from_db()
        self.assertEqual(job.status, "cancelled")
        next_job = self.import_job()
        claim_next_job()
        self.assertFalse(cancel_job(next_job, self.owner))

    def test_limits_are_bounded_per_map_per_user_and_for_the_whole_database_queue(self):
        self.import_job()
        with self.assertRaises(ValidationError):
            self.import_job()
        self.import_job(self.another_board())
        with self.assertRaises(ValidationError):
            self.import_job(self.another_board())
        self.assertEqual(MapJob.objects.filter(status="queued").count(), 2)
        with override_settings(MAP_JOB_MAX_WAITING=2, MAP_JOB_MAX_PER_USER=10), self.assertRaises(ValidationError):
            self.import_job(self.another_board())

    def test_pending_uploads_count_towards_owner_quota_and_rejection_leaves_no_extra_file(self):
        with override_settings(USER_MEDIA_QUOTA_BYTES=len(self.image)):
            first = self.import_job()
            original_path = Path(first.input_image.path)
            with self.assertRaises(ValidationError):
                self.import_job(self.another_board())
            self.assertEqual(MapJob.objects.count(), 1)
            self.assertEqual(list(Path(self.media.name).rglob("*.png")), [original_path])

    def test_map_deletion_releases_pending_input_even_when_job_is_cascade_deleted(self):
        job = self.import_job()
        path = Path(job.input_image.path)
        self.setup.delete()
        self.board.delete()
        self.assertFalse(MapJob.objects.filter(pk=job.pk).exists())
        self.assertFalse(path.exists())

    def test_newer_map_edit_is_never_overwritten_before_or_during_computation(self):
        for mutate_during in (False, True):
            with self.subTest(mutate_during=mutate_during):
                job = self.import_job()
                original_data = deepcopy(self.board.map_data)
                newer_data = deepcopy(original_data)
                newer_data["regions"][0]["name"] = "Newer region edit"
                newer_data["version"] += 1
                def changed(*args):
                    result = compute_job(*args)
                    MapTemplate.objects.filter(pk=self.board.pk).update(map_data=newer_data)
                    return result
                if not mutate_during:
                    MapTemplate.objects.filter(pk=self.board.pk).update(map_data=newer_data)
                with patch("home.map_job_operations.compute_job", side_effect=changed if mutate_during else compute_job):
                    self.execute(job)
                self.assertEqual((job.status, job.error_code), ("failed", "stale"))
                self.assertFalse(MapImportDraft.objects.exists())
                self.board.refresh_from_db()
                self.assertEqual(self.board.map_data["regions"][0]["name"], "Newer region edit")
                self.board.map_data = original_data
                self.board.save()

    def test_reanalyze_uses_same_original_and_rejects_changed_source_draft(self):
        first = self.execute(self.import_job())
        draft = MapImportDraft.objects.get(pk=first.result_id)
        params = {"threshold": 100, "minimum_area": 5, "detail_tolerance": 0, "border_limit": 32, "playable_boundary": None}
        job = enqueue_job(self.request, self.board, "reanalyze", params, source_draft=draft)
        self.execute(job)
        self.assertEqual(job.status, "succeeded", job.error_code)
        draft.refresh_from_db()
        self.assertEqual(draft.preview_data["threshold"], 100)
        self.assertEqual(Path(draft.source_image.path).read_bytes(), self.image)
        job = enqueue_job(self.request, self.board, "reanalyze", params, source_draft=draft)
        draft.preview_data["newer-selection"] = True
        draft.save()
        self.execute(job)
        self.assertEqual((job.status, job.error_code), ("failed", "stale"))
        draft.refresh_from_db()
        self.assertTrue(draft.preview_data["newer-selection"])

    def test_repair_and_merge_update_are_queued_and_only_modify_preview(self):
        before = deepcopy((self.board.map_data, self.board.geometry_data))
        with patch("home.geometry_views.diagnose_and_repair", side_effect=AssertionError("web repaired geometry")):
            response = self.client.post(reverse("geometry_preview", args=[self.board.pk]),
                {"line_threshold": 90, "smoothing": 0, "minimum_area": 5})
        self.assertEqual(response.status_code, 302)
        job = self.execute(MapJob.objects.get())
        self.assertEqual(job.status, "succeeded", job.error_code)
        draft = GeometryRepairDraft.objects.get(pk=job.result_id)
        with patch("home.geometry_views.apply_operations", side_effect=AssertionError("web changed geometry")):
            response = self.client.post(reverse("geometry_update", args=[self.board.pk, draft.pk]),
                {"action": "merge", "source_id": "r1", "target_id": "r0", "name_resolution": "target",
                 "sc_resolution": "target", "coast_resolution": "target", "confirm_metadata": "on", "draft_revision": 0},
                HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 202, response.content)
        self.assertIn("redirect_url", response.json())
        updated = self.execute(MapJob.objects.filter(status="queued").get())
        self.assertEqual(updated.status, "succeeded", updated.error_code)
        draft.refresh_from_db()
        self.assertEqual(len(draft.preview_data["current"]["map_data"]["regions"]), 1)
        self.assertEqual(draft.preview_data["revision"], 1)
        self.board.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data), before)
        with patch("home.geometry_views.geometry_analysis", side_effect=AssertionError("review recomputed geometry")):
            self.assertEqual(self.client.get(result_url(updated)).status_code, 200)

    def test_edited_geometry_draft_rejects_queued_operation_without_losing_newer_changes(self):
        job = self.execute(enqueue_job(self.request, self.board, "repair", {"threshold": 90, "smoothing": 0, "minimum_area": 5, "post": {}}))
        draft = GeometryRepairDraft.objects.get(pk=job.result_id)
        update = enqueue_job(self.request, self.board, "repair_update", {"post": {"action": ["reset"]}}, source_draft=draft)
        draft.preview_data["revision"] = 9
        draft.save()
        self.execute(update)
        self.assertEqual((update.status, update.error_code), ("failed", "stale"))
        draft.refresh_from_db()
        self.assertEqual(draft.preview_data["revision"], 9)

    def test_expiry_restart_and_result_cleanup_do_not_repeat_or_delete_drafts(self):
        expired = self.import_job()
        path = Path(expired.input_image.path)
        MapJob.objects.filter(pk=expired.pk).update(expires_at=timezone.now() - timedelta(seconds=1))
        cleanup_jobs()
        expired.refresh_from_db()
        self.assertEqual((expired.status, expired.error_code), ("failed", "expired"))
        self.assertFalse(path.exists())
        abandoned = self.import_job()
        claim_next_job()
        self.assertIsNone(claim_next_job())
        abandoned.refresh_from_db()
        self.assertEqual((abandoned.status, abandoned.error_code), ("failed", "interrupted"))
        succeeded = self.execute(self.import_job())
        MapJob.objects.filter(pk=succeeded.pk).update(finished_at=timezone.now() - timedelta(days=2))
        cleanup_jobs()
        self.assertFalse(MapJob.objects.filter(pk=succeeded.pk).exists())
        self.assertTrue(MapImportDraft.objects.filter(pk=succeeded.result_id).exists())

    def test_failure_does_not_expose_backend_paths_or_details(self):
        job = self.import_job()
        with patch("home.map_job_operations.compute_job", side_effect=OSError("private-password-should-not-appear /private/path")):
            self.execute(job)
        self.assertEqual((job.status, job.error_code, job.error_detail), ("failed", "worker_error", ""))
        payload = self.client.get(reverse("map_job_status", args=[self.board.pk, job.pk]), HTTP_ACCEPT="application/json")
        self.assertNotIn("private-password", payload.content.decode())
