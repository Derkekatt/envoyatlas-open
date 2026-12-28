"""Actual OS locks, kill/wait timeout and a wholly isolated child round trip."""
from contextlib import contextmanager
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
from unittest.mock import patch
import uuid

from django.conf import settings
from django.test import SimpleTestCase, override_settings

from .map_job_lock import host_lease
from .map_job_worker import supervise_job


LOCK_CHILD = '''
import sys
from django.conf import settings
settings.configure(DEBUG=True, MAP_JOB_LOCK_PATH=sys.argv[1])
from home.map_job_lock import host_lease
with host_lease(child=sys.argv[2] == "child") as acquired:
    print("LOCKED" if acquired else "BUSY", flush=True)
    if acquired: sys.stdin.readline()
'''


class MapJobProcessTests(SimpleTestCase):
    def setUp(self):
        self.folder = TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.root = Path(self.folder.name)
        self.override = override_settings(MAP_JOB_LOCK_PATH=self.root / "heavy.lock",
            MAP_WORKER_HEARTBEAT_PATH=self.root / "heartbeat")
        self.override.enable()
        self.addCleanup(self.override.disable)

    @contextmanager
    def child_lock(self, lane):
        process = subprocess.Popen([sys.executable, "-c", LOCK_CHILD, str(self.root / "heavy.lock"), lane],
            cwd=settings.BASE_DIR, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        try:
            yield process, process.stdout.readline().strip()
        finally:
            if process.poll() is None:
                process.stdin.write("STOP\n")
                process.stdin.flush()
                process.wait(timeout=10)
            for stream in (process.stdin, process.stdout, process.stderr):
                stream.close()

    def test_host_lock_excludes_another_process_not_just_other_threads(self):
        with host_lease() as acquired:
            self.assertTrue(acquired)
            with self.child_lock("parent") as (_, state):
                self.assertEqual(state, "BUSY")
        with self.child_lock("parent") as (_, state):
            self.assertEqual(state, "LOCKED")

    def test_surviving_child_keeps_slot_when_parent_lane_is_released(self):
        with host_lease() as acquired:
            self.assertTrue(acquired)
            keeper = self.child_lock("child")
            process, state = keeper.__enter__()
            self.assertEqual(state, "LOCKED")
        try:
            with host_lease() as acquired:
                self.assertFalse(acquired)
            with self.child_lock("parent") as (_, state):
                self.assertEqual(state, "BUSY")
        finally:
            keeper.__exit__(None, None, None)
        with host_lease() as acquired:
            self.assertTrue(acquired)

    @override_settings(MAP_JOB_TIMEOUT_SECONDS=1)
    def test_parent_timeout_kills_and_reaps_child_before_releasing_slot(self):
        actual_popen = subprocess.Popen
        processes, failures = [], []
        def launch(*args, **kwargs):
            process = actual_popen([sys.executable, "-c",
                'import sys,time; print("READY",flush=True); sys.stdin.readline(); time.sleep(30)'], **kwargs)
            processes.append(process)
            return process
        job = SimpleNamespace(pk=uuid.uuid4(), claim_token=uuid.uuid4())
        started = time.monotonic()
        with patch("home.map_job_worker.subprocess.Popen", side_effect=launch), \
                patch("home.map_job_worker.fail_job", side_effect=lambda *args: failures.append(args)):
            with host_lease() as acquired:
                self.assertTrue(acquired)
                supervise_job(job)
                self.assertIsNotNone(processes[0].poll())
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(failures[-1][2], "timeout")
        self.assertTrue((self.root / "heartbeat").exists())
        with host_lease() as acquired:
            self.assertTrue(acquired)

    def test_real_worker_subprocess_uses_only_temporary_database_and_media(self):
        script = r'''
import json, os, sys
from pathlib import Path
import django
django.setup()
from django.conf import settings
from django.db import connections
from django.core.management import call_command
from django.test import RequestFactory, override_settings
from django.contrib.auth import get_user_model
root = Path(sys.argv[1])
database = connections.databases["default"].copy()
database["NAME"] = str(root / "isolated.sqlite3")
connections["default"].close()
del connections["default"]
connections.databases["default"] = database
call_command("migrate", verbosity=0, interactive=False)
from home.test_parties import fixture_setup
from home.map_jobs import enqueue_job
from home.map_job_worker import worker_tick
from home.models import MapJob, MapImportDraft, GeometryRepairDraft
import cv2, numpy as np
owner = get_user_model().objects.create_user("temporary-worker-owner")
board, setup = fixture_setup(owner, region_count=2, nation_count=2)
request = RequestFactory().post("/"); request.user = owner
image = np.full((30,60),255,np.uint8)
cv2.rectangle(image,(0,0),(59,29),0,2)
cv2.line(image,(30,0),(30,29),0,2)
raw = cv2.imencode(".png",image)[1].tobytes()
with override_settings(MEDIA_ROOT=root/"media", MAP_JOB_LOCK_PATH=root/"shared.lock",
 MAP_WORKER_HEARTBEAT_PATH=root/"heartbeat", MAP_JOB_TIMEOUT_SECONDS=20):
 first = enqueue_job(request, board, "import", {"threshold":90,"minimum_area":5}, image_bytes=raw,filename="original.png")
 worker_tick(); first.refresh_from_db()
 second = enqueue_job(request, board, "repair", {"threshold":90,"smoothing":0,"minimum_area":5,"post":{}})
 worker_tick(); second.refresh_from_db()
 print(json.dumps({"import":first.status,"import_code":first.error_code,"repair":second.status,
  "repair_code":second.error_code,"imports":MapImportDraft.objects.count(),
  "repairs":GeometryRepairDraft.objects.count(),"map_version":board.map_data["version"]}))
'''
        environment = os.environ.copy()
        environment.update(DJANGO_SETTINGS_MODULE="config.settings", DJANGO_SECRET_KEY="isolated-worker-test-key-" + "x" * 60,
            DJANGO_DEBUG="1", DJANGO_DATABASE_ENGINE="sqlite", DJANGO_LOCAL_ADMIN_2FA_BYPASS="0",
            DJANGO_EMAIL_BACKEND="django.core.mail.backends.dummy.EmailBackend", DJANGO_EMAIL_EXTERNAL_DELIVERY="0",
            DJANGO_EMAIL_TWO_FACTOR_ENABLED="0", DJANGO_MEDIA_ROOT=str(self.root / "media"))
        result = subprocess.run([sys.executable, "-c", script, str(self.root)], cwd=settings.BASE_DIR,
            env=environment, capture_output=True, text=True, timeout=60)
        self.assertEqual(result.returncode, 0, "Isolated worker fixture failed (no live database was used).")
        payload = json.loads(result.stdout.strip().splitlines()[-1])
        self.assertEqual(payload, {"import": "succeeded", "import_code": "", "repair": "succeeded",
            "repair_code": "", "imports": 1, "repairs": 1, "map_version": 1})
