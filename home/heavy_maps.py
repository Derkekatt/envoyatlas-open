"""One heavy layout of a huge map at a time in each process (15 December 2026).

Two threads that built the editor or a preview of Holy Roman Empire 1789 at
the same time (often the same page loaded again while the first was still
working) needed twice the memory and each took twice as long. With this lock
the second waits, and then mostly finds the results already in the caches.
Ordinary maps never wait: only maps with many outline points take the lock.
"""
from contextlib import contextmanager
import threading

# Holy Roman Empire 1789 has 138 556 points, North America 104 418 and Africa
# 56 502; Berlin 1945 (27 612) and the standard maps stay below the limit.
HEAVY_ARC_POINTS = 50_000

_lock = threading.RLock()


def arc_points(geometry):
    arcs = geometry.get("arcs") if isinstance(geometry, dict) else None
    return sum(len(arc) for arc in arcs) if isinstance(arcs, list) else 0


def is_heavy(geometry):
    return arc_points(geometry) >= HEAVY_ARC_POINTS


@contextmanager
def heavy_map(geometry):
    """Hold the process-wide lock while working on a huge map; re-entrant."""
    if not is_heavy(geometry):
        yield
        return
    with _lock:
        yield
