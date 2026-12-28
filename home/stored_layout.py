"""The static picture of a map, computed once and stored (15 December 2026).

Every map on the site is drawn from two parts: the static layout (outlines,
names, supply-centre and unit positions, coast names and the map's control
notes), which depends only on the locked map, and the game state on top of it
(colours and units). For Holy Roman Empire 1789 the layout took about seven
seconds and a lot of memory, in every server process and after every restart.

Now it is computed once per map content, language and layout code, and kept in
the database (StoredMapLayout, compressed JSON); reading it takes milliseconds.
An ordinary map is computed at once the first time it is shown. A huge map
(heavy_maps.is_heavy) is computed by the map worker, in the slice of the map
workshop, while web pages show «Kartet tegnes …» and check again
(stored_layout_queue.py). A web request therefore never computes a huge map;
scripts, the game worker and Discord jobs still compute one when they need it.

The key contains a hash of this module and every home module it imports, and
of the translated texts in them: a new release with other layout code simply
computes the pictures again. Nothing private is stored: only the locked map.
"""
from collections import OrderedDict
from contextvars import ContextVar
from datetime import timedelta
from functools import lru_cache
import ast
import hashlib
import json
from pathlib import Path
import threading
import zlib

from django.conf import settings
from django.db import DatabaseError, IntegrityError, transaction
from django.utils import timezone, translation

# Raise when the content of the stored layout changes without a code change.
FORMAT = 1
HOME = Path(__file__).resolve().parent
_MEMORY = OrderedDict()
_MEMORY_LIMIT = 8
_MEMORY_LOCK = threading.Lock()
_VERSIONS = {}
# Set by the web middleware (stored_layout_queue.py): may a huge map wait for
# the map worker? Everywhere else (scripts, workers, tests) it is computed.
defer_heavy = ContextVar("envoyatlas_defer_heavy_layout", default=False)


class LayoutPending(Exception):
    """The map worker is drawing this huge map; show a message and ask again."""

    def __init__(self, fingerprint, language, state):
        super().__init__(fingerprint)
        self.fingerprint, self.language, self.state = fingerprint, language, state


def layout_fingerprint(board, geometry):
    """Content key of a map, whatever the order of its keys.

    PostgreSQL gives JSON keys back in its own order, so a party just created
    in memory and the same party read from the database must still have the
    same key. Sorting the keys costs nothing measurable: about 9 ms for Berlin
    1945 and 50 ms for Holy Roman Empire 1789 on the PC.
    """
    value = [board, geometry]
    try:
        raw = json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    except TypeError:
        # Number and text keys in one object cannot be sorted together; as
        # JSON they are all text, which is also what the database gives back.
        raw = json.dumps(json.loads(json.dumps(value)), ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return hashlib.blake2b(raw.encode(), digest_size=16).hexdigest()


def current_language():
    return (translation.get_language() or settings.LANGUAGE_CODE).lower()[:16]


def site_languages():
    return [code.lower() for code, _name in settings.LANGUAGES]


def _home_imports(name):
    tree = ast.parse((HOME / f"{name}.py").read_text(encoding="utf-8-sig"))
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level == 1:
                found.update([node.module.split(".")[0]] if node.module else [alias.name for alias in node.names])
            elif node.level == 0 and (node.module or "").startswith("home."):
                found.add(node.module.split(".")[1])
        elif isinstance(node, ast.Import):
            found.update(alias.name.split(".")[1] for alias in node.names if alias.name.startswith("home."))
    return {item for item in found if (HOME / f"{item}.py").is_file()}


@lru_cache(maxsize=1)
def layout_modules():
    """This module and every home module it imports, also inside functions."""
    todo, seen = ["stored_layout"], set()
    while todo:
        name = todo.pop()
        if name not in seen:
            seen.add(name)
            todo.extend(_home_imports(name) - seen)
    return tuple(sorted(seen))


@lru_cache(maxsize=1)
def _code_state():
    digest = hashlib.blake2b(digest_size=16)
    digest.update(f"format {FORMAT}\n".encode())
    messages = set()
    for name in layout_modules():
        source = (HOME / f"{name}.py").read_bytes()
        digest.update(name.encode() + b"\0" + source + b"\0")
        for node in ast.walk(ast.parse(source)):
            if (isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in {"gettext", "gettext_lazy"}
                    and node.args and isinstance(node.args[0], ast.Constant) and isinstance(node.args[0].value, str)):
                messages.add(node.args[0].value)
    return digest.digest(), tuple(sorted(messages))


def layout_version(language):
    """Hash of the layout code and of its texts in this language."""
    version = _VERSIONS.get(language)
    if version is None:
        code, messages = _code_state()
        with translation.override(language):
            texts = json.dumps([translation.gettext(message) for message in messages], ensure_ascii=False)
        version = _VERSIONS[language] = hashlib.blake2b(code + texts.encode(), digest_size=16).hexdigest()
    return version


def pack(value):
    return zlib.compress(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode(), 6)


def unpack(packed):
    return json.loads(zlib.decompress(packed))


def _recall(key):
    with _MEMORY_LOCK:
        packed = _MEMORY.get(key)
        if packed is not None:
            _MEMORY.move_to_end(key)
        return packed


def _remember(key, packed):
    with _MEMORY_LOCK:
        _MEMORY[key] = packed
        _MEMORY.move_to_end(key)
        while len(_MEMORY) > _MEMORY_LIMIT:
            _MEMORY.popitem(last=False)


def clear_memory():
    with _MEMORY_LOCK:
        _MEMORY.clear()


def compute_layout(board, geometry):
    """The static part of every picture of this map, in the active language.

    The same steps as party_views.map_preview took before (15 December 2026):
    names and symbols, coasts, unit anchors (with automatic armies moved off
    supply centres placed by hand), supply centres beside the units, names in
    the free space, and the map's control notes for the play screen. Also the
    simplified shapes of the game cards in «Mine partier» and «Finn parti»
    (map_thumbnails.party_thumbnail), which were computed in every process.
    """
    from .coast_names import coast_display_context
    from .connections import coast_audit
    from .heavy_maps import heavy_map
    from .map_display_layout import display_anchor_context, display_positions
    from .map_symbols import geometry_analysis, svg_region_context, symbol_context, unique_border_path
    from .map_thumbnails import bounded_thumbnail
    with heavy_map(geometry):
        board_regions = board.get("regions", [])
        analysis = geometry_analysis(geometry)
        symbols = symbol_context(geometry, board_regions, analysis=analysis)
        coasts = coast_display_context(board, geometry)
        anchors = display_anchor_context(board, geometry, analysis=analysis, coast_display=coasts)
        sizes, placed = display_positions(board_regions, analysis, symbols, anchors,
                                          width=geometry.get("width"), height=geometry.get("height"))
        regions = svg_region_context(geometry, board_regions, analysis=analysis,
                                     obstacles={region_id: item["obstacles"] for region_id, item in placed.items()})
        for region in regions:
            region.update(symbols.get(region["id"], {}))
            point = placed.get(region["id"], {}).get("sc")
            if point:
                region["sc_x"], region["sc_y"] = point
            region["coast_labels"] = [{"code": code, **item} for code, item in coasts.get(region["id"], {}).items()]
        return {"width": geometry["width"], "height": geometry["height"],
                "border_path": unique_border_path(geometry, analysis=analysis), "symbol_sizes": sizes,
                "regions": regions, "anchors": anchors, "coasts": coasts, "warnings": coast_audit(board, geometry),
                "card": bounded_thumbnail(board, geometry)}


def _row_filter(fingerprint, language, version):
    from .stored_layout_models import StoredMapLayout
    return StoredMapLayout.objects.filter(fingerprint=fingerprint, language=language, version=version)


def store_layout(fingerprint, language, version, packed, *, heavy):
    """Save a computed layout; a second process saving the same one is fine."""
    from .stored_layout_models import StoredMapLayout
    now = timezone.now()
    ready = {"state": StoredMapLayout.READY, "data": packed, "source": b"", "heavy": heavy,
             "error": "", "updated_at": now, "used_at": now}
    try:
        with transaction.atomic():
            if not _row_filter(fingerprint, language, version).update(**ready):
                StoredMapLayout.objects.create(fingerprint=fingerprint, language=language, version=version, **ready)
    except IntegrityError:
        # Another process stored the same picture at the same moment.
        try:
            with transaction.atomic():
                _row_filter(fingerprint, language, version).update(**ready)
        except DatabaseError:
            return False
    except DatabaseError:
        # A read-only or busy database must not stop the page; the picture
        # is simply computed again next time.
        return False
    return True


def queue_layout(fingerprint, language, version, board, geometry):
    """Ask the map worker for this picture; True if it was not asked before."""
    from .stored_layout_models import StoredMapLayout
    try:
        with transaction.atomic():
            StoredMapLayout.objects.create(fingerprint=fingerprint, language=language, version=version,
                                           state=StoredMapLayout.PENDING, heavy=True, source=pack([board, geometry]))
    except IntegrityError:
        return False
    return True


def static_layout(board, geometry, *, fingerprint=None):
    """The stored static layout of this map in the active language.

    Always a new copy, so a caller may change it. Raises LayoutPending only
    inside a web request (``defer_heavy``) and only for a huge map that the
    map worker has not finished yet.
    """
    from .heavy_maps import is_heavy
    from .stored_layout_models import StoredMapLayout
    language = current_language()
    fingerprint = fingerprint or layout_fingerprint(board, geometry)
    version = layout_version(language)
    key = (fingerprint, language, version)
    packed = _recall(key)
    if packed is not None:
        return unpack(packed)
    row = _row_filter(fingerprint, language, version).values_list("pk", "state", "data", "used_at").first()
    if row is not None and row[1] == StoredMapLayout.READY and row[2]:
        pk, _state, data, used_at = row
        packed = bytes(data)
        _remember(key, packed)
        if used_at is None or used_at < timezone.now() - timedelta(days=1):
            # Lets the worker forget pictures that nobody has looked at for long.
            StoredMapLayout.objects.filter(pk=pk).update(used_at=timezone.now())
        return unpack(packed)
    heavy = is_heavy(geometry)
    if heavy and defer_heavy.get():
        if row is None:
            queue_layout(fingerprint, language, version, board, geometry)
        raise LayoutPending(fingerprint, language, row[1] if row is not None else StoredMapLayout.PENDING)
    packed = pack(compute_layout(board, geometry))
    store_layout(fingerprint, language, version, packed, heavy=heavy)
    _remember(key, packed)
    return unpack(packed)
