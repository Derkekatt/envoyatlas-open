"""Try exported maps with the code of the Discord bot DiplomacyGM itself (28 December 2026).

The tests of home/export_diplomacygm.py read the files with a small reading of
our own. If the bot changes its format, that reading is out of date and the
tests still pass. This script lets the bot's own code do the work: it reads the
maps, compares them with the ones here, judges every possible order, plays whole
years with typed orders and draws the maps. Every winter all the players try to
build in all the centres, before and after the game master has written the lines
for shared home centres. Nothing goes to Discord, and no token is needed.

The bot belongs in a temporary folder of its own, never in the project. Its
licence is the GPL, so none of its code may be copied into ours.

    git clone https://github.com/Imperial-Diplomacy/DiplomacyGM.git <folder>/bot
    python -m venv <folder>/venv
    <folder>/venv/Scripts/python -m pip install -r <folder>/bot/requirements.txt
    python scripts/try_in_diplomacygm.py <folder>/bot <folder>/venv/Scripts/python.exe

It takes the boards of the tests, the example map, some random maps and the map
packages you name after that. With --pictures it also makes the pictures people
see on Discord, if Inkscape is installed. They are written to <folder>/bot/try.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
import argparse
import asyncio
import itertools
import json
import logging
import os
import random
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
PREFIX = "Try "         # every folder made here begins with try_


# Here: export the maps ------------------------------------------------------

def frozen(package):
    """The copy a starting setup has of its map, from a map package and without a database."""
    from home.coast_names import snapshot_coast_metadata
    from home.godip_export import export_map
    from home.map_symbols import geometry_analysis, render_geometry
    from home.models import MapTemplate
    board = MapTemplate(name=package["name"], map_data=package["map_data"], geometry_data=package["geometry_data"], editor_state=package["editor_state"])
    geometry = render_geometry(board)
    analysis = geometry_analysis(geometry)
    return export_map(board.map_data, geometry, analysis=analysis), snapshot_coast_metadata(board.map_data, geometry, analysis=analysis)


def sources(packages, count):
    """(name, rules, setup, geometry) for each map."""
    from unittest import SkipTest
    from home import test_export_diplomacygm_20261228 as tests
    from home.map_package import read_package
    from home.setup_service import set_homes
    try:
        rules, setup, geometry = (tests.EUROPE[f"{part}_snapshot"] for part in ("map", "setup", "geometry"))
        yield "Europe", rules, setup, geometry
        # Up to three home countries for every centre, whoever has it at the start.
        dice, shared, countries = random.Random(4), deepcopy(setup), [nation["id"] for nation in setup["nations"]]
        set_homes(shared, {region["id"]: dice.sample(countries, dice.randint(0, 3)) for region in rules["regions"] if region.get("supply_center")})
        yield "Europe with shared homes", rules, shared, geometry
    except SkipTest:
        print("The Europe board is not in this copy.")
    for title, make in tests.SPECIAL.items():
        rules, setup, _, geometry = make()
        yield title, rules, setup, geometry
    for seed in range(1, count + 1):
        try:
            rules, setup, _, geometry = tests.scattered(100 + seed, 14 + seed * 7 % 47)
        except ValueError as error:
            print(f"Random map {seed} is not a map: {error}")
            continue
        yield f"random {seed}", rules, setup, geometry
    for path in [ROOT / "examples/viking-age.envoyatlas-map.zip", *packages]:
        package = read_package(Path(path).read_bytes())
        if not package["setups"]:
            print(f"{path} has no starting setup.")
            continue
        rules, geometry = frozen(package)
        yield package["name"], rules, package["setups"][0]["setup_data"], geometry


def export(bot, name, rules, setup, geometry):
    """Write the folder the bot reads, and what it should find there beside it."""
    from home.export_diplomacygm import bot_files, bot_map
    from home.stored_layout import compute_layout
    layout = compute_layout(rules, geometry)
    board = bot_map(PREFIX + name, rules, setup, layout)
    folder = bot / "variants" / board.folder
    folder.mkdir()
    for path, text in bot_files(board, layout, geometry).items():
        (folder / Path(path).name).write_text(text, encoding="utf-8", newline="\n")
    rows, nations = {row["id"]: row for row in board.regions}, {nation["id"]: nation["name"] for nation in board.nations}

    def title(place):
        return " ".join(filter(None, (rows[place[0]]["name"], place[1])))

    (folder / "expected.json").write_text(json.dumps({
        "army": [sorted(rows[end]["name"] for end in ends) for ends in board.army], "fleet": [sorted(map(title, ends)) for ends in board.fleet],
        "regions": {row["name"]: {"code": row["code"], "sea": row["sea"], "centre": row["centre"], "coasts": sorted(row["coasts"].values()),
                                  "owner": nations.get(row["owner"]), "home": nations.get(row["home"])} for row in board.regions},
        "units": [[rows[unit["region"]]["name"], unit["coast"], nations[unit["nation"]], unit["type"]] for unit in board.units],
        "commands": board.commands, "shared": board.shared, "victory": board.victory, "nations": list(nations.values())}, ensure_ascii=False), encoding="utf-8")
    return board.folder


# There: with the bot's Python -----------------------------------------------

class Trial:
    """One map in the hands of the bot's own code."""

    def __init__(self, bot, folder):
        self.folder, self.problems, self.count = folder, [], Counter()
        self.want = json.loads((bot / "variants" / folder / "expected.json").read_text(encoding="utf-8"))
        self.regions = self.want["regions"]
        os.chdir(bot)
        sys.path.insert(0, str(bot / "src"))
        logging.basicConfig(level=logging.ERROR)
        self.links = {"Army": {}, "Fleet": {}}
        for kind, links in self.links.items():
            for first, second in self.want[kind.lower()]:
                links.setdefault(first, set()).add(second)
                links.setdefault(second, set()).add(first)

    def board(self):
        """The map at the start, with the units a game master has to add."""
        from DiploGM.map_parser.vector.vector import get_parser
        from DiploGM.parse_edit_state import _parse_command
        parser = get_parser(self.folder, force_refresh=True)
        if isinstance(parser, str):
            raise SystemExit(parser)
        board = parser.parse()
        self.before = {(unit.province.name, unit.coast, unit.player.name, unit.unit_type.name) for unit in board.units}
        for line in self.want["commands"]:
            _parse_command(line, board)
        return board

    def same(self, what, there, here):
        if there != here:
            self.problems.append(f"{what}: only in the bot {sorted(map(str, there - here))[:6]}, only here {sorted(map(str, here - there))[:6]}")

    def compare(self):
        """The same regions, owners, units and moves, and every name and code leads to its own region."""
        from DiploGM.models.adjacency import Terrain
        from DiploGM.models.tile import ProvinceType
        board, sea = self.board(), ProvinceType.SEA
        army, fleet = set(), set()
        for province in board.provinces:
            army |= {(province.name, other.name) for other in province.adjacencies.get_all(Terrain.LAND) if sea not in (province.type, other.type)}
            for coast in province.adjacencies.coasts or {None}:
                near = province.adjacencies.get_all_with_coasts(coast)
                if province.type == sea:
                    near = near | {(other, None) for other in province.adjacencies.get_all(Terrain.SEA)}
                fleet |= {(province.get_name(coast), other.get_name(shore)) for other, shore in near}
        for kind, found in (("Army", army), ("Fleet", fleet)):
            self.same(f"{kind} moves", found, {(first, second) for first, near in self.links[kind].items() for second in near})
        for what, there, here in (
                ("regions", lambda province: True, lambda region: True), ("seas", lambda province: province.type == sea, lambda region: region["sea"]),
                ("centres", lambda province: province.has_supply_center, lambda region: region["centre"])):
            self.same(what, {province.name for province in board.provinces if there(province)}, {name for name, region in self.regions.items() if here(region)})
        self.same("coasts", {(province.name, *sorted(province.adjacencies.coasts)) for province in board.provinces},
                  {(name, *region["coasts"]) for name, region in self.regions.items()})
        self.same("homes", {(province.name, getattr(province.core_data.core, "name", None)) for province in board.provinces},
                  {(name, region["home"]) for name, region in self.regions.items()})
        self.same("countries", {player.name for player in board.players}, set(self.want["nations"]))
        self.same("units", self.before, {tuple(unit) for unit in self.want["units"]})
        self.same("units to add", {len(board.units) - len(self.before)}, {len(self.want["commands"])})
        self.same("victory", {board.data["victory_count"]}, {self.want["victory"]})
        for name, region in self.regions.items():
            for coast in [None, *region["coasts"]]:
                for text in (name, name.lower(), region["code"], region["code"].lower()):
                    text = " ".join(filter(None, (text, coast)))
                    try:
                        province, shore = board.get_province_and_coast(text)
                        found = province.name, shore
                    except ValueError as error:
                        found = str(error)
                    if found != (name, coast):
                        self.problems.append(f"«{text}» leads to {found}")

    def judge(self):
        """Every unit in every place, with a move to every other place: legal there exactly when it is legal here."""
        from DiploGM.adjudicator.validate_order import OrderValidity, order_is_valid
        from DiploGM.models.order import Move
        from DiploGM.models.unit import Unit
        board, checked = self.board(), 0
        player, types = next(iter(board.players)), {kind.name: kind for kind in board.unit_types.values()}
        for unit in list(board.units):
            unit.province.unit = None
        provinces = {province.name: province for province in board.provinces}
        for name, region in self.regions.items():
            places = ([] if region["sea"] else [("Army", None)]) + [("Fleet", coast) for coast in region["coasts"] or [None]]
            for kind, coast in places:
                here = " ".join(filter(None, (name, coast)))
                provinces[name].unit = Unit(types[kind], player, provinces[name], coast)
                for other, target in self.regions.items():
                    for shore in target["coasts"] if kind == "Fleet" and target["coasts"] else [None]:
                        if other != name:
                            there = " ".join(filter(None, (other, shore)))
                            valid = order_is_valid(provinces[name], Move(destination=provinces[other], destination_coast=shore))[0] == OrderValidity.VALID
                            checked += 1
                            if valid != (there in self.links[kind].get(here, ())):
                                self.problems.append(f"{kind} {here} - {there}: {'legal' if valid else 'not legal'} in the bot only")
            provinces[name].unit = None
        return checked

    def split(self, title):
        """«Spain nc» → («Spain», «nc»)."""
        name = title if title in self.regions else title.rsplit(" ", 1)[0]
        return name, title[len(name) + 1:] or None

    def orders(self, board, dice):
        """Something for every unit to do, typed the way people type."""
        def typed(province, coast=None):
            name = dice.choice([province.name, self.regions[province.name]["code"], province.name.lower(), province.name.replace(" ", "_")])
            return " ".join(filter(None, (name, coast)))

        def near(unit):
            place = unit.province.name if unit.unit_type.name == "Army" else unit.province.get_name(unit.coast)
            return sorted(self.links[unit.unit_type.name].get(place, ()))

        units, lines = sorted(board.units, key=lambda unit: unit.province.name), []
        if board.turn.is_moves():
            plans = {unit.province.name: self.split(dice.choice(near(unit))) if near(unit) and dice.random() < .7 else None for unit in units}
            for unit in units:
                letter, name, plan = unit.unit_type.name[0], unit.province.name, plans[unit.province.name]
                reach = {self.split(place)[0] for place in near(unit)}
                moving = [(other, target) for other, target in plans.items() if other != name and target and target[0] in reach]
                still = [other for other, target in plans.items() if other in reach and not target]
                if plan:
                    lines.append(f"{dice.choice([letter + ' ', ''])}{typed(unit.province)} {dice.choice(['-', 'to', 'move'])} {typed(board.get_province(plan[0]), plan[1])}")
                elif moving and dice.random() < .8:
                    other, target = dice.choice(moving)
                    lines.append(f"{letter} {typed(unit.province)} S {typed(board.get_province(other))} - {typed(board.get_province(target[0]), target[1])}")
                elif still and dice.random() < .7:
                    lines.append(f"{letter} {typed(unit.province)} supports {typed(board.get_province(dice.choice(still)))}")
                else:
                    lines.append(f"{letter} {typed(unit.province)} {dice.choice(['H', 'holds'])}")
        elif board.turn.is_retreats():
            for unit in (unit for unit in units if unit.retreat_options is not None):
                choices = sorted(unit.retreat_options, key=lambda option: (option[0].name, option[1] or ""))
                lines.append(f"{unit.unit_type.name[0]} {typed(unit.province)} - {typed(*dice.choice(choices))}" if choices and dice.random() < .8
                             else f"{typed(unit.province)} disbands")
        else:
            for power in sorted(board.players, key=lambda power: power.name):
                spare = len(power.centers) - len(power.units)
                homes = [province for province in sorted(power.centers, key=lambda province: province.name)
                         if province.core_data.core is power and province.unit is None]
                for home in homes[:max(0, spare)]:
                    ports = self.regions[home.name]["coasts"] or ([None] if home.name in self.links["Fleet"] else [])
                    lines.append(f"build F {typed(home, dice.choice(ports))}" if ports and dice.random() < .5 else f"build A {typed(home)}")
                lines += [f"disband {typed(unit.province)}" for unit in sorted(power.units, key=lambda unit: unit.province.name)[:max(0, -spare)]]
        return lines

    def builders(self, board):
        """{(country, centre)}: the builds the bot accepts from the players themselves."""
        from DiploGM.parse_order import parse_order
        found, asked = set(), deepcopy(board)
        for power, (name, region) in itertools.product(asked.players, self.regions.items()):
            if region["centre"]:
                if "Unable to validate" not in "".join(parse_order(f".order\nbuild A {name}", power, asked)["messages"]):
                    found.add((power.name, name))
                power.build_orders.clear()
                self.count["builds tried"] += 1
        return found

    def winter(self, board):
        """The game master writes the line for every shared home centre with a new owner, as the READ ME says."""
        from DiploGM.parse_edit_state import _parse_command
        owned = {(province.owner.name, province.name) for province in board.provinces if province.has_supply_center and province.owner}
        if wrong := self.builders(board) - owned:
            self.problems.append(f"{board.turn}: before the line of the game master, these can build in a centre they do not own: {sorted(wrong)}")
        for centre, lines in self.want["shared"].items():
            province = board.get_province(centre)
            sharing = province.owner is not None and province.owner.name in lines
            if sharing:
                self.count["new owners in shared centres"] += province.core_data.core is not province.owner
                _parse_command(lines[province.owner.name], board)
            self.count[f"shared centres {'where the owner can build' if sharing and not province.unit else 'that are occupied' if sharing else 'nobody can use'}"] += 1
        homes = {name: self.want["shared"].get(name, [region["home"]]) for name, region in self.regions.items()}
        self.same(f"{board.turn}, builds", self.builders(board), {
            (power, name) for power, name in owned if power in homes[name] and board.get_province(name).unit is None})

    def play(self, years, seed):
        """Whole years: typed orders, the bot's own map of them, and its own decisions."""
        from DiploGM.adjudicator.make_adjudicator import make_adjudicator
        from DiploGM.mapper.mapper import Mapper
        from DiploGM.parse_order import parse_order
        board, dice, written, pictures = self.board(), random.Random(seed), 0, {"start": Mapper(self.board()).draw_current_map()[0]}
        for _ in range(years * 5):
            if not (board.turn.is_moves() or board.turn.is_retreats()):
                self.winter(board)
            lines = self.orders(board, dice)
            if lines:
                text = "\n".join(parse_order(".order\n" + "\n".join(lines), None, board)["messages"])
                written += len(lines)
                if "Unable to validate" in text or "Warnings" in text:
                    self.problems.append(f"{board.turn}: {text[-300:]}")
            picture = Mapper(board).draw_moves_map(board.turn, None)[0]
            pictures.setdefault("orders", picture) if len(pictures) > 1 or board.turn.is_moves() else None
            board = make_adjudicator(board).run()
            board.turn = board.turn.get_next_turn()
        return written, pictures

    def draw(self, pictures):
        """The pictures people see on Discord: the bot sends its drawing through Inkscape."""
        from DiploGM.utils.image import svg_to_png
        style = json.loads(Path("variants", self.folder, "config.json").read_text(encoding="utf-8"))["svg config"]
        for label, svg in pictures.items():
            Path("try", f"{self.folder}-{label}.png").write_bytes(asyncio.run(svg_to_png(svg, "map.svg", style))[0])


def read(bot, folder, years, pictures):
    trial = Trial(bot, folder)
    trial.compare()
    judged = trial.judge()
    written, drawn = trial.play(years, seed=1)
    if pictures:
        trial.draw(drawn)
    # More games where countries share home centres, so the centres change hands in many ways. A small map is quick to play on.
    more = 0 if not trial.want["shared"] else 24 if len(trial.regions) < 20 else 3
    written += sum(trial.play(years, 2 + game)[0] for game in range(more))
    print(f"{'DIFFERENT' if trial.problems else 'the same '}  {folder}: {len(trial.regions)} regions, {judged} moves judged, {written} orders, "
          + ", ".join(f"{number} {what}" for what, number in sorted(trial.count.items())))
    for problem in trial.problems[:12]:
        print(f"    {problem}")
    return bool(trial.problems)


# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("bot", type=Path, help="the folder with the bot")
    parser.add_argument("python", help="the Python where the packages of the bot are installed")
    parser.add_argument("packages", nargs="*", type=Path, help="map packages with a starting setup")
    parser.add_argument("--random", type=int, default=12, help="how many random maps (12)")
    parser.add_argument("--years", type=int, default=4, help="how many years to play on each map (4)")
    parser.add_argument("--pictures", action="store_true", help="also draw with Inkscape")
    parser.add_argument("--read", help=argparse.SUPPRESS)
    options = parser.parse_intermixed_args()
    bot = options.bot.resolve()
    if options.read:
        return read(bot, options.read, options.years, options.pictures)
    if not (bot / "src/DiploGM").is_dir() or ROOT in (bot, *bot.parents):
        parser.error("the first argument must be a clone of the bot outside this project")
    for path in [*bot.glob("variants/try_*"), *bot.glob("assets/try_*")]:
        shutil.rmtree(path) if path.is_dir() else path.unlink()
    (bot / "try").mkdir(exist_ok=True)
    if not (bot / "config.toml").exists():
        (bot / "config.toml").write_text('[bot]\ndiscord_token = ""\n', encoding="utf-8")

    sys.path.insert(0, str(ROOT))
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    os.environ.setdefault("DJANGO_SECRET_KEY", "only-for-trying-maps-on-this-computer")
    import django
    django.setup()
    folders = [export(bot, *source) for source in sources([path.resolve() for path in options.packages], options.random)]

    def run(folder):
        command = [options.python, __file__, str(bot), options.python, "--read", folder, "--years", str(options.years), *["--pictures"] * options.pictures]
        result = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600,
                                env={**os.environ, "PYTHONUTF8": "1"})
        lines = result.stdout.strip() or f"DIFFERENT  {folder}: {result.stderr.strip()[-900:]}"
        print(lines, flush=True)
        return result.returncode

    with ThreadPoolExecutor(6) as pool:
        different = sum(map(bool, pool.map(run, folders)))
    print(f"{len(folders) - different} of {len(folders)} maps are the same in the bot.")
    return different > 0


if __name__ == "__main__":
    raise SystemExit(int(main()))
