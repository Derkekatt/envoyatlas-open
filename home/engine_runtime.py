"""Initialize a GoDip position without resolving or advancing its phase."""
from django.utils.translation import gettext, gettext_lazy
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading

from django.conf import settings

_build_lock = threading.Lock()
_permission_paths = {}


def bridge_executable(*, fresh_permissions=False):
    configured = os.environ.get("GODIP_BRIDGE_PATH")
    if configured:
        if not Path(configured).is_file() or (os.name != "nt" and not os.access(configured, os.X_OK)):
            raise ValueError(gettext('GODIP_BRIDGE_PATH viser ikke til et kjørbart GoDip-program.'))
        return configured
    root = Path(settings.BASE_DIR) / "engine" / "godipbridge"
    go = shutil.which("go")
    if not go:
        portable = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs/go-portable-1.27.2/go/bin/go.exe"
        go = str(portable) if portable.is_file() else None
    if not go:
        raise ValueError(gettext('GoDip kan ikke startes: installer Go eller sett GODIP_BRIDGE_PATH til den kompilerte adapteren.'))
    files = sorted(root.rglob("*.go")) + [root / "go.mod", root / "go.sum"]
    digest = hashlib.sha256(b"".join(path.read_bytes() for path in files)).hexdigest()[:20]
    if fresh_permissions:
        if digest in _permission_paths and Path(_permission_paths[digest]).is_file():
            return _permission_paths[digest]
        # A sandbox-built Windows executable can be unreadable to the user's
        # development server. Build with the current process's own permissions.
        cache = Path(tempfile.mkdtemp(prefix="diplomacy-engine-user-"))
    else:
        cache = Path(tempfile.gettempdir()) / "diplomacy-engine"
        cache.mkdir(exist_ok=True)
    executable = cache / (digest + (".exe" if os.name == "nt" else ""))
    with _build_lock:
        if not executable.is_file():
            env = os.environ.copy()
            env.update(GOPROXY="off", GOTOOLCHAIN="local")
            if fresh_permissions:
                env["GOCACHE"] = str(cache / "go-cache")
            else:
                env.setdefault("GOCACHE", str(cache / "go-cache"))
            with tempfile.TemporaryDirectory(prefix="build-", dir=cache) as build_dir:
                output = Path(build_dir) / executable.name
                try:
                    result = subprocess.run([go, "build", "-o", str(output), "./cmd/godip-json"], cwd=root,
                                            env=env, capture_output=True, text=True, timeout=120)
                except (OSError, subprocess.TimeoutExpired) as error:
                    raise ValueError(gettext('GoDip-programmet kunne ikke kompileres lokalt.')) from error
                if result.returncode:
                    raise ValueError(gettext('GoDip-programmet kunne ikke kompileres. Kontroller lokal Go-installasjon og avhengigheter.'))
                os.replace(output, executable)
    if fresh_permissions:
        _permission_paths[digest] = str(executable)
    return str(executable)


def _engine_json(payload):
    def run(executable):
        return subprocess.run([executable], input=json.dumps(payload, ensure_ascii=False),
                              capture_output=True, text=True, encoding="utf-8", timeout=30)
    try:
        try:
            result = run(bridge_executable())
        except PermissionError:
            if os.environ.get("GODIP_BRIDGE_PATH"):
                raise
            result = run(bridge_executable(fresh_permissions=True))
    except OSError as error:
        raise ValueError(gettext('GoDip-programmet kunne ikke kjøres. Kontroller programmets tilgangsrettigheter eller GODIP_BRIDGE_PATH.')) from error
    except subprocess.TimeoutExpired as error:
        raise ValueError(gettext('GoDip svarte ikke. Partiet er ikke startet; prøv igjen etter å ha kontrollert motoren.')) from error
    if result.returncode:
        raise ValueError(gettext('GoDip avviste kart/startoppsett: ') + result.stderr.strip()[:800])
    try:
        return json.loads(result.stdout)
    except (ValueError, TypeError) as error:
        raise ValueError(gettext('GoDip returnerte et ugyldig svar.')) from error


def run_engine(payload):
    position = _engine_json(payload)
    if not isinstance(position, dict) or not isinstance(position.get("phase"), dict):
        raise ValueError(gettext('GoDip returnerte ikke en gyldig spillfase.'))
    return position


def initialize_position(board, setup_rules):
    from .open_sea import engine_board
    position = run_engine({"operation": "initialize", "map": engine_board(board), "setup": setup_rules})
    if position.get("phase") != {"year": 1901, "season": "Spring", "type": "Movement"}:
        raise ValueError(gettext('GoDip initialiserte ikke den forventede første bevegelsesfasen.'))
    return position


def resolve_position(board, setup_rules, position, orders, *, validate=False, cored_homes=None, revoked_homes=None):
    # Result also has resolutions/validations; the strict Position schema does
    # not. Explicit empty maps prevent LoadMap from restoring starting units.
    state = {field: position[field] for field in ("phase", "units", "supply_centers", "dislodged", "dislodgers", "bounces") if field in position}
    state.setdefault("units", {})
    state.setdefault("supply_centers", {})
    from .open_sea import engine_board
    payload = {"operation": "validate" if validate else "resolve", "map": engine_board(board),
               "setup": setup_rules, "position": state, "orders": orders}
    if cored_homes:
        payload["cored_homes"] = cored_homes
    if revoked_homes:
        # Only Imperial games with a takeover send this; others stay unchanged.
        payload["revoked_homes"] = revoked_homes
    return run_engine(payload)


def decide_battles(board, setup_rules, position, orders, winners, *, rest=False):
    """One movement phase where somebody says who wins the battles (engine/godipbridge/battles.go).

    ``winners`` maps battle IDs to the winner's place, or "" for nobody. The
    answer has ``waiting`` and ``battles``. While battles wait, the position is
    unchanged; otherwise it is the position after the phase. ``rest`` lets the
    ordinary rules decide the battles that are not in ``winners``.
    """
    from .open_sea import engine_board
    state = {field: position[field] for field in ("phase", "units", "supply_centers") if field in position}
    result = run_engine({"operation": "battles", "map": engine_board(board), "setup": setup_rules, "position": state,
                         "orders": orders, "answers": {"winners": winners, "rest": rest}})
    if type(result.get("waiting")) is not bool or not isinstance(result.get("battles"), list):
        raise ValueError(gettext('GoDip returnerte et ugyldig svar.'))
    return result


def simulate_position(board, setup_rules, position, simulation):
    """Score many order sets for one movement phase (engine/godipbridge/simulate.go).

    Only for the computer player: nothing is saved, and
    the plans never contain another player's secret orders.
    """
    from .open_sea import engine_board
    state = {field: position[field] for field in ("phase", "units", "supply_centers") if field in position}
    result = _engine_json({"operation": "simulate", "map": engine_board(board), "setup": setup_rules,
                           "position": state, "simulation": simulation})
    scores = result.get("scores") if isinstance(result, dict) else None
    if not isinstance(scores, list) or len(scores) != len(simulation["samples"]):
        raise ValueError(gettext('GoDip returnerte et ugyldig svar.'))
    return scores
