"""Private, maintenance-only transfer of application data and referenced media.

This is an operator-controlled backup, never a public upload format. Django
settings, SMTP credentials, sessions, challenges and worker jobs are excluded.
Primary keys remain explicit; permission/content-type foreign keys are natural.
"""
from collections import Counter
from contextlib import contextmanager
from datetime import date, datetime, time
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from urllib.parse import unquote, urlsplit
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile

from django.apps import apps
from django.conf import settings
from django.core import serializers
from django.core.serializers.json import DjangoJSONEncoder
from django.core.management.color import no_style
from django.db import connection, models, transaction
from django.db.migrations.recorder import MigrationRecorder
from django.utils import timezone
from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext, gettext_lazy

from .map_source_storage import MAP_IMAGE_DIRECTORIES

FORMAT = "envoyatlas-private-site-snapshot"
VERSION = 1
MAX_ARCHIVE_BYTES = 2 * 1024**3
MAX_TOTAL_BYTES = 4 * 1024**3
MAX_FILE_BYTES = 512 * 1024**2
MAX_DATA_BYTES = 128 * 1024**2
MAX_MANIFEST_BYTES = 4 * 1024**2
MAX_MEMBERS = 10000
MAX_RECORDS = 1000000
CHUNK = 1024**2
EXCLUDED = frozenset({
    "home.accountratelimit", "home.chatsendquota",
    "home.emailsecondfactorchallenge", "home.secondfactoremailchange",
    "home.mapjob", "home.mapjobqueue", "home.mapcalculationjob", "home.mapprocessingjob",
})
RESET_FIELDS = {
    "home.accountsecurity": {"pending_email": "", "verification_nonce": "", "verification_sent_at": None},
    "home.adminsecondfactor": {"pending_encrypted": "", "pending_nonce": "", "pending_started_at": None},
    "home.emailsecondfactor": {"last_sent_at": None},
    "home.siteemailconfiguration": {"test_digest": "", "test_sent_at": None, "test_recipient": "", "outbound_verified_at": None},
}
MEDIA_PREFIXES = {*MAP_IMAGE_DIRECTORIES, "profile_avatars", "instruction_videos"}
LEGACY_MEDIA_KEYS = {"source_image", "source_image_url", "avatar_url"}
EXPORT_HELP = gettext_lazy("Eksporter en privat fullkopi av nettstedets data og brukte mediefiler. Stopp nettsiden og arbeidere først.")
IMPORT_HELP = gettext_lazy("Importer en privat fullkopi til en tom, migrert database. Eksisterende brukerdata overskrives aldri.")
MAINTENANCE_HELP = gettext_lazy("Bekreft at alle nettsideprosesser og arbeidere som bruker databasen, er stoppet.")
DRY_HELP = gettext_lazy("Kontroller hele importen i en transaksjon som rulles tilbake, uten å skrive mediefiler.")
EXPORT_WRITTEN = gettext_lazy("Privat fullkopi skrevet: %(records)s poster og %(assets)s mediefiler. Flytt filen via en privat, kryptert forbindelse; den inneholder kontodata.")
IMPORT_VALIDATED = gettext_lazy("Fullkopien er kontrollert uten varige endringer: %(records)s poster og %(assets)s mediefiler.")
IMPORT_WRITTEN = gettext_lazy("Fullkopien er importert: %(records)s poster og %(assets)s mediefiler. Kontroller innlogging, e-post og partier før serveren åpnes.")


class SiteSnapshotError(ValueError):
    pass


def _invalid():
    return SiteSnapshotError(gettext("Fullkopien er ugyldig, ufullstendig eller for stor. Ingen data er importert."))


def _maintenance(confirmed):
    if confirmed is not True:
        raise SiteSnapshotError(gettext("Stopp nettsiden og alle arbeidere, og bruk --maintenance-confirmed før fullkopiering eller import."))


def snapshot_models():
    # New home models are included by default, except explicitly named transient
    # job models. A manifest schema check refuses silently dropped new fields.
    groups = apps.get_model("auth", "Group")
    user = apps.get_model(settings.AUTH_USER_MODEL)
    result = [groups, user]
    result.extend(sorted((model for model in apps.get_app_config("home").get_models()
                          if model._meta.label_lower not in EXCLUDED), key=lambda model: model._meta.label_lower))
    if apps.is_installed("django.contrib.admin"):
        result.append(apps.get_model("admin", "LogEntry"))
    return result


def _schema():
    return {model._meta.label_lower: [[field.name, field.get_internal_type(), field.primary_key,
        field.null, field.remote_field.model._meta.label_lower if field.is_relation else None]
        for field in [*model._meta.local_fields, *model._meta.local_many_to_many]] for model in snapshot_models()}


def _migrations():
    return sorted([list(row) for row in MigrationRecorder(connection).migration_qs.values_list("app", "name")])


def _key_fingerprint():
    # The key stays in private server configuration. Only a domain-separated
    # fingerprint is portable; it cannot decrypt any saved factor.
    material = json.dumps([settings.SECRET_KEY, *getattr(settings, "SECRET_KEY_FALLBACKS", [])],
                          separators=(",", ":"), ensure_ascii=True).encode()
    return sha256(b"envoyatlas-site-snapshot-key-v1\0" + material).hexdigest()


class _SnapshotEncoder(DjangoJSONEncoder):
    def default(self, value):
        # Django's normal JSON encoder truncates datetimes to milliseconds.
        # A database transfer must retain complete stored timestamp precision.
        if isinstance(value, (datetime, date, time)):
            return value.isoformat()
        return super().default(value)


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"), cls=_SnapshotEncoder).encode("utf-8")


def _object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise _invalid()
        result[key] = value
    return result


def _load(raw):
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_object,
                          parse_constant=lambda value: (_ for _ in ()).throw(_invalid()))
    except (ValueError, UnicodeError, RecursionError):
        raise _invalid() from None


def _media_name(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value or "\0" in value:
        raise _invalid()
    path = PurePosixPath(value)
    if path.is_absolute() or str(path) != value or any(part in {".", ".."} for part in path.parts):
        raise _invalid()
    if len(value) > 1000:
        raise _invalid()
    for part in path.parts:
        if part.endswith((".", " ")) or re.fullmatch(r"(?:con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\..*)?", part, re.I):
            raise _invalid()
    return value


def _media_root():
    root = Path(settings.MEDIA_ROOT).resolve()
    if not str(settings.MEDIA_ROOT) or root == Path(root.anchor):
        raise _invalid()
    return root


def _media_path(name):
    name = _media_name(name)
    root = _media_root()
    path = root.joinpath(*PurePosixPath(name).parts)
    if not path.resolve().is_relative_to(root):
        raise _invalid()
    current = path
    while current != root:
        if current.is_symlink():
            raise _invalid()
        current = current.parent
    return path


def _legacy_refs(value, *, key=None):
    if isinstance(value, dict):
        for item_key, item in value.items():
            yield from _legacy_refs(item, key=item_key)
    elif isinstance(value, list):
        for item in value:
            yield from _legacy_refs(item, key=key)
    elif isinstance(value, str) and key in LEGACY_MEDIA_KEYS:
        prefix = urlsplit(settings.MEDIA_URL).path.rstrip("/") + "/"
        try:
            path = unquote(urlsplit(value).path)
        except ValueError:
            return
        if path.startswith(prefix):
            yield _media_name(path[len(prefix):])
        elif path.split("/", 1)[0] in MEDIA_PREFIXES and "/" in path:
            yield _media_name(path)


def _referenced_media(records):
    names = set()
    for row in records:
        model = apps.get_model(row["model"])
        for field in model._meta.local_fields:
            value = row["fields"].get(field.name)
            if isinstance(field, models.FileField) and value:
                names.add(_media_name(value))
            elif isinstance(field, models.JSONField):
                names.update(_legacy_refs(value))
    # Reject case collisions even when exporting on a case-sensitive server.
    if len({name.casefold() for name in names}) != len(names):
        raise _invalid()
    return names


def _factor_check(records, fingerprint):
    factors = [row for row in records if row["model"] == "home.adminsecondfactor"
               and (row["fields"].get("secret_encrypted") or row["fields"].get("recovery_hashes"))]
    if factors and not constant_time_compare(fingerprint, _key_fingerprint()):
        raise SiteSnapshotError(gettext("Administratorens app og gjenopprettingskoder krever samme private DJANGO_SECRET_KEY som på kildemaskinen. Nøkkelen følger ikke med fullkopien."))
    from .two_factor import _decrypt
    for row in factors:
        if row["fields"].get("secret_encrypted"):
            try:
                _decrypt(row["pk"], row["fields"]["secret_encrypted"])
            except ValueError:
                raise SiteSnapshotError(gettext("En lagret 2FA-app kunne ikke kontrolleres. Kontroller den private nøkkelen og bruker-ID-ene før import.")) from None


def export_snapshot(output, *, maintenance_confirmed=False):
    _maintenance(maintenance_confirmed)
    output = Path(output)
    public_roots = [_media_root()]
    if getattr(settings, "STATIC_ROOT", None):
        public_roots.append(Path(settings.STATIC_ROOT).resolve())
    public_roots.extend(Path(value[1] if isinstance(value, (tuple, list)) else value).resolve()
                        for value in getattr(settings, "STATICFILES_DIRS", []))
    public_roots.extend((Path(config.path) / "static").resolve() for config in apps.get_app_configs())
    if any(output.resolve().is_relative_to(root) for root in public_roots):
        raise SiteSnapshotError(gettext("Fullkopien må lagres privat utenfor mediemappen. Bruk en ny fil; eksisterende filer overskrives ikke."))
    records, counts, data_bytes = [], Counter(), 2
    with transaction.atomic():
        for model in snapshot_models():
            for instance in model._base_manager.order_by(model._meta.pk.name).iterator(chunk_size=500):
                row = serializers.serialize("python", [instance], use_natural_foreign_keys=True)[0]
                row["fields"].update(RESET_FIELDS.get(row["model"], {}))
                data_bytes += len(_json(row)) + 1
                if data_bytes > MAX_DATA_BYTES:
                    raise _invalid()
                records.append(row)
                counts[row["model"]] += 1
                if len(records) > MAX_RECORDS:
                    raise _invalid()
        _factor_check(records, _key_fingerprint())
        raw = _json(records)
        if len(raw) > MAX_DATA_BYTES:
            raise _invalid()
        names = _referenced_media(records)
        if len(names) + 2 > MAX_MEMBERS:
            raise _invalid()
        descriptor = None
        created = False
        try:
            descriptor = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            created = True
            os.chmod(output, 0o600)
            with os.fdopen(descriptor, "wb") as target:
                descriptor = None
                with ZipFile(target, "w", compression=ZIP_DEFLATED, allowZip64=True) as archive:
                    archive.writestr("data.json", raw)
                    assets, total = [], len(raw)
                    for name in sorted(names):
                        path = _media_path(name)
                        before = path.stat()
                        if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_FILE_BYTES:
                            raise _invalid()
                        digest, size = sha256(), 0
                        with path.open("rb") as source, archive.open("media/" + name, "w", force_zip64=True) as destination:
                            while chunk := source.read(CHUNK):
                                size += len(chunk)
                                total += len(chunk)
                                if size > MAX_FILE_BYTES or total > MAX_TOTAL_BYTES:
                                    raise _invalid()
                                digest.update(chunk)
                                destination.write(chunk)
                        after = path.stat()
                        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns) or size != before.st_size:
                            raise _invalid()
                        assets.append({"name": name, "size": size, "sha256": digest.hexdigest()})
                    manifest_raw = _json({"format": FORMAT, "version": VERSION,
                        "created_at": timezone.now().isoformat(), "source_vendor": connection.vendor,
                        "model_schema": _schema(), "migrations": _migrations(), "excluded_models": sorted(EXCLUDED),
                        "reset_fields": RESET_FIELDS, "secret_key_fingerprint": _key_fingerprint(),
                        "data_size": len(raw), "data_sha256": sha256(raw).hexdigest(),
                        "counts": dict(counts), "assets": assets})
                    if len(manifest_raw) > MAX_MANIFEST_BYTES:
                        raise _invalid()
                    archive.writestr("manifest.json", manifest_raw)
            if output.stat().st_size > MAX_ARCHIVE_BYTES:
                raise _invalid()
        except Exception as error:
            if descriptor is not None:
                os.close(descriptor)
            if created:
                output.unlink(missing_ok=True)
            if isinstance(error, SiteSnapshotError):
                raise
            raise SiteSnapshotError(gettext("Fullkopien kunne ikke skrives eller en brukt mediefil mangler. Ingen eksisterende fil er overskrevet.")) from None
    return {"records": len(records), "assets": len(names), "counts": dict(counts)}


def _validate_records(records, manifest):
    if not isinstance(records, list) or len(records) > MAX_RECORDS:
        raise _invalid()
    allowed = {model._meta.label_lower: model for model in snapshot_models()}
    seen, counts = set(), Counter()
    for row in records:
        if not isinstance(row, dict) or set(row) != {"model", "pk", "fields"} or row["model"] not in allowed:
            raise _invalid()
        model = allowed[row["model"]]
        expected = {field.name for field in [*model._meta.local_fields, *model._meta.local_many_to_many] if not field.primary_key}
        if not isinstance(row["fields"], dict) or set(row["fields"]) != expected or row["pk"] is None:
            raise _invalid()
        try:
            identity = (row["model"], str(model._meta.pk.to_python(row["pk"])))
        except Exception:
            raise _invalid() from None
        if identity in seen:
            raise _invalid()
        seen.add(identity)
        counts[row["model"]] += 1
        if any(row["fields"].get(field) != value for field, value in RESET_FIELDS.get(row["model"], {}).items()):
            raise _invalid()
    if dict(counts) != manifest["counts"]:
        raise _invalid()
    _factor_check(records, manifest["secret_key_fingerprint"])


@contextmanager
def _validated_archive(package):
    try:
        info = Path(package).stat()
        if info.st_size > MAX_ARCHIVE_BYTES or not stat.S_ISREG(info.st_mode):
            raise _invalid()
        with ZipFile(package) as archive:
            infos = archive.infolist()
            names = [info.filename for info in infos]
            if (len(infos) > MAX_MEMBERS or len(set(names)) != len(names)
                    or len({name.casefold() for name in names}) != len(names)
                    or sum(info.file_size for info in infos) > MAX_TOTAL_BYTES
                    or any(info.flag_bits & 1 or info.is_dir() or stat.S_ISLNK(info.external_attr >> 16)
                           or info.compress_type not in {0, ZIP_DEFLATED} for info in infos)):
                raise _invalid()
            by_name = {info.filename: info for info in infos}
            if by_name["manifest.json"].file_size > MAX_MANIFEST_BYTES or by_name["data.json"].file_size > MAX_DATA_BYTES:
                raise _invalid()
            manifest = _load(archive.read("manifest.json"))
            required = {"format", "version", "created_at", "source_vendor", "model_schema", "migrations", "excluded_models", "reset_fields", "secret_key_fingerprint", "data_size", "data_sha256", "counts", "assets"}
            if not isinstance(manifest, dict) or set(manifest) != required or manifest["format"] != FORMAT or manifest["version"] != VERSION:
                raise _invalid()
            if manifest["model_schema"] != _schema() or manifest["migrations"] != _migrations() or manifest["reset_fields"] != RESET_FIELDS or manifest["excluded_models"] != sorted(EXCLUDED):
                raise SiteSnapshotError(gettext("Fullkopien og målserveren har ulike modeller eller migreringer. Bruk samme prosjektversjon og kjør migrate først."))
            raw = archive.read("data.json")
            if len(raw) != manifest["data_size"] or sha256(raw).hexdigest() != manifest["data_sha256"]:
                raise _invalid()
            records = _load(raw)
            _validate_records(records, manifest)
            expected, asset_names = {"data.json", "manifest.json"}, set()
            if not isinstance(manifest["assets"], list):
                raise _invalid()
            for asset in manifest["assets"]:
                if not isinstance(asset, dict) or set(asset) != {"name", "size", "sha256"}:
                    raise _invalid()
                name = _media_name(asset["name"])
                member = "media/" + name
                if member in expected or type(asset["size"]) is not int or not 0 <= asset["size"] <= MAX_FILE_BYTES:
                    raise _invalid()
                expected.add(member)
                asset_names.add(name)
                info = by_name[member]
                if info.file_size != asset["size"]:
                    raise _invalid()
                digest = sha256()
                with archive.open(info) as stream:
                    while chunk := stream.read(CHUNK):
                        digest.update(chunk)
                if digest.hexdigest() != asset["sha256"]:
                    raise _invalid()
            if set(names) != expected or _referenced_media(records) != asset_names:
                raise _invalid()
            yield archive, manifest, records
    except SiteSnapshotError:
        raise
    except (BadZipFile, OSError, KeyError, TypeError, ValueError, RuntimeError, NotImplementedError, RecursionError):
        raise _invalid() from None


def _empty_target(*, replace_seed):
    from .curated_content import ContentPackageError, SEED_ID, _remove_unchanged_seed
    included = {model._meta.label_lower for model in snapshot_models()}
    for model in apps.get_models():
        label = model._meta.label_lower
        if (label in included or label.startswith(("auth.", "home.", "admin.", "sessions."))) and label != "auth.permission":
            query = model._base_manager.all()
            if label == "home.maptemplate" and replace_seed:
                query = query.exclude(pk=SEED_ID)
            if query.exists():
                raise SiteSnapshotError(gettext("Måldatabasen inneholder allerede brukerdata. Import krever en tom, migrert database; ingen eksisterende data overskrives."))
    if replace_seed:
        try:
            _remove_unchanged_seed()
        except ContentPackageError:
            raise SiteSnapshotError(gettext("Øyriket-eksemplet er endret eller har referanser. Det blir ikke slettet.")) from None


def import_snapshot(package, *, maintenance_confirmed=False, replace_seed=False, dry_run=False):
    _maintenance(maintenance_confirmed)
    created, committed = [], False
    with _validated_archive(package) as (archive, manifest, records):
        root = _media_root()
        # Refuse to merge into a directory containing unrelated or old media.
        if root.exists() and any(path.is_file() or path.is_symlink() for path in root.rglob("*")):
            raise SiteSnapshotError(gettext("Målserverens mediemappe må være tom før import. Eksisterende filer overskrives aldri."))
        try:
            with transaction.atomic(), connection.constraint_checks_disabled():
                _empty_target(replace_seed=replace_seed)
                # Explicit PKs are retained even on models with natural_key().
                # Only foreign keys to permissions, content types, users and
                # groups use natural keys. No --natural-primary behaviour.
                deferred = []
                for obj in serializers.deserialize("python", records, handle_forward_references=True):
                    obj.save()
                    if obj.deferred_fields:
                        deferred.append(obj)
                for obj in deferred:
                    obj.save_deferred_fields()
                connection.check_constraints()
                if dry_run:
                    transaction.set_rollback(True)
                else:
                    for asset in manifest["assets"]:
                        path = _media_path(asset["name"])
                        path.parent.mkdir(parents=True, exist_ok=True)
                        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                        created.append(path)
                        with os.fdopen(descriptor, "wb") as destination, archive.open("media/" + asset["name"]) as source:
                            while chunk := source.read(CHUNK):
                                destination.write(chunk)
                    # PostgreSQL sequences do not advance for explicit PKs.
                    # Reset them only for a real import, never for a dry run.
                    with connection.cursor() as cursor:
                        for sql in connection.ops.sequence_reset_sql(no_style(), snapshot_models()):
                            cursor.execute(sql)
            committed = not dry_run
        except SiteSnapshotError:
            raise
        except Exception:
            raise SiteSnapshotError(gettext("Importkontrollen mislyktes. Databasen er rullet tilbake, og ingen eksisterende data er overskrevet.")) from None
        finally:
            if not committed:
                for path in created:
                    path.unlink(missing_ok=True)
    return {"records": len(records), "assets": len(manifest["assets"]), "dry_run": dry_run, "counts": manifest["counts"]}
