"""Export selected content only; no database fixtures or account state."""
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from home.curated_content import (ContentPackageError, EXPORT_HELP, EXPORT_WRITE_ERROR,
                                  EXPORT_WRITTEN, SOURCE_HELP, export_package)


class Command(BaseCommand):
    help = EXPORT_HELP

    def add_arguments(self, parser):
        parser.add_argument("--map", dest="map_id", required=True)
        parser.add_argument("--setup", dest="setup_id", required=True)
        parser.add_argument("--output", type=Path, required=True)
        parser.add_argument("--include-source-images", action="store_true", help=SOURCE_HELP)

    def handle(self, *args, **options):
        try:
            data = export_package(options["map_id"], options["setup_id"], include_source_images=options["include_source_images"])
            # Exclusive creation also protects a previously curated package.
            with options["output"].open("xb") as stream:
                stream.write(data)
        except ContentPackageError as error:
            raise CommandError(str(error)) from None
        except OSError:
            raise CommandError(str(EXPORT_WRITE_ERROR)) from None
        self.stdout.write(str(EXPORT_WRITTEN))
