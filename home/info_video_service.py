"""Bounded video uploads and single-range streaming; no external URL fetching."""
from django.utils.translation import gettext, gettext_lazy
from pathlib import PurePosixPath
import re
from urllib.parse import parse_qs, urlsplit

from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.http import FileResponse, Http404, HttpResponse, StreamingHttpResponse

MAX_VIDEO_BYTES = 50 * 1024 * 1024
VIDEO_TYPES = {".mp4": "video/mp4", ".webm": "video/webm"}
YOUTUBE_HOSTS = {"youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be"}
YOUTUBE_ID = re.compile(r"[A-Za-z0-9_-]{11}")


def video_administrator(user):
    return bool(user.is_authenticated and user.is_active and user.is_superuser)


def _video_url_parts(value):
    value = value.strip()
    URLValidator(schemes=["https", "http"])(value)
    try:
        parts = urlsplit(value)
        parts.port  # Reject malformed ports before either link or player use.
    except ValueError:
        raise ValidationError(gettext('Skriv inn en gyldig videolenke.')) from None
    if parts.username is not None or parts.password is not None:
        raise ValidationError(gettext('Videolenken kan ikke inneholde brukernavn eller passord.'))
    return value, parts


def youtube_video_id(value):
    """Return an ID for exact, supported YouTube hosts; never fetch metadata.

    Other valid services remain ordinary links. A recognised YouTube host with
    an unsupported path or malformed ID is rejected instead of embedded.
    """
    _, parts = _video_url_parts(value)
    if parts.hostname not in YOUTUBE_HOSTS:
        return None
    video_id = None
    if parts.port is None:
        path = parts.path.rstrip("/")
        if parts.hostname in {"youtu.be", "www.youtu.be"}:
            video_id = path[1:] if path.startswith("/") else None
        elif path == "/watch":
            try:
                ids = parse_qs(parts.query, max_num_fields=32).get("v", [])
            except ValueError:
                ids = []
            video_id = ids[0] if len(ids) == 1 else None
        else:
            match = re.fullmatch(r"/(?:shorts|live|embed)/([A-Za-z0-9_-]{11})", path)
            video_id = match.group(1) if match else None
    if not isinstance(video_id, str) or YOUTUBE_ID.fullmatch(video_id) is None:
        raise ValidationError(gettext('Bruk en YouTube-lenke til én video: watch, youtu.be, shorts, live eller embed.'))
    return video_id


def validate_youtube_url(value):
    video_id = youtube_video_id(value)
    if video_id is None:
        raise ValidationError(gettext('Bruk en lenke fra youtube.com eller youtu.be. Andre videolenker kan velges under flere innstillinger.'))
    return "https://www.youtube.com/watch?v=" + video_id


def validate_video_url(value):
    value, _ = _video_url_parts(value)
    video_id = youtube_video_id(value)
    return "https://www.youtube.com/watch?v=" + video_id if video_id else value


def video_presentation(video):
    """Decorate a model or unsaved preview without trusting stored hrefs."""
    video.safe_external_url = ""
    video.youtube_id = ""
    if video.external_url:
        try:
            video.safe_external_url = validate_video_url(video.external_url)
            video.youtube_id = youtube_video_id(video.safe_external_url) or ""
        except ValidationError:
            pass
    return video


def validate_video_upload(upload):
    extension = PurePosixPath(upload.name.replace("\\", "/")).suffix.lower()
    if extension not in VIDEO_TYPES:
        raise ValidationError(gettext('Bruk en MP4- eller WebM-fil. HTML og andre filtyper er ikke tillatt.'))
    if upload.size <= 0 or upload.size > MAX_VIDEO_BYTES:
        raise ValidationError(gettext('Videofilen må være større enn null og høyst 50 MiB.'))
    upload.seek(0)
    header = upload.read(512)
    upload.seek(0)
    # Content-Type and filename alone are supplied by the browser, so also
    # inspect the actual container. This is a format gate, not transcoding.
    mp4 = (len(header) >= 16 and header[4:8] == b"ftyp"
           and 16 <= int.from_bytes(header[:4], "big") <= upload.size)
    webm = header.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in header
    if (extension == ".mp4" and not mp4) or (extension == ".webm" and not webm):
        raise ValidationError(gettext('Filinnholdet stemmer ikke med MP4/WebM-formatet. Velg en gyldig videofil.'))
    return VIDEO_TYPES[extension]


def _range_bounds(value, size):
    match = re.fullmatch(r"bytes=(\d*)-(\d*)", value.strip())
    if not match or not any(match.groups()) or size <= 0:
        raise ValueError
    start, end = match.groups()
    if not start:
        amount = int(end)
        if amount <= 0:
            raise ValueError
        return max(0, size - amount), size - 1
    first, last = int(start), int(end) if end else size - 1
    if first >= size or last < first:
        raise ValueError
    return first, min(last, size - 1)


def stream_video(request, video):
    if not video.file or video.file_mime not in VIDEO_TYPES.values():
        raise Http404
    try:
        size = video.file.storage.size(video.file.name)
    except (OSError, ValueError):
        raise Http404
    bounds = None
    # RFC 9110: Range is meaningful on GET only, not HEAD.
    if request.method == "GET" and request.headers.get("Range"):
        try:
            bounds = _range_bounds(request.headers["Range"], size)
        except (ValueError, OverflowError):
            response = HttpResponse(status=416)
            response["Content-Range"] = ('bytes */%(size)s' % {'size': size})
            response["Cache-Control"] = "private, no-store"
            return response
    first, last = bounds or (0, size - 1)
    length = max(0, last - first + 1)
    if request.method == "HEAD":
        response = HttpResponse(content_type=video.file_mime)
    else:
        try:
            stream = video.file.storage.open(video.file.name, "rb")
        except (OSError, ValueError):
            raise Http404
        if bounds:
            def chunks():
                try:
                    stream.seek(first)
                    remaining = length
                    while remaining:
                        chunk = stream.read(min(64 * 1024, remaining))
                        if not chunk:
                            break
                        remaining -= len(chunk)
                        yield chunk
                finally:
                    stream.close()
            response = StreamingHttpResponse(chunks(), content_type=video.file_mime, status=206)
            # Also close if the WSGI client disconnects before first iteration.
            response._resource_closers.append(stream.close)
            response["Content-Range"] = ('bytes %(first)s-%(last)s/%(size)s' % {'first': first, 'last': last, 'size': size})
        else:
            response = FileResponse(stream, content_type=video.file_mime)
    extension = "mp4" if video.file_mime == "video/mp4" else "webm"
    response["Content-Disposition"] = ('inline; filename="instruction.%(extension)s"' % {'extension': extension})
    response["Content-Length"] = str(length)
    response["Accept-Ranges"] = "bytes"
    response["Cache-Control"] = "private, no-store"
    response["Vary"] = "Cookie"
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'; sandbox"
    return response
