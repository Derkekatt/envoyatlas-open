"""Links to EnvoyAtlas on other sites (15 December 2026).

An administrator pastes the addresses of the Discord server and the channels
on YouTube, TikTok, X and Reddit on Administrasjon → Lenker til fellesskapet.
They are kept on the one site row (like the Buy Me a Coffee link), shown at
the foot of every page and on the About page. An empty field is left out.

Each link must be a plain https address on that platform's own site, so a
mistyped or pasted look-alike address is refused before anyone sees it.
"""
from urllib.parse import urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db import transaction
from django.utils.translation import gettext, gettext_lazy

MAX_URL = 300

# (field, name shown, the hosts it may point to, an example). The names are
# the platforms' own and are not translated.
PLATFORMS = (
    ("discord_url", "Discord", ("discord.gg", "discord.com"), "https://discord.gg/…"),
    ("youtube_url", "YouTube", ("youtube.com", "youtu.be"), "https://www.youtube.com/@…"),
    ("tiktok_url", "TikTok", ("tiktok.com",), "https://www.tiktok.com/@…"),
    ("x_url", "X", ("x.com", "twitter.com"), "https://x.com/…"),
    ("reddit_url", "Reddit", ("reddit.com",), "https://www.reddit.com/r/…"),
)
FIELDS = tuple(field for field, *_ in PLATFORMS)
# What a visitor finds there, on the front page.
ABOUT = {
    "discord_url": gettext_lazy("Finn motspillere, vis fram kart og still spørsmål."),
    "youtube_url": gettext_lazy("Videoer om spillet og kartene."),
    "tiktok_url": gettext_lazy("Korte klipp av kart og partier."),
    "x_url": gettext_lazy("Nyheter og små oppdateringer."),
    "reddit_url": gettext_lazy("Innlegg om kart og varianter."),
}


def _platform(field):
    for row in PLATFORMS:
        if row[0] == field:
            return row
    raise KeyError(field)


def clean_link(field, value):
    """The link as it is saved: "" or an https address on the platform. Raises ValidationError."""
    _, name, hosts, example = _platform(field)
    value = (value or "").strip()
    if not value:
        return ""
    if len(value) > MAX_URL:
        raise ValidationError(gettext('Lenken kan ha høyst %(max)s tegn.') % {"max": MAX_URL})
    try:
        URLValidator(schemes=["https"])(value)
    except ValidationError:
        raise ValidationError(gettext('Skriv en hel adresse som begynner med https://, for eksempel %(example)s.')
                              % {"example": example}) from None
    parts = urlsplit(value)
    if parts.username or parts.password:
        raise ValidationError(gettext('Lenken kan ikke inneholde brukernavn eller passord.'))
    host = (parts.hostname or "").lower()
    if parts.port or not any(host == allowed or host.endswith("." + allowed) for allowed in hosts):
        raise ValidationError(gettext('Lenken må gå til %(platform)s, for eksempel %(example)s.')
                              % {"platform": name, "example": example})
    return value


def community_links(config=None):
    """The saved links in a fixed order: [{"name", "url", "field", "about"}]; empty or invalid ones are left out."""
    if config is None:
        from .site_email import email_configuration
        config = email_configuration()
    links = []
    for field, name, *_ in PLATFORMS:
        try:
            url = clean_link(field, getattr(config, field, ""))
        except ValidationError:
            url = ""
        if url:
            links.append({"name": name, "url": url, "field": field, "about": ABOUT[field]})
    return links


def save_community_links(actor, values):
    """Save all five links on the site row (the row is created from today's values if missing)."""
    from .site_email import email_configuration
    from .support_models import SiteEmailConfiguration
    cleaned = {field: clean_link(field, values.get(field, "")) for field in FIELDS}
    with transaction.atomic():
        row = SiteEmailConfiguration.objects.select_for_update().filter(pk=1).first()
        if row is None:
            # The fallback (settings) values, so mail and the site name stay as they are.
            current = email_configuration()
            row = SiteEmailConfiguration(site_name=current.site_name, from_email=current.from_email or "",
                                         from_name=current.from_name or "")
        for field, url in cleaned.items():
            setattr(row, field, url)
        row.updated_by = actor
        row.save()
    return cleaned
