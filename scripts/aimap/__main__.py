"""Run the AI map workshop:  .venv\\Scripts\\python.exe scripts\\aimap <command> ..."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aimap.cli import main  # noqa: E402

raise SystemExit(main())
