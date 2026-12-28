"""Uploaded cosmetic art: create, replace, rename, publish and delete (administrators only).

The file is read by home/cosmetic_art.py. The web pictures and the uploaded
file are stored in CosmeticArtImage; a picture's address contains its digest,
so browsers may keep it. A new file gives new addresses, and the old pictures
are kept, so pages that are already open keep working. An upload starts as a
draft that only administrators see. A published item can be given to users,
and can no longer be deleted, only get a new file.
"""
import hashlib
import io
import logging

from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import gettext

from .cosmetic_art import MAX_UPLOAD_BYTES, ArtError, process
from .cosmetics import (KINDS, PATTERN, PATTERN_TONES, REGISTRY, TAG, TAG_STYLES, CosmeticError, _administrator,
                        invalidate_uploads)
from .cosmetics_models import CosmeticArt, CosmeticArtImage, UserCosmetic

logger = logging.getLogger(__name__)


def _digest(data):
    return hashlib.sha256(data).hexdigest()[:32]


def _key(kind, name):
    base = slugify(name)[:36].strip("-") or "art"
    key, number = f"{kind}-art-{base}", 2
    while key in REGISTRY or CosmeticArt.objects.filter(key=key).exists():
        key, number = f"{kind}-art-{base}-{number}", number + 1
    return key


def clean_texts(kind, *, name_nb, name_en, label_nb="", label_en="", style=""):
    """The names (and for a tag its text and colour) checked: both languages are needed."""
    texts = {"name_nb": (name_nb or "").strip()[:80], "name_en": (name_en or "").strip()[:80],
             "label_nb": (label_nb or "").strip()[:40] if kind == TAG else "",
             "label_en": (label_en or "").strip()[:40] if kind == TAG else ""}
    if not texts["name_nb"] or not texts["name_en"]:
        raise CosmeticError(gettext('Skriv navnet både på norsk og engelsk.'))
    if kind == TAG and (not texts["label_nb"] or not texts["label_en"]):
        raise CosmeticError(gettext('Skriv teksten i merket både på norsk og engelsk.'))
    if kind == TAG:
        texts["style"] = style if style in TAG_STYLES else "blue"
    elif kind == PATTERN:
        texts["style"] = style if style in PATTERN_TONES else "auto"
    else:
        texts["style"] = ""
    return texts


def _read(kind, upload):
    source = upload.read(MAX_UPLOAD_BYTES + 1)
    if len(source) > MAX_UPLOAD_BYTES:
        raise ArtError(gettext('Filen er for stor (over 20 MB).'))
    return source, process(kind, io.BytesIO(source))


def _store(art, source, result):
    pictures = {}
    for part, data in result.pictures.items():
        digest = _digest(data)
        CosmeticArtImage.objects.create(art=art, part=part, digest=digest, data=data)
        pictures[part] = digest
    # Only the newest uploaded file is kept (for reading again later); old pictures stay for open pages.
    art.images.filter(part="source").delete()
    CosmeticArtImage.objects.create(art=art, part="source", digest=_digest(source), data=source)
    art.pictures, art.warnings = pictures, list(result.warnings)


def create(actor, kind, upload, **texts):
    """Read ``upload`` (a .ora file) as ``kind`` and save it as a draft, or raise ArtError/CosmeticError."""
    _administrator(actor)
    if kind not in KINDS:
        raise CosmeticError(gettext('Ukjent type.'))
    texts = clean_texts(kind, **texts)
    source, result = _read(kind, upload)
    with transaction.atomic():
        art = CosmeticArt.objects.create(key=_key(kind, texts["name_en"]), kind=kind, created_by=actor, **texts)
        _store(art, source, result)
        art.save(update_fields=["pictures", "warnings", "updated_at"])
    invalidate_uploads()
    logger.info(gettext('Kosmetikk %(key)s ble lastet opp av %(actor)s.'), {"key": art.key, "actor": actor.pk})
    return art


def replace(actor, art, upload):
    """A new file for an item (also a published one): owners see the new pictures."""
    _administrator(actor)
    source, result = _read(art.kind, upload)
    with transaction.atomic():
        art = CosmeticArt.objects.select_for_update().get(pk=art.pk)
        _store(art, source, result)
        art.save(update_fields=["pictures", "warnings", "updated_at"])
    invalidate_uploads()
    logger.info(gettext('Kosmetikk %(key)s fikk en ny fil fra %(actor)s.'), {"key": art.key, "actor": actor.pk})
    return art


def update_texts(actor, art, **texts):
    _administrator(actor)
    texts = clean_texts(art.kind, **texts)
    CosmeticArt.objects.filter(pk=art.pk).update(updated_at=timezone.now(), **texts)
    invalidate_uploads()


def publish(actor, art):
    """Make a draft available: it can then be given to users."""
    _administrator(actor)
    if not art.pictures:
        raise CosmeticError(gettext('Gjenstanden har ingen bilder ennå.'))
    CosmeticArt.objects.filter(pk=art.pk, status=CosmeticArt.DRAFT).update(
        status=CosmeticArt.PUBLISHED, published_at=timezone.now(), updated_at=timezone.now())
    invalidate_uploads()
    logger.info(gettext('Kosmetikk %(key)s ble publisert av %(actor)s.'), {"key": art.key, "actor": actor.pk})


def delete_draft(actor, art):
    """Delete an upload that was never published and that nobody owns."""
    _administrator(actor)
    with transaction.atomic():
        art = CosmeticArt.objects.select_for_update().get(pk=art.pk)
        if art.status != CosmeticArt.DRAFT:
            raise CosmeticError(gettext('En publisert gjenstand kan ikke slettes. Last opp en ny fil i stedet.'))
        if UserCosmetic.objects.filter(key=art.key).exists():
            raise CosmeticError(gettext('Noen eier denne gjenstanden, så den kan ikke slettes.'))
        art.delete()
    invalidate_uploads()
