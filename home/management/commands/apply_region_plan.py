"""Fix straits on a map with a written plan (21 December 2026, home/region_plan.py).

    manage.py apply_region_plan <map> <plan.json> [--setup ID ...] [--apply] [--allow-drops]

<map> is a map ID or an exact map name. <plan.json> is a file, or the name of
a checked plan in home/region_plan.py (traditional-europe-straits). A file
holds a JSON list of steps:

    [{"sea": "Baltic Sea", "land": "Denmark", "line": [[412, 244], [432, 244]]}]

Each step splits the sea along the line (map pixels) and makes the smaller
piece («piece": "new", or "kept" for the other one) part of the land region
as an amphibious region. Without --apply nothing is saved; the command shows
which connections disappear or appear and what the setups keep.

Take a backup first. Parties are never changed.
"""
import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.utils.translation import override

from home.region_plan import KNOWN_PLANS, PlanError, read_plan, run_plan
from home.management.commands.map_tools import find_map


class Command(BaseCommand):
    help = "Split seas at straits and merge the strait into a land region (amphibious), then publish the new version."

    def add_arguments(self, parser):
        parser.add_argument("map")
        parser.add_argument("plan")
        parser.add_argument("--setup", action="append", default=[], help="Start setup ID to move to the new map version (repeatable).")
        parser.add_argument("--apply", action="store_true", help="Save the result. Without it everything is rolled back.")
        parser.add_argument("--allow-drops", action="store_true", help="Allow setups to lose assignments that no longer fit.")

    def handle(self, *args, **options):
        board = find_map(options["map"])
        try:
            plan = options["plan"]
            steps = read_plan(plan if plan in KNOWN_PLANS else Path(plan).read_text(encoding="utf-8"))
            with override("nb"):
                summary = run_plan(board.pk, steps, options["setup"], apply=options["apply"], allow_drops=options["allow_drops"])
        except (PlanError, ValueError, OSError) as error:
            raise CommandError(str(error)) from error
        self.stdout.write(json.dumps(summary, ensure_ascii=False, indent=2))
        if not options["apply"]:
            self.stdout.write("Prøvekjøring: ingenting er lagret. Legg til --apply for å lagre.")
