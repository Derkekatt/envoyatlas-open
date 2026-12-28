"""Map tools for the command line (9 December 2026).

Made for the map workshop on the PC, so that Claude can look at and help with
the user's maps when asked. On the PC, run through the launcher so the PC's
own map database is used:

    .venv\\Scripts\\python.exe scripts\\desktop_workshop.py manage map_tools list
    ... map_tools show <map>            regions, names and approval
    ... map_tools export <map> <file>   a map package (.envoyatlas-map.zip) with the owner's setups
    ... map_tools import <file> [--owner NAME]

<map> is a map ID or an exact map name. Output is JSON, one object per line,
so it is easy to read for people and programs.
"""
import json
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError

from home.map_package import MapPackageError, build_package, create_map, create_setups, map_summary, read_package
from home.models import MapTemplate


def find_map(value):
    rows = MapTemplate.objects.filter(archived_at__isnull=True)
    try:
        return rows.get(pk=value)
    except (MapTemplate.DoesNotExist, ValueError, Exception):
        pass
    matches = list(rows.filter(name=value)[:2])
    if len(matches) != 1:
        raise CommandError(f"Fant ikke ett kart med ID eller navn {value!r}.")
    return matches[0]


class Command(BaseCommand):
    help = "List, show, export and import maps (map packages)."

    def add_arguments(self, parser):
        commands = parser.add_subparsers(dest="action", required=True)
        commands.add_parser("list")
        show = commands.add_parser("show")
        show.add_argument("map")
        export = commands.add_parser("export")
        export.add_argument("map")
        export.add_argument("file")
        load = commands.add_parser("import")
        load.add_argument("file")
        load.add_argument("--owner", default="")

    def emit(self, value):
        self.stdout.write(json.dumps(value, ensure_ascii=False))

    def handle(self, *args, **options):
        action = options["action"]
        if action == "list":
            for board in MapTemplate.objects.filter(archived_at__isnull=True, is_builtin=False).order_by("-updated_at"):
                self.emit(map_summary(board))
        elif action == "show":
            board = find_map(options["map"])
            summary = map_summary(board)
            summary["regions_list"] = [{"id": region.get("id"), "name": region.get("name", ""),
                                        "kind": region.get("region_kind", ""), "terrain": region.get("terrain", ""),
                                        "supply_center": bool(region.get("supply_center"))}
                                       for region in board.map_data.get("regions", [])]
            self.emit(summary)
        elif action == "export":
            board = find_map(options["map"])
            target = Path(options["file"])
            target.write_bytes(build_package(board, setups_of=board.owner))
            self.emit({"exported": str(target), "map": map_summary(board),
                       "setups": board.startsetup_set.filter(owner=board.owner, archived_at__isnull=True,
                                                             is_builtin=False).count()})
        elif action == "import":
            username = options["owner"] or (settings.DESKTOP_WORKSHOP_USER if getattr(settings, "DESKTOP_WORKSHOP", False) else "")
            if not username:
                raise CommandError("Oppgi --owner med brukernavnet som skal eie kartet.")
            try:
                owner = get_user_model().objects.get(username=username)
            except get_user_model().DoesNotExist:
                if getattr(settings, "DESKTOP_WORKSHOP", False):
                    from home.desktop_mode import desktop_user
                    owner = desktop_user()
                else:
                    raise CommandError(f"Fant ikke brukeren {username!r}.") from None
            try:
                with open(options["file"], "rb") as handle:
                    package = read_package(handle)
                board, approved = create_map(owner, package)
            except (OSError, MapPackageError) as error:
                raise CommandError(str(error)) from None
            created, skipped = create_setups(owner, board, package)
            self.emit({"imported": map_summary(board), "approved": approved,
                       "setups": [{"id": str(setup.pk), "name": setup.name} for setup in created], "setups_skipped": skipped})
