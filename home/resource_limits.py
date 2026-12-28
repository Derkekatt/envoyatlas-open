"""Bounded local-media storage; one lock also covers independent web workers."""
from contextlib import contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import threading

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.storage import FileSystemStorage
from django.utils.translation import gettext

_owner = ContextVar("media_upload_owner", default=None)
_thread_lock = threading.RLock()


class MediaQuotaExceeded(ValidationError, ValueError):
    def __str__(self):
        return self.message


@contextmanager
def media_owner(user_id):
    token = _owner.set(user_id)
    try:
        yield
    finally:
        _owner.reset(token)


@contextmanager
def _budget_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    with _thread_lock, (root / ".upload-budget.lock").open("a+b") as handle:
        if handle.tell() == 0:
            handle.write(b"\0")
            handle.flush()
        handle.seek(0)
        if os.name == "nt":
            import msvcrt
            # Blocking, process-wide storage admission; no map calculation here.
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _referenced_names(user_id):
    if user_id is None:
        return set()
    from .models import MapTemplate, MapImportDraft
    from .social_models import Profile
    from .map_job_models import MapJob
    names = set(MapTemplate.objects.filter(owner_id=user_id).values_list("source_image", flat=True))
    names.update(MapImportDraft.objects.filter(map_template__owner_id=user_id).values_list("source_image", flat=True))
    names.update(Profile.objects.filter(user_id=user_id).values_list("avatar", flat=True))
    names.update(MapJob.objects.filter(owner_id=user_id).values_list("input_image", flat=True))
    names.discard("")
    return names


def _inventory(root):
    sizes = {}
    metadata = {".upload-budget.lock", ".upload-owners.json", ".upload-owners.pending"}
    for path in root.rglob("*"):
        if path.is_symlink():
            continue
        relative = path.relative_to(root).as_posix()
        if path.is_file() and relative not in metadata:
            sizes[relative] = path.stat().st_size
    ledger_path = root / ".upload-owners.json"
    try:
        ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.exists() else {}
        if not isinstance(ledger, dict):
            raise ValueError
    except (ValueError, OSError):
        # Never silently discard quota attribution after damaged metadata.
        raise MediaQuotaExceeded(gettext("Lagringsoversikten må kontrolleres av administrator før nye filer kan lastes opp.")) from None
    return sizes, {name: owner for name, owner in ledger.items() if name in sizes}


def _check(root, user_id, additional_bytes, *, sizes=None, ledger=None):
    if sizes is None:
        sizes, ledger = _inventory(root)
    if sum(sizes.values()) + additional_bytes > settings.MEDIA_QUOTA_BYTES:
        raise MediaQuotaExceeded(gettext("Nettstedets lagringsgrense er nådd. Kontakt support før du laster opp flere filer."))
    if user_id is not None:
        owned = _referenced_names(user_id) | {name for name, owner in ledger.items() if owner == user_id}
        used = sum(size for name, size in sizes.items() if name in owned)
        if used + additional_bytes > settings.USER_MEDIA_QUOTA_BYTES:
            raise MediaQuotaExceeded(gettext("Du har nådd lagringsgrensen for opplastinger. Fjern ubrukte utkast eller kontakt support."))


def ensure_media_capacity(user, additional_bytes):
    """Preflight only; the storage backend repeats it atomically at actual save."""
    root = Path(settings.MEDIA_ROOT).resolve()
    user_id = getattr(user, "pk", user) if user is not None else None
    with _budget_lock(root):
        _check(root, user_id, additional_bytes)


class BudgetedFileSystemStorage(FileSystemStorage):
    def _save(self, name, content):
        root = Path(self.location).resolve()
        with _budget_lock(root):
            sizes, ledger = _inventory(root)
            user_id = _owner.get()
            _check(root, user_id, content.size, sizes=sizes, ledger=ledger)
            saved = super()._save(name, content)
            if user_id is not None:
                ledger[saved] = user_id
            ledger_path = root / ".upload-owners.json"
            temporary = root / ".upload-owners.pending"
            try:
                temporary.write_text(json.dumps(ledger, separators=(",", ":")), encoding="utf-8")
                os.replace(temporary, ledger_path)
            except OSError:
                super().delete(saved)
                raise MediaQuotaExceeded(gettext("Filen kunne ikke registreres trygt. Prøv opplastingen på nytt.")) from None
            return saved
