"""Validate or import a private snapshot into a newly migrated empty site."""
from pathlib import Path
from django.core.management.base import BaseCommand, CommandError
from home.curated_content import SEED_HELP
from home.site_snapshot import DRY_HELP, IMPORT_HELP, IMPORT_VALIDATED, IMPORT_WRITTEN, MAINTENANCE_HELP, SiteSnapshotError, import_snapshot


class Command(BaseCommand):
    help = IMPORT_HELP

    def add_arguments(self, parser):
        parser.add_argument("package", type=Path)
        parser.add_argument("--maintenance-confirmed", action="store_true", help=MAINTENANCE_HELP)
        parser.add_argument("--replace-seed", action="store_true", help=SEED_HELP)
        parser.add_argument("--dry-run", action="store_true", help=DRY_HELP)

    def handle(self, *args, **options):
        try:
            result = import_snapshot(options["package"], maintenance_confirmed=options["maintenance_confirmed"],
                replace_seed=options["replace_seed"], dry_run=options["dry_run"])
        except SiteSnapshotError as error:
            raise CommandError(str(error)) from None
        self.stdout.write(str(IMPORT_VALIDATED if result["dry_run"] else IMPORT_WRITTEN) % result)
