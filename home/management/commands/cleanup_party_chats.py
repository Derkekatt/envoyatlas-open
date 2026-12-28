from django.core.management.base import BaseCommand

from home.chat_service import purge_due_chats


class Command(BaseCommand):
    help = "Sletter meldingsinnhold etter partichattens oppbevaringsfrist. Kjøres også av spillarbeideren."

    def handle(self, *args, **options):
        count = purge_due_chats()
        self.stdout.write(f"Slettet meldingsinnhold i {count} partier.")
