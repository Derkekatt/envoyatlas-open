"""Measure the computer players: whole games without people, database or browser.

    python scripts/computer_tournament.py --games 24 --jobs 6
    python scripts/computer_tournament.py --levels hard,normal,easy --years 8

The levels change places from game to game, so every level plays every country
equally often. Use a number of games that the number of levels divides. The result is the average number of supply centres per country
at the end, compared with the average at the start, and the time per movement phase. Run it
after a change in home/computer_player.py: «hard» should clearly beat
«normal», and «normal» should clearly beat «easy».

``--set NAME=VALUE`` changes a number in home/computer_player.py for the
countries of the first level only, to see if the change helps.
"""
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
import argparse
import json
import os
import random
import secrets
import sys
import time

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE = ROOT / "examples" / "viking-age.envoyatlas-map.zip"
TRACED = ROOT / "scripts" / "guide" / "traditional_europe.json"
sys.path.insert(0, str(ROOT))
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")
os.environ.setdefault("DJANGO_SECRET_KEY", secrets.token_urlsafe(48))

# The seven countries of the classic game on the Traditional Europe map.
CLASSIC = {
    "Austria": {"Vienna": "Army", "Budapest": "Army", "Trieste": "Fleet"},
    "England": {"London": "Fleet", "Edinburgh": "Fleet", "Liverpool": "Army"},
    "France": {"Paris": "Army", "Marseilles": "Army", "Brest": "Fleet"},
    "Germany": {"Berlin": "Army", "Munich": "Army", "Kiel": "Fleet"},
    "Italy": {"Rome": "Army", "Venice": "Army", "Naples": "Fleet"},
    "Russia": {"Moscow": "Army", "Warsaw": "Army", "Sevastopol": "Fleet", "St. Petersburg": "Fleet"},
    "Turkey": {"Constantinople": "Army", "Smyrna": "Army", "Ankara": "Fleet"},
}


def classic_setup(board):
    """The standard start, found by name. South coast for St. Petersburg if it has two."""
    names = {region["name"].casefold().replace(" ", "").replace(".", ""): region for region in board["regions"]}
    homes, centers, units = {}, {region["id"]: "Neutral" for region in board["regions"] if region.get("supply_center")}, []
    for nation, places in CLASSIC.items():
        homes[nation] = []
        for name, kind in places.items():
            region = names[name.casefold().replace(" ", "").replace(".", "")]
            homes[nation].append(region["id"])
            centers[region["id"]] = nation
            coasts = region.get("coasts", [])
            units.append({"region": region["id"] + (f"/{coasts[-1]}" if kind == "Fleet" and coasts else ""), "nation": nation, "type": kind})
    return {"id": "classic", "map_id": board["id"], "map_version": board["version"], "nations": list(CLASSIC),
            "homes": homes, "supply_centers": centers, "units": units}


def big_board(size=18, nations=16):
    """A made-up map with 324 provinces and 16 countries, to see how the time grows."""
    sea = {(x, y) for x in range(size) for y in range(size) if (x // 3 + 2 * (y // 3)) % 4 == 0}
    near = {(x, y): [(x + dx, y + dy) for dx, dy in ((1, 0), (0, 1), (-1, 0), (0, -1)) if 0 <= x + dx < size and 0 <= y + dy < size]
            for x in range(size) for y in range(size)}
    name = "r{0[0]}x{0[1]}".format
    land = [place for place in near if place not in sea]
    regions = [{"id": name(place), "name": name(place), "supply_center": place in land and (place[0] + place[1]) % 2 == 0,
                "terrain": "sea" if place in sea else "coast" if sea & set(near[place]) else "land"} for place in near]
    connections = []
    for place, others in near.items():
        for other in others:
            if place < other:
                modes = [] if {place, other} & sea else ["army"]
                if {place, other} & sea or sea & set(near[place]) and sea & set(near[other]):
                    modes.append("fleet")
                connections.append({"from": name(place), "to": name(other), "modes": modes})
    centers = [region["id"] for region in regions if region["supply_center"]]
    step = len(centers) // nations
    countries = [f"country{index}" for index in range(nations)]
    homes = {country: centers[index * step:index * step + 4] for index, country in enumerate(countries)}
    owner = {home: country for country, places in homes.items() for home in places}
    return ({"schema_version": 1, "id": "big", "version": 1, "regions": regions, "connections": connections},
            {"id": "big", "map_id": "big", "map_version": 1, "nations": countries, "homes": homes,
             "supply_centers": {center: owner.get(center, "Neutral") for center in centers},
             "units": [{"region": home, "nation": country, "type": "Army"} for home, country in owner.items()]})


def load(name):
    if name == "big":
        return big_board()
    from home.setup_service import export_setup
    if name == "example":
        from home.map_package import read_package
        data = read_package(EXAMPLE.read_bytes())
        data["setup_data"] = data["setups"][0]["setup_data"]
    else:
        data = json.loads((ROOT / "scripts" / "guide" / ("workshop_map.json" if name == "workshop" else "traditional_europe.json")).read_text(encoding="utf-8"))
    board = data.get("map_snapshot")
    if board is None:
        from home.godip_export import export_map
        board = export_map(data["map_data"], data["geometry_data"], require_complete=False)
    if name == "classic":
        return board, classic_setup(board)
    setup = data.get("setup_snapshot") or data["setup_data"]
    rules = export_setup(setup, board, setup_id="tournament", require_ready=False)
    if not rules["units"]:
        # The players place their own units on this map; so do the computers.
        from home import computer_player
        from home.open_sea import engine_board
        from home.party_rules import inherited_start_configuration
        placed = computer_player.choose_start_units(computer_player.Board(engine_board(board)), rules["supply_centers"],
                                                    inherited_start_configuration(board, setup), random.Random(1))
        rules["units"] = [unit for units in placed.values() for unit in units]
    return board, rules


def play(task):
    import django
    django.setup()
    from home import computer_player as computer
    from home.engine_runtime import initialize_position, resolve_position, simulate_position
    number, name, levels, years, changes, seed = task
    board_rules, setup = load(name)
    from home.open_sea import engine_board
    board, rng = computer.Board(engine_board(board_rules)), random.Random(seed + number)
    nations = setup["nations"]
    # Some countries are far better than others. The games come in groups with
    # the same seats, where the levels change places until all have had each seat.
    seating = nations[:]
    random.Random(f"{seed}-{number // len(levels)}").shuffle(seating)
    level = {nation: levels[(index + number) % len(levels)] for index, nation in enumerate(seating)}
    plain = {key: getattr(computer, key) for key in changes}
    position = initialize_position(board_rules, setup)
    slowest, spent, phases, illegal = 0.0, 0.0, 0, 0
    first = Counter(position["supply_centers"].values())
    while position["phase"]["year"] < 1901 + years:
        kind, orders = position["phase"]["type"], []
        for group, chosen in enumerate(dict.fromkeys(levels)):
            mine = {nation for nation in nations if level[nation] == chosen}
            for key, value in (changes if group == 0 else plain).items():
                setattr(computer, key, value)
            started = time.perf_counter()
            if kind == "Movement":
                made = computer.choose_movement(board, position, mine, rng, level=chosen.split("+")[0],
                                                simulate=lambda batch: simulate_position(board_rules, setup, position, batch))
                spent += time.perf_counter() - started
                slowest = max(slowest, time.perf_counter() - started)
                phases += 1
            elif kind == "Retreat":
                made = computer.choose_retreats(board, position, mine, rng, lambda wanted: resolve_position(
                    board_rules, setup, position, wanted, validate=True)["order_validations"])
            else:
                made = computer.choose_adjustments(board, position, mine, lambda nation: setup["homes"][nation], rng)
            orders += [order for rows in made.values() for order in rows]
        if orders:
            checked = resolve_position(board_rules, setup, position, orders, validate=True)
            illegal += sum(status != "OK" for status in checked["order_validations"])
        position = resolve_position(board_rules, setup, position, orders)
        centers = Counter(position["supply_centers"].values())
        if any(count > len(board.centers) // 2 for nation, count in centers.items() if nation != "Neutral"):
            break
    centers = Counter(position["supply_centers"].values())
    leader = max(nations, key=lambda nation: centers[nation])
    return {"level": level, "centers": {nation: centers[nation] for nation in nations}, "first": {nation: first[nation] for nation in nations},
            "leader": level[leader], "solo": centers[leader] > len(board.centers) // 2, "year": position["phase"]["year"], "spent": spent, "phases": phases,
            "slowest": slowest, "illegal": illegal, "neutral": centers["Neutral"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--games", type=int, default=24)
    parser.add_argument("--jobs", type=int, default=max(1, min(10, (os.cpu_count() or 2) - 6)))
    parser.add_argument("--levels", default="hard,normal,easy", help="«normal+,normal» compares a change (--set) with today's numbers")
    parser.add_argument("--map", default="classic" if TRACED.is_file() else "example", choices=("classic", "four", "workshop", "example", "big"),
                        help="the open copy of the project has «example» and «big»")
    parser.add_argument("--years", type=int, default=8)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--set", action="append", default=[], metavar="NAME=VALUE")
    options = parser.parse_args()
    changes = {key: float(value) for key, _, value in (item.partition("=") for item in options.set)}
    tasks = [(number, options.map, options.levels.split(","), options.years, changes, options.seed * 1000) for number in range(options.games)]
    # The engine is built once here, so the games only have to run it.
    import django
    django.setup()
    from home.engine_runtime import bridge_executable
    os.environ["GODIP_BRIDGE_PATH"] = bridge_executable()
    started = time.monotonic()
    with ProcessPoolExecutor(max_workers=options.jobs) as pool:
        games = list(pool.map(play, tasks))
    share, seats, leads, gone, by_country = defaultdict(list), Counter(), Counter(), Counter(), defaultdict(list)
    for game in games:
        leads[game["leader"]] += 1
        for nation, level in game["level"].items():
            seats[level] += 1
            share[level].append(game["centers"][nation] - game["first"][nation])
            gone[level] += game["centers"][nation] == 0
            by_country[nation].append(game["centers"][nation])
    print(f"{len(games)} games on «{options.map}» in {time.monotonic() - started:.0f} s · to {max(game['year'] for game in games)} · "
          f"{sum(game['solo'] for game in games)} solo wins · {sum(game['illegal'] for game in games)} illegal orders · "
          f"neutral left {sum(game['neutral'] for game in games) / len(games):.1f}")
    for level in dict.fromkeys(options.levels.split(",")):
        values = share[level]
        mean = sum(values) / len(values)
        error = (sum((value - mean) ** 2 for value in values) / max(1, len(values) - 1) / len(values)) ** 0.5
        print(f"  {level:<9} {mean:+.2f} ± {error:.2f} centres per country · leads {leads[level]}/{len(games)} · wiped out {gone[level]}/{seats[level]}")
    print("  per country: " + ", ".join(f"{nation[:12]} {sum(values) / len(values):.1f}" for nation, values in sorted(by_country.items())))
    print(f"  time per movement phase and level: {1000 * sum(game['spent'] for game in games) / sum(game['phases'] for game in games):.0f} ms, "
          f"slowest {1000 * max(game['slowest'] for game in games):.0f} ms")


if __name__ == "__main__":
    main()
