"""Public rankings use centre ownership, never occupation or secret orders.

Occupation is reported separately as *pending*: under the official rules a
centre only changes owner when a unit still stands in it at the end of autumn
(after retreats). Pending counts use the public position, never orders.
"""
from collections import Counter

from django.utils.translation import gettext, gettext_lazy
from .display_time import display_phase

PENDING_PHASES = {"Movement", "Retreat"}
from .party_rules import party_rules, victory_description


def leaderboard_data(party, nation=None, record=None, stage="after"):
    historical = record is not None
    if historical:
        position = record.after if stage == "after" else record.before
        owners = position.get("supply_centers", {})
        units = position.get("units", {})
    elif party.status == "waiting":
        position = {}
        owners = party.setup_snapshot.get("supply_centers", {})
        units = {unit["region"]: unit for unit in party.setup_snapshot.get("units", [])}
    else:
        position = party.position_data
        owners = party.position_data.get("supply_centers", {})
        units = party.position_data.get("units", {})
    centers = {region["id"] for region in party.map_snapshot.get("regions", [])
               if region.get("supply_center") and region.get("terrain") != "blocked"}
    occupied = {}
    if (position or {}).get("phase", {}).get("type") in PENDING_PHASES:
        for location, unit in units.items():
            place = location.split("/")[0]
            if place in centers and unit.get("nation") and owners.get(place) != unit["nation"]:
                occupied[place] = unit["nation"]
    from .fog import fog_active
    if fog_active(party):
        # Fog of war: occupation is only reported where the viewer's own
        # country is involved. SC counts after autumn stay public.
        occupied = {place: occupier for place, occupier in occupied.items()
                    if nation and nation in {occupier, owners.get(place)}}
    pending_gain = Counter(occupied.values())
    pending_loss = Counter(owners.get(place) for place in occupied)
    surrendered = set()
    seats = list(party.participants.all())
    if party.is_test:
        seats += list(party.test_seats.all())
    for seat in seats:
        if seat.surrendered_at and (not historical or seat.surrendered_at <= record.processed_at):
            surrendered.add(seat.nation)
    from .computer_seats import computer_nations
    computers = computer_nations(party)
    rows = []
    for country in party.setup_snapshot.get("nations", []):
        key = country["id"]
        count = sum(place in centers and owner == key for place, owner in owners.items())
        has_units = any(unit.get("nation") == key for unit in
                        [*units.values(), *position.get("dislodged", {}).values()])
        status = gettext('Overgitt') if key in surrendered else gettext('Eliminert') if not count and not has_units and party.status != "waiting" else gettext('Aktiv')
        if key in computers:
            status = gettext('Datamaskinen') + (" · " + status if status == gettext('Eliminert') else "")
        rows.append({"nation": key, "name": country["name"], "color": country["color"], "sc": count,
                     "is_own": key == nation, "status": status,
                     "pending_gain": pending_gain[key], "pending_loss": pending_loss[key]})
    rows.sort(key=lambda row: (-row["sc"], row["name"].casefold(), row["nation"]))
    rank, previous = 0, None
    for index, row in enumerate(rows, 1):
        if row["sc"] != previous:
            rank = index
        row["rank"] = rank
        previous = row["sc"]
    from .play_screen import phase_label
    phase = record.before.get("phase", {}) if historical else party.position_data.get("phase", {})
    label = phase_label(display_phase(party, phase))
    if historical:
        label = gettext("Historikk: %(phase)s") % {"phase": label} + (gettext(' – etter behandling') if stage == "after" else gettext(' – før behandling'))
    return {"rows": rows, "historical": historical, "label": label, "occupied_centres": len(occupied),
            "sc_target": party_rules(party)["victory"].get("sc"), "victory_rules": victory_description(party)}
