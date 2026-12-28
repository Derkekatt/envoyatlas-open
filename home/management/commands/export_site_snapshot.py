"""Create a private full transfer while the deployment is stopped."""
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from home.site_snapshot import EXPORT_HELP, EXPORT_WRITTEN, MAINTENANCE_HELP, SiteSnapshotError, export_snapshot


class Command(BaseCommand):
    help = EXPORT_HELP

    def add_arguments(self, parser):
        parser.add_argument("--output", type=Path, required=True)
        parser.add_argument("--maintenance-confirmed", action="store_true", help=MAINTENANCE_HELP)

    def handle(self, *args, **options):
        try:
            result = export_snapshot(options["output"], maintenance_confirmed=options["maintenance_confirmed"])
        except SiteSnapshotError as error:
            raise CommandError(str(error)) from None
        self.stdout.write(str(EXPORT_WRITTEN) % result)
