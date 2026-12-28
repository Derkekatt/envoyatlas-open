"""Authorized raster media; uploaded files never bypass application access rules."""
from django.utils.translation import gettext, gettext_lazy
from pathlib import Path, PurePosixPath

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.http import FileResponse, Http404
from django.views.decorators.http import require_safe

from .image_import import MAX_IMAGE_BYTES, _encoded_dimensions
from .models import MapImportDraft, MapTemplate
from .map_source_storage import MAP_IMAGE_DIRECTORIES
from .social_models import Profile


def _source_access(request, rows):
    user = request.user
    if user.is_authenticated:
        if user.is_staff:
            return rows.exists()
        if rows.filter(owner=user).exists():
            return True
    # Preserve the existing local, ownerless workshop. This exception does not
    # apply to account-owned maps, and is disabled outside development.
    return bool(user.is_authenticated and settings.DEBUG and request.META.get("REMOTE_ADDR") in {"127.0.0.1", "::1"}
                and rows.filter(owner__isnull=True).exists())


def _raster_header(stream, size):
    """Read only enough metadata to identify a bounded PNG/JPEG upload.

    A JPEG may have large EXIF segments before its dimensions, so grow the
    header up to the existing upload bound rather than assuming 64 KiB is enough.
    """
    if not 0 < size <= MAX_IMAGE_BYTES:
        return None
    header = stream.read(min(24, size))
    while _encoded_dimensions(header) is None and len(header) < size:
        if not header.startswith(b"\xff\xd8"):
            return None
        remaining = min(max(4096, len(header)), size - len(header))
        chunk = stream.read(remaining)
        if not chunk:
            return None
        header += chunk
    stream.seek(0)
    return header if _encoded_dimensions(header) is not None else None


@require_safe
def protected_media(request, path):
    parts = PurePosixPath(path)
    if not path or "\\" in path or parts.is_absolute() or any(p in {".", ".."} for p in parts.parts):
        raise Http404
    # Only files referenced by an allowed model row are eligible. Published
    # start setups share frozen vectors, never the private original image.
    allowed = False
    storage = None
    if parts.parts[0] == "profile_avatars":
        allowed = Profile.objects.filter(avatar=path).exists()
        storage = Profile._meta.get_field("avatar").storage
    elif parts.parts[0] in MAP_IMAGE_DIRECTORIES:
        # An approved import keeps its immutable original path; a directory
        # name is not a lifecycle or access rule. Copies may share that path.
        allowed = _source_access(request, MapTemplate.objects.filter(source_image=path))
        if not allowed:
            draft_maps = MapImportDraft.objects.filter(source_image=path).values("map_template_id")
            allowed = _source_access(request, MapTemplate.objects.filter(pk__in=draft_maps))
        storage = MapTemplate._meta.get_field("source_image").storage
    if not allowed:
        raise Http404
    # Preserve local symlink containment. Object storage has no local path and
    # is accessed only through the FileField's authorised storage backend.
    if isinstance(storage, FileSystemStorage):
        root = Path(storage.location).resolve()
        if not Path(storage.path(path)).resolve().is_relative_to(root):
            raise Http404
    stream = None
    try:
        size = storage.size(path)
        if not 0 < size <= MAX_IMAGE_BYTES:
            raise Http404
        stream = storage.open(path, "rb")
        header = _raster_header(stream, size)
        if header is None:
            raise Http404
    except (OSError, ValueError, Http404):
        if stream is not None:
            stream.close()
        raise Http404
    mime = "image/png" if header.startswith(b"\x89PNG\r\n\x1a\n") else "image/jpeg"
    response = FileResponse(stream, content_type=mime)
    response["Content-Disposition"] = 'inline; filename="image.' + ("png" if mime == "image/png" else "jpg") + '"'
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    response["Cache-Control"] = "private, no-store"
    response["Vary"] = "Cookie"
    return response
