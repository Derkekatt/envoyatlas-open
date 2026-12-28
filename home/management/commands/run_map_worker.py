"""Run one host-serial map worker, apart from web and game deadlines."""
import time

from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from home.map_job_worker import worker_tick, WORKER_HELP, INTERVAL_HELP, ONCE_HELP, INTERVAL_ERROR, WORKER_STOPPED


class Command(BaseCommand):
    help = WORKER_HELP

    def add_arguments(self, parser):
        parser.add_argument("--once", action="store_true", help=ONCE_HELP)
        parser.add_argument("--interval", type=float, default=2, help=INTERVAL_HELP)

    def handle(self, *args, **options):
        if not 1 <= options["interval"] <= 60:
            raise CommandError(str(INTERVAL_ERROR))
        try:
            # After a restart (often a new release) the huge maps of current
            # parties are drawn first, before anyone asks (stored_layout_queue.py).
            from home.stored_layout_queue import queue_active_layouts
            try:
                queue_active_layouts()
            except DatabaseError:
                pass
            while True:
                worker_tick()
                if options["once"]:
                    return
                time.sleep(options["interval"])
        except KeyboardInterrupt:
            self.stdout.write(str(WORKER_STOPPED))
