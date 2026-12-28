"""Saved versions of each map in the map workshop on the PC (16 December 2026).

Only the program on the PC keeps them, in its own data folder
(``DESKTOP_VERSIONS_DIR``, set by ``scripts/desktop_workshop.py``); the
website never writes them. A version is kept:

- once before the first change (``first``), so the map as it was when the
  program got this feature can always be found again;
- before an image import, a region edit (step 2) and a restore;
- at most every five minutes while the map is being saved (``auto``);
- whenever the user asks (``manual``, with an optional name).

A version is the draft as it was (rules, geometry and editor state) in a
gzip file, with a small JSON file beside it that the list reads, so the list
never opens the large files. A version that is the same map as the newest
one is not written again. The 60 newest automatic versions and the 20 newest
«before» versions are kept; the user's own versions are never removed.
"""
from datetime import datetime, timedelta, timezone
import gzip
import hashlib
import json
import logging
import os
from pathlib import Path
import re
import uuid
import zlib

from django.conf import settings

logger = logging.getLogger(__name__)

FORMAT = 1
AUTO_INTERVAL_SECONDS = 300
KEEP_AUTOMATIC = 60
KEEP_BEFORE = 20
LABEL_LENGTH = 80
KINDS = ("first", "auto", "manual", "before_edit", "before_import", "before_restore")
STAMP = "%Y%m%dT%H%M%S%fZ"
NAME = re.compile(r"^(?P<stamp>\d{8}T\d{12}Z)-v(?P<version>\d{1,9})-(?P<kind>[a-z_]{3,20})$")
META = ".meta.json"
DATA = ".json.gz"


class VersionError(Exception):
    """A version that does not exist, or a file that cannot be read."""


def enabled():
    return bool(getattr(settings, "DESKTOP_WORKSHOP", False) and getattr(settings, "DESKTOP_VERSIONS_DIR", ""))


def folder(map_id):
    # The UUID check keeps every path inside the versions folder.
    return Path(settings.DESKTOP_VERSIONS_DIR) / str(uuid.UUID(str(map_id)))


def version_ids(map_id):
    """The map's version ids, newest first: each id starts with its UTC time."""
    try:
        entries = os.listdir(folder(map_id))
    except (FileNotFoundError, NotADirectoryError):
        return []
    ids = (entry[:-len(META)] for entry in entries if entry.endswith(META))
    return sorted((item for item in ids if NAME.match(item)), reverse=True)


def saved_at(version_id):
    return datetime.strptime(NAME.match(version_id)["stamp"], STAMP).replace(tzinfo=timezone.utc)


def _meta(map_id, version_id):
    try:
        meta = json.loads((folder(map_id) / (version_id + META)).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return meta if isinstance(meta, dict) else None


def listing(map_id):
    """What the list shows, newest first. Unreadable entries are left out."""
    items = []
    for version_id in version_ids(map_id):
        meta = _meta(map_id, version_id)
        if meta is None:
            continue
        kind = NAME.match(version_id)["kind"]
        items.append({"id": version_id, "kind": kind, "saved_at": saved_at(version_id),
                      "label": str(meta.get("label") or "")[:LABEL_LENGTH], "name": str(meta.get("name") or ""),
                      "version": meta.get("version"), "regions": meta.get("regions"), "step": meta.get("step"),
                      "size": meta.get("size") or 0, "hash": str(meta.get("hash") or "")})
    return items


def _encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _content(map_template):
    """The rules and geometry as JSON text, and the hash that compares maps."""
    rules = _encode(map_template.map_data or {})
    shapes = _encode(map_template.geometry_data or {})
    return rules, shapes, hashlib.sha256(rules.encode("utf-8") + b"\n" + shapes.encode("utf-8")).hexdigest()


def content_hash(map_template):
    return _content(map_template)[2]


def _write_file(path, data):
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_bytes(data)
    os.replace(temporary, path)


def remember(map_template, kind, *, label="", strict=False, force=False):
    """Keep a version of the map as it is now and return its id, or None.

    ``auto`` waits AUTO_INTERVAL_SECONDS after the newest version, ``first``
    is only written when the map has no versions, and nothing is written
    when the map is the same as in the newest version, unless ``force`` or
    ``manual``.
    A failure is logged and never stops the caller's own save, unless
    ``strict`` (a restore must not go ahead without its safety copy).
    """
    if not enabled():
        return None
    if kind not in KINDS:
        raise ValueError(kind)
    # A version the user asks for is always kept, even if nothing has changed.
    force = force or kind == "manual"
    try:
        ids = version_ids(map_template.pk)
        if kind == "first" and ids:
            return None
        if kind == "auto" and ids and not force:
            if (datetime.now(timezone.utc) - saved_at(ids[0])).total_seconds() < AUTO_INTERVAL_SECONDS:
                return None
        rules, shapes, digest = _content(map_template)
        if ids and not force and (_meta(map_template.pk, ids[0]) or {}).get("hash") == digest:
            return None
        return _write(map_template, kind, str(label or "").strip()[:LABEL_LENGTH], rules, shapes, digest)
    except Exception:
        if strict:
            raise
        logger.exception("Kunne ikke lagre en versjon av kartet %s", map_template.pk)
        return None


def _write(map_template, kind, label, rules, shapes, digest):
    target = folder(map_template.pk)
    target.mkdir(parents=True, exist_ok=True)
    version = int((map_template.map_data or {}).get("version", 1) or 1)
    moment = datetime.now(timezone.utc)
    version_id = f"{moment.strftime(STAMP)}-v{version}-{kind}"
    while (target / (version_id + META)).exists():
        moment += timedelta(microseconds=1)
        version_id = f"{moment.strftime(STAMP)}-v{version}-{kind}"
    state = map_template.editor_state if isinstance(map_template.editor_state, dict) else {}
    head = {"format": FORMAT, "map_id": str(map_template.pk), "name": map_template.name, "kind": kind, "label": label,
            "saved_at": moment.isoformat(), "source_image": map_template.source_image.name or ""}
    # The large parts were encoded once for the hash; splice them in.
    body = _encode(head)[:-1] + ',"editor_state":' + _encode(state) + ',"geometry_data":' + shapes + ',"map_data":' + rules + "}"
    data = gzip.compress(body.encode("utf-8"), compresslevel=1)
    _write_file(target / (version_id + DATA), data)
    meta = {"name": map_template.name, "label": label, "version": version, "hash": digest, "size": len(data),
            "regions": len((map_template.map_data or {}).get("regions", [])), "step": state.get("step")}
    # The small file is written last: a version without it is never listed.
    _write_file(target / (version_id + META), _encode(meta).encode("utf-8"))
    _prune(map_template.pk)
    return version_id


def _prune(map_id):
    automatic, before = [], []
    for version_id in version_ids(map_id):
        kind = NAME.match(version_id)["kind"]
        if kind != "manual":
            (before if kind.startswith("before_") else automatic).append(version_id)
    for version_id in automatic[KEEP_AUTOMATIC:] + before[KEEP_BEFORE:]:
        for suffix in (META, DATA):
            try:
                (folder(map_id) / (version_id + suffix)).unlink()
            except FileNotFoundError:
                pass


def load(map_id, version_id):
    """The saved map of one version, checked before anything uses it."""
    if not isinstance(version_id, str) or not NAME.match(version_id):
        raise VersionError(version_id)
    path = folder(map_id) / (version_id + DATA)
    if not (folder(map_id) / (version_id + META)).exists():
        raise VersionError(version_id)
    try:
        content = json.loads(gzip.decompress(path.read_bytes()).decode("utf-8"))
    except (OSError, EOFError, ValueError, zlib.error) as error:
        raise VersionError(version_id) from error
    if (not isinstance(content, dict) or content.get("format") != FORMAT
            or content.get("map_id") != str(uuid.UUID(str(map_id)))
            or not isinstance(content.get("map_data"), dict) or not isinstance(content["map_data"].get("regions"), list)
            or not isinstance(content.get("geometry_data"), dict) or not isinstance(content.get("editor_state"), dict)):
        raise VersionError(version_id)
    return content


def restore(map_template, version_id):
    """Make an older version the map's draft again; the caller holds the row lock.

    The map as it is now is kept as a version first, and nothing changes if
    that fails. The revision number always goes up, so an editor still open
    in another window cannot overwrite the restored map. The name, sharing,
    approved versions and a party draft that is waiting for the map stay as
    they are now.
    """
    from .map_source_storage import is_map_image_name

    content = load(map_template.pk, version_id)
    remember(map_template, "before_restore", strict=True)
    data = content["map_data"]
    data["id"] = str(map_template.pk)
    data["version"] = int((map_template.map_data or {}).get("version", 1) or 1) + 1
    state = content["editor_state"]
    state.pop("party_draft", None)
    if (map_template.editor_state or {}).get("party_draft"):
        state["party_draft"] = map_template.editor_state["party_draft"]
    map_template.map_data = data
    map_template.geometry_data = content["geometry_data"]
    map_template.editor_state = state
    fields = ["map_data", "geometry_data", "editor_state", "updated_at"]
    # The helper image from before an image import, while it is still there.
    image = content.get("source_image") or ""
    storage = map_template.source_image.storage
    if image and image != map_template.source_image.name and is_map_image_name(image) and storage.exists(image):
        map_template.source_image = image
        fields.append("source_image")
    map_template.save(update_fields=fields)
    return content
