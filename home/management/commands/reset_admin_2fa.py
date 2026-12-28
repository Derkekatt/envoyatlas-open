"""Local recovery requires the real password and explicit terminal confirmation."""
import getpass
import warnings

from django.contrib.auth import get_user_model
from django.contrib.admin.models import LogEntry, CHANGE
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from home.email_factor import reset_factor
from home.two_factor import requires_two_factor


class Command(BaseCommand):
    help = "Ugyldiggjør administratorens e-postkoder og 2FA-økter uten å fjerne kravet om e-postkode."

    def add_arguments(self, parser):
        parser.add_argument("username", help="Administratorkontoen som skal logges inn på nytt med e-postkode.")

    @sensitive_variables("password")
    def handle(self, *args, **options):
        user = get_user_model().objects.filter(username=options["username"], is_active=True).first()
        if not user or not requires_two_factor(user):
            raise CommandError("Velg en eksisterende, aktiv administratorkonto.")
        self.stdout.write("Dette ugyldiggjør ubrukte e-postkoder og tidligere 2FA-bekreftelser. Neste innlogging krever passord og en ny e-postkode.")
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                password = getpass.getpass("Gjeldende administratorpassord (skjult): ")
            if not user.check_password(password):
                raise CommandError("Passordet stemmer ikke. Ingenting er endret.")
            if input(f"Skriv NULLSTILL 2FA {user.username} for å bekrefte: ").strip() != f"NULLSTILL 2FA {user.username}":
                self.stdout.write("Avbrutt. Ingenting er endret.")
                return
            with transaction.atomic():
                reset_factor(user)
                LogEntry.objects.log_actions(user_id=user.pk, queryset=get_user_model().objects.filter(pk=user.pk), action_flag=CHANGE,
                    change_message="2FA nullstilt gjennom lokal terminal etter passord og uttrykkelig bekreftelse.")
        except (EOFError, KeyboardInterrupt, getpass.GetPassWarning):
            raise CommandError("Avbrutt. Bruk en lokal terminal med skjult passordfelt.") from None
        except ValueError as error:
            raise CommandError(str(error)) from None
        self.stdout.write(self.style.SUCCESS("Gamle koder og 2FA-bekreftelser er ugyldige. Passord, e-post og administratorrettigheter er uendret; ny e-postkode er fortsatt obligatorisk."))
