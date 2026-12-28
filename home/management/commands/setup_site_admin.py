"""Create a local administrator without putting a password in command arguments."""
import getpass
import warnings

from django.contrib.auth import get_user_model, password_validation
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.core.validators import validate_email
from django.db import IntegrityError, transaction

from home.account_models import AccountSecurity
from home.social_models import Profile


class Command(BaseCommand):
    help = "Opprett en lokal administrator med skjult passordfelt. Eksisterende kontoer endres ikke."

    def add_arguments(self, parser):
        parser.add_argument("--username", default="SiteAdmin", help="Innloggingsnavn (standard: SiteAdmin).")
        parser.add_argument("--display-name", default="Administrator", help="Offentlig visningsnavn (standard: Administrator).")
        parser.add_argument("--no-input", action="store_false", dest="interactive", default=True,
                            help="Tillater bare kontroll av en konto som allerede finnes; oppretter ingen konto.")

    def handle(self, *args, **options):
        user_model = get_user_model()
        username = options["username"].strip()
        display_name = options["display_name"].strip()
        try:
            user_model._meta.get_field(user_model.USERNAME_FIELD).clean(username, None)
        except ValidationError as error:
            raise CommandError("Ugyldig innloggingsnavn: " + "; ".join(error.messages)) from None
        if not display_name or len(display_name) > 80:
            raise CommandError("Visningsnavnet må ha mellom 1 og 80 tegn.")

        existing = user_model.objects.filter(**{user_model.USERNAME_FIELD + "__iexact": username}).first()
        if existing is not None:
            if existing.is_active and existing.is_staff and existing.is_superuser:
                self.stdout.write("Administratorkontoen finnes allerede. Passord, profil og e-post er ikke endret.")
                self.stdout.write("Bruk Konto for å endre visningsnavn, eller Djangos changepassword lokalt ved behov.")
                return
            raise CommandError("Navnet tilhører en eksisterende konto. Ingen rettigheter eller passord er endret. "
                               "Velg et annet navn med --username.")
        if not options["interactive"]:
            raise CommandError("Ingen konto er opprettet. Kjør kommandoen i en lokal terminal uten --no-input.")

        other_admins = user_model.objects.filter(is_active=True, is_staff=True, is_superuser=True).count()
        self.stdout.write(f"Andre aktive administratorkontoer: {other_admins}. Disse blir beholdt uendret.")
        self.stdout.write(f"Ny lokal administrator: {username}. Visningsnavn: {display_name}.")
        self.stdout.write("Bruk et nytt, unikt passord fra en passordbehandler, eller en lang, unik passfrase (minst 14 tegn).")
        self.stdout.write("Ingen adresse blir automatisk godkjent for passordgjenoppretting.")
        try:
            confirmation = input(f"Skriv OPPRETT {username} for å fortsette: ").strip()
            if confirmation != f"OPPRETT {username}":
                self.stdout.write("Avbrutt. Ingen konto er opprettet.")
                return
            address = input("Din egen e-postadresse (valgfritt; Enter lar feltet stå tomt): ").strip()
            if address:
                try:
                    validate_email(address)
                except ValidationError:
                    raise CommandError("Ugyldig e-postadresse. Ingen konto er opprettet.") from None

            # Never accept getpass's fallback to an echoed input stream.
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                password = getpass.getpass("Nytt passord (skjult): ")
                repeated = getpass.getpass("Gjenta passord (skjult): ")
            if password != repeated:
                raise CommandError("Passordene er forskjellige. Ingen konto er opprettet.")
            if len(password) < 14:
                raise CommandError("Administratorpassordet må ha minst 14 tegn. Ingen konto er opprettet.")
            candidate = user_model(**{user_model.USERNAME_FIELD: username, "email": address})
            try:
                password_validation.validate_password(password, candidate)
            except ValidationError as error:
                raise CommandError("Passordet ble avvist: " + "; ".join(error.messages)) from None

            with transaction.atomic():
                user = user_model.objects.create_superuser(username=username, email="", password=password)
                Profile.objects.create(user=user, display_name=display_name)
                # This trusted, terminal-created local operator can administer
                # the site before SMTP exists. Recovery still needs confirmation.
                AccountSecurity.objects.create(user=user, requires_email_verification=False,
                                               pending_email=address, email_verified_at=None)
        except (EOFError, KeyboardInterrupt):
            raise CommandError("Avbrutt. Ingen konto er opprettet.") from None
        except getpass.GetPassWarning:
            raise CommandError("Terminalen kan ikke skjule passordet. Ingen konto er opprettet. "
                               "Kjør fra en vanlig lokal PowerShell-terminal.") from None
        except IntegrityError:
            raise CommandError("Kontoen kunne ikke opprettes; ingen eksisterende konto er endret.") from None

        self.stdout.write(self.style.SUCCESS("Administratorkontoen er opprettet lokalt. Passordet er ikke skrevet til fil eller logg."))
        self.stdout.write("Logg inn på http://127.0.0.1:8001/accounts/login/. Administrasjon: http://127.0.0.1:8001/admin/.")
        self.stdout.write("Passordgjenoppretting er ikke aktiv før du har bekreftet din egen adresse via Konto → E-post og bekreftelse.")
        if address:
            self.stdout.write("Adressen er bare lagret som ubekreftet forslag. Ingen e-post er sendt av denne kommandoen.")
