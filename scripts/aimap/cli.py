"""Commands of the AI map workshop. Run with no arguments, or «guide», for help."""
import argparse
import json
import os
import re
import shutil
import sqlite3
import sys
import time
from pathlib import Path

from . import VERSION, balance, geo, sources
from . import spec as specs
from .paths import ROOT, home, project_path, projects_dir

QUICK = """EnvoyAtlas AI map workshop ({version}). Read the guide first: scripts/aimap/GUIDE.md (or: guide --full)

  new NAME [--example africa|rome-100|north-america]   start a project (spec.json) in {projects}
  find DATASET [TEXT]           look up countries/provinces/historical states
       [--country XXX] [--bbox W S E N]   DATASET: ne/countries ne/provinces hist/<year> ...
  sources | fetch DATASET...    list / download reference data
  geo PROJECT                   borders only: build/borders.png + build/preview.png (fast loop)
  build PROJECT                 everything in a throwaway workshop: map, coasts, canals, SC,
                                approval, setup, GoDip start check, out/ files and report
  balance PROJECT               balance and colour report for the current spec (after one build)
  region PROJECT CODE...        a region's neighbours, coasts and fleet moves
  find ne/places CITY           a town's lon,lat (for seed points)
  maps                          the maps in the user's PC map workshop (read only)
  copy MAP PROJECT              start a project from a COPY of a PC workshop map
  install PROJECT               add the built map + setup to the PC map workshop (backup first)

Run as:  .venv\\Scripts\\python.exe scripts\\aimap <command> ...   (from the repository folder)
"""


def say(text=""):
    print(text, flush=True)


# ---- Django ----------------------------------------------------------------
def _go_on_path():
    if shutil.which("go"):
        return
    portable = Path(os.environ.get("LOCALAPPDATA", "")) / "Programs" / "go-portable-1.27.2" / "go" / "bin"
    for candidate in (Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Go" / "bin", portable, Path("/usr/local/go/bin")):
        if (candidate / ("go.exe" if os.name == "nt" else "go")).exists():
            os.environ["PATH"] = str(candidate) + os.pathsep + os.environ.get("PATH", "")
            return


def start_django(data_dir=None, *, migrate=True):
    """Configure Django like the PC map workshop. data_dir None = the user's real workshop."""
    _go_on_path()
    sys.path.insert(0, str(ROOT / "scripts"))
    import desktop_workshop
    if data_dir is not None:
        desktop_workshop.DATA = Path(data_dir)
    desktop_workshop.configure()
    if migrate:
        desktop_workshop.setup_django()
    else:
        import django
        django.setup()
        from django.db import connection
        from django.db.migrations.executor import MigrationExecutor
        if MigrationExecutor(connection).migration_plan(MigrationExecutor(connection).loader.graph.leaf_nodes()):
            raise SystemExit("The PC map workshop's database is older than this code. Start the PC program once "
                             "(it updates the database), close it, and try again.")
    return desktop_workshop.DATA


def fresh_workshop(folder):
    """A new, empty workshop database for one build; a migrated copy is kept to save time."""
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    migrations = sorted(str(path.relative_to(ROOT)) for path in (ROOT / "home" / "migrations").glob("0*.py"))
    key = f"{len(migrations)}-{migrations[-1].split(os.sep)[-1][:4] if migrations else 0}"
    template = home() / "cache" / f"empty-workshop-{key}.sqlite3"
    if template.exists():
        shutil.copyfile(template, folder / "kartverksted.sqlite3")
    start_django(folder)
    if not template.exists():
        template.parent.mkdir(parents=True, exist_ok=True)
        source = sqlite3.connect(folder / "kartverksted.sqlite3")
        target = sqlite3.connect(template)
        with target:
            source.backup(target)
        source.close()
        target.close()


# ---- commands ----------------------------------------------------------------
def cmd_guide(args):
    if getattr(args, "full", False):
        say((Path(__file__).parent / "GUIDE.md").read_text(encoding="utf-8"))
        return
    say(QUICK.format(version=VERSION, projects=projects_dir()))


def cmd_new(args):
    path = project_path(args.name)
    if (path / "spec.json").exists() and not args.force:
        raise SystemExit(f"{path / 'spec.json'} exists already (use --force to start over)")
    path.mkdir(parents=True, exist_ok=True)
    data = dict(specs.TEMPLATE, name=args.title or args.name)
    if args.example:
        example = Path(__file__).parent / "examples" / f"{args.example}.json"
        if not example.exists():
            raise SystemExit(f"no example {args.example!r}; examples: "
                             + ", ".join(p.stem for p in (Path(__file__).parent / "examples").glob("*.json")))
        data = json.loads(example.read_text(encoding="utf-8"))
    (path / "spec.json").write_text(specs.dumps(data), encoding="utf-8")
    say(f"project: {path}\nedit spec.json, then: geo {args.name}")


def cmd_sources(args):
    for name, (file_name, _) in sources.NATURAL_EARTH.items():
        cached = sources.dataset_path(name).exists()
        say(f"{name:<18} {'cached ' if cached else 'download'}  {file_name}")
    cached = [year for year in sources.HIST_YEARS if sources.dataset_path(f"hist/{year}").exists()]
    say(f"hist/<year>        cached: {' '.join(cached) or '-'}")
    say(f"                   years: {' '.join(sources.HIST_YEARS)}")
    for licence in sources.LICENCES.values():
        say(f"licence: {licence}")


def cmd_fetch(args):
    for name in args.datasets:
        path = sources.fetch(name, force=args.force)
        say(f"{name}: {path} ({path.stat().st_size // 1024} kB)")


def cmd_find(args):
    rows, total = sources.find(args.dataset, args.text or "", country=args.country,
                               bbox=args.bbox, limit=args.limit)
    kind = sources.kind_of(args.dataset)
    if kind == "places":
        say(f"{total} found{f', showing {len(rows)}' if total > len(rows) else ''} (biggest first); name | country, population | lon,lat")
        for feature in rows:
            say(f"{feature.name} | {feature.extra} | {feature.centre()[0]},{feature.centre()[1]}")
        return
    prefix = {"countries": "c:", "provinces": "p:", "history": "h:", "land": "", "lakes": ""}[kind]
    say(f"{total} found{f', showing {len(rows)}' if total > len(rows) else ''} (largest first); ref | name | type | km² | lon,lat")
    for feature in rows:
        ref = (f"p:{feature.country}/{feature.name}" if kind == "provinces" else
               f"{prefix}{feature.key}" if kind != "land" else f"#{feature.key}")
        say(f"{ref} | {feature.name} | {feature.extra} | {feature.area_km2():,.0f} | "
            f"{feature.centre()[0]},{feature.centre()[1]}")


def _load(args):
    project = project_path(args.project)
    try:
        return project, specs.load(project)
    except specs.SpecError as error:
        raise SystemExit("spec.json has problems:\n  " + "\n  ".join(error.problems)) from None


def _print_geo(report):
    say(f"geo: {report['size'][0]} x {report['size'][1]} px at {report['km_per_px']:g} km/px; regions {report['regions']}")
    say("smallest land regions (px): " + ", ".join(f"{code} {px}" for px, code in report["smallest_land_px"]))
    for line in report["warnings"]:
        say(f"  warning: {line}")


def run_geo(project, spec):
    try:
        report = geo.build(spec, project / "build", log=say)
    except (geo.GeoError, sources.SourceError) as error:
        lines = getattr(error, "problems", [str(error)])
        raise SystemExit("geo failed:\n  " + "\n  ".join(lines) + f"\n(look at {project / 'build' / 'preview.png'})") from None
    _print_geo(report)
    return report


def cmd_geo(args):
    project, spec = _load(args)
    if spec["base"]:
        raise SystemExit("this project is a copy of an existing map: its borders come from that map (run build)")
    run_geo(project, spec)
    say(f"look at {project / 'build' / 'preview.png'}")


def cmd_build(args):
    project, spec = _load(args)
    started = time.monotonic()
    geo_report = None
    if not spec["base"]:
        if args.skip_geo and (project / "build" / "labels.npy").exists():
            say("geo: kept from the last run")
        else:
            geo_report = run_geo(project, spec)
    say("site: a throwaway map workshop in build/workshop")
    fresh_workshop(project / "build" / "workshop")
    from .render import render_setup
    from .site import Builder, SiteError, build_user
    builder = Builder(project, spec, build_user(), log=say)
    step = "import"
    try:
        if spec["base"]:
            codes = json.loads((project / "base" / "codes.json").read_text(encoding="utf-8"))["codes"]
            builder.import_base(project / spec["base"], codes)
        else:
            builder.state = {}
            builder.import_image()
            step = "terrain"
            builder.terrain()
            step = "straits"
            builder.straits()
        step = "canals"
        builder.canals()
        step = "coast names"
        builder.coast_names()
        step = "supply centres"
        builder.supply_centres()
        step = "approval"
        builder.complete()
        step = "setup"
        setup = builder.setup()
        step = "files"
        builder.write_outputs()
    except (SiteError, ValueError) as error:
        raise SystemExit(f"build failed at «{step}»: {error}") from None
    graph = json.loads((project / "build" / "graph.json").read_text(encoding="utf-8"))
    render_setup(builder.board, setup.setup_data if setup else None, project / "out" / "setup-preview.png",
                 codes=builder.code_of)
    lines = report_lines(spec, graph, geo_report)
    (project / "out" / "report.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
    for line in lines:
        say(line)
    say(f"done in {time.monotonic() - started:.0f} s. Look at {project / 'out' / 'setup-preview.png'}; "
        f"when it is right: install {args.project}")


def report_lines(spec, graph, geo_report=None):
    lines = [f"map «{spec['name']}»"]
    terrain = {}
    for info in graph["regions"].values():
        terrain[info["terrain"]] = terrain.get(info["terrain"], 0) + 1
    lines.append(f"terrain: {terrain}")
    for code, coasts in graph.get("coast_seas", {}).items():
        names = graph["regions"][code]["coast_names"]
        lines.append(f"separate coasts {code}: " + ", ".join(f"{names.get(c, c)} -> {'/'.join(s) or '-'}" for c, s in coasts.items()))
    islands = [code for code, info in graph["regions"].items()
               if info["terrain"] in ("land", "coast") and not graph["army"].get(code)]
    if islands:
        lines.append(f"land regions armies cannot walk to (islands; convoys only): {', '.join(sorted(islands))}")
    codes = {info["id"]: code for code, info in graph["regions"].items()}
    for item in graph.get("conflicts", []) + graph.get("warnings", []):
        where = ", ".join(codes.get(rid, rid) for rid in item.get("region_ids") or [item.get("region_id")] if rid)
        if item.get("code") != "confirmed_coast_group":  # the canals asked for in the spec
            lines.append(f"workshop: {item.get('code')} {where}: {str(item.get('message', ''))[:200]}")
    text, warnings = balance.report(spec, graph)
    lines += text
    colour_text, colour_warnings = balance.colour_report(spec, graph) if spec["nations"] else ([], [])
    lines += colour_text
    for line in (geo_report or {}).get("warnings", []):
        lines.append(f"warning (geo): {line}")
    for line in warnings + colour_warnings:
        lines.append(f"warning: {line}")
    return lines


def cmd_balance(args):
    project, spec = _load(args)
    path = project / "build" / "graph.json"
    if not path.exists():
        raise SystemExit("run build first (the balance uses the finished map's connections)")
    for line in report_lines(spec, json.loads(path.read_text(encoding="utf-8"))):
        say(line)


def cmd_region(args):
    """Neighbours and coasts of some regions, from the last build (or the last geo run)."""
    project, spec = _load(args)
    graph_path, labels_path = project / "build" / "graph.json", project / "build" / "labels.json"
    if graph_path.exists():
        graph = json.loads(graph_path.read_text(encoding="utf-8"))
        for code in args.codes:
            info = graph["regions"].get(code)
            if not info:
                say(f"{code}: not in the last build")
                continue
            army = sorted({c.split("/")[0] for c in graph["army"].get(code, [])})
            fleet_from = [loc for loc in graph["fleet"] if loc == code or loc.startswith(code + "/")]
            say(f"{code} {info['name']} | {info['terrain']}{' | SC' if info['sc'] else ''} | army: {' '.join(army) or '-'}")
            for location in fleet_from:
                name = info["coast_names"].get(location.partition("/")[2], "")
                say(f"  fleet {location}{f' ({name})' if name else ''}: {' '.join(sorted(graph['fleet'][location]))}")
    elif labels_path.exists():
        meta = json.loads(labels_path.read_text(encoding="utf-8"))
        kinds = {item["code"]: item for item in meta["table"].values()}
        for code in args.codes:
            touching = sorted((length, b if a == code else a) for a, b, length in meta["adjacency"] if code in (a, b))
            say(f"{code} {kinds.get(code, {}).get('name', '?')} ({kinds.get(code, {}).get('km2', 0):,} km²) touches "
                f"(border px): " + ", ".join(f"{other} {length}" for length, other in reversed(touching)))
        say("(from the geo step; build gives the real army and fleet moves)")
    else:
        raise SystemExit("run geo or build first")


def cmd_maps(args):
    start_django(None, migrate=False)
    from home.map_package import map_summary
    from home.models import MapTemplate
    for board in MapTemplate.objects.filter(archived_at__isnull=True, is_builtin=False).order_by("-updated_at"):
        summary = map_summary(board)
        say(f"{summary['name']} | regions {summary['regions']} | SC {summary['supply_centres']} | "
            f"approved {summary['approved']} | id {summary['id']}")


def region_codes(regions):
    """Short unique codes from region names (for copies of existing maps)."""
    codes = {}
    for region in regions:
        words = re.findall(r"[a-z0-9]+", sources.fold(region.get("name") or region["id"]))
        if not words:
            words = ["r"]
        options = [words[0][:3]] if len(words) == 1 else [words[0][:2] + words[1][:1], words[0][:1] + words[1][:2]]
        options.append("".join(word[:1] for word in words)[:4])
        options = [re.sub(r"^[0-9]", "R", option.upper()) for option in options if option]
        code = next((option for option in options if option not in codes and specs.CODE.fullmatch(option)), None)
        number = 2
        while code is None or code in codes:
            code = f"{options[0][:7]}{number}"
            number += 1
        codes[code] = region
    return codes


def cmd_copy(args):
    project = project_path(args.project)
    if (project / "spec.json").exists() and not args.force:
        raise SystemExit(f"{project} has a spec.json already (use --force)")
    start_django(None, migrate=False)
    from home.management.commands.map_tools import find_map
    from home.map_package import build_package
    try:
        board = find_map(args.map)
    except Exception as error:  # noqa: BLE001 - CommandError with a readable text
        raise SystemExit(str(error)) from None
    (project / "base").mkdir(parents=True, exist_ok=True)
    (project / "base" / "base.envoyatlas-map.zip").write_bytes(build_package(board))
    regions = board.map_data.get("regions", [])
    codes = region_codes(regions)
    table = {code: {"id": region["id"], "name": region.get("name", ""), "terrain": region.get("terrain", ""),
                    "sc": bool(region.get("supply_center"))} for code, region in codes.items()}
    (project / "base" / "codes.json").write_text(json.dumps({"map_id": str(board.id), "map_name": board.name,
                                                             "codes": table}, ensure_ascii=False, indent=0),
                                                 encoding="utf-8")
    spec = {"name": f"{board.name} (AI)"[:100], "description": board.description,
            "notes": f"A copy of the PC workshop map «{board.name}»; the original is never changed.",
            "base": "base/base.envoyatlas-map.zip",
            "supply_centres": [code for code, info in table.items() if info["sc"]],
            "canals": [], "coast_names": {}, "nations": {}, "setup": {"name": "", "description": ""}}
    (project / "spec.json").write_text(specs.dumps(spec), encoding="utf-8")
    say(f"copied «{board.name}» into {project} (the original is not changed). Region codes:")
    for code, info in table.items():
        say(f"{code} | {info['name']} | {info['terrain']}{' | SC' if info['sc'] else ''}")


def backup_database(path):
    """A consistent copy of the PC workshop's database (safe while the program is open)."""
    target = path.with_name(f"{path.name}.backup-aimap-{time.strftime('%Y%m%d-%H%M%S')}")
    source = sqlite3.connect(path)
    copy = sqlite3.connect(target)
    with copy:
        source.backup(copy)
    source.close()
    copy.close()
    old = sorted(path.parent.glob(f"{path.name}.backup-aimap-*"))[:-5]
    for item in old:  # the program's own safety copies: keep the newest five
        item.unlink()
    return target


def cmd_install(args):
    project, spec = _load(args)
    packages = sorted((project / "out").glob("*.envoyatlas-map.zip"))
    saved_path = project / "out" / "setup.json"
    if not packages or not saved_path.exists():
        raise SystemExit("nothing to install: run build first")
    data_dir = start_django(None, migrate=False)
    from django.conf import settings

    from home.desktop_mode import desktop_user
    from home.map_package import create_map, read_package
    from home.map_snapshots import snapshot_map
    from home.models import MapTemplate, StartSetup
    from home.setup_service import validate_setup
    from .site import verify_setup
    database = Path(settings.DATABASES["default"]["NAME"])
    backup = backup_database(database)
    say(f"backup: {backup}")
    owner = desktop_user()
    with open(packages[0], "rb") as handle:
        package = read_package(handle)
    name, number = package["name"], 2
    while MapTemplate.objects.filter(owner=owner, name=name, archived_at__isnull=True).exists():
        name, number = f"{package['name']} ({number})", number + 1
    package["name"] = name
    board, approved = create_map(owner, package)
    say(f"map «{board.name}» added (id {board.id}), approved: {approved}")
    saved = json.loads(saved_path.read_text(encoding="utf-8"))
    setup = None
    if saved.get("setup_data") and approved:
        version = board.approved_versions.first()
        snapshot = snapshot_map(board, version=version.version)
        data = validate_setup(saved["setup_data"], snapshot["map_rules"], require_ready=True)
        setup = StartSetup.objects.create(owner=owner, map_template=board, name=saved["name"],
                                          description=saved.get("description", ""), setup_data=data, **snapshot)
        result = verify_setup(setup)
        say(f"setup «{setup.name}» added (id {setup.id}); GoDip: {result['engine']}")
    elif saved.get("setup_data"):
        say("the map came in as a draft, so the setup was not added: open the map, press «Fullfør», "
            "then run install again")
    log = project / "installed.json"
    history = json.loads(log.read_text(encoding="utf-8")) if log.exists() else []
    history.append({"time": time.strftime("%Y-%m-%d %H:%M:%S"), "map_id": str(board.id), "map_name": board.name,
                    "setup_id": str(setup.id) if setup else "", "data_dir": str(data_dir), "backup": str(backup)})
    log.write_text(json.dumps(history, ensure_ascii=False, indent=1), encoding="utf-8")
    say("open «EnvoyAtlas Kartverksted» on the desktop: the map is in the list (reload the page if it is open)")


def build_parser():
    parser = argparse.ArgumentParser(prog="aimap", description="EnvoyAtlas AI map workshop. See scripts/aimap/GUIDE.md.")
    commands = parser.add_subparsers(dest="command")
    guide = commands.add_parser("guide")
    guide.add_argument("--full", action="store_true", help="print the whole GUIDE.md")
    guide.set_defaults(run=cmd_guide)
    new = commands.add_parser("new")
    new.add_argument("name")
    new.add_argument("--title", default="")
    new.add_argument("--example", default="")
    new.add_argument("--force", action="store_true")
    new.set_defaults(run=cmd_new)
    commands.add_parser("sources").set_defaults(run=cmd_sources)
    fetch = commands.add_parser("fetch")
    fetch.add_argument("datasets", nargs="+")
    fetch.add_argument("--force", action="store_true")
    fetch.set_defaults(run=cmd_fetch)
    find = commands.add_parser("find")
    find.add_argument("dataset")
    find.add_argument("text", nargs="?", default="")
    find.add_argument("--country", default="")
    find.add_argument("--bbox", nargs=4, type=float, metavar=("W", "S", "E", "N"))
    find.add_argument("--limit", type=int, default=60)
    find.set_defaults(run=cmd_find)
    for name, function in (("geo", cmd_geo), ("balance", cmd_balance), ("install", cmd_install)):
        command = commands.add_parser(name)
        command.add_argument("project")
        command.set_defaults(run=function)
    region = commands.add_parser("region")
    region.add_argument("project")
    region.add_argument("codes", nargs="+")
    region.set_defaults(run=cmd_region)
    build = commands.add_parser("build")
    build.add_argument("project")
    build.add_argument("--skip-geo", action="store_true", help="reuse build/borders.png from the last run")
    build.set_defaults(run=cmd_build)
    commands.add_parser("maps").set_defaults(run=cmd_maps)
    copy = commands.add_parser("copy")
    copy.add_argument("map")
    copy.add_argument("project")
    copy.add_argument("--force", action="store_true")
    copy.set_defaults(run=cmd_copy)
    return parser


def main(argv=None):
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args = build_parser().parse_args(argv)
    if not getattr(args, "run", None):
        cmd_guide(args)
        return 0
    try:
        args.run(args)
    except sources.SourceError as error:
        raise SystemExit(str(error)) from None
    return 0
