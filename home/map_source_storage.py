"""Reference-aware lifetimes for immutable original map images.

An import approval transfers a database reference, not file bytes. Both legacy
image directories remain valid; their prefix never grants access to a file.
"""
import logging
from pathlib import PurePosixPath

from django.db import transaction
from django.db.models import F

from .models import MapImportDraft, MapTemplate


MAP_IMAGE_DIRECTORIES = frozenset({"map_sources", "map_import_drafts", "map_job_inputs"})


def lock_source_map(map_id):
    """Serialise reference transfers/copies before reading an original path.

    The no-op UPDATE takes the same row write lock on PostgreSQL and SQLite;
    select_for_update alone has no effect on SQLite. Call inside atomic().
    """
    MapTemplate.objects.filter(pk=map_id).update(updated_at=F("updated_at"))


def is_map_image_name(name):
    if not name or "\\" in name:
        return False
    path = PurePosixPath(name)
    return (not path.is_absolute() and len(path.parts) > 1
            and path.parts[0] in MAP_IMAGE_DIRECTORIES
            and all(part not in {".", ".."} for part in path.parts))


def source_is_referenced(name, *, using="default"):
    from .map_job_models import MapJob
    return (MapTemplate.objects.using(using).filter(source_image=name).exists()
            or MapImportDraft.objects.using(using).filter(source_image=name).exists()
            or MapJob.objects.using(using).filter(input_image=name).exists())


def remove_unused_source_after_commit(storage, name, *, using="default"):
    """Never remove a shared original or bytes belonging to rolled-back work.

    Recheck references when the outermost transaction commits, since a copy or
    replacement may have been added later in the same transaction. Failures
    leave a recoverable unused file rather than a broken map.
    """
    if not is_map_image_name(name):
        return

    def cleanup():
        try:
            if source_is_referenced(name, using=using):
                return
            storage.delete(name)
        except Exception:
            # Remote backends may raise SDK exceptions rather than OSError.
            # Do not expose credentials or turn committed work into a 500.
            logging.getLogger(__name__).warning("Could not remove an unused map source image.")

    transaction.on_commit(cleanup, using=using)
