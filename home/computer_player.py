"""The computer players of the practice games. No database, no Django models.

How a movement phase is decided:

1. ``Outlook`` gives every place a value for every country. Supply centres of
   strong neighbours and threatened centres of one's own are worth the most,
   and the value spreads outwards step by step, so units are drawn towards
   where something can be gained or must be defended.
2. ``Planner`` makes several different, complete sets of orders for each
   country: moves, supports, convoys and joint attacks on one place.
3. ``choose_movement`` lets the game engine try many combinations of those
   plans at once (``engine_runtime.simulate_position``) and keeps the plans
   that do well against what the others may do.

The computer never sees the orders a person has saved. For the person's own
country it only imagines plans, the same way as for every other country.

Everything works on any map: only the locked board, the position and the build
rights are read. ``rng`` decides all chance, so a test can repeat a game.
"""
from collections import defaultdict
import math

LEVELS = ("easy", "normal", "hard")
# plans: alternatives per country. rounds: attempts per round; later rounds
# expect the others to choose their better plans. temperature: how often a
# plan that is not the best is chosen anyway.
SETTINGS = {
    "easy": {"plans": 4, "rounds": (), "temperature": 0.6, "noise": 0.9},
    "normal": {"plans": 8, "rounds": (80,), "temperature": 0.12, "noise": 0.5},
    "hard": {"plans": 24, "rounds": (240, 360), "temperature": 0.02, "noise": 0.4},
}
STEPS = 8
FADE = 0.55          # how fast the value of a place fades per step
FAR_SHORE = 0.2      # an army looks across one sea province, with less weight
NEUTRAL_VALUE = 60.0
POTENTIAL = 0.6      # the best place on the board, measured in supply centres
ATTEMPTS = 3         # tries per wanted plan; many tries give the same orders
CENTER_FALL, CENTER_SPRING = 1.0, 0.45
# How the engine scores what a set of orders leads to (engine/godipbridge/simulate.go).
OWN_DISLODGED, OTHERS_DISLODGED = -0.35, 0.05
STANDING, ONE_STEP, TWO_STEPS, ACROSS = 1.6, 1.0, 0.25, 0.15
OWNER_INFLUENCE = 0.7
PLACE_WEIGHT = 0.5   # the general value of a place compared with a supply centre


FULL_EFFORT_UNITS = 45  # with more units on the board, fewer plans are tried, so a turn stays quick


def base(location):
    return location.split("/")[0]


def power(centers):
    """The weight of a country: twice as many centres is much more than twice as dangerous."""
    return centers * centers + 4.0 * centers + 16.0


class Board:
    """Where armies and fleets can go on one locked map."""

    def __init__(self, map_rules):
        self.regions = {region["id"]: region for region in map_rules.get("regions", [])}
        self.centers = {key for key, region in self.regions.items() if region.get("supply_center")}
        links = {"Army": defaultdict(set), "Fleet": defaultdict(set)}
        for edge in map_rules.get("connections", []):
            for mode in edge.get("modes", []):
                kind = "Army" if mode == "army" else "Fleet"
                links[kind][edge["from"]].add(edge["to"])
                links[kind][edge["to"]].add(edge["from"])
        # Sorted lists keep a game with the same chance repeatable.
        self.steps = {kind: {place: sorted(others) for place, others in found.items()} for kind, found in links.items()}
        self.reach = {kind: {place: sorted({base(other) for other in others}) for place, others in found.items()}
                      for kind, found in self.steps.items()}
        self.shores = {place: [other for other in self.reach["Fleet"][place] if self.regions[other]["terrain"] == "coast"]
                       for place in self.steps["Fleet"] if self.regions[base(place)]["terrain"] == "sea"}
        self.seas = defaultdict(list)
        for sea, shores in sorted(self.shores.items()):
            for shore in shores:
                self.seas[shore].append(sea)
        self.across = {}
        for place in self.steps["Army"]:
            near = set(self.reach["Army"][place]) | {place}
            self.across[place] = sorted({shore for sea in self.seas.get(place, []) for shore in self.shores[sea]} - near)
        self._influence = None

    def places(self, kind):
        return self.steps[kind]

    def within(self, kind, place):
        """The provinces a unit can enter, attack or support."""
        return self.reach[kind].get(place, [])

    def influence(self):
        """{"Army|place": {centre: weight}}: how much a unit counts for taking or holding a centre."""
        if self._influence is None:
            self._influence = {}
            for kind, steps in self.steps.items():
                for place, near in steps.items():
                    row = {center: ACROSS for center in self.across.get(place, []) if center in self.centers} if kind == "Army" else {}
                    row.update({base(far): TWO_STEPS for other in near for far in steps.get(other, []) if base(far) in self.centers})
                    row.update({base(other): ONE_STEP for other in near if base(other) in self.centers})
                    if base(place) in self.centers:
                        row[base(place)] = STANDING
                    self._influence[kind + "|" + place] = row
        return self._influence


class Outlook:
    """The position as the computer reads it, with values per country."""

    def __init__(self, board, position):
        self.board, self.phase = board, position["phase"]
        self.units = position.get("units", {})
        self.owners = position.get("supply_centers", {})
        self.at = {base(place): place for place in self.units}
        self.counts = defaultdict(int)
        for owner in self.owners.values():
            self.counts[owner] += 1
        # How many units of each country can enter (or stand in) a province.
        self.presence = defaultdict(lambda: defaultdict(int))
        for place, unit in self.units.items():
            self.presence[base(place)][unit["nation"]] += 1
            for other in board.within(unit["type"], place):
                self.presence[other][unit["nation"]] += 1
        self._potential = {}

    @property
    def fall(self):
        return self.phase.get("season") != "Spring"

    def pressure(self, province, nation):
        """The strongest single opponent's number of units that can be used there."""
        return max((count for other, count in self.presence[province].items() if other != nation), default=0)

    def interest(self, nation):
        """What each supply centre is worth to ``nation`` right now."""
        worth = {}
        for center in self.board.centers:
            owner = self.owners.get(center)
            if owner == nation:
                threats = [other for other, count in self.presence[center].items() if other != nation and count]
                worth[center] = 0.7 * max((power(self.counts[other]) for other in threats), default=0.0)
            elif owner in self.counts and owner != "Neutral":
                worth[center] = power(self.counts[owner])
            else:
                worth[center] = NEUTRAL_VALUE
        return worth

    def potential(self, nation):
        """{"Army": {place: value}, "Fleet": …}: how good it is to have a unit there later."""
        if nation in self._potential:
            return self._potential[nation]
        worth, result = self.interest(nation), {}
        for kind in ("Army", "Fleet"):
            layer = {place: worth.get(base(place), 0.0) for place in self.board.places(kind)}
            total = {place: 0.5 * value for place, value in layer.items()}
            weight = 1.0
            for _ in range(STEPS):
                best = defaultdict(float)
                for place, value in layer.items():
                    best[base(place)] = max(best[base(place)], value)
                following = {}
                for place, value in layer.items():
                    near = value + sum(best[other] for other in self.board.reach[kind][place])
                    if kind == "Army":
                        near += FAR_SHORE * sum(best[other] for other in self.board.across[place])
                    following[place] = near / 5.0
                layer = following
                for place, value in layer.items():
                    total[place] += weight * value
                weight *= FADE
            result[kind] = total
        top = max((value for places in result.values() for value in places.values()), default=0.0) or 1.0
        for places in result.values():
            for place in places:
                places[place] *= POTENTIAL / top
        self._potential[nation] = result
        return result


class Planner:
    """Complete and varied order sets for one country."""

    def __init__(self, outlook, nation, rng):
        self.outlook, self.board, self.nation, self.rng = outlook, outlook.board, nation, rng
        self.units = {place: unit["type"] for place, unit in sorted(outlook.units.items()) if unit["nation"] == nation}
        self.potential = outlook.potential(nation)
        self.gain = CENTER_FALL if outlook.fall else CENTER_SPRING

    def _want(self, kind, place, noise):
        """How much the unit wants to be there after this phase."""
        province, outlook = base(place), self.outlook
        value = self.potential[kind].get(place, 0.0)
        if province in self.board.centers:
            owner = outlook.owners.get(province)
            if owner != self.nation:
                value += self.gain
            elif outlook.pressure(province, self.nation):
                value += 0.8 * self.gain
        return value * (1.0 + self.rng.uniform(-noise, noise)) if noise else value

    def make(self, noise, focus=None):
        self.noise, self.orders, self.claimed, self.backing = noise, {}, {}, defaultdict(int)
        if focus:
            self._joint(focus)
        waiting = [place for place in self.units if place not in self.orders]
        self.rng.shuffle(waiting)
        for place in waiting:
            self._assign(place, ())
        self._use_idle()
        return list(self.orders.values())

    def focuses(self):
        """Contested places worth a joint effort, the best first."""
        found = {}
        for place, kind in self.units.items():
            for province in {base(place), *self.board.within(kind, place)}:
                if self.outlook.pressure(province, self.nation) and sum(
                        province == base(other) or province in self.board.within(other_kind, other)
                        for other, other_kind in self.units.items()) >= 2:
                    found[province] = max(found.get(province, 0.0), max((self._want(kind_, target, 0) for kind_ in ("Army", "Fleet")
                        for target in [province, *(province + "/" + coast for coast in self.board.regions[province].get("coasts", []))]
                        if target in self.potential[kind_]), default=0.0))
        return sorted(found, key=lambda province: (-found[province], province))

    # ---- one unit ------------------------------------------------------------
    def _claim(self, place, order, province):
        self.orders[place] = order
        self.claimed[province] = place

    def _hold(self, place):
        self._claim(place, {"kind": "hold", "from": place}, base(place))

    def _support(self, place, province):
        helped = self.claimed[province]
        order = self.orders[helped]
        if order["kind"] in {"move", "move_via_convoy"}:
            self.orders[place] = {"kind": "support_move", "from": place, "supported_from": helped, "to": province}
        else:
            self.orders[place] = {"kind": "support_hold", "from": place, "target": helped}
        self.claimed.setdefault(base(place), place)
        self.backing[province] += 1

    def _entry(self, place, province, noise=None):
        """The best way (coast) for this unit into a province, with its value."""
        kind = self.units[place]
        ways = [target for target in self.board.places(kind).get(place, []) if base(target) == province]
        return max(((self._want(kind, target, self.noise if noise is None else noise), target) for target in ways), default=(0.0, None))

    def _assign(self, place, chain):
        if place in self.orders:
            return
        kind, outlook, home = self.units[place], self.outlook, base(place)
        options = []
        if home not in self.claimed:
            options.append((self._want(kind, place, self.noise), "hold", place))
        for target in self.board.places(kind).get(place, []):
            province = base(target)
            if province in self.claimed:
                continue
            value, occupant = self._want(kind, target, self.noise), outlook.at.get(province)
            if occupant and outlook.units[occupant]["nation"] != self.nation:
                value *= 0.35  # hopeless alone, but it may cut a support
            else:
                value *= 1.0 / (1.0 + 0.35 * outlook.pressure(province, self.nation))
            options.append((value, "move", target))
        for province in self.board.within(kind, place):
            helper = self.claimed.get(province)
            if helper and helper != place and self.backing[province] < outlook.pressure(province, self.nation):
                value = 0.75 * max(self._want(self.units[helper], self._goal(helper), 0), 0.1)
                options.append((value * (1 + self.rng.uniform(-self.noise, self.noise)), "support", province))
        if kind == "Army":
            options.extend(self._voyages(place))
        for value, action, target in sorted(options, key=lambda item: (-item[0], item[1], str(item[2]))):
            if action == "hold":
                return self._hold(place)
            if action == "support":
                return self._support(place, target)
            if action == "voyage":
                province, fleets = target
                if province in self.claimed or any(fleet in self.orders for fleet in fleets):
                    continue
                if not self._vacate(place, province, chain):
                    continue
                self._claim(place, {"kind": "move_via_convoy", "from": place, "to": province}, province)
                for fleet in fleets:
                    self.orders[fleet] = {"kind": "convoy", "from": fleet, "supported_from": place, "to": province}
                    self.claimed.setdefault(base(fleet), fleet)
                return None
            if self._vacate(place, base(target), chain):
                return self._claim(place, {"kind": "move", "from": place, "to": target}, base(target))
        return self._hold(place) if home not in self.claimed else self.orders.setdefault(place, {"kind": "hold", "from": place})

    def _goal(self, place):
        order = self.orders[place]
        return order["to"] if order["kind"] in {"move", "move_via_convoy"} else place

    def _vacate(self, place, province, chain):
        """Is the province free of our own units, or will the one there leave?"""
        occupant = self.outlook.at.get(province)
        if not occupant or occupant not in self.units:
            return True
        if occupant == place or occupant in chain:
            return False
        if occupant not in self.orders:
            self._assign(occupant, (*chain, place))
        order = self.orders.get(occupant, {})
        return (order.get("kind") in {"move", "move_via_convoy"} and base(order["to"]) != base(place)
                and province not in self.claimed and place not in self.orders)

    def _voyages(self, place):
        """Landings by a chain of our own fleets that have nothing else to do."""
        near = set(self.board.within("Army", place)) | {base(place)}
        found, queue = {}, [(sea, (sea,)) for sea in self.board.seas.get(base(place), []) if self._idle_fleet(sea)]
        while queue:
            sea, route = queue.pop(0)
            for shore in self.board.shores[sea]:
                if shore not in near and shore not in self.claimed and shore not in found:
                    found[shore] = route
            if len(route) < 3:
                for other in self.board.places("Fleet").get(sea, []):
                    if other in self.board.shores and other not in route and self._idle_fleet(other):
                        queue.append((other, (*route, other)))
        options = []
        for shore, route in sorted(found.items()):
            value = self._want("Army", shore, self.noise) if shore in self.potential["Army"] else 0.0
            occupant = self.outlook.at.get(shore)
            if occupant and occupant not in self.units:
                value *= 0.35
            else:
                value *= 1.0 / (1.0 + 0.35 * self.outlook.pressure(shore, self.nation))
            options.append((value - 0.08 * len(route), "voyage", (shore, route)))
        return options

    def _idle_fleet(self, sea):
        return self.units.get(sea) == "Fleet" and sea not in self.orders

    # ---- several units --------------------------------------------------------
    def _joint(self, province):
        """Take or keep one place together: one unit there, and help from the others."""
        outlook = self.outlook
        standing = outlook.at.get(province)
        helpers = [place for place, kind in self.units.items() if province in self.board.within(kind, place) and place != standing]
        if standing in self.units:
            self._hold(standing)
        else:
            ranked = []
            for place in helpers:
                value, target = self._entry(place, province)
                if target:
                    ranked.append((value - self._want(self.units[place], place, self.noise), place, target))
            if not ranked:
                return
            _, mover, target = max(ranked)
            self._claim(mover, {"kind": "move", "from": mover, "to": target}, province)
            helpers.remove(mover)
        self.rng.shuffle(helpers)
        wanted = outlook.pressure(province, self.nation)
        for place in helpers[:max(1, wanted)]:
            if base(place) not in self.claimed:
                self._support(place, province)

    def _use_idle(self):
        """A unit that holds defends just as well while it supports a neighbour."""
        for place, order in list(self.orders.items()):
            if order["kind"] != "hold":
                continue
            choices = []
            for province in self.board.within(self.units[place], place):
                helped = self.claimed.get(province)
                if helped and helped != place and self.orders[helped]["kind"] != "hold" or helped and helped != place and province == base(helped):
                    danger = self.outlook.pressure(province, self.nation)
                    if danger or self.outlook.at.get(province) not in {None, helped}:
                        choices.append((min(danger, self.backing[province] + 1) - self.backing[province] * 0.5
                                        + self._want(self.units[helped], self._goal(helped), 0), province))
            if choices:
                self._support(place, max(choices)[1])


def _softmax(scores, temperature):
    top = max(scores)
    return [math.exp(max(-60.0, (score - top) / max(temperature, 1e-6))) for score in scores]


def country_plans(outlook, nation, rng, settings):
    """Different plans for one country. The first one is made without chance."""
    planner = Planner(outlook, nation, rng)
    if not planner.units:
        return [[]]
    plans, seen = [], set()
    focuses = planner.focuses()

    def add(plan):
        key = tuple(sorted(tuple(sorted(order.items())) for order in plan))
        if key not in seen:
            seen.add(key)
            plans.append(plan)

    add(planner.make(0.0))
    attempts = 0
    while len(plans) < settings["plans"] and attempts < settings["plans"] * ATTEMPTS:
        attempts += 1
        focus = None
        if focuses and attempts % 3:
            focus = focuses[min(int(rng.expovariate(0.6)), len(focuses) - 1)]
        add(planner.make(rng.uniform(0.05, settings["noise"]), focus))
    return plans


def choose_movement(board, position, nations, rng, *, level="normal", simulate=None):
    """{country: [orders]} for the countries in ``nations``.

    ``simulate(simulation)`` is the engine's batch. Without it, or when it
    fails, each country uses the plan it made without chance.
    """
    settings = SETTINGS[level]
    outlook = Outlook(board, position)
    effort = min(1.0, FULL_EFFORT_UNITS / max(1, len(outlook.units)))
    settings = {**settings, "plans": max(4, round(settings["plans"] * effort)),
                "rounds": tuple(max(60, round(count * effort)) for count in settings["rounds"])}
    everyone = sorted({unit["nation"] for unit in position.get("units", {}).values()})
    playing = [nation for nation in everyone if nation in nations]
    if not playing:
        return {}
    if not settings["rounds"] or simulate is None:
        # The easy level does not think ahead: any of its own plans will do.
        return {nation: rng.choice(country_plans(outlook, nation, rng, settings)) if not settings["rounds"]
                else Planner(outlook, nation, rng).make(0.0) for nation in playing}
    plans = [country_plans(outlook, nation, rng, settings) for nation in everyone]
    simulation = {
        "nations": everyone, "plans": plans, "samples": [],
        "values": [{kind + "|" + place: round(PLACE_WEIGHT * value, 5) for kind, places in outlook.potential(nation).items()
                    for place, value in places.items()} for nation in everyone],
        "influence": board.influence(), "owner_influence": OWNER_INFLUENCE, "center_value": 1.0, "settles": outlook.fall,
        "own_dislodged": OWN_DISLODGED, "others_dislodged": OTHERS_DISLODGED,
    }
    weights = [[1.0] * len(choices) for choices in plans]
    totals = [[0.0] * len(choices) for choices in plans]
    tries = [[0.0] * len(choices) for choices in plans]
    for number, attempts in enumerate(settings["rounds"]):
        # Every plan is tried equally often; what the others do follows the weights.
        samples = []
        for attempt in range(attempts):
            focus = attempt % len(everyone)
            sample = [rng.choices(range(len(choices)), weights[index])[0] for index, choices in enumerate(plans)]
            sample[focus] = (attempt // len(everyone)) % len(plans[focus])
            samples.append(sample)
        scores = simulate({**simulation, "samples": samples})
        if number:
            totals = [[0.4 * value for value in row] for row in totals]
            tries = [[0.4 * value for value in row] for row in tries]
        for sample, row in zip(samples, scores):
            for index, plan in enumerate(sample):
                totals[index][plan] += row[index]
                tries[index][plan] += 1.0
        for index in range(len(plans)):
            known = [total / count for total, count in zip(totals[index], tries[index]) if count]
            floor = min(known) if known else 0.0
            means = [total / count if count else floor for total, count in zip(totals[index], tries[index])]
            weights[index] = _softmax(means, 0.15 if number + 1 < len(settings["rounds"]) else settings["temperature"])
    return {nation: plans[index][rng.choices(range(len(plans[index])), weights[index])[0]]
            for index, nation in enumerate(everyone) if nation in playing}


def choose_retreats(board, position, nations, rng, validate):
    """Retreats to the best free place, one unit per place. ``validate(orders)`` returns one status each."""
    outlook = Outlook(board, position)
    candidates = []
    for place, unit in sorted(position.get("dislodged", {}).items()):
        if unit["nation"] not in nations:
            continue
        potential = outlook.potential(unit["nation"])[unit["type"]]
        for target in board.places(unit["type"]).get(place, []):
            if base(target) in outlook.at:
                continue
            value = potential.get(target, 0.0)
            if base(target) in board.centers and outlook.owners.get(base(target)) != unit["nation"]:
                value += CENTER_FALL if outlook.fall else CENTER_SPRING
            candidates.append((value * rng.uniform(0.95, 1.05), unit["nation"], {"kind": "retreat", "from": place, "to": target}))
    statuses = validate([order for _, _, order in candidates]) if candidates else []
    legal = [candidate for candidate, status in zip(candidates, statuses) if status == "OK"]
    orders, taken = {}, set()
    for _, nation, order in sorted(legal, key=lambda item: (-item[0], item[2]["from"], item[2]["to"])):
        if order["from"] in orders or base(order["to"]) in taken:
            continue
        orders[order["from"]] = (nation, order)
        taken.add(base(order["to"]))
    result = defaultdict(list)
    for nation, order in orders.values():
        result[nation].append(order)
    return dict(result)


def _building_sites(board, home):
    """[(unit type, location)] a country can choose between in a home province."""
    region = board.regions.get(home, {})
    sites = [("Army", home)] if region.get("terrain") in {"land", "coast"} else []
    if region.get("terrain") == "coast":
        sites += [("Fleet", home + "/" + coast) for coast in region.get("coasts", [])] or [("Fleet", home)]
    # Not a unit that could never leave.
    return [(kind, place) for kind, place in sites if board.within(kind, place)]


def _place_units(board, potential, homes, count, rng, *, armies=0, fleets=0):
    """The best ``count`` new units, at most one per home, with a mix of armies and fleets."""
    chosen, used = [], set()
    for _ in range(count):
        options = []
        total = max(1, armies + fleets)
        for home in homes:
            if home in used:
                continue
            for kind, place in _building_sites(board, home):
                value = potential[kind].get(place, 0.0) * (1.15 - 0.4 * (fleets if kind == "Fleet" else armies) / total)
                options.append((value * rng.uniform(0.9, 1.1), kind, place, home))
        if not options:
            break
        _, kind, place, home = max(options)
        fleets, armies = fleets + (kind == "Fleet"), armies + (kind == "Army")
        used.add(home)
        chosen.append((kind, place))
    return chosen


def choose_start_units(board, supply_centers, places, rng):
    """{country: units} before the first phase, when the players place their own units.

    ``places`` is {country: {"count": number, "allowed": [provinces]}}.
    """
    outlook = Outlook(board, {"phase": {"season": "Spring"}, "units": {}, "supply_centers": supply_centers})
    result = {}
    for nation, config in sorted(places.items()):
        chosen = _place_units(board, outlook.potential(nation), sorted(config.get("allowed", [])), config.get("count", 0), rng)
        result[nation] = [{"nation": nation, "region": place, "type": kind} for kind, place in chosen]
    return result


def choose_adjustments(board, position, nations, homes, rng):
    """Builds where they are most useful, and removals where they are missed the least.

    ``homes(nation)`` are the provinces where the country may build if it owns
    them and they are empty.
    """
    outlook, result = Outlook(board, position), {}
    for nation in sorted(nations):
        own = {place: unit["type"] for place, unit in sorted(outlook.units.items()) if unit["nation"] == nation}
        balance = outlook.counts[nation] - len(own)
        potential = outlook.potential(nation)
        if balance < 0:
            def missed(place):
                value = potential[own[place]].get(place, 0.0)
                if base(place) in board.centers:
                    value += 0.3 if outlook.owners.get(base(place)) == nation else 0.5
                return value * rng.uniform(0.95, 1.05)
            result[nation] = [{"kind": "disband", "from": place} for place in sorted(own, key=missed)[:-balance]]
            continue
        free = [home for home in sorted(homes(nation)) if home not in outlook.at and outlook.owners.get(home) == nation]
        fleets = sum(kind == "Fleet" for kind in own.values())
        orders = [{"kind": "build", "from": place, "unit_type": kind} for kind, place in
                  _place_units(board, potential, free, balance, rng, armies=len(own) - fleets, fleets=fleets)]
        if orders:
            result[nation] = orders
    return result
