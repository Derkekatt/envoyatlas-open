"""Internal worker child; no map data or secrets on command arguments."""
import json
import os
import signal
import sys
import threading

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connections

from home.map_job_lock import host_lease
from home.map_job_operations import execute_claimed_job


class Command(BaseCommand):
    help = "Internal map-worker child."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("job_id")
        parser.add_argument("token")

    def handle(self, *args, **options):
        config = os.environ.pop("ENVOYATLAS_MAP_JOB_DATABASE", "")
        lock = os.environ.pop("ENVOYATLAS_MAP_JOB_LOCK", "")
        timeout = os.environ.pop("ENVOYATLAS_MAP_JOB_TIMEOUT", "")
        if not config or not lock or not timeout:
            return
        connections["default"].close()
        del connections["default"]
        connections.databases["default"] = json.loads(config)
        settings.MAP_JOB_LOCK_PATH = lock
        seconds = int(timeout) + 5
        if os.name != "nt":
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
            signal.alarm(seconds)
        else:
            watchdog = threading.Timer(seconds, lambda: os._exit(124))
            watchdog.daemon = True
            watchdog.start()
        with host_lease(child=True) as acquired:
            if not acquired:
                return
            self.stdout.write("READY")
            self.stdout.flush()
            if sys.stdin.readline().strip() != "START":
                return
            execute_claimed_job(options["job_id"], options["token"])
