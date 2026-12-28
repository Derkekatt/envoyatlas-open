"""Map packages: one file that carries a map between EnvoyAtlas installations.

Added 9 December 2026 for the map workshop on the PC. A package is a ZIP
file with exactly these members:

- ``manifest.json``: format, version, name, whether the map was approved, and
  the SHA-256 of every other member;
- ``map.json``: ``map_data``, ``geometry_data`` and ``editor_state``;
- optionally ``source-image.png`` or ``source-image.jpg``: the helper image
  that the map was traced from;
- optionally ``setups.json`` (from 15 December 2026, package version 2): the
  starting setups that the person who downloaded the package made for the
  map. A package without setups stays version 1, so older installations can
  still read it.

Reading a package never trusts it. The ZIP, the JSON and the image are
checked against fixed limits. The map is then opened with the site's own
editor and completion code before anything is saved. If the map was approved
where it was made, it is approved again here with the normal checks, so it
works exactly like a map made on this site.
"""
from copy import deepcopy
from hashlib import sha256
import io
import json
from pathlib import PurePosixPath
import uuid
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils import timezone
from django.utils.text import slugify
from django.utils.translation import gettext

FORMAT = "envoyatlas-map-package"
VERSION = 1
SETUP_VERSION = 2  # the version of a package that carries setups.json
MAX_PACKAGE_BYTES = 50 * 1024 * 1024
MAX_MAP_JSON_BYTES = 40 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
MAX_SETUPS_JSON_BYTES = 8 * 1024 * 1024
MAX_SETUPS = 50
MAX_REGIONS = 3000
IMAGE_MEMBERS = {"source-image.png": ".png", "source-image.jpg": ".jpg"}
ALLOWED_MEMBERS = {"manifest.json", "map.json", "setups.json", *IMAGE_MEMBERS}
# Parts of the editor state that only make sense where the map was made.
LOCAL_EDITOR_KEYS = {"party_draft"}


class MapPackageError(ValueError):
    pass


def _digest(data):
    return sha256(data).hexdigest()


def package_filename(board):
    name = slugify(board.name) or "kart"
    return f"{name[:60]}.envoyatlas-map.zip"


def package_setups(board, user):
    """The starting setups that ``user`` made for this map, oldest first (never other people's)."""
    from .models import StartSetup
    if not getattr(user, "pk", None):
        return []
    rows = StartSetup.objects.filter(map_template=board, owner=user, archived_at__isnull=True,
                                     is_builtin=False).order_by("created_at", "id")[:MAX_SETUPS]
    return [{"name": setup.name, "description": setup.description, "setup_data": setup.setup_data} for setup in rows]


def build_package(board, setups_of=None):
    """The package bytes for one map (the owner's current draft).

    ``setups_of`` is the user whose own starting setups for the map go with it.
    """
    from .map_completion import completion_state
    editor_state = {key: value for key, value in deepcopy(board.editor_state or {}).items() if key not in LOCAL_EDITOR_KEYS}
    body = json.dumps({"map_data": board.map_data, "geometry_data": board.geometry_data or {},
                       "editor_state": editor_state}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    members = {"map.json": body}
    setups = package_setups(board, setups_of) if setups_of is not None else []
    if setups:
        members["setups.json"] = json.dumps(setups, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if board.source_image:
        suffix = PurePosixPath(board.source_image.name).suffix.lower()
        member = "source-image.png" if suffix == ".png" else "source-image.jpg" if suffix in {".jpg", ".jpeg"} else ""
        if member:
            try:
                with board.source_image.open("rb") as handle:
                    members[member] = handle.read(MAX_PACKAGE_BYTES + 1)
            except (FileNotFoundError, OSError):
                pass  # the helper image is optional; the map itself is complete without it
    manifest = {"format": FORMAT, "version": SETUP_VERSION if setups else VERSION, "name": board.name,
                "description": board.description,
                "created_at": timezone.now().isoformat(), "approved": bool(completion_state(board)["current"]),
                "files": {name: _digest(data) for name, data in members.items()}}
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def _text(value, limit, *, required=False):
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise MapPackageError(gettext('Kartpakken har et ugyldig navn eller en ugyldig beskrivelse.'))
    return value.strip()


def read_package(handle):
    """Check a package and return its parts. ``handle`` is a file or bytes."""
    data = handle if isinstance(handle, bytes) else handle.read(MAX_PACKAGE_BYTES + 1)
    if len(data) > MAX_PACKAGE_BYTES:
        raise MapPackageError(gettext('Kartpakken er for stor. Største størrelse er 50 MB.'))
    try:
        archive = ZipFile(io.BytesIO(data))
        infos = archive.infolist()
    except (BadZipFile, ValueError, OSError):
        raise MapPackageError(gettext('Filen er ikke en kartpakke fra EnvoyAtlas.')) from None
    names = [info.filename for info in infos]
    if (len(names) != len(set(names)) or not set(names) <= ALLOWED_MEMBERS or "manifest.json" not in names
            or "map.json" not in names or len([name for name in names if name in IMAGE_MEMBERS]) > 1):
        raise MapPackageError(gettext('Filen er ikke en kartpakke fra EnvoyAtlas.'))
    limits = {"manifest.json": MAX_MANIFEST_BYTES, "map.json": MAX_MAP_JSON_BYTES, "setups.json": MAX_SETUPS_JSON_BYTES}
    members = {}
    for info in infos:
        limit = limits.get(info.filename, 8 * 1024 * 1024)
        if info.file_size > limit or info.flag_bits & 0x1:
            raise MapPackageError(gettext('En del av kartpakken er for stor eller kryptert.'))
        with archive.open(info) as member:
            content = member.read(limit + 1)
        if len(content) > limit:
            raise MapPackageError(gettext('En del av kartpakken er for stor eller kryptert.'))
        members[info.filename] = content
    try:
        manifest = json.loads(members["manifest.json"].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise MapPackageError(gettext('Filen er ikke en kartpakke fra EnvoyAtlas.')) from None
    if not isinstance(manifest, dict) or manifest.get("format") != FORMAT:
        raise MapPackageError(gettext('Filen er ikke en kartpakke fra EnvoyAtlas.'))
    if manifest.get("version") not in (VERSION, SETUP_VERSION) or (manifest.get("version") == VERSION) == ("setups.json" in members):
        raise MapPackageError(gettext('Kartpakken er laget med en annen versjon av EnvoyAtlas. Lag den på nytt.'))
    files = manifest.get("files")
    if not isinstance(files, dict) or set(files) != set(members) - {"manifest.json"}:
        raise MapPackageError(gettext('Kartpakken er ufullstendig eller endret.'))
    for name, expected in files.items():
        if not isinstance(expected, str) or _digest(members[name]) != expected:
            raise MapPackageError(gettext('Kartpakken er ufullstendig eller endret.'))
    try:
        body = json.loads(members["map.json"].decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise MapPackageError(gettext('Kartpakken er ufullstendig eller endret.')) from None
    if not isinstance(body, dict):
        raise MapPackageError(gettext('Kartpakken er ufullstendig eller endret.'))
    map_data, geometry, editor_state = body.get("map_data"), body.get("geometry_data"), body.get("editor_state")
    if not isinstance(map_data, dict) or not isinstance(geometry, dict) or not isinstance(editor_state, dict):
        raise MapPackageError(gettext('Kartdataene i pakken har feil form.'))
    regions = map_data.get("regions")
    if not isinstance(regions, list) or len(regions) > MAX_REGIONS:
        raise MapPackageError(gettext('Kartdataene i pakken har feil form.'))
    seen = set()
    for region in regions:
        if not isinstance(region, dict) or not isinstance(region.get("id"), str) or not region["id"] or len(region["id"]) > 120:
            raise MapPackageError(gettext('Kartdataene i pakken har feil form.'))
        if region["id"] in seen or not isinstance(region.get("name", ""), str) or len(region.get("name", "")) > 100:
            raise MapPackageError(gettext('Kartdataene i pakken har feil form.'))
        seen.add(region["id"])
    image = next(((name, members[name]) for name in members if name in IMAGE_MEMBERS), None)
    if image:
        from .image_import import ImageImportError, _encoded_dimensions, _validate_dimensions
        dimensions = _encoded_dimensions(image[1])
        png = image[1][:8] == bytes.fromhex("89504e470d0a1a0a")
        try:
            if not dimensions or png != (image[0] == "source-image.png"):
                raise ValueError
            _validate_dimensions(*dimensions)
        except (ImageImportError, ValueError):
            raise MapPackageError(gettext('Hjelpebildet i kartpakken kan ikke brukes.')) from None
    return {"name": _text(manifest.get("name"), 100, required=True), "description": _text(manifest.get("description", ""), 5000),
            "approved": manifest.get("approved") is True, "map_data": map_data, "geometry_data": geometry,
            "editor_state": {key: value for key, value in editor_state.items() if key not in LOCAL_EDITOR_KEYS},
            "image": image, "setups": _read_setups(members.get("setups.json"))}


def _read_setups(content):
    """The setups member in its outer shape; the setup data is checked against the map on import."""
    if content is None:
        return []
    try:
        setups = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise MapPackageError(gettext('Startoppsettene i kartpakken har feil form.')) from None
    if not isinstance(setups, list) or not 0 < len(setups) <= MAX_SETUPS:
        raise MapPackageError(gettext('Startoppsettene i kartpakken har feil form.'))
    result = []
    for item in setups:
        if not isinstance(item, dict) or not isinstance(item.get("setup_data"), dict):
            raise MapPackageError(gettext('Startoppsettene i kartpakken har feil form.'))
        name, description = item.get("name"), item.get("description", "")
        if (not isinstance(name, str) or not name.strip() or len(name) > 100
                or not isinstance(description, str) or len(description) > 5000):
            raise MapPackageError(gettext('Startoppsettene i kartpakken har feil form.'))
        result.append({"name": name.strip(), "description": description.strip(), "setup_data": item["setup_data"]})
    return result


def _opens_in_editor(board):
    """The site's own code must be able to show and check the map."""
    from .map_symbols import render_geometry
    from .map_validation import prepare_completion
    from .views import editor_context
    try:
        geometry = render_geometry(board)
        prepare_completion(deepcopy(board.map_data), geometry)
        editor_context(board)
    except Exception:  # noqa: BLE001 - any failure means the package cannot be used here
        return False
    return True


def create_map(owner, package):
    """Save a checked package as a new private map. Returns (map, approved)."""
    from .map_completion import MapCompletionError, complete_map
    from .models import MapTemplate
    from .resource_limits import media_owner
    new_id = uuid.uuid4()
    map_data = deepcopy(package["map_data"])
    map_data["id"], map_data["version"] = str(new_id), 1
    with transaction.atomic():
        board = MapTemplate(id=new_id, owner=owner, name=package["name"], description=package["description"],
                            map_data=map_data, geometry_data=deepcopy(package["geometry_data"]),
                            editor_state=deepcopy(package["editor_state"]))
        if not _opens_in_editor(board):
            raise MapPackageError(gettext('Kartverkstedet kunne ikke åpne kartet i pakken. Ingenting er lagret.'))
        board.save()
        if package["image"]:
            name, content = package["image"]
            with media_owner(getattr(owner, "pk", None)):
                board.source_image.save(f"{new_id.hex}{IMAGE_MEMBERS[name]}", ContentFile(content), save=False)
            board.save(update_fields=["source_image"])
    approved = False
    if package["approved"]:
        try:
            complete_map(board.pk, 1)
            approved = True
        except MapCompletionError:
            approved = False  # stays a draft; the editor shows what to fix
        board.refresh_from_db()
    return board, approved


def create_setups(owner, board, package):
    """Save the package's setups on the new map. Returns (created setups, names not added).

    A setup needs an approved map, and it must fit the map as it was approved
    here: the same checks as the setup editor, but an unfinished setup comes
    along as the draft it was.
    """
    from .map_snapshots import snapshot_map
    from .models import StartSetup
    from .setup_service import validate_setup
    setups = package.get("setups") or []
    version = board.approved_versions.first() if setups else None
    if version is None:
        return [], [setup["name"] for setup in setups]
    snapshot = snapshot_map(board, version=version.version)
    created, skipped = [], []
    for item in setups:
        try:
            data = validate_setup(item["setup_data"], snapshot["map_rules"])
        except (ValueError, TypeError, KeyError):
            skipped.append(item["name"])
            continue
        created.append(StartSetup.objects.create(owner=owner, map_template=board, name=item["name"],
                                                 description=item["description"], setup_data=data, **deepcopy(snapshot)))
    return created, skipped


def map_summary(board):
    """A short description for the command line (used by Claude on the PC)."""
    from .map_completion import completion_state
    regions = board.map_data.get("regions", [])
    state = completion_state(board)
    return {"id": str(board.pk), "name": board.name, "regions": len(regions),
            "supply_centres": sum(1 for region in regions if region.get("supply_center")),
            "version": board.map_data.get("version", 1), "approved": state["current"],
            "approved_version": state["version"], "updated_at": board.updated_at.isoformat() if board.updated_at else "",
            "has_helper_image": bool(board.source_image)}


