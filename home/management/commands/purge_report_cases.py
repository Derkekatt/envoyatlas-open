from django.core.management.base import BaseCommand

from home.report_service import purge_closed_reports


class Command(BaseCommand):
    help = "Slett lukkede rapporter og separat bevis etter 180 dager; minimal logg beholdes i høyst ett år."

    def handle(self, *args, **options):
        count = purge_closed_reports()
        self.stdout.write(f"Slettet {count} lukkede rapportsaker med rapportbevis.")
