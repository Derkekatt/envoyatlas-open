"""Fog of war: the part of the board one country can see (optional rule).

Two variants are chosen when the party is created and locked at the start:

* ``territory``: the land and coast regions the country controls and every
  region bordering them, plus its own units and the regions around them;
* ``units``: only the regions with the country's own units and the regions
  bordering those units.

In both, a country always sees its own units and supply centres, so orders
and builds work as usual. Everything is filtered on the server: hidden units,
owners, orders and outcomes never reach the browser, a Discord picture or a
public spectator. The number of supply centres per country stays public. The
fog lifts for everyone when the party ends.
"""
from copy import deepcopy

MODES = ("territory", "units")
LAND = {"land", "coast"}


def fog_mode(rules):
    """The chosen variant, or None. Accepts a rules dict or a party."""
    if not isinstance(rules, dict):
        rules = getattr(rules, "rules", None) or {}
    fog = rules.get("fog")
    mode = fog.get("mode") if isinstance(fog, dict) else None
    return mode if mode in MODES else None


def fog_active(party):
    """Fog applies while the game is played; a finished game is revealed."""
    return party.status == "running" and fog_mode(party.rules) is not None


def _base(location):
    return str(location).split("/")[0]


def neighbours(board):
    links = {}
    for edge in board.get("connections", []):
        first, second = _base(edge.get("from", "")), _base(edge.get("to", ""))
        if first and second and first != second:
            links.setdefault(first, set()).add(second)
            links.setdefault(second, set()).add(first)
    return links


def visible_regions(board, position, territories, nation, mode):
    """Base region IDs ``nation`` sees in ``position``; empty without a country."""
    if not nation or mode not in MODES:
        return set()
    position = position or {}
    regions = {region["id"]: region for region in board.get("regions", [])}
    seen = {_base(location) for field in ("units", "dislodged")
            for location, unit in (position.get(field) or {}).items() if unit.get("nation") == nation}
    if mode == "territory":
        seen |= {place for place, owner in (territories or {}).items()
                 if owner == nation and regions.get(place, {}).get("terrain") in LAND}
    links = neighbours(board)
    visible = set(seen)
    for place in seen:
        visible |= links.get(place, set())
    # Your own centres are always in view, so builds can be chosen.
    visible |= {place for place, owner in (position.get("supply_centers") or {}).items() if owner == nation}
    return visible & set(regions)


def fog_position(position, visible):
    """A copy of ``position`` with everything outside ``visible`` removed."""
    result = deepcopy(position or {})
    keep = lambda location: _base(location) in visible
    for field in ("units", "dislodged", "supply_centers", "territories", "bounces", "resolutions"):
        if isinstance(result.get(field), dict):
            result[field] = {key: value for key, value in result[field].items() if keep(key)}
    if isinstance(result.get("dislodgers"), dict):
        result["dislodgers"] = {source: target for source, target in result["dislodgers"].items()
                                if keep(source) and keep(target)}
    if isinstance(result.get("coring"), dict):
        result["coring"] = fog_coring(result["coring"], visible, None)
    return result


def fog_territories(territories, visible):
    return {place: owner for place, owner in (territories or {}).items() if place in visible}


def fog_coring(state, visible, nation):
    """Coring news only for visible centres and the viewer's own country."""
    state = deepcopy(state or {})
    if isinstance(state.get("progress"), dict):
        state["progress"] = {place: entry for place, entry in state["progress"].items()
                             if place in visible or isinstance(entry, dict) and nation and entry.get("nation") == nation}
    for field in ("completed", "revoked"):
        if isinstance(state.get(field), dict):
            state[field] = {owner: (list(places) if nation and owner == nation else
                                    [place for place in places if place in visible])
                            for owner, places in state[field].items() if isinstance(places, list)}
    if isinstance(state.get("last_results"), list):
        state["last_results"] = [entry for entry in state["last_results"] if isinstance(entry, dict) and
                                 (entry.get("region") in visible or nation and entry.get("nation") == nation)]
    return state


def order_visible(order, before_visible, after_visible):
    """A finished order is shown when its unit was in view, or it moved into view."""
    if _base(order.get("from", "")) in before_visible:
        return True
    return order.get("kind") in {"move", "move_via_convoy", "retreat"} and _base(order.get("to", "")) in after_visible
