"""Discord users and EnvoyAtlas accounts (8 December 2026).

Discord signs every interaction, so the Discord user ID in it is proven. That
is used three ways, always shown only to that person (ephemeral messages):

- a new account with one click (the person accepts the terms in Discord);
- a one-time link that connects an existing site account (log in, confirm);
- a one-time link that opens the site as the linked account.

Links hold a random code; only its hash is stored, and each works once.
Administrator accounts and accounts with a second factor never use the
login link: they log in on the site as before.
"""
from datetime import timedelta
from hashlib import sha256
import re
import secrets

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext

from .discord_models import DiscordAccount, DiscordLinkCode

AGES = {"link": timedelta(minutes=15), "login": timedelta(minutes=10)}


def discord_user(payload):
    """The person behind an interaction: {"id", "name"}."""
    user = (payload.get("member") or {}).get("user") or payload.get("user") or {}
    name = str(user.get("global_name") or user.get("username") or "")[:64]
    return {"id": str(user.get("id") or ""), "name": name, "username": str(user.get("username") or "")[:64]}


def account_for(discord_id):
    row = DiscordAccount.objects.select_related("user").filter(discord_id=str(discord_id)).first()
    return row if row and row.user.is_active else None


def problem_for(user):
    """Why this account may not play right now, or ""."""
    from .account_security import active_restriction
    if not user.is_active:
        return gettext("Kontoen finnes ikke lenger.")
    if active_restriction(user):
        return gettext("Kontoen er sperret. Kontakt support på nettsiden.")
    return ""


def _hash(code):
    return sha256(code.encode()).hexdigest()


def make_code(person, purpose, *, guild_id=""):
    """A one-time address for this Discord user; returns the full URL."""
    if purpose not in AGES:
        raise ValueError("unknown purpose")
    now = timezone.now()
    DiscordLinkCode.objects.filter(expires_at__lt=now - timedelta(days=1)).delete()
    code = secrets.token_urlsafe(32)
    DiscordLinkCode.objects.create(code_hash=_hash(code), purpose=purpose, discord_id=person["id"],
                                   username=person.get("username", ""), guild_id=str(guild_id or ""),
                                   expires_at=now + AGES[purpose])
    return settings.ACCOUNT_SITE_URL.rstrip("/") + reverse("discord_code", args=[purpose, code])


def find_code(code, purpose):
    """The unused, unexpired row for this code (not yet spent)."""
    if not isinstance(code, str) or not 20 <= len(code) <= 100:
        return None
    return DiscordLinkCode.objects.filter(code_hash=_hash(code), purpose=purpose, used_at__isnull=True,
                                          expires_at__gt=timezone.now()).first()


def spend_code(row):
    """True once: the first caller gets the code, a repeat gets False."""
    return bool(DiscordLinkCode.objects.filter(pk=row.pk, used_at__isnull=True).update(used_at=timezone.now()))


def login_allowed(user):
    """The Discord login link is for ordinary player accounts only."""
    from .email_factor_models import EmailSecondFactor
    from .two_factor_models import AdminSecondFactor
    return (user.is_active and not user.is_staff and not user.is_superuser
            and not AdminSecondFactor.objects.filter(user=user).exists()
            and not EmailSecondFactor.objects.filter(user=user).exists())


def _username_from(name):
    from .account_deletion import is_reserved_username
    base = re.sub(r"[^\w.@+-]", "", str(name or "").replace(" ", "_"))[:30] or "spiller"
    if is_reserved_username(base):
        base = "d-" + base
    model = get_user_model()
    candidate = base
    for number in range(2, 200):
        if not model.objects.filter(username__iexact=candidate).exists():
            return candidate
        candidate = f"{base}-{number}"
    return f"{base}-{secrets.token_hex(3)}"


def create_account(person):
    """A new account for this Discord user, who accepted the terms in Discord."""
    from .account_models import AccountSecurity
    from .account_security import consume_limit
    if account_for(person["id"]) or DiscordAccount.objects.filter(discord_id=person["id"]).exists():
        raise ValueError(gettext("Discord-brukeren din er allerede koblet til en konto."))
    for _attempt in range(3):
        try:
            with transaction.atomic():
                if not consume_limit("registration:site", "site", limit=settings.REGISTRATIONS_PER_HOUR, seconds=3600):
                    raise ValueError(gettext("Mange oppretter konto akkurat nå. Prøv igjen senere."))
                now = timezone.now()
                # No password and no e-mail: Discord has already checked the
                # person, and the login link from the bot opens the site.
                user = get_user_model().objects.create_user(username=_username_from(person.get("username") or person.get("name")),
                                                            password=None, email="")
                AccountSecurity.objects.create(user=user, requires_email_verification=False,
                                               terms_version=settings.LEGAL_TERMS_VERSION, terms_accepted_at=now)
                return DiscordAccount.objects.create(user=user, discord_id=person["id"], username=person.get("username", ""),
                                                     created_from_discord=True)
        except IntegrityError:
            continue
    raise ValueError(gettext("Kontoen kunne ikke opprettes. Prøv igjen."))


def link(user, row):
    """Connect the site account to the Discord user in the code."""
    problem = problem_for(user)
    if problem:
        raise ValueError(problem)
    with transaction.atomic():
        other = DiscordAccount.objects.select_for_update().filter(discord_id=row.discord_id).exclude(user=user).first()
        if other:
            raise ValueError(gettext("Denne Discord-brukeren er allerede koblet til en annen EnvoyAtlas-konto. Koble den fra der først."))
        if not spend_code(row):
            raise ValueError(gettext("Lenken er allerede brukt. Be om en ny med /envoyatlas account."))
        account, _ = DiscordAccount.objects.update_or_create(user=user, defaults={
            "discord_id": row.discord_id, "username": row.username, "linked_at": timezone.now(), "direct_messages": True})
    return account


def can_unlink(user):
    """Only when the person can still log in without Discord."""
    from .account_models import GoogleIdentity
    return user.has_usable_password() or GoogleIdentity.objects.filter(user=user).exists()


def unlink(user):
    if not can_unlink(user):
        raise ValueError(gettext("Kontoen har bare Discord som innlogging. Legg til e-post og lag et passord først, ellers mister du kontoen."))
    DiscordAccount.objects.filter(user=user).delete()
