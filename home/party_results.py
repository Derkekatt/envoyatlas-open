"""How a game's result and map read to people.

``Party.result["winners"]`` stores the winning countries' IDs, the values the
rules engine uses. Pages must never show those IDs: a participant reads the
winning players' names with their countries, for example «Kari (Frankrike)».
A spectator view passes ``identities=False`` and reads only the countries,
because the players behind them are not public there. In an anonymous game
``public_profile`` already gives every viewer the country instead of a name.
"""
from copy import deepcopy

from django.utils.dateparse import parse_datetime
from django.utils.translation import gettext, ngettext


def winner_labels(party, *, identities=True):
    from .profiles import public_profile
    countries = {row["id"]: row.get("name") or gettext('Ukjent land') for row in (party.setup_snapshot or {}).get("nations", [])}
    winners = list((party.result or {}).get("winners", []))
    seats = {}
    if identities and winners and not party.is_test:
        seats = {row.nation: row for row in party.participants.filter(nation__in=winners).select_related("user__public_profile")}
    labels = []
    for nation in winners:
        country = countries.get(nation, gettext('Ukjent land'))
        seat = seats.get(nation)
        player = public_profile(seat.user, party=party, nation=nation)["display_name"] if seat else ""
        labels.append(gettext('%(player)s (%(country)s)') % {"player": player, "country": country}
                      if player and player != country else country)
    return labels


def result_summary(labels):
    if not labels:
        return gettext('Avsluttet uten vinner.')
    return ngettext('Vinner: %(names)s.', 'Vinnere: %(names)s.', len(labels)) % {"names": ", ".join(labels)}


def finished_at(party):
    value = (party.result or {}).get("finished_at")
    return parse_datetime(value) if isinstance(value, str) else None


def result_context(party):
    """Template values for the «game has finished» box (lobby and game page)."""
    if party.status != "finished":
        return {}
    labels = winner_labels(party)
    return {"winner_labels": labels, "result_summary": result_summary(labels), "result_finished_at": finished_at(party)}


def game_map_data(party):
    """What a map preview draws: the locked start positions until the game
    starts, then the position after the last processed phase. For a finished
    game that is the map as it looked when the game ended."""
    data = deepcopy(party.setup_snapshot or {})
    from .fog import fog_active
    # Fog of war: the position stays hidden until the game has ended.
    if party.status in {"running", "finished"} and not fog_active(party):
        data["territories"] = deepcopy(party.territories)
        data["supply_centers"] = deepcopy((party.position_data or {}).get("supply_centers", {}))
        data["units"] = [dict(unit, region=location) for location, unit in (party.position_data or {}).get("units", {}).items()]
    return data
