"""Portable, explicitly selected map content; never accounts or game records.

The archive is an operator-controlled transfer, not a database backup. Private
drafts and public snapshots stay separate and no graph is recalculated.
"""
from copy import deepcopy
from hashlib import sha256
from importlib import import_module
from io import BytesIO
import json
from pathlib import PurePosixPath
import re
from uuid import UUID
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils.dateparse import parse_datetime
from django.utils.timezone import is_aware
from django.utils.translation import gettext, gettext_lazy

from .models import MapTemplate, MapVersion, StartSetup


EXPORT_HELP = gettext_lazy("Eksporter ett valgt kart med ferdige versjoner og ett startoppsett, uten kontoer eller partier.")
IMPORT_HELP = gettext_lazy("Importer en innholdspakke til en eksisterende eier. Eksisterende innhold overskrives aldri.")
OWNER_HELP = gettext_lazy("Eksisterende brukernavn som skal eie det importerte innholdet.")
SOURCE_HELP = gettext_lazy("Ta også med det private originalbildet. Bildet blir ikke en offentlig nettadresse.")
SEED_HELP = gettext_lazy("Fjern bare det uendrede Øyriket-eksemplet fra migrering 0002 dersom ingen data viser til det.")
EXPORT_WRITTEN = gettext_lazy("Innholdspakken er skrevet. Ingen kontoer, partier eller innloggingsdata er tatt med.")
EXPORT_WRITE_ERROR = gettext_lazy("Innholdspakken kunne ikke skrives. Velg en ny fil i en eksisterende mappe.")
IMPORT_READ_ERROR = gettext_lazy("Innholdspakken kunne ikke leses. Ingen data er importert.")
IMPORT_RACE_ERROR = gettext_lazy("Importen ble avbrutt fordi data er endret. Ingen eksisterende data er overskrevet.")
IMPORT_WRITTEN = gettext_lazy("Importert: ett kart, %(versions)s ferdige kartversjoner og ett startoppsett. Eier: %(owner)s.")
OWNER_ERROR = gettext_lazy("Velg en eksisterende, aktiv brukerkonto som eier. Ingen konto opprettes av importen.")

FORMAT = "envoyatlas-curated-content"
MAX_PACKAGE_BYTES = 128 * 1024 * 1024
MAP_FIELDS = ("name", "description", "is_shared", "is_builtin", "archived_at", "published_data",
              "attribution", "map_data", "geometry_data", "created_at", "updated_at")
VERSION_FIELDS = ("version", "name", "map_data", "map_rules", "geometry_data", "fingerprint", "validation", "completed_at")
SETUP_FIELDS = ("name", "description", "is_shared", "is_builtin", "archived_at", "published_data", "attribution",
                "map_name", "map_rules", "map_geometry", "setup_data", "revision", "created_at", "updated_at")
DATE_FIELDS = {"archived_at", "created_at", "updated_at", "completed_at"}
DICT_FIELDS = {"published_data", "attribution", "map_data", "geometry_data", "map_rules", "validation", "map_geometry", "setup_data"}
SEED_ID = UUID("38c5ef91-00fb-4e7f-88ec-ff41b4d92655")


class ContentPackageError(ValueError):
    pass


def _invalid():
    return ContentPackageError(gettext("Innholdspakken er ugyldig eller ufullstendig. Ingen data er importert."))


def _row(obj, fields):
    row = {"id": str(obj.pk)}
    for name in fields:
        value = getattr(obj, name)
        row[name] = value.isoformat() if name in DATE_FIELDS and value is not None else deepcopy(value)
    return row


def _editor_state(state):
    """Keep import/coast preparation, without user-specific panels/selections."""
    result = {"step": 6, "import_accepted": True}
    if isinstance(state, dict):
        if type(state.get("step")) is int and 1 <= state["step"] <= 6:
            result["step"] = state["step"]
        if type(state.get("import_accepted")) is bool:
            result["import_accepted"] = state["import_accepted"]
        signature = state.get("coast_preparation")
        if isinstance(signature, str) and re.fullmatch(r"[0-9a-f]{64}", signature):
            result["coast_preparation"] = signature
    return result


def export_package(map_id, setup_id, *, include_source_images=False):
    with transaction.atomic():
        try:
            board = MapTemplate.objects.get(pk=UUID(str(map_id)))
            setup = StartSetup.objects.get(pk=UUID(str(setup_id)), map_template=board)
        except (MapTemplate.DoesNotExist, StartSetup.DoesNotExist, ValueError):
            raise ContentPackageError(gettext("Velg et eksisterende kart og startoppsettet som hører til akkurat dette kartet.")) from None
        manifest = {"format": FORMAT, "format_version": 1,
                    "map": _row(board, MAP_FIELDS),
                    "versions": [_row(version, VERSION_FIELDS) for version in board.approved_versions.order_by("version")],
                    "setup": _row(setup, SETUP_FIELDS)}
        manifest["map"]["editor_state"] = _editor_state(board.editor_state)
        manifest["map"]["source_asset"] = None
        manifest["setup"]["map_template_id"] = str(board.pk)
        assets = {}
        if include_source_images and board.source_image:
            suffix = PurePosixPath(board.source_image.name).suffix.lower()
            if suffix not in {".png", ".jpg", ".jpeg"}:
                raise ContentPackageError(gettext("Originalbildet må være PNG eller JPG for å tas med i innholdspakken."))
            try:
                with board.source_image.storage.open(board.source_image.name, "rb") as stream:
                    data = stream.read(MAX_PACKAGE_BYTES + 1)
            except OSError:
                raise ContentPackageError(gettext("Originalbildet kunne ikke leses. Ingen innholdspakke er skrevet.")) from None
            if len(data) > MAX_PACKAGE_BYTES:
                raise _invalid()
            member = "assets/source-" + str(board.pk) + suffix
            manifest["map"]["source_asset"] = {"member": member, "sha256": sha256(data).hexdigest()}
            assets[member] = data
        raw = json.dumps(manifest, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        if len(raw) + sum(map(len, assets.values())) > MAX_PACKAGE_BYTES:
            raise _invalid()
        output = BytesIO()
        with ZipFile(output, "w", compression=ZIP_DEFLATED) as archive:
            archive.writestr("content.json", raw)
            for name, data in assets.items():
                archive.writestr(name, data)
        return output.getvalue()


def _validate_row(row, fields, extra=()):
    if not isinstance(row, dict) or set(row) != {"id", *fields, *extra}:
        raise _invalid()
    try:
        if str(UUID(row["id"])) != row["id"]:
            raise ValueError
        for name in fields:
            value = row[name]
            if name in DATE_FIELDS:
                if value is None and name == "archived_at":
                    continue
                parsed = parse_datetime(value) if isinstance(value, str) else None
                if parsed is None or not is_aware(parsed):
                    raise ValueError
                row[name] = parsed
            elif name in DICT_FIELDS:
                if not isinstance(value, dict):
                    raise ValueError
            elif name in {"is_shared", "is_builtin"}:
                if type(value) is not bool:
                    raise ValueError
            elif name in {"version", "revision"}:
                if type(value) is not int or value < 1:
                    raise ValueError
            elif not isinstance(value, str):
                raise ValueError
        if not row.get("name") or len(row["name"]) > 100:
            raise ValueError
        if "fingerprint" in row and not re.fullmatch(r"[0-9a-f]{64}", row["fingerprint"]):
            raise ValueError
    except (ValueError, TypeError, OverflowError):
        raise _invalid() from None


def _read_package(data):
    try:
        if len(data) > MAX_PACKAGE_BYTES:
            raise _invalid()
        with ZipFile(BytesIO(data)) as archive:
            entries = archive.infolist()
            names = [entry.filename for entry in entries]
            if len(names) > 2 or len(set(names)) != len(names) or "content.json" not in names:
                raise _invalid()
            if any(entry.flag_bits & 1 for entry in entries) or sum(entry.file_size for entry in entries) > MAX_PACKAGE_BYTES:
                raise _invalid()
            # Never extract archive paths; even an optional image is read by its
            # exact expected member and written through private Django storage.
            manifest = json.loads(archive.read("content.json"), parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            if (not isinstance(manifest, dict) or set(manifest) != {"format", "format_version", "map", "versions", "setup"}
                    or manifest["format"] != FORMAT or type(manifest["format_version"]) is not int or manifest["format_version"] != 1):
                raise _invalid()
            board, setup, versions = manifest["map"], manifest["setup"], manifest["versions"]
            _validate_row(board, MAP_FIELDS, ("editor_state", "source_asset"))
            _validate_row(setup, SETUP_FIELDS, ("map_template_id",))
            if (not isinstance(versions, list) or len(versions) > 256 or setup["map_template_id"] != board["id"]
                    or board["map_data"].get("id") != board["id"] or setup["map_rules"].get("id") != board["id"]
                    or board["editor_state"] != _editor_state(board["editor_state"])):
                raise _invalid()
            for version in versions:
                _validate_row(version, VERSION_FIELDS)
                if version["map_data"].get("id") != board["id"] or version["map_rules"].get("id") != board["id"]:
                    raise _invalid()
            if len({version["id"] for version in versions}) != len(versions) or len({version["version"] for version in versions}) != len(versions):
                raise _invalid()
            asset = board["source_asset"]
            asset_data = None
            expected = {"content.json"}
            if asset is not None:
                if not isinstance(asset, dict) or set(asset) != {"member", "sha256"}:
                    raise _invalid()
                allowed = {"assets/source-" + board["id"] + suffix for suffix in (".png", ".jpg", ".jpeg")}
                if asset["member"] not in allowed or not isinstance(asset["sha256"], str):
                    raise _invalid()
                expected.add(asset["member"])
                if set(names) != expected:
                    raise _invalid()
                asset_data = archive.read(asset["member"])
                if sha256(asset_data).hexdigest() != asset["sha256"]:
                    raise _invalid()
            if set(names) != expected:
                raise _invalid()
            return manifest, asset_data
    except (BadZipFile, KeyError, TypeError, ValueError, UnicodeError, RuntimeError, NotImplementedError, OSError):
        raise _invalid() from None


def _remove_unchanged_seed():
    seed = MapTemplate.objects.select_for_update().filter(pk=SEED_ID).first()
    if seed is None:
        return False
    # Reuse the actual data migration's defaults rather than a second seed copy.
    captured = {}
    class CaptureManager:
        @staticmethod
        def get_or_create(**kwargs):
            captured.update(kwargs)
    class CaptureApps:
        @staticmethod
        def get_model(*args):
            return type("Seed", (), {"objects": CaptureManager()})
    import_module("home.migrations.0002_add_test_map").add_test_map(CaptureApps(), None)
    defaults = captured["defaults"]
    unchanged = (seed.name == defaults["name"] and seed.map_data == defaults["map_data"]
                 and seed.owner_id is None and not any((seed.geometry_data, seed.editor_state, seed.source_image,
                 seed.is_shared, seed.is_builtin, seed.archived_at, seed.description, seed.published_data, seed.attribution)))
    referenced = any(relation.related_model._base_manager.filter(**{relation.field.name: seed}).exists()
                     for relation in MapTemplate._meta.related_objects)
    if not unchanged or referenced:
        raise ContentPackageError(gettext("Øyriket-eksemplet er endret eller har referanser. Det blir ikke slettet."))
    seed.delete()
    return True


def import_package(data, *, owner, replace_seed=False):
    manifest, asset_data = _read_package(data)
    board_data, setup_data, versions = manifest["map"], manifest["setup"], manifest["versions"]
    if owner is None or owner.pk is None or not owner.is_active or not type(owner).objects.filter(pk=owner.pk).exists():
        raise ContentPackageError(str(OWNER_ERROR))
    saved_asset = None
    storage = MapTemplate._meta.get_field("source_image").storage
    try:
        with transaction.atomic():
            if (MapTemplate.objects.filter(pk=board_data["id"]).exists() or StartSetup.objects.filter(pk=setup_data["id"]).exists()
                    or MapVersion.objects.filter(pk__in=[version["id"] for version in versions]).exists()):
                raise ContentPackageError(gettext("En ID i innholdspakken finnes allerede. Eksisterende kart, versjoner og startoppsett overskrives ikke."))
            removed_seed = _remove_unchanged_seed() if replace_seed else False
            kwargs = {name: board_data[name] for name in MAP_FIELDS if name not in {"created_at", "updated_at"}}
            board = MapTemplate.objects.create(id=board_data["id"], owner=owner, editor_state=board_data["editor_state"], **kwargs)
            if asset_data is not None:
                suffix = PurePosixPath(board_data["source_asset"]["member"]).suffix
                saved_asset = storage.save("map_sources/curated-" + str(board.pk) + "-" + sha256(asset_data).hexdigest()[:16] + suffix,
                                           ContentFile(asset_data))
            MapTemplate.objects.filter(pk=board.pk).update(source_image=saved_asset or "",
                created_at=board_data["created_at"], updated_at=board_data["updated_at"])
            for row in versions:
                version = MapVersion.objects.create(id=row["id"], map_template=board,
                    **{name: row[name] for name in VERSION_FIELDS if name != "completed_at"})
                MapVersion.objects.filter(pk=version.pk).update(completed_at=row["completed_at"])
            setup = StartSetup.objects.create(id=setup_data["id"], owner=owner, map_template=board,
                **{name: setup_data[name] for name in SETUP_FIELDS if name not in {"created_at", "updated_at"}})
            StartSetup.objects.filter(pk=setup.pk).update(created_at=setup_data["created_at"], updated_at=setup_data["updated_at"])
        return {"map_id": str(board.pk), "setup_id": str(setup.pk), "versions": len(versions),
                "source_images": int(saved_asset is not None), "seed_removed": removed_seed}
    except Exception:
        # Storage writes are not database transactions. Remove only the new
        # object written here if a later database operation rolls back.
        if saved_asset is not None:
            storage.delete(saved_asset)
        raise
