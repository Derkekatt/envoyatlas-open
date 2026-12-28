"""Balance and colour checks for the nations in spec.json.

Uses build/graph.json (written by «build»): the real connections of the
finished map, in region codes. Distances are moves on that graph (armies and
fleets together); off-map areas are never crossed.
"""
import math
from collections import deque

# Neutral land and sea in the site's light and dark themes (home/static/home/theme.css).
THEME = {"land (light)": "#ece0bd", "sea (light)": "#a7d5ea", "land (dark)": "#4b4632", "sea (dark)": "#0d3d57"}
# Well separated colours that read well on both themes; «colours» suggests from these.
PALETTE = ["#d1495b", "#3a5fa8", "#2a9d8f", "#8e5bd6", "#f08a3c", "#57a773", "#e0559b", "#a0522d",
           "#22b6d6", "#c9a227", "#6b4f9c", "#1f7a4d", "#b5179e", "#e76f51", "#4361ee", "#7a8b99",
           "#9c2a2a", "#00a6a6", "#ff7f11", "#5c6b2f"]


def adjacency(graph):
    nodes = {code: set() for code, info in graph["regions"].items() if info["terrain"] != "blocked"}
    for table in (graph["army"], graph["fleet"]):
        for a, others in table.items():
            for b in others:
                a0, b0 = a.split("/")[0], b.split("/")[0]
                if a0 != b0 and a0 in nodes and b0 in nodes:
                    nodes[a0].add(b0)
                    nodes[b0].add(a0)
    return nodes


def distances(nodes, sources):
    seen = {code: 0 for code in sources if code in nodes}
    queue = deque(seen)
    while queue:
        code = queue.popleft()
        for other in nodes[code]:
            if other not in seen:
                seen[other] = seen[code] + 1
                queue.append(other)
    return seen


def report(spec, graph):
    """Lines of text and a list of warnings."""
    nodes = adjacency(graph)
    regions = graph["regions"]
    nations = spec["nations"]
    lines, warnings = [], []
    land = [code for code, info in regions.items() if info["terrain"] in ("land", "coast")]
    seas = [code for code, info in regions.items() if info["terrain"] == "sea"]
    neutral = list(spec["supply_centres"])
    homes = {nation["name"]: list(nation["homes"]) for nation in nations}
    total = len(neutral) + sum(len(codes) for codes in homes.values())
    lines.append(f"land regions {len(land)}, seas {len(seas)}, supply centres {total} "
                 f"(homes {total - len(neutral)}, neutral {len(neutral)}), win at {total // 2 + 1}")
    if not nations:
        lines.append("no nations yet")
        return lines, warnings
    lines.append(f"per nation: {len(land) / len(nations):.1f} land regions, {total / len(nations):.1f} SC "
                 f"(classic Diplomacy: 8.6 land regions and 4.9 SC per nation)")
    if not 5 <= len(land) / len(nations) <= 12:
        warnings.append(f"{len(land) / len(nations):.1f} land regions per nation: 6-10 is usual; "
                        f"consider {'fewer' if len(land) / len(nations) < 5 else 'more'} nations")
    dist = {name: distances(nodes, codes) for name, codes in homes.items()}
    share = {name: 0.0 for name in homes}
    owned = {name: [] for name in homes}
    for code in neutral:
        best = min(d.get(code, 99) for d in dist.values())
        nearest = [name for name in homes if dist[name].get(code, 99) == best]
        for name in nearest:
            share[name] += 1 / len(nearest)
            owned[name].append(f"{code}{'' if len(nearest) == 1 else '/' + str(len(nearest))}:{best}")
    lines.append("nation          homes  A/F   neutral share  neutral SC ≤2 moves  nearest rivals (moves)")
    for nation in nations:
        name = nation["name"]
        units = [unit for unit in nation["homes"].values() if unit] + [unit for unit in nation["units"].values() if unit]
        armies = sum(1 for unit in units if unit == "A")
        near = sorted((min(dist[name].get(h, 99) for h in homes[other]), other) for other in homes if other != name)
        reach = sum(1 for code in neutral if dist[name].get(code, 99) <= 2)
        lines.append(f"{name[:15]:<15} {len(homes[name]):>5}  {armies}/{len(units) - armies}   {share[name]:>13.1f}  "
                     f"{reach:>19}  " + ", ".join(f"{other} {d}" for d, other in near[:3]))
        if reach == 0 and neutral:
            warnings.append(f"{name} has no neutral SC within 2 moves: it cannot grow in the first year")
        for other, other_homes in homes.items():
            touching = [code for code in homes[name] if any(code in nodes.get(h, ()) for h in other_homes)]
            if other != name and touching and name < other:
                warnings.append(f"{name} and {other} have neighbouring home centres ({', '.join(touching)}): "
                                f"they meet on the first move (fine for rivals, unfair if it is only them)")
    lines.append("neutral SCs nearest each nation (CODE:moves, /2 = shared by two):")
    for name in homes:
        lines.append(f"  {name}: {' '.join(sorted(owned[name], key=lambda item: (int(item.rsplit(':', 1)[1]), item))) or '-'}")
    values = [value for value in share.values()]
    if neutral and max(values) > 1.7 * max(min(values), 0.5):
        low = min(share, key=share.get)
        high = max(share, key=share.get)
        warnings.append(f"neutral SCs are uneven: {high} {share[high]:.1f} vs {low} {share[low]:.1f}; move or add "
                        f"neutral centres near {low}")
    far = []
    sc_codes = set(neutral) | {code for codes in homes.values() for code in codes}
    to_sc = distances(nodes, sc_codes)
    for code in land:
        if to_sc.get(code, 99) >= 3:
            far.append(code)
    if far:
        lines.append(f"land regions 3+ moves from any SC (candidates for a neutral SC): {', '.join(sorted(far))}")
    for code in neutral + [c for codes in homes.values() for c in codes]:
        if code not in nodes:
            warnings.append(f"{code} is not a playable region")
    return lines, warnings


def _lab(colour):
    rgb = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    rgb = [((c + 0.055) / 1.055) ** 2.4 if c > 0.04045 else c / 12.92 for c in rgb]
    x = (rgb[0] * 0.4124 + rgb[1] * 0.3576 + rgb[2] * 0.1805) / 0.95047
    y = rgb[0] * 0.2126 + rgb[1] * 0.7152 + rgb[2] * 0.0722
    z = (rgb[0] * 0.0193 + rgb[1] * 0.1192 + rgb[2] * 0.9505) / 1.08883

    def f(t):
        return t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116

    fx, fy, fz = f(x), f(y), f(z)
    return 116 * fy - 16, 500 * (fx - fy), 200 * (fy - fz)


def difference(a, b):
    return math.dist(_lab(a), _lab(b))


MANY_NATIONS = 20  # above this, only nations that meet early need colours apart (no palette has 100 distinct ones)
MEET_MOVES = 3


def colour_report(spec, graph=None):
    lines, warnings = [], []
    nations = spec["nations"]
    meets = None
    if graph and len(nations) > MANY_NATIONS:
        nodes = adjacency(graph)
        meets = {}
        for nation in nations:
            reach = distances(nodes, [code.split("/")[0] for code in nation["homes"]])
            meets[nation["name"]] = {other["name"] for other in nations if other is not nation
                                     and min((reach.get(code.split("/")[0], 99) for code in other["homes"]), default=99) <= MEET_MOVES}
        lines.append(f"{len(nations)} nations: colours are compared with nations whose homes are at most {MEET_MOVES} moves away")
    for index, nation in enumerate(nations):
        closest = sorted((difference(nation["color"], other["color"]), other["name"]) for other in nations
                         if other is not nation and (meets is None or other["name"] in meets[nation["name"]]))
        theme = sorted((difference(nation["color"], value), label) for label, value in THEME.items())
        lines.append(f"{nation['name'][:15]:<15} {nation['color']}  nearest {'nation' if meets is None else 'nearby nation'} "
                     f"{closest[0][1] if closest else '-'} {closest[0][0] if closest else 0:.0f}, "
                     f"nearest map colour {theme[0][1]} {theme[0][0]:.0f}")
        if closest and closest[0][0] < 20 and nation["name"] < closest[0][1]:
            warnings.append(f"{nation['name']} and {closest[0][1]} look alike (difference {closest[0][0]:.0f}, want 20+)")
        if theme[0][0] < 18:
            warnings.append(f"{nation['name']} is close to the neutral {theme[0][1]} (difference {theme[0][0]:.0f}, want 18+)")
    used = [nation["color"] for nation in nations]
    free = [colour for colour in PALETTE if all(difference(colour, other) >= 20 for other in used)]
    lines.append("unused palette colours that stand apart: " + (" ".join(free[:8]) or "-"))
    return lines, warnings
