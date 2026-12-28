"""Where the AI map workshop keeps its files.

Everything lives outside OneDrive and outside the PC map workshop's own folder:

    %LOCALAPPDATA%\\EnvoyAtlas\\KI-kartverksted\\
        cache\\        downloaded reference data (Natural Earth, historical borders)
        projects\\     one folder per map project (spec.json, build\\, out\\)

AIMAP_HOME moves the whole folder (the tests use a temporary one).
"""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def home():
    value = os.environ.get("AIMAP_HOME")
    if value:
        return Path(value)
    return Path(os.environ.get("LOCALAPPDATA", Path.home())) / "EnvoyAtlas" / "KI-kartverksted"


def cache_dir():
    path = home() / "cache"
    path.mkdir(parents=True, exist_ok=True)
    return path


def projects_dir():
    path = home() / "projects"
    path.mkdir(parents=True, exist_ok=True)
    return path


def project_path(value):
    """A project is given by its name (under projects\\) or by a folder path."""
    path = Path(value)
    if path.is_absolute() or len(path.parts) > 1:
        return path.resolve()
    return projects_dir() / value
