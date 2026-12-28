"""Print a new VAPID key pair as KEY=VALUE lines, for piping into set-settings.

On the server, the private key goes straight into the private environment file
and is never shown:

    manage.py beta generate_webpush_keys | python3 deploy/ops.py beta set-settings

Refuses when keys exist: new keys would stop every device's notifications.
"""
from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from home.web_push import generate_vapid_keys


class Command(BaseCommand):
    help = "Lager et nytt nøkkelpar for push-varsler (VAPID) som KEY=VALUE-linjer."

    def add_arguments(self, parser):
        parser.add_argument("--replace", action="store_true", help="Lag nye nøkler selv om det finnes nøkler.")

    def handle(self, *args, **options):
        if settings.WEBPUSH_PRIVATE_KEY and not options["replace"]:
            raise CommandError("Push keys already exist; new keys would stop every device's notifications.")
        private, public = generate_vapid_keys()
        self.stdout.write(f"DJANGO_WEBPUSH_PUBLIC_KEY={public}\nDJANGO_WEBPUSH_PRIVATE_KEY={private}")
