"""Import curated content, explicitly rebinding it to a local account."""
from pathlib import Path

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import IntegrityError
from home.curated_content import (ContentPackageError, IMPORT_HELP, IMPORT_READ_ERROR,
                                  IMPORT_RACE_ERROR, IMPORT_WRITTEN, MAX_PACKAGE_BYTES,
                                  OWNER_ERROR, OWNER_HELP, SEED_HELP, import_package)


class Command(BaseCommand):
    help = IMPORT_HELP

    def add_arguments(self, parser):
        parser.add_argument("package", type=Path)
        parser.add_argument("--owner", required=True, help=OWNER_HELP)
        parser.add_argument("--replace-seed", action="store_true", help=SEED_HELP)

    def handle(self, *args, **options):
        users = get_user_model()
        try:
            owner = users.objects.get(**{users.USERNAME_FIELD: options["owner"]})
        except users.DoesNotExist:
            raise CommandError(str(OWNER_ERROR)) from None
        try:
            with options["package"].open("rb") as stream:
                data = stream.read(MAX_PACKAGE_BYTES + 1)
            result = import_package(data, owner=owner, replace_seed=options["replace_seed"])
        except ContentPackageError as error:
            raise CommandError(str(error)) from None
        except OSError:
            raise CommandError(str(IMPORT_READ_ERROR)) from None
        except IntegrityError:
            raise CommandError(str(IMPORT_RACE_ERROR)) from None
        self.stdout.write(str(IMPORT_WRITTEN) %
                          {"versions": result["versions"], "owner": owner.get_username()})
