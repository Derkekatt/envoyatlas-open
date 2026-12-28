"""«Støtt oss» (12 December 2026): the link to Buy Me a Coffee and the thanks.

Payment never happens on EnvoyAtlas (payment stays off, see CLAUDE.md). The
page «Støtt EnvoyAtlas» links to the creator page on Buy Me a Coffee. The
supporter writes their EnvoyAtlas user name in the message there, and an
administrator gives the «Støttespiller» tag and the supporter frame on
Administrasjon → Støtt oss. As with all cosmetics, the user chooses on the
account page whether to show them.

The link is one field on the site row (SiteEmailConfiguration.support_url),
set by an administrator on the same page. While it is empty, the menu button
is hidden and the page says that support is not available yet.
"""
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.utils.translation import gettext

from .cosmetics import CosmeticError, grant, revoke

SUPPORTER_ITEMS = ("tag-supporter", "frame-supporter")
SOURCE = "support"
MAX_URL = 300


def clean_support_url(value):
    """The link as it is saved: "" or a plain https address. Raises ValidationError."""
    value = (value or "").strip()
    if not value:
        return ""
    if len(value) > MAX_URL:
        raise ValidationError(gettext('Lenken kan ha høyst %(max)s tegn.') % {"max": MAX_URL})
    try:
        URLValidator(schemes=["https"])(value)
    except ValidationError:
        raise ValidationError(gettext('Skriv en hel adresse som begynner med https://, for eksempel https://buymeacoffee.com/navn.')) from None
    parts = urlsplit(value)
    if parts.username or parts.password:
        raise ValidationError(gettext('Lenken kan ikke inneholde brukernavn eller passord.'))
    return value


def support_url(config=None):
    """The saved link, or "" when none is set (or it is not a valid https address)."""
    if config is None:
        from .site_email import email_configuration
        config = email_configuration()
    try:
        return clean_support_url(getattr(config, "support_url", ""))
    except ValidationError:
        return ""


def save_support_url(actor, value):
    """Save the link on the site row; creates the row from today's values if it is missing."""
    from .site_email import email_configuration
    from .support_models import SiteEmailConfiguration
    url = clean_support_url(value)
    with transaction.atomic():
        row = SiteEmailConfiguration.objects.select_for_update().filter(pk=1).first()
        if row is None:
            # The fallback (settings) values, so mail and the site name stay as they are.
            current = email_configuration()
            row = SiteEmailConfiguration(site_name=current.site_name, from_email=current.from_email or "",
                                         from_name=current.from_name or "")
        row.support_url = url
        row.updated_by = actor
        row.save()
    return url


def is_supporter(user):
    from .cosmetics_models import UserCosmetic
    return bool(getattr(user, "is_authenticated", False)) and UserCosmetic.objects.filter(user=user, key__in=SUPPORTER_ITEMS).exists()


def thank(actor, user, note=""):
    """Give the tag and the frame (the ones the user does not have yet)."""
    from .cosmetics_models import UserCosmetic
    with transaction.atomic():
        have = set(UserCosmetic.objects.filter(user=user, key__in=SUPPORTER_ITEMS).values_list("key", flat=True))
        missing = [key for key in SUPPORTER_ITEMS if key not in have]
        if not missing:
            raise CosmeticError(gettext('Brukeren har allerede merket og rammen for støttespillere.'))
        for key in missing:
            grant(actor, user, key, note=note, source=SOURCE)
    return missing


def unthank(actor, user):
    """Take the tag and the frame back; if the user shows them, they are taken off."""
    from .cosmetics_models import UserCosmetic
    with transaction.atomic():
        have = [key for key in SUPPORTER_ITEMS if UserCosmetic.objects.filter(user=user, key=key).exists()]
        if not have:
            raise CosmeticError(gettext('Brukeren har ikke merket eller rammen for støttespillere.'))
        for key in have:
            revoke(actor, user, key)
    return have


def supporters(limit=200):
    """Users who own the tag or the frame, newest first."""
    from .cosmetics_models import UserCosmetic
    from .profiles import public_profile
    rows = (UserCosmetic.objects.filter(key__in=SUPPORTER_ITEMS).select_related("user", "granted_by")
            .order_by("-granted_at", "-id"))
    result = {}
    for row in rows:
        entry = result.get(row.user_id)
        if entry is None:
            if len(result) >= limit:
                continue
            entry = result[row.user_id] = {"user": row.user, "keys": [], "granted_at": row.granted_at,
                                           "granted_by": row.granted_by, "note": row.note}
        entry["keys"].append(row.key)
    for entry in result.values():
        entry["profile"] = public_profile(entry["user"])
    return list(result.values())
