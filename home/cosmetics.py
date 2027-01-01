"""Cosmetics ("kosmetikk"): profile frames, tags, country patterns, troops and supply centre markers.

This is the base system. The items are defined here in code. An
administrator gives them to users (moderation tools), and each user chooses
what to show on the account page. There is no way to buy or earn items yet,
and the items below are simple examples. Real art is added later as new
entries here; a frame or tag also gets a CSS rule (social.css), keyed by the
item's key.

- Frame ("profilramme"): a ring around the profile picture.
- Tag ("merke"): a short badge after the name, like the administrator badge.
- Pattern ("landmønster"): drawn over the regions in the player's country
  colour on the game map, in a slightly lighter or darker shade of that
  colour. The tile is an SVG path in a ``size`` x ``size`` square, so a new
  pattern needs no new code.
- Unit ("tropper"): drawn art for the army and the fleet on the game map,
  in the player's country colour.
- Supply centre marker ("SC-punkt"): a drawing in place of the ring on the
  supply centres the player owns on the game map, in the country's colour.

Items can also be drawn in a Krita template and uploaded by an administrator
(home/cosmetic_art.py, CosmeticArt). A published upload is an item like the
ones below; its pictures are served by ``cosmetic_art_image``.

Nothing is shown in anonymous parties, where a rare item could reveal who
plays. Ownership is stored in UserCosmetic; what a user shows is stored on
Profile, so pages that already load the profile need no extra query.
"""
import colorsys
import logging
import re
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.utils.translation import gettext, gettext_lazy

logger = logging.getLogger(__name__)

# Each kind is also the name of its field on Profile.
FRAME, TAG, PATTERN, UNIT, CENTRE = "frame", "tag", "pattern", "unit", "sc"
KINDS = (FRAME, TAG, PATTERN, UNIT, CENTRE)
KIND_LABELS = {FRAME: gettext_lazy('Profilramme'), TAG: gettext_lazy('Merke'), PATTERN: gettext_lazy('Landmønster'),
               UNIT: gettext_lazy('Tropper (hær og flåte)'), CENTRE: gettext_lazy('SC-punkt (forsyningssenter)')}
# Colours an uploaded tag can have; each has a light and a dark variant in cosmetics.css.
TAG_STYLES = {"blue": gettext_lazy('Blå'), "green": gettext_lazy('Grønn'), "purple": gettext_lazy('Lilla'),
              "gold": gettext_lazy('Gull'), "red": gettext_lazy('Rød'), "grey": gettext_lazy('Grå')}
PATTERN_TONES = {"auto": gettext_lazy('Automatisk (lysere på mørke land, mørkere på lyse)'), "lighter": gettext_lazy('Alltid lysere'),
                 "darker": gettext_lazy('Alltid mørkere')}
# An uploaded pattern tile (256 px) covers this many tile units on the map (map-skins.js scales them).
PICTURE_TILE_UNITS = 32
UPLOAD_CACHE_SECONDS = 30
SOURCE_LABELS = {"admin": gettext_lazy('Fra administrator'), "support": gettext_lazy('Takk for støtten (Støtt oss)'),
                 "playtest": gettext_lazy('Takk for at du testet EnvoyAtlas før lanseringen'),
                 "pioneer": gettext_lazy('Takk for at du ble med i 2026')}
EMPTY = {"frame": "", "tag": "", "tag_label": "", "frame_art": "", "tag_icon": "", "tag_style": ""}


@dataclass(frozen=True)
class Item:
    key: str
    kind: str
    name: object                # on the account and administrator pages
    label: object = ""          # tag: the text after the name
    tile: tuple = ()            # pattern: (size, rotation in degrees, SVG path in the tile)
    tone: str = "auto"          # pattern: "auto", "lighter" or "darker"
    art: tuple = ()             # uploaded: ((part, picture URL), ...)
    style: str = ""             # uploaded tag: a colour in TAG_STYLES
    uploaded: bool = False

    def url(self, part):
        return dict(self.art).get(part, "")


class Localized:
    """An uploaded name or tag text: Norwegian or English after the active language."""

    def __init__(self, nb, en):
        self.nb, self.en = nb, en

    def __str__(self):
        from django.utils.translation import get_language
        return self.en if (get_language() or "").lower().startswith("en") else self.nb

    def __bool__(self):
        return bool(self.nb or self.en)


ITEMS = (
    Item("frame-gold", FRAME, gettext_lazy('Gullramme')),
    Item("frame-silver", FRAME, gettext_lazy('Sølvramme')),
    Item("frame-bronze", FRAME, gettext_lazy('Bronseramme')),
    # «Støtt oss» (12 December 2026): given together with tag-supporter, see home/support_us.py.
    Item("frame-supporter", FRAME, gettext_lazy('Støttespillerramme')),
    # The first users (14 December 2026), see home/early_thanks.py: the playtesters get this frame with
    # tag-beta, and everyone who joins in 2026 gets the pioneer frame.
    Item("frame-beta", FRAME, gettext_lazy('Betatesterramme')),
    Item("frame-pioneer-2026", FRAME, gettext_lazy('Pionerramme 2026')),
    Item("tag-vip", TAG, gettext_lazy('VIP-merke'), label=gettext_lazy('VIP')),
    Item("tag-supporter", TAG, gettext_lazy('Støttespillermerke'), label=gettext_lazy('Støttespiller')),
    Item("tag-beta", TAG, gettext_lazy('Betatestermerke'), label=gettext_lazy('Betatester')),
    Item("pattern-stripes", PATTERN, gettext_lazy('Striper'), tile=(10, 0, "M0 0H10V3.5H0Z")),
    Item("pattern-dots", PATTERN, gettext_lazy('Prikker'), tile=(10, 0, "M3 5A2 2 0 1 0 7 5A2 2 0 1 0 3 5Z")),
    Item("pattern-grid", PATTERN, gettext_lazy('Rutenett'), tile=(10, 0, "M0 0H10V1.4H0ZM0 1.4H1.4V10H0Z")),
)
REGISTRY = {entry.key: entry for entry in ITEMS}


class CosmeticError(ValueError):
    pass


_uploads = {"at": None, "items": {}}


def art_item(art):
    """A CosmeticArt row as a registry item."""
    from django.urls import reverse
    urls = tuple((part, reverse("cosmetic_art_image", args=[digest])) for part, digest in sorted((art.pictures or {}).items()))
    return Item(art.key, art.kind, Localized(art.name_nb, art.name_en), label=Localized(art.label_nb, art.label_en),
                tile=(PICTURE_TILE_UNITS, 0, "") if art.kind == PATTERN else (),
                tone=art.style if art.kind == PATTERN and art.style in PATTERN_TONES else "auto",
                art=urls, style=art.style if art.kind == TAG and art.style in TAG_STYLES else "", uploaded=True)


def invalidate_uploads():
    """Read the published uploads again (this process; others within UPLOAD_CACHE_SECONDS)."""
    _uploads["at"] = None


def _published():
    import time
    from .cosmetics_models import CosmeticArt
    now = time.monotonic()
    if _uploads["at"] is None or now - _uploads["at"] > UPLOAD_CACHE_SECONDS:
        rows = CosmeticArt.objects.filter(status=CosmeticArt.PUBLISHED, kind__in=KINDS).order_by("kind", "published_at", "pk")
        _uploads["items"] = {row.key: art_item(row) for row in rows}
        _uploads["at"] = now
    return _uploads["items"]


def item(key, kind=None):
    """The item for ``key`` (of ``kind``): in the code or a published upload, else None."""
    found = REGISTRY.get(key or "")
    if found is None and key:
        found = _published().get(key)
        if found is None and "-art-" in key:
            # Published since the last read in this process: read again once.
            from .cosmetics_models import CosmeticArt
            if CosmeticArt.objects.filter(key=key, status=CosmeticArt.PUBLISHED).exists():
                invalidate_uploads()
                found = _published().get(key)
    return found if found is not None and (kind is None or found.kind == kind) else None


def items(kind=None):
    return [entry for entry in (*ITEMS, *_published().values()) if kind is None or entry.kind == kind]


def shown(profile):
    """The frame and tag a profile shows, for public_profile()."""
    if profile is None:
        return dict(EMPTY)
    frame, tag = item(profile.frame, FRAME), item(profile.tag, TAG)
    return {"frame": frame.key if frame else "", "tag": tag.key if tag else "", "tag_label": str(tag.label) if tag else "",
            "frame_art": frame.url("frame") if frame else "", "tag_icon": tag.url("icon") if tag else "",
            "tag_style": tag.style if tag else ""}


def owned(user):
    """The registry items a user owns, per kind, in registry order."""
    from .cosmetics_models import UserCosmetic
    keys = set(UserCosmetic.objects.filter(user=user).values_list("key", flat=True))
    return {kind: [entry for entry in items(kind) if entry.key in keys] for kind in KINDS}


def _administrator(actor):
    if not (actor is not None and actor.is_active and actor.is_superuser):
        raise CosmeticError(gettext('Bare administratorer kan dele ut eller fjerne kosmetikk.'))


def grant(actor, user, key, *, note="", source="admin"):
    """Give ``user`` the item ``key``. It is not shown until the user chooses it."""
    from .account_deletion import is_deleted_account
    from .cosmetics_models import UserCosmetic
    _administrator(actor)
    entry = item(key)
    if entry is None:
        raise CosmeticError(gettext('Ukjent kosmetikk.'))
    if not user.is_active or is_deleted_account(user):
        raise CosmeticError(gettext('Kontoen er slettet eller deaktivert.'))
    try:
        with transaction.atomic():
            row = UserCosmetic.objects.create(user=user, key=entry.key, source=source,
                                              note=(note or "").strip()[:200], granted_by=actor)
    except IntegrityError as error:
        raise CosmeticError(gettext('Brukeren har allerede denne kosmetikken.')) from error
    logger.info(gettext('Kosmetikk %(key)s ble gitt til bruker %(user)s av %(actor)s.'),
                {"key": entry.key, "user": user.pk, "actor": actor.pk})
    return row


def revoke(actor, user, key):
    """Take an item back. If the user shows it, it is taken off at once."""
    from .cosmetics_models import UserCosmetic
    from .social_models import Profile
    _administrator(actor)
    with transaction.atomic():
        # The same lock as equip(), so an item cannot be put on while it is taken back.
        list(Profile.objects.select_for_update().filter(user=user))
        deleted, _ = UserCosmetic.objects.filter(user=user, key=key).delete()
        if not deleted:
            raise CosmeticError(gettext('Brukeren har ikke denne kosmetikken.'))
        for kind in KINDS:
            Profile.objects.filter(user=user, **{kind: key}).update(**{kind: ""})
    logger.info(gettext('Kosmetikk %(key)s ble fjernet fra bruker %(user)s av %(actor)s.'),
                {"key": key, "user": user.pk, "actor": actor.pk})


def equip(user, choices):
    """Choose what to show: ``choices`` maps a kind to an owned key, or "" for none."""
    from .cosmetics_models import UserCosmetic
    from .social_models import Profile
    changes = {}
    for kind, key in choices.items():
        key = (key or "").strip()
        if kind not in KINDS or (key and item(key, kind) is None):
            raise CosmeticError(gettext('Ukjent kosmetikk.'))
        changes[kind] = key
    if not changes:
        return
    with transaction.atomic():
        Profile.objects.select_for_update().get_or_create(user=user)
        wanted = {key for key in changes.values() if key}
        if wanted - set(UserCosmetic.objects.filter(user=user, key__in=wanted).values_list("key", flat=True)):
            raise CosmeticError(gettext('Du kan bare velge kosmetikk du eier.'))
        # Only these columns, so a profile saved at the same time is kept.
        Profile.objects.filter(user=user).update(**changes)


_HEX = re.compile(r"^#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})$")


def shade(color, tone="auto", amount=.14):
    """The country colour a little lighter or darker, as #rrggbb.

    "auto" makes light colours darker and dark colours lighter, so the
    pattern is always visible. None for a colour that is not #rgb or #rrggbb.
    """
    match = _HEX.match(str(color or "").strip())
    if not match:
        return None
    value = match.group(1)
    if len(value) == 3:
        value = "".join(character * 2 for character in value)
    red, green, blue = (int(value[index:index + 2], 16) / 255 for index in (0, 2, 4))
    if tone not in {"lighter", "darker"}:
        tone = "darker" if .299 * red + .587 * green + .114 * blue >= .5 else "lighter"
    hue, lightness, saturation = colorsys.rgb_to_hls(red, green, blue)
    lightness = max(0., lightness - amount) if tone == "darker" else min(1., lightness + amount)
    return "#" + "".join(f"{round(part * 255):02x}" for part in colorsys.hls_to_rgb(hue, lightness, saturation))


def pattern_payload(key, color, entry=None):
    """What the map draws for one country, or None. ``entry`` instead of ``key`` for a draft."""
    entry = entry or item(key, PATTERN)
    tint = shade(color, entry.tone) if entry and entry.tile else None
    if tint is None:
        return None
    size, rotate, path = entry.tile
    if entry.uploaded:
        image = entry.url("tile")
        return {"key": entry.key, "color": tint, "size": size, "rotate": rotate, "image": image} if image else None
    return {"key": entry.key, "color": tint, "size": size, "rotate": rotate, "d": path}


def unit_payload(key, entry=None):
    """The pictures the map draws for one country's units, or None. ``entry`` instead of ``key`` for a draft."""
    entry = entry or item(key, UNIT)
    if entry is None or entry.kind != UNIT:
        return None
    payload = {side: {"tone": entry.url(f"{side}_tone"), "fixed": entry.url(f"{side}_fixed")} for side in ("army", "fleet")}
    return {"key": entry.key, **payload} if all(payload[side]["tone"] and payload[side]["fixed"] for side in payload) else None


def centre_payload(key, entry=None):
    """The pictures the map draws on one country's supply centres, or None. ``entry`` instead of ``key`` for a draft."""
    entry = entry or item(key, CENTRE)
    if entry is None or entry.kind != CENTRE or not (entry.url("tone") and entry.url("fixed")):
        return None
    return {"key": entry.key, "tone": entry.url("tone"), "fixed": entry.url("fixed")}


def nation_cosmetics(party):
    """What the game views draw, from the players' choices: three {nation id: ...} with the
    patterns, the unit pictures and the supply centre markers.

    All are empty in anonymous parties. One query per call.
    """
    from django.db.models import Q
    from .models import PartyParticipant
    from .profiles import party_is_anonymous
    patterns, units, centres = {}, {}, {}
    if party_is_anonymous(party):
        return patterns, units, centres
    colors = {row["id"]: row.get("color", "") for row in (party.setup_snapshot or {}).get("nations", []) if row.get("id")}
    if not colors:
        return patterns, units, centres
    rows = (PartyParticipant.objects.filter(party=party, nation__in=list(colors), user__is_active=True)
            .filter(Q(user__public_profile__pattern__gt="") | Q(user__public_profile__unit__gt="") | Q(user__public_profile__sc__gt=""))
            .values_list("nation", "user__public_profile__pattern", "user__public_profile__unit", "user__public_profile__sc"))
    for nation, pattern, unit, centre in rows:
        for chosen, payload in ((patterns, pattern and pattern_payload(pattern, colors.get(nation))),
                                (units, unit and unit_payload(unit)), (centres, centre and centre_payload(centre))):
            if payload:
                chosen[nation] = payload
    return patterns, units, centres


def nation_skins(party):
    """{nation id: pattern} for the game views (see nation_cosmetics)."""
    return nation_cosmetics(party)[0]


def preview_pattern(key, color="#4f7cac", entry=None, px=40):
    """A pattern on a sample colour, for the account and administrator pages (``px`` wide)."""
    payload = pattern_payload(key, color, entry)
    if not payload:
        return None
    if payload.get("image"):
        # A drawn tile is shown about two times across the preview.
        payload["size"] = 20
    return {**payload, "base": color, "px": px, "id": f"{payload['key']}-{color.lstrip('#').lower()}-{px}"}


def unit_tint(color):
    """An SVG feColorMatrix that multiplies a grey picture with ``color``: white becomes the colour."""
    match = _HEX.match(str(color or "").strip())
    value = match.group(1) if match else "698d78"
    if len(value) == 3:
        value = "".join(character * 2 for character in value)
    red, green, blue = (int(value[index:index + 2], 16) / 255 for index in (0, 2, 4))
    return f"{red:.4f} 0 0 0 0 0 {green:.4f} 0 0 0 0 0 {blue:.4f} 0 0 0 0 0 1 0"


def preview_units(key, color="#3f7cc4", entry=None, px=72):
    """The army and the fleet in a sample colour, for the account and administrator pages."""
    payload = unit_payload(key, entry)
    if not payload:
        return None
    return {**payload, "color": color, "matrix": unit_tint(color), "px": px, "px_half": px // 2,
            "id": f"{payload['key']}-{color.lstrip('#').lower()}-{px}"}


def preview_centre(key, color="#3f7cc4", entry=None, px=24):
    """A supply centre marker on its country's colour, as on the map, for the account and administrator pages."""
    payload = centre_payload(key, entry)
    if not payload:
        return None
    return {**payload, "color": color, "matrix": unit_tint(color), "px": px, "place": (40 - px) // 2,
            "id": f"{payload['key']}-{color.lstrip('#').lower()}-{px}"}
