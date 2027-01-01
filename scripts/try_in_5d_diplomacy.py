"""Try exported maps in the real «5D Diplomacy With Multiverse Time Travel» (28 December 2026).

The tests of home/export_5d.py check the files against what we have read in the
code of the game. If the game changes, those tests still pass. This script puts
each map into the game itself, the way the READ ME in the download tells people
to, builds the game and plays through its server, also with units that travel
in time and make new timelines. With --page it also builds the page people play
on, and leaves the games running until you press Enter, so you can look at them.

Every move, retreat, unit and supply centre must end the same way as in GoDip.
In the winter somebody also tries to build in every free centre where it is not
allowed, and the game must refuse all of them.
The guide of the game says that all the orders in the world are judged together,
as on a single enormous board. So that is what GoDip gets here: the boards of
every timeline as one big map, with the connections between them.

The maps are on trial, not the judge of the game. A few rare things it decides in
another way than GoDip are never in the orders: see «drawn» and «untangled».

The game belongs in a temporary folder of its own, never in the project. Its
licence is the AGPL, and none of its code may be copied into ours.

    git clone https://github.com/Oliveriver/5d-diplomacy-with-multiverse-time-travel.git <folder>/game
    python scripts/try_in_5d_diplomacy.py <folder>/game

You need .NET SDK 8. For --page you also need Node 20 and the packages of the
page: run «yarn install» in <folder>/game/client first. If the two programs are
not on the PATH, name their folders with --dotnet and --node. Everything they
fetch and build ends up in <folder>/try, which you can delete afterwards.

It takes the boards of the tests, the example map, some random maps and the map
packages you name after the folder.
"""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZipFile
import argparse
import json
import os
import random
import re
import shutil
import socket
import subprocess
import sys
import threading
import time

ROOT = Path(__file__).resolve().parents[1]
EF_VERSION = "8.0.11"  # the same as the packages of the game
# The numbers the READ ME asks people to change by hand.
VICTORY = (("server/Utilities/Constants.cs", "VictoryRequiredCentreCount"), ("client/src/utils/constants.ts", "victoryRequiredCentreCount"))
UNIT_WIDTH = ("client/src/utils/constants.ts", "unitWidth")
KINDS = {"hold": "Hold", "move": "Move", "retreat": "Move", "support_hold": "Support", "support_move": "Support",
         "convoy": "Convoy", "build": "Build", "disband": "Disband"}
SEASONS = ("Spring", "Fall", "Winter")
FIRST = (1, 1901, "Spring")  # a board is a timeline, a year and a season
TRAVEL = .12                 # how often a unit goes to another board, when it can
LOCATION = ("timeline", "year", "phase", "region")


def base(place):
    return place.split("/")[0]


def time_of(board):
    return 3 * board[1] + SEASONS.index(board[2])


def following(board):
    """The next board of the same timeline."""
    timeline, year, season = board
    return timeline, year + (season == "Winter"), SEASONS[(SEASONS.index(season) + 1) % 3]


# The game -------------------------------------------------------------------

class Tools:
    """Runs .NET and Node with a small environment, and with all their files in our own folder."""

    def __init__(self, work, dotnet, node):
        home, self.ef = work / "home", work / "tools"
        home.mkdir(parents=True, exist_ok=True)
        wanted = ("PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "OS", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
                  "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMDATA", "LANG", "LC_ALL")
        self.env = {name: value for name, value in os.environ.items() if name.upper() in wanted}
        self.env["PATH"] = os.pathsep.join([*(str(folder) for folder in (dotnet, node, self.ef) if folder), self.env.get("PATH", "")])
        self.env |= dict.fromkeys(("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "DOTNET_CLI_HOME"), str(home))
        self.env |= {"NUGET_PACKAGES": os.environ.get("NUGET_PACKAGES", str(work / "packages")), "DOTNET_CLI_TELEMETRY_OPTOUT": "1", "DOTNET_NOLOGO": "1",
                     "DOTNET_GENERATE_ASPNET_CERTIFICATE": "false", "DOTNET_ADD_GLOBAL_TOOLS_TO_PATH": "false",
                     # No program stays in the background after a build.
                     "MSBUILDDISABLENODEREUSE": "1", "UseSharedCompilation": "false"}
        if dotnet:
            self.env["DOTNET_ROOT"] = str(dotnet)

    def path(self, program):
        found = shutil.which(program, path=self.env["PATH"])
        if not found:
            raise SystemExit(f"«{program}» was not found. The top of this file says what you need.")
        return found

    def run(self, folder, program, *arguments):
        result = subprocess.run([self.path(program), *map(str, arguments)], cwd=folder, env=self.env, capture_output=True,
                                text=True, encoding="utf-8", errors="replace", timeout=900)
        if result.returncode:
            raise RuntimeError(f"{program} {arguments[0]}: {(result.stdout + result.stderr).strip()[-1500:]}")
        return result.stdout


def put_in(game, folder, name, rules, setup, geometry):
    """A copy of the game with this map in it, after the steps of the READ ME."""
    from home import export_5d
    from home.stored_layout import compute_layout
    layout = compute_layout(rules, geometry)
    board = export_5d.game_board(name, rules, setup, layout)
    for part in ("server", "client"):
        shutil.copytree(game / part, folder / part, ignore=shutil.ignore_patterns("bin", "obj", "node_modules", "dist", "*.db", "*.db-*"))
    with ZipFile(BytesIO(export_5d.game_zip(name, rules, setup, layout, geometry))) as archive:
        archive.extractall(folder)
    for path, constant, old, new in [(*place, export_5d.GAME_VICTORY, board.victory) for place in VICTORY] + [
            (*UNIT_WIDTH, export_5d.GAME_UNIT, board.unit_width)]:
        text, changed = re.subn(rf"(\b{constant} = ){old}\b", rf"\g<1>{new}", (folder / path).read_text(encoding="utf-8"))
        if changed != 1:
            raise SystemExit(f"{path} has no «{constant} = {old}» any more. The steps in the READ ME are out of date.")
        (folder / path).write_text(text, encoding="utf-8", newline="\n")
    # The pictures of the old map are still there, as when people skip that step. A file that is replaced can keep its old name.
    pictures = {path.stem for path in (folder / "client/src/assets/map").iterdir()}
    if lost := sorted(row["code"] for row in board.regions if row["code"] not in pictures):
        raise SystemExit(f"{name}: the page of the game finds no picture for {', '.join(lost)}.")
    return board


def free_port():
    with socket.socket() as found:
        found.bind(("127.0.0.1", 0))
        return found.getsockname()[1]


class Server:
    """The game's own server for one map, on this computer only."""

    def __init__(self, tools, folder):
        self.log, self.address = folder / "server.log", f"http://127.0.0.1:{free_port()}"
        library = next(folder.glob("server/bin/Debug/net*/5dDiplomacyWithMultiverseTimeTravel.dll"))
        with self.log.open("wb") as log:
            self.process = subprocess.Popen([tools.path("dotnet"), str(library)], cwd=folder / "server", stdout=log, stderr=log, env={
                **tools.env, "ASPNETCORE_ENVIRONMENT": "Development", "ASPNETCORE_URLS": self.address, "Logging__LogLevel__Default": "Warning"})
        for _ in range(150):
            try:
                socket.create_connection(("127.0.0.1", int(self.address.rsplit(":", 1)[1])), 1).close()
                return
            except OSError:
                if self.process.poll() is not None:
                    break
                time.sleep(.2)
        self.stop()
        raise RuntimeError("the server did not start: " + self.tail())

    def tail(self):
        return self.log.read_text(encoding="utf-8", errors="replace").strip()[:1500]

    def call(self, method, path, body=None):
        request = Request(self.address + path, method=method, headers={"Content-Type": "application/json"},
                          data=None if body is None else json.dumps(body).encode())
        try:
            with urlopen(request, timeout=120) as response:
                text = response.read()
        except HTTPError as error:
            raise RuntimeError(f"{method} {path}: {error.code} {error.read()[:900].decode(errors='replace')} {self.tail()}") from None
        return json.loads(text) if text else None

    def stop(self):
        self.process.terminate()
        self.process.wait(20)


# One map in both places -----------------------------------------------------

class Trial:
    def __init__(self, name, board, rules, setup):
        from home.export_shared import map_links, start_units
        from home.setup_service import export_setup
        self.name, self.board, self.rules, self.problems, self.count = name, board, rules, [], Counter()
        self.codes = {(row["id"], row["coast"]): row["code"] for row in board.regions}
        self.countries = {nation["id"]: nation["code"] for nation in board.nations}
        self.sea = {region["id"] for region in rules["regions"] if region["terrain"] == "sea"}
        links = {frozenset((first, second)) for first, second, _ in board.connections}
        self.near = {"Army": {}, "Fleet": {}}
        for kind, pairs in zip(self.near, map_links(rules)):
            for first, second in map(sorted, pairs):
                # The few connections the game cannot have are named in the READ ME.
                if frozenset((self.code(first, kind), self.code(second, kind))) in links:
                    self.near[kind].setdefault(first, set()).add(second)
                    self.near[kind].setdefault(second, set()).add(first)
                else:
                    self.count["connections left out"] += 1
        # GoDip only needs the ids of the countries. Some boards of the tests have names the site would refuse.
        nations = [{**nation, "name": nation["id"]} for nation in setup["nations"]]
        self.setup = export_setup({"schema_version": 1, **setup, "nations": nations}, rules, setup_id="try", require_ready=False)
        there = {unit["code"] for unit in board.units}
        self.setup["units"] = [unit for unit in start_units(rules, setup) if self.code(unit["region"], unit["type"]) in there]
        # Regions without connections are not in the game, so nobody owns a centre there or builds in it.
        owners = self.setup["supply_centers"]
        owners |= {place: "Neutral" for place in owners if (place, None) not in self.codes}
        self.homes = {nation: {home for home in homes if (home, None) in self.codes} for nation, homes in self.setup["homes"].items()}

    def code(self, place, kind):
        """The place in the other game: a fleet stands in the part of its coast, if the region has parts."""
        region, _, coast = place.partition("/")
        parts = [(region, coast), (region, "*")] if kind == "Fleet" else []
        return next((self.codes[part] for part in [*parts, (region, None)] if part in self.codes), None)

    def codes_of(self, units):
        return {self.code(place, unit["type"]): (self.countries[unit["nation"]], unit["type"]) for place, unit in units.items()}

    def same(self, what, there, here):
        if there != here:
            only = [sorted(map(str, first.items() - second.items()))[:5] for first, second in ((there, here), (here, there))]
            self.problems.append(f"{what}: in the game {only[0]}, here {only[1]}")

    def builds(self, units, owners, dice):
        """What every country builds or disbands on one winter board."""
        orders, full = [], {base(place) for place in units}
        for nation in self.countries:
            own = sorted(place for place, unit in units.items() if unit["nation"] == nation)
            spare = sum(owner == nation for owner in owners.values()) - len(own)
            homes = [home for home in sorted(self.homes[nation]) if owners.get(home) == nation and home not in full | self.sea]
            orders += [{"kind": "disband", "from": place} for place in dice.sample(own, max(0, -spare))]
            for home in dice.sample(homes, max(0, min(spare, len(homes)))):
                ports = sorted(place for place in self.near["Fleet"] if base(place) == home)
                orders.append({"kind": "build", "from": dice.choice(ports), "unit_type": "Fleet"} if ports and dice.random() < .5
                              else {"kind": "build", "from": home, "unit_type": "Army"})
        return orders

    def not_allowed(self, units, owners, orders, dice):
        """{centre: a country that cannot build there on this winter board}, for every centre without a unit or a build."""
        full = {base(place) for place in units} | {base(order["from"]) for order in orders} | self.sea
        free = [place for place, _ in self.codes if place in owners and place not in full]
        wrong = {place: [nation for nation in self.countries if owners[place] != nation or place not in self.homes[nation]] for place in free}
        return {place: dice.choice(nations) for place, nations in wrong.items() if nations}

    def play(self, server, years, seed):
        """One game with random orders, until there is a difference or a winner."""
        dice, game = random.Random(f"{self.name} {seed}"), Game(self, server, strict=bool(seed % 2))
        for turn in range(1, 3 * years + 1):
            if self.problems or game.world.get("winner"):
                break
            game.turn(dice, f"game {seed}, turn {turn}")
        self.count["games"] += 1
        self.count["won"] += bool(game.world.get("winner"))


class Game:
    """The boards of every timeline, who stands there, and all the orders so far.

    A spot is a place on one board: «spa-t2y1902f/nc» is the north coast of
    «spa» in timeline 2, autumn 1902. The big map for GoDip consists of spots.
    """

    def __init__(self, trial, server, strict):
        from home.engine_runtime import initialize_position
        self.trial, self.server, self.strict = trial, server, strict
        self.address = f"/game/{server.call('POST', '/game', {'isSandbox': True, 'player': None, 'hasStrictAdjacencies': strict})['id']}"
        self.units, self.owners, self.children, self.where, self.orders, self.retreats = {}, {}, {}, {}, {}, {}
        start = initialize_position(trial.rules, trial.setup)
        self.add(FIRST, start["units"], start["supply_centers"])
        self.world = server.call("GET", self.address)
        self.compare([FIRST], "the start")

    def add(self, board, units, owners):
        self.units[board], self.owners[board], self.children[board] = units, owners, []
        for place in {region for region, coast in self.trial.codes if coast is None} | set(self.trial.near["Fleet"]):
            self.where[self.spot(place, board)] = place, board

    @staticmethod
    def spot(place, board):
        region, _, coast = place.partition("/")
        return f"{region}-t{board[0]}y{board[1]}{board[2][0].lower()}" + (f"/{coast}" if coast else "")

    def together(self, first, second):
        """Are the two spots on the same board?"""
        return self.where[first][1] == self.where[second][1]

    def beside(self, board):
        """The boards one step away: another timeline at the same time, or the same timeline before or after. Nobody travels to the winter."""
        timeline, year, season = board
        before, after = ((year, "Spring"), (year + 1, "Spring")) if season == "Fall" else ((year - 1, "Fall"), (year, "Fall"))
        return [step for step in ((timeline - 1, year, season), (timeline + 1, year, season), (timeline, *before), (timeline, *after)) if step in self.units]

    def near(self, kind, spot):
        """Where a unit can go: to a neighbour, or to the same place on a board beside this one. If the rules are not strict, also to a neighbour there."""
        place, board = self.where[spot]
        ways = self.trial.near[kind].get(place, set())
        found = {self.spot(way, board) for way in ways}
        for other in self.beside(board):
            found |= {self.spot(way, other) for way in ({place} if self.strict else {place} | ways)}
        return found

    def everyone(self, boards=None):
        """Every unit on these boards. Without a list: on all of them, except in the winter."""
        boards = [board for board in self.units if board[2] != "Winter"] if boards is None else boards
        return {self.spot(place, board): unit for board in boards for place, unit in self.units[board].items()}

    def active(self):
        """The last board of every timeline."""
        last = {}
        for board in sorted(self.units, key=time_of):
            last[board[0]] = board
        return list(last.values())

    # Orders that are legal: something for every unit to do.

    def new_orders(self, boards, dice):
        units = self.everyone()
        for _ in range(20):
            orders = self.untangled(self.drawn(boards, units, dice), units)
            if orders is not None:
                return orders
        return {spot: {"kind": "hold", "from": spot} for spot in self.everyone(boards)}

    def drawn(self, boards, units, dice):
        """Random orders for the units on these boards. The orders on older boards stand."""
        orders, mine = dict(self.orders), sorted(self.everyone(boards))
        at = {base(spot): spot for spot in units}
        near = {spot: self.near(units[spot]["type"], spot) for spot in mine}
        sea = {spot for spot, (place, _) in self.where.items() if place in self.trial.sea}
        dice.shuffle(mine)
        shores = {ship: set(map(base, near[ship])) for ship in mine if ship in sea}
        for spot in mine:
            # A voyage over one sea or two, to somewhere the army cannot walk.
            free = [ship for ship in shores if ship not in orders]
            starts = [ship for ship in free if spot in shores[ship]]
            if units[spot]["type"] != "Army" or not starts or dice.random() < .5:
                continue
            chain = [dice.choice(starts)]
            longer = [ship for ship in free if ship in shores[chain[0]] and ship not in starts]
            if longer and dice.random() < .5:
                chain.append(dice.choice(longer))
            ends = shores[chain[-1]] - sea - {spot} - near[spot]
            if len(chain) > 1:
                # The game does not accept a fleet the voyage does not need.
                ends -= shores[chain[0]]
            if dice.random() > TRAVEL * 3:
                ends = {end for end in ends if self.together(spot, end)}
            if ends:
                end = dice.choice(sorted(ends))
                orders[spot] = {"kind": "move", "from": spot, "to": end}
                orders |= {ship: {"kind": "convoy", "from": ship, "supported_from": spot, "to": end} for ship in chain}
        for spot in mine:
            home, away = ([way for way in sorted(near[spot]) if self.together(spot, way) == same] for same in (True, False))
            ways = away if dice.random() < TRAVEL else home if dice.random() < .55 else []
            if spot not in orders and ways:
                # An attack tells more than a walk.
                orders[spot] = {"kind": "move", "from": spot, "to": max(dice.choices(ways, k=2), key=lambda way: base(way) in at)}
        moving = {spot: order["to"] for spot, order in orders.items() if order["kind"] == "move"}
        # No support for an army at sea. As long as somebody attacks its fleets, the judge of the game counts that support in
        # a wrong way. Two armies can even end up in the same region, and then the game cannot be opened again.
        at_sea = {order["supported_from"] for order in orders.values() if order["kind"] == "convoy"}
        for spot in mine:
            if spot in orders:
                continue
            reach = set(map(base, near[spot]))
            # Not against a unit of the same country. That never drives it away, but the judges do not agree about the rest.
            own = {region for region, other in at.items() if units[other]["nation"] == units[spot]["nation"]}
            helped = [{"kind": "support_move", "from": spot, "supported_from": other, "to": to} for other, to in sorted(moving.items())
                      if base(to) in reach - own and other not in at_sea | {spot} and self.may_help(spot, to, units[spot], units[other])] * 3
            helped += [{"kind": "support_hold", "from": spot, "target": at[region]} for region in sorted(reach & set(at))
                       if at[region] not in moving and self.may_help(spot, at[region], units[spot], units[at[region]])]
            abroad = [order for order in helped if not self.together(spot, order.get("target") or order["to"])]
            helped = abroad if abroad and dice.random() < .5 else helped
            orders[spot] = dice.choice(helped) if helped and dice.random() < .85 else {"kind": "hold", "from": spot}
        return {spot: orders[spot] for spot in mine}

    def may_help(self, spot, target, unit, other):
        """With strict rules a unit only reaches exactly the same place on another board, not another coast there."""
        return not self.strict or self.together(spot, target) or (
            self.trial.code(self.where[spot][0], unit["type"]) == self.trial.code(self.where[target][0], other["type"]))

    def untangled(self, new, units):
        """The orders without supports in a ring, where every result waits for another one. None if older orders are part of one.

        An example: A is attacked. It supports an attack on B, and B supports A.
        Both supports are cut, so two units against A win. The judge of the
        game waits for the results of the attacks first, and lets all of them fail.
        """
        orders, at = {**self.orders, **new}, {base(spot): spot for spot in units}
        attacks, helpers, waits = {}, {}, {}
        for spot, order in orders.items():
            if order["kind"] == "move":
                attacks.setdefault(base(order["to"]), set()).add(spot)
            elif order["kind"] != "hold":
                helpers.setdefault(order.get("supported_from") or order["target"], set()).add(spot)
        for spot, order in orders.items():
            if order["kind"] == "move":
                there = {at[base(order["to"])]} if base(order["to"]) in at else set()
                waits[spot] = there.union(*(helpers.get(unit, ()) for unit in attacks[base(order["to"])] | there))
            else:
                waits[spot] = attacks.get(base(spot), set()) if order["kind"] != "hold" else set()
        while free := [spot for spot, others in waits.items() if not others & waits.keys()]:
            for spot in free:
                del waits[spot]
        ring = {spot for spot in waits if orders[spot]["kind"].startswith("support")}
        return None if ring - new.keys() else {spot: {"kind": "hold", "from": spot} if spot in ring else order for spot, order in new.items()}

    # The same turn in both places.

    def turn(self, dice, title):
        from home.engine_runtime import resolve_position
        active, count = self.active(), self.trial.count
        new, rows, result, refused = self.new_orders([board for board in active if board[2] != "Winter"], dice), [], {}, set()
        self.orders |= new
        for board in active:
            if board[2] == "Winter":
                orders, units = self.trial.builds(self.units[board], self.owners[board], dice), dict(self.units[board])
                for order in orders:
                    if order["kind"] == "build":
                        units[order["from"]] = {"nation": self.owners[board][base(order["from"])], "type": order["unit_type"]}
                    spot = self.spot(order["from"], board)
                    rows.append(self.row({**order, "from": spot}, {spot: units[order["from"]]}))
                count["somewhere new"] += sum(
                    order["kind"] == "build" and self.trial.setup["supply_centers"].get(base(order["from"])) != self.owners[board][base(order["from"])]
                    for order in orders)
                for place, nation in self.trial.not_allowed(self.units[board], self.owners[board], orders, dice).items():
                    unit = {"nation": nation, "type": "Army"}
                    rows.append(self.row({"kind": "build", "from": self.spot(place, board)}, {self.spot(place, board): unit}))
                    refused.add(self.in_game(self.spot(place, board), unit))
                gone = {order["from"] for order in orders if order["kind"] == "disband"}
                result[board] = {place: unit for place, unit in units.items() if place not in gone}
        units = self.everyone()
        self.send(rows + [self.row(order, units) for order in new.values()])
        built = {tuple(row["location"][field] for field in LOCATION): row["status"] for row in self.world["orders"] if row["$type"] == "Build"}
        for row in rows:
            place = tuple(row["location"][field] for field in LOCATION)
            if row["$type"] == "Build" and built.get(place) != ("Invalid" if place in refused else "Success"):
                self.trial.problems.append(f"{title}: {row['unit']['owner']} builds in {place}, which should be "
                                           f"{'refused' if place in refused else 'allowed'}: {built.get(place)}")
        count["refused"] += len(refused)

        boards = self.touched(board for board in active if board[2] != "Winter")
        rules, setup, here = self.big_map(boards)
        orders = {spot: order for spot, order in self.orders.items() if spot in here["units"]}
        after = resolve_position(rules, setup, here, list(orders.values()))
        said = {tuple(row["location"][field] for field in LOCATION): row["status"] for row in self.world["orders"]
                if row["$type"] not in ("Build", "Disband") and not row["status"].startswith("Retreat")}
        for spot, order in orders.items():
            status, well = said.get(self.in_game(spot, units[spot])), after["resolutions"].get(spot) in (None, "", "OK")
            if status in (None, "Invalid"):
                self.trial.problems.append(f"{title}: the game does not accept {order}")
            elif order["kind"] == "move":
                count["moves that succeed"] += well and spot in new
                count["journeys"] += spot in new and not self.together(spot, order["to"])
                if (status == "Success") != well:
                    self.trial.problems.append(f"{title}: {order} is a {status} in the game, here {after['resolutions'].get(spot)}")

        # Units that are driven away. On an older board where nothing new happened, they went away long ago.
        lost, asked = after.get("dislodged") or {}, {}
        taken = {base(order["to"]): spot for spot, order in self.retreats.items() if order["kind"] == "retreat"}
        flagged = {(board["timeline"], board["year"], board["phase"], code) for board in self.world["boards"]
                   for code, unit in board["units"].items() if unit["mustRetreat"]}
        for spot, unit in sorted(lost.items()):
            ways = [{"kind": "retreat", "from": spot, "to": way} for way in sorted(self.near(unit["type"], spot)) if self.together(spot, way)]
            allowed = resolve_position(rules, setup, after, ways, validate=True)["order_validations"] if ways else []
            ways = [order for order, status in zip(ways, allowed) if status == "OK"]
            if self.in_game(spot, unit) in flagged:
                flagged.remove(self.in_game(spot, unit))
                # Not to a region where another unit went when this board was judged the last time. The game does not notice
                # that, and it cannot be opened again with two units in one region.
                free = [order for order in ways if taken.get(base(order["to"]), spot) == spot]
                asked[spot] = dice.choice(free) if free and dice.random() < .8 else {"kind": "disband", "from": spot}
            elif not ways:
                self.retreats.pop(spot, None)  # it had somewhere to go the last time
            if bool(ways) != (spot in asked or spot in self.retreats):
                self.trial.problems.append(f"{title}: {spot} {'must' if ways else 'cannot'} retreat here, but not in the game")
        if flagged:
            self.trial.problems.append(f"{title}: these must retreat in the game only: {sorted(flagged)[:5]}")
        if self.trial.problems:
            return
        self.retreats = {spot: order for spot, order in self.retreats.items() if spot in lost or spot not in here["units"]} | asked
        if asked:
            count["retreats"] += len(asked)
            self.send([self.row(order, lost, retreat=True) for order in asked.values()])
        if lost:
            after = resolve_position(rules, setup, after, [order for spot, order in self.retreats.items() if spot in lost])
        for spot, unit in after["units"].items():
            place, board = self.where[spot]
            result.setdefault(board, {})[place] = unit
        self.advance(boards, active, result, title)

    def touched(self, boards):
        """These boards, and those the orders tie to them. Nothing can change on the others."""
        found = set(boards)
        ties = [{self.where[order[end]][1] for end in ("from", "to", "supported_from", "target") if end in order} for order in self.orders.values()]
        while more := set().union(*(tie for tie in ties if tie & found)) - found:
            found |= more
        return sorted(found)

    def big_map(self, boards):
        """These boards as one map for the engine, with everybody on it. It has no supply centres: the owners are counted here."""
        trial, regions, links = self.trial, [], {}
        everywhere = {"Army": {region for region, coast in trial.codes if coast is None} - trial.sea, "Fleet": set(trial.near["Fleet"])}
        for board in boards:
            regions += [{**region, "id": self.spot(region["id"], board), "supply_center": False} for region in trial.rules["regions"]
                        if (region["id"], None) in trial.codes]
            for kind, places in everywhere.items():
                for spot in (self.spot(place, board) for place in places):
                    for way in self.near(kind, spot):
                        if self.where[way][1] in boards:
                            links.setdefault((min(spot, way), max(spot, way)), set()).add(kind.lower())
        # The engine wants a home for every country.
        homes = {nation: f"home{index}" for index, nation in enumerate(trial.countries)}
        regions += [{"id": home, "name": home, "terrain": "land", "supply_center": True, "coasts": []} for home in homes.values()]
        owners = {home: nation for nation, home in homes.items()}
        links = [{"from": first, "to": second, "modes": sorted(kinds)} for (first, second), kinds in links.items()]
        return ({**trial.rules, "regions": regions, "connections": links},
                {**trial.setup, "homes": {nation: [home] for nation, home in homes.items()}, "supply_centers": owners, "units": []},
                {"phase": {"year": FIRST[1], "season": FIRST[2], "type": "Movement"}, "units": self.everyone(boards), "supply_centers": owners})

    def advance(self, boards, active, result, title):
        """The boards that come now. An older board where the result is new gets a new timeline."""
        added = []
        for board in sorted({*boards, *active}, key=lambda board: (time_of(board), board)):
            units, owners, (timeline, *when) = result.get(board, {}), self.owners[board], following(board)
            if board[2] == "Fall":
                owners = owners | {base(place): unit["nation"] for place, unit in units.items() if base(place) in owners}
            if board not in active:
                known = [(line, *when) for line in (timeline, *self.children[board])]
                if any(self.units.get(other) == units and self.owners[other] == owners for other in known):
                    continue
                timeline = max(line for line, _, _ in self.units) + 1
                self.children[board].append(timeline)
                self.trial.count["new timelines"] += 1
            added.append((timeline, *when))
            self.add(added[-1], units, owners)
        self.compare(added, title)

    # The words and the answers of the other game.

    def row(self, order, units, *, retreat=False):
        """One of our orders in the words of the game."""
        def at(spot, unit):
            return dict(zip(LOCATION, self.in_game(spot, unit)))

        kind, unit = order["kind"], units[order["from"]]
        row = {"$type": KINDS[kind], "status": "RetreatNew" if retreat else "New", "location": at(order["from"], unit),
               "unit": {"owner": self.trial.countries[unit["nation"]], "type": unit["type"], "mustRetreat": retreat}}
        if kind in ("move", "retreat"):
            row["destination"] = at(order["to"], unit)
        elif kind in ("support_move", "convoy"):
            other, name = units[order["supported_from"]], "supportLocation" if kind == "support_move" else "convoyLocation"
            row |= {name: at(order["supported_from"], other), "destination": at(order["to"], other)}
        elif kind == "support_hold":
            row |= dict.fromkeys(("supportLocation", "destination"), at(order["target"], units[order["target"]]))
        return row

    def in_game(self, spot, unit):
        place, board = self.where[spot]
        return *board, self.trial.code(place, unit["type"])

    def send(self, rows):
        self.trial.count.update(row["$type"] for row in rows)
        self.server.call("POST", self.address + "/orders", {"players": list(self.trial.countries.values()), "orders": rows})
        self.world = self.server.call("GET", self.address)

    def compare(self, added, title):
        """The new boards, and who has won."""
        trial, there = self.trial, {(board["timeline"], board["year"], board["phase"]): board for board in self.world["boards"]}
        trial.same(f"{title}, boards", dict.fromkeys(there), dict.fromkeys(self.units))
        held = {nation: set() for nation in trial.countries}
        for board in self.active():
            for region, owner in self.owners[board].items():
                if owner in held:
                    held[owner].add(region)
        for board in added:
            if board in there:
                units = {code: (unit["owner"], unit["type"]) for code, unit in there[board]["units"].items()}
                owners = {trial.codes[region, None]: trial.countries[owner] for region, owner in self.owners[board].items() if owner in trial.countries}
                trial.same(f"{title}, units on {board}", units, trial.codes_of(self.units[board]))
                trial.same(f"{title}, supply centres on {board}", there[board]["centres"], owners)
        # A centre counts once, also for a country that has it in several timelines.
        (best, most), (_, second), *_ = *Counter({nation: len(regions) for nation, regions in held.items()}).most_common(2), (None, 0)
        won = trial.countries[best] if most >= trial.board.victory and most > second else None
        if self.world.get("winner") != won:
            trial.problems.append(f"{title}: the winner is {self.world.get('winner')} in the game and {won} here")


# The page -------------------------------------------------------------------

def build_page(tools, game, folder, server):
    """What «yarn build» does, with the packages of the first copy. Returns the address of the page."""
    client = folder / "client"
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(game / "client/node_modules"), str(client / "node_modules"))
    else:
        (client / "node_modules").symlink_to(game / "client/node_modules")
    (client / ".env.local").write_text(f'VITE_SERVER_URL="{server.address}"\n', encoding="utf-8")
    tools.run(client, "node", "node_modules/typescript/bin/tsc")
    tools.run(client, "node", "node_modules/vite/bin/vite.js", "build")

    class Quiet(SimpleHTTPRequestHandler):
        def log_message(self, *arguments):
            pass

    page = ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(client / "dist")))
    threading.Thread(target=page.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{page.server_address[1]}/"


# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("game", type=Path, help="the folder with the game")
    parser.add_argument("packages", nargs="*", type=Path, help="map packages with a starting setup")
    parser.add_argument("--random", type=int, default=4, help="how many random maps (4)")
    parser.add_argument("--games", type=int, default=6, help="how many games on each map (6)")
    parser.add_argument("--years", type=int, default=3, help="how many years in each game (3)")
    parser.add_argument("--only", help="only the maps with this in their name")
    parser.add_argument("--page", action="store_true", help="also build the page, and wait so you can open it")
    parser.add_argument("--dotnet", type=Path, help="the folder with .NET SDK 8")
    parser.add_argument("--node", type=Path, help="the folder with Node 20")
    options = parser.parse_intermixed_args()
    game = options.game.resolve()
    if not (game / "server/Data").is_dir() or ROOT in (game, *game.parents):
        parser.error("the first argument must be a clone of the game outside this project")
    if options.page and not (game / "client/node_modules").is_dir():
        parser.error("run «yarn install» in the client folder of the game first")
    work = game.parent / "try"
    maps, tools = work / "maps", Tools(work, *(folder and folder.resolve() for folder in (options.dotnet, options.node)))
    shutil.rmtree(maps, ignore_errors=True)

    sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
    os.environ.setdefault("DJANGO_SECRET_KEY", "only-for-trying-maps-on-this-computer")
    import django
    django.setup()
    from try_in_diplomacygm import sources
    trials = []
    for name, rules, setup, geometry in sources([path.resolve() for path in options.packages], options.random):
        if options.only and options.only.casefold() not in name.casefold():
            continue
        folder = maps / re.sub(r"\W+", "-", name.casefold()).strip("-")
        trials.append((folder, Trial(name, put_in(game, folder, name, rules, setup, geometry), rules, setup)))

    # Once for all of them: the packages, the tool for the database and a database without games.
    if not shutil.which("dotnet-ef", path=str(tools.ef)):
        tools.run(work, "dotnet", "tool", "install", "dotnet-ef", "--version", EF_VERSION, "--tool-path", tools.ef)
    one, servers = trials[0][0] / "server", []
    tools.run(one, "dotnet", "build")
    tools.run(one, "dotnet-ef", "database", "update", "--context", "SqliteGameContext", "--no-build")
    empty = Path(shutil.copy(one / "5dDiplomacy.db", work / "empty.db"))

    def run(item):
        folder, trial = item
        start, page = time.monotonic(), ""
        try:
            tools.run(folder / "server", "dotnet", "build")
            shutil.copy(empty, folder / "server/5dDiplomacy.db")
            server = Server(tools, folder)
            servers.append(server)
            for seed in range(1, options.games + 1):
                if not trial.problems:
                    trial.play(server, options.years, seed)
            if options.page:
                page = "  " + build_page(tools, game, folder, server)
            else:
                server.stop()
        except (RuntimeError, ValueError, OSError, subprocess.TimeoutExpired) as error:
            trial.problems.append(str(error))
        count = trial.count
        print(f"{'DIFFERENT' if trial.problems else 'the same '}  {trial.name}: {len(trial.board.regions)} regions, {count['games']} games, "
              + ", ".join(f"{count[kind] - (count['refused'] if kind == 'Build' else 0)} {kind.lower()}s"
                          for kind in ("Move", "Support", "Convoy", "Build", "Disband"))
              + (f", {count['somewhere new']} builds where another country began, or nobody" if trial.board.own_homes() else "")
              + f", {count['refused']} builds refused"
              + f", {count['retreats']} retreats, {count['journeys']} journeys in time, "
              + f"{count['new timelines']} new timelines"
              + (f", {count['connections left out']} connections left out" if count["connections left out"] else "")
              + (f", {count['won']} won" if count["won"] else "") + f", {time.monotonic() - start:.0f} s{page}", flush=True)
        for problem in trial.problems[:8]:
            print(f"    {problem}", flush=True)
        return bool(trial.problems)

    try:
        with ThreadPoolExecutor(4) as pool:
            different = sum(pool.map(run, trials))
        print(f"{len(trials) - different} of {len(trials)} maps are the same in the game.")
        if options.page:
            input("The pages are open until you press Enter. ")
    finally:
        for server in servers:
            server.stop()
    return different > 0


if __name__ == "__main__":
    raise SystemExit(int(main()))
