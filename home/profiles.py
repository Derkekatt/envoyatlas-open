"""Public identity and expiring activity; never expose private email or last-seen."""
from django.utils.translation import gettext, gettext_lazy
from datetime import timedelta
import uuid

import cv2
import numpy as np
from django.core.files.base import ContentFile
from django.db import transaction
from django.db.models import Q
from django.templatetags.static import static
from django.utils import timezone

from .cosmetics import EMPTY as EMPTY_COSMETICS, shown as shown_cosmetics
from .image_import import _encoded_dimensions
from .social_models import Profile

PRESENCE_TTL = timedelta(minutes=3)
HEARTBEAT_INTERVAL = timedelta(seconds=60)
MAX_AVATAR_BYTES = 2 * 1024 * 1024


def party_is_anonymous(party):
    rules = getattr(party, "rules", {}) or {}
    keys = ("anonymous", "anonymous_players", "hide_identities", "hide_player_identities")
    return any(bool(source.get(key)) for source in (rules, rules.get("privacy", {})) if isinstance(source, dict) for key in keys)


def chat_is_anonymous(party):
    """The party chat shows countries instead of names (party rule), or the
    whole party hides identities."""
    rules = getattr(party, "rules", {}) or {}
    chat = rules.get("chat")
    return party_is_anonymous(party) or isinstance(chat, dict) and chat.get("anonymous") is True


def public_profile(user, party=None, nation=None, *, anonymous=None):
    if anonymous is None:
        anonymous = party is not None and party_is_anonymous(party)
    if party is not None and anonymous:
        if isinstance(nation, dict):
            name = nation.get("name", gettext('Spiller'))
        else:
            nations = (getattr(party, "setup_snapshot", {}) or {}).get("nations", [])
            name = next((row.get("name", gettext('Spiller')) for row in nations if row.get("id") == nation), gettext('Spiller'))
        return {"user_id": None, "display_name": name, "avatar_url": static("home/default-avatar.svg"), "active": None,
                "role_label": "", **EMPTY_COSMETICS}
    from .account_deletion import is_deleted_account
    if is_deleted_account(user):
        # The owner deleted the account: shared history keeps a neutral label.
        return {"user_id": None, "display_name": gettext('Slettet bruker'), "avatar_url": static("home/default-avatar.svg"),
                "active": None, "role_label": "", **EMPTY_COSMETICS}
    try:
        profile = user.public_profile
    except Profile.DoesNotExist:
        profile = None
    active = None
    if profile and profile.show_presence:
        active = bool(profile.last_active and profile.last_active >= timezone.now() - PRESENCE_TTL)
    elif profile is None:
        active = False
    return {"user_id": user.pk, "display_name": (profile.display_name if profile else "") or user.get_username(),
            "avatar_url": profile.avatar.url if profile and profile.avatar else static("home/default-avatar.svg"), "active": active,
            "role_label": (gettext('Administrator') if user.is_active and user.is_superuser else
                           gettext('Moderator') if user.is_active and user.is_staff and user.has_perm("home.review_report") else ""),
            # The chosen profile frame and tag (home/cosmetics.py).
            **shown_cosmetics(profile)}


def heartbeat(user):
    now = timezone.now()
    profile, _ = Profile.objects.get_or_create(user=user)
    if profile.show_presence:
        Profile.objects.filter(pk=profile.pk).filter(
            Q(last_active__lt=now - HEARTBEAT_INTERVAL) | Q(last_active__isnull=True)
        ).update(last_active=now)


def normalized_avatar(upload):
    if upload.size > MAX_AVATAR_BYTES:
        raise ValueError(gettext('Profilbildet er for stort. Velg PNG/JPG på høyst 2 MB.'))
    raw = upload.read(MAX_AVATAR_BYTES + 1)
    if len(raw) > MAX_AVATAR_BYTES:
        raise ValueError(gettext('Profilbildet er for stort. Maksimum er 2 MB.'))
    dimensions = _encoded_dimensions(raw)
    if dimensions is None or min(dimensions) < 1:
        raise ValueError(gettext('Filen må inneholde et gyldig PNG- eller JPG-bilde.'))
    width, height = dimensions
    if max(width, height) > 4096 or width * height > 16_000_000:
        raise ValueError(gettext('Bildet må være høyst 4096 piksler per side og 16 megapiksler.'))
    try:
        image = cv2.imdecode(np.frombuffer(raw, dtype=np.uint8), cv2.IMREAD_COLOR | cv2.IMREAD_IGNORE_ORIENTATION)
        if image is None:
            raise ValueError(gettext('Bildet kunne ikke leses. Velg et gyldig PNG/JPG-bilde.'))
        h, w = image.shape[:2]
        if (w, h) != dimensions:
            raise ValueError(gettext('Bildets størrelse stemmer ikke med bildeinnholdet.'))
        # Re-encoding removes EXIF and all original metadata. Preserve aspect ratio.
        scale = min(1, 192 / max(w, h))
        image = cv2.resize(image, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
        valid, encoded = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 88])
        if not valid:
            raise ValueError(gettext('Bildet kunne ikke lagres.'))
        return ContentFile(encoded.tobytes(), name=f"{uuid.uuid4().hex}.jpg")
    except cv2.error as error:
        raise ValueError(gettext('Bildet kunne ikke leses. Velg et gyldig PNG/JPG-bilde.')) from error


def update_profile(user, *, display_name, show_presence, avatar=None, remove_avatar=False):
    name = display_name.strip()
    if not name or len(name) > 80:
        raise ValueError(gettext('Visningsnavnet må ha mellom 1 og 80 tegn.'))
    image = normalized_avatar(avatar) if avatar else None
    with transaction.atomic():
        profile, _ = Profile.objects.select_for_update().get_or_create(user=user)
        from .moderation_service import active_actions
        if name == profile.display_name and active_actions(kind="name_change", user=user).exists():
            raise ValueError(gettext('Velg et nytt visningsnavn. Det nåværende navnet oppfyller ikke kravet om navneendring.'))
        old_name, storage = profile.avatar.name, profile.avatar.storage
        profile.display_name, profile.show_presence = name, bool(show_presence)
        if not show_presence:
            profile.last_active = None
        if image:
            profile.avatar.save(image.name, image, save=False)
        elif remove_avatar:
            profile.avatar = ""
        profile.save()
        from .moderation_models import ModerationAction
        for action in active_actions(kind="name_change", user=user):
            ModerationAction.objects.create(actor=user, user=user, kind="revoke", reversal_of=action,
                                             reason=gettext('Brukeren har lagret et nytt visningsnavn.'))
        if old_name and old_name != profile.avatar.name:
            transaction.on_commit(lambda: storage.delete(old_name))
    return profile
