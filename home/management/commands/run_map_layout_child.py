"""Internal map-worker child that draws one stored map picture (15 December 2026).

Started by map_job_worker.supervise_layout with the same private environment
and start handshake as run_map_job_child; no map data on command arguments.
"""
import json
import os
import signal
import sys
import threading

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connections

from home.map_job_lock import host_lease


class Command(BaseCommand):
    help = "Internal map-worker child for a stored map picture."
    requires_system_checks = []

    def add_arguments(self, parser):
        parser.add_argument("layout_id", type=int)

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
            from home.stored_layout_models import StoredMapLayout
            from home.stored_layout_queue import draw_claimed_layout
            try:
                draw_claimed_layout(options["layout_id"])
            except Exception as error:
                # Only the kind of error, never map data; the parent tries again.
                StoredMapLayout.objects.filter(pk=options["layout_id"]).update(error=type(error).__name__[:200])
                sys.exit(1)
