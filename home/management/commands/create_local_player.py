"""A player and a map for a copy of the site on your own computer.

    python manage.py create_local_player anna

On envoyatlas.site people confirm an e-mail address before they play. A copy on
your own computer sends no e-mail, so this command makes an ordinary account
that needs none, and gives it the example map with a finished starting setup.
It refuses to run on a site that others can reach.
"""
from pathlib import Path
import getpass
import warnings

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.urls import reverse
from django.utils import timezone, translation

from config.local_admin_security import local_admin_settings_safe
from home.account_deletion import is_reserved_username
from home.account_models import AccountSecurity
from home.engine_runtime import bridge_executable
from home.map_package import create_map, create_setups, read_package

EXAMPLE = Path(settings.BASE_DIR) / "examples" / "viking-age.envoyatlas-map.zip"


def new_password():
    """Asked for twice and never shown, not even when the terminal cannot hide it."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            first, second = getpass.getpass("Password (hidden): "), getpass.getpass("The same password again: ")
    except getpass.GetPassWarning:
        raise CommandError("This terminal cannot hide the password. Use an ordinary terminal window.") from None
    if first != second:
        raise CommandError("The two passwords are different. No account was made.")
    return first


class Command(BaseCommand):
    help = "For a site on your own computer: make a player who needs no e-mail, with an example map to play on."

    def add_arguments(self, parser):
        parser.add_argument("username", help="the name to log in with")
        parser.add_argument("--no-map", action="store_true", help="only the account, without the example map")

    def handle(self, *args, **options):
        if not local_admin_settings_safe(settings.DEBUG, settings.ALLOWED_HOSTS, settings.ACCOUNT_SITE_URL):
            raise CommandError("Only for a site on your own computer: it needs DJANGO_DEBUG=1 and nothing but local addresses.")
        users, username = get_user_model(), options["username"].strip()
        with translation.override("en-gb"):
            try:
                users._meta.get_field(users.USERNAME_FIELD).clean(username, None)
            except ValidationError as error:
                raise CommandError(" ".join(error.messages)) from None
            if is_reserved_username(username) or users.objects.filter(username__iexact=username).exists():
                raise CommandError(f"The name {username} is taken. Choose another one.")
            password = new_password()
            try:
                validate_password(password, users(username=username))
            except ValidationError as error:
                raise CommandError(" ".join(error.messages)) from None
            with transaction.atomic():
                user = users.objects.create_user(username=username, password=password, email="")
                AccountSecurity.objects.create(user=user, requires_email_verification=False,
                                               terms_version=settings.LEGAL_TERMS_VERSION, terms_accepted_at=timezone.now())
                if not options["no_map"]:
                    package = read_package(EXAMPLE.read_bytes())
                    board, approved = create_map(user, package)
                    setups, left_out = create_setups(user, board, package)
                    if not approved or not setups or left_out:
                        raise CommandError("The example map does not fit this version of the program. No account was made.")
            self.stdout.write(f"Made the player {username}" + ("." if options["no_map"] else f" with the map “{board.name}”."))
            self.stdout.write("Building the program that decides the orders (only the first time) ...")
            try:
                bridge_executable()
            except ValueError as error:
                self.stdout.write(self.style.WARNING(f"{error}\n  Games need it. Install Go from https://go.dev/dl/ and run this once:\n"
                                                     "  go -C engine/godipbridge mod download"))
        site = settings.ACCOUNT_SITE_URL.rstrip("/")
        self.stdout.write(f"  Start the site:  python manage.py runserver {site.split('//')[-1]}")
        self.stdout.write(f"  Log in:          {site}{reverse('login')}")
        self.stdout.write(f"  Play alone:      {site}{reverse('practice_home')}")
