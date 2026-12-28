"""Small private heartbeat files for systemd monitoring; no user or game data."""
import os
from pathlib import Path
import time

_last_write = {}


def write_heartbeat(path):
    if not path:
        return
    target = Path(path)
    now = time.monotonic()
    if now - _last_write.get(str(target), -10) < 5 and target.is_file():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + f".{os.getpid()}.tmp")
    temporary.write_text(str(int(time.time())), encoding="ascii")
    temporary.replace(target)
    _last_write[str(target)] = now
