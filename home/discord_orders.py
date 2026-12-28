"""The order panel in Discord (8 December 2026).

A player picks a unit, an order and a target from menus. Every choice comes
from the same checks as the game screen (``legal_options``, GoDip) and is
saved with ``save_order``, so the rules, deadlines and secrecy are the same.
The player is always the one who clicked: the country is looked up from the
linked account, never read from the button.

Button IDs carry short numbers instead of long region IDs, and a piece of the
phase key, so a panel from an earlier phase cannot change the new phase.
"""
from django.urls import reverse
from django.utils.translation import gettext

from . import discord_ui as ui
from .coast_names import location_label
from .gameplay import delete_order, order_sources, phase_action_nations, phase_key, readiness, save_order, set_ready
from .gameplay_models import PartyOrder
from .play_screen import legal_options, order_text, phase_label

KINDS = {"h": "hold", "m": "move", "s": "support", "v": "move_via_convoy", "c": "convoy", "o": "core",
         "r": "retreat", "d": "disband", "ba": "build", "bf": "build"}


def kind_label(code):
    return {"h": gettext("Hold"), "m": gettext("Flytt"), "s": gettext("Støtt"), "v": gettext("Flytt med konvoi"),
            "c": gettext("Konvoier en hær"), "o": gettext("Coring"), "r": gettext("Retrett"),
            "d": gettext("Fjern enheten"), "ba": gettext("Bygg hær"), "bf": gettext("Bygg flåte")}[code]


def places(party):
    """Every place on the locked map, in a fixed order (regions, then coasts)."""
    result = []
    for region in party.map_snapshot.get("regions", []):
        result.append(region["id"])
        result.extend(region["id"] + "/" + code for code in region.get("coasts", []))
    return result


def number(party, place):
    return places(party).index(place)


def place_at(party, value):
    try:
        index = int(value)
        return places(party)[index] if index >= 0 else None
    except (ValueError, IndexError):
        return None


def token(party):
    return phase_key(party)[:8]


def name(party, place):
    return location_label(party.map_snapshot, party.geometry_snapshot, place)


def nation_row(party, nation):
    return next((row for row in party.setup_snapshot.get("nations", []) if row["id"] == nation), {"id": nation, "name": nation})


def _orders(party, nation):
    rows = PartyOrder.objects.filter(party=party, phase_key=phase_key(party), nation=nation)
    return {row.province: row.order for row in rows}


def _unit_label(party, place, unit):
    kind = unit.get("type")
    word = gettext("Bygg") if kind == "build" else gettext("Flåte") if kind == "Fleet" else gettext("Hær")
    return f"{word} · {name(party, place)}"


def _text(party, order):
    units = dict(party.position_data.get("units", {}))
    if party.position_data.get("phase", {}).get("type") == "Retreat":
        units.update(party.position_data.get("dislodged", {}))
    return order_text(order, party.map_snapshot, party.geometry_snapshot, units)


def panel(game, party, nation, *, note="", mention=None, offset=0):
    """The main panel: the player's units and orders, ready, map."""
    phase = party.position_data.get("phase", {})
    country = nation_row(party, nation)
    title = f"{country.get('name', nation)} · {phase_label(phase)}"
    play = ui.button(gettext("Åpne spillet på nettsiden"), url=ui.site(reverse("party_play", args=[party.pk])))
    head = f"<@{mention}> " if mention else ""
    if party.status != "running":
        return ui.message(head + gettext("Partiet er ikke i gang."), embeds=[], components=[ui.row(play)], mention=mention)
    lines = []
    if note:
        lines += [note, ""]
    if party.phase_deadline:
        lines.append(gettext("**Frist:** %(time)s (%(left)s)") % {"time": ui.timestamp(party.phase_deadline, "F"),
                                                                    "left": ui.timestamp(party.phase_deadline, "R")})
    if phase.get("type") == "StartUnits":
        lines.append(gettext("Velg startenhetene dine på nettsiden."))
        return ui.message(head, embeds=[ui.embed(title, "\n".join(lines), colour_value=ui.colour(country.get("color")))],
                          components=[ui.row(play)], mention=mention)
    sources = order_sources(party, nation)
    acting = nation in phase_action_nations(party)
    saved = _orders(party, nation)
    if phase.get("type") == "Adjustment":
        units = sum(unit["nation"] == nation for unit in party.position_data.get("units", {}).values())
        centres = sum(owner == nation for owner in party.position_data.get("supply_centers", {}).values())
        if centres > units and sources:
            lines.append(gettext("Du kan bygge %(count)s enheter.") % {"count": centres - units})
        elif units > centres:
            lines.append(gettext("Du må fjerne %(count)s enheter.") % {"count": units - centres})
    lines.append("")
    shown = set()
    for place, unit in sources.items():
        base = place.split("/")[0]
        order = saved.get(base)
        if unit.get("type") == "build":
            if base in shown:
                continue
            shown.add(base)
            if order:
                lines.append("• " + _text(party, order))
            continue
        lines.append("• " + (_text(party, order) if order else
                             gettext("%(unit)s: ingen ordre ennå (holder)") % {"unit": _unit_label(party, place, unit)}))
    if not sources:
        lines.append(gettext("Du har ingen handlinger i denne fasen."))
    ready = nation in readiness(party)["ready_nations"]
    if acting:
        lines += ["", gettext("✅ Du har meldt deg klar.") if ready else gettext("Trykk «Jeg er klar» når ordrene er ferdige.")]
    components = []
    choices = []
    for place, unit in sources.items():
        base = place.split("/")[0]
        if unit.get("type") == "build" and "/" in place:
            continue
        order = saved.get(base)
        choices.append({"label": _unit_label(party, place, unit), "value": str(number(party, place)),
                        "description": _text(party, order) if order else gettext("Ingen ordre ennå")})
    if choices:
        components.append(ui.select(f"ea:u:{game.pk}:{token(party)}", ui.page(choices, offset, gettext("Flere …")),
                                    gettext("Velg en enhet for å gi ordre")))
    ready_button = (ui.button(gettext("Ikke klar likevel"), f"ea:r:{game.pk}:{token(party)}:0") if ready else
                    ui.button(gettext("Jeg er klar"), f"ea:r:{game.pk}:{token(party)}:1", style=ui.SUCCESS)) if acting else None
    components.append(ui.row(ready_button, ui.button(gettext("Kart med mine ordre"), f"ea:m:{game.pk}"),
                             ui.button(gettext("Oppdater"), f"ea:o:{game.pk}"), play))
    return ui.message(head, embeds=[ui.embed(title, "\n".join(lines).strip(), colour_value=ui.colour(country.get("color")))],
                      components=components, mention=mention)


def _kinds(party, nation, place, unit):
    phase = party.position_data.get("phase", {}).get("type")
    region = next((row for row in party.map_snapshot.get("regions", []) if row["id"] == place.split("/")[0]), {})
    if phase == "Retreat":
        return ["r", "d"]
    if phase == "Adjustment":
        if unit.get("type") != "build":
            return ["d"]
        return ["ba", "bf"] if region.get("terrain") == "coast" else ["ba"]
    kinds = ["h", "m", "s"]
    if unit.get("type") == "Army" and region.get("terrain") == "coast":
        kinds.append("v")
    if unit.get("type") == "Fleet" and region.get("terrain") == "sea":
        kinds.append("c")
    from .coring import coring_enabled
    if coring_enabled(party) and region.get("supply_center"):
        kinds.append("o")
    return kinds


def unit_panel(game, party, nation, place, *, note=""):
    unit = order_sources(party, nation).get(place)
    if unit is None:
        return panel(game, party, nation, note=gettext("Enheten kan ikke få ordre nå."))
    country = nation_row(party, nation)
    saved = _orders(party, nation).get(place.split("/")[0])
    lines = [note, ""] if note else []
    lines.append(gettext("**Nå:** %(order)s") % {"order": _text(party, saved) if saved else gettext("ingen ordre (holder)")})
    lines.append(gettext("Velg hva enheten skal gjøre."))
    index, phase = number(party, place), token(party)
    buttons = [ui.button(kind_label(code), f"ea:k:{game.pk}:{phase}:{index}:{code}", style=ui.PRIMARY)
               for code in _kinds(party, nation, place, unit)]
    extra = [ui.button(gettext("Tilbake"), f"ea:o:{game.pk}")]
    if saved:
        extra.insert(0, ui.button(gettext("Slett ordren"), f"ea:x:{game.pk}:{phase}:{index}", style=ui.DANGER))
    return ui.message("", embeds=[ui.embed(_unit_label(party, place, unit), "\n".join(lines),
                                           colour_value=ui.colour(country.get("color")))],
                      components=[ui.row(*buttons[:5]), ui.row(*buttons[5:]), ui.row(*extra)])


def _choice_panel(game, party, nation, place, text, custom_id, options, *, offset=0):
    country = nation_row(party, nation)
    unit = order_sources(party, nation).get(place, {})
    return ui.message("", embeds=[ui.embed(_unit_label(party, place, unit), text, colour_value=ui.colour(country.get("color")))],
                      components=[ui.select(custom_id, ui.page(options, offset, gettext("Flere …")), gettext("Velg")),
                                  ui.row(ui.button(gettext("Tilbake"), f"ea:o:{game.pk}"))])


def _save(game, party, user, nation, order, place):
    try:
        clean = save_order(party.pk, user, nation, order, phase_key(party))
    except (ValueError, PermissionError) as error:
        party.refresh_from_db()
        return unit_panel(game, party, nation, place, note="⚠️ " + str(error)) if place in order_sources(party, nation) \
            else panel(game, party, nation, note="⚠️ " + str(error))
    party.refresh_from_db()
    return panel(game, party, nation, note="✅ " + gettext("Lagret: %(order)s") % {"order": _text(party, clean)})


def _targets(party, places_list):
    return [{"label": name(party, place), "value": str(number(party, place))} for place in places_list]


def handle(game, party, user, nation, action, parts, values):
    """One click in a panel; returns the message body for the update."""
    if action == "o":
        return panel(game, party, nation)
    if not parts or parts[0] != token(party):
        return panel(game, party, nation, note=gettext("Fasen er endret. Her er de nye valgene."))
    parts = parts[1:]
    value = values[0] if values else ""
    if value.startswith("__page:"):
        offset = value.split(":", 1)[1]
        if action == "u":
            return panel(game, party, nation, offset=offset)
        # Paging inside a target menu: show the same menu from that offset.
        return _again(game, party, user, nation, action, parts, offset)
    if action == "r":
        set_ready(party.pk, user, nation, phase_key(party), ready=parts[:1] == ["1"])
        party.refresh_from_db()
        return panel(game, party, nation)
    if action == "u":
        place = place_at(party, value)
        return unit_panel(game, party, nation, place) if place else panel(game, party, nation)
    place = place_at(party, parts[0]) if parts else None
    if not place or place not in order_sources(party, nation):
        return panel(game, party, nation, note=gettext("Enheten kan ikke få ordre nå."))
    if action == "x":
        delete_order(party.pk, user, nation, place.split("/")[0], phase_key(party))
        party.refresh_from_db()
        return panel(game, party, nation, note=gettext("Ordren er slettet. Enheten holder hvis du ikke gir en ny."))
    if action == "k":
        return _kind(game, party, user, nation, place, parts[1] if len(parts) > 1 else "")
    if action == "t":
        target = place_at(party, value)
        code = parts[1] if len(parts) > 1 else ""
        kind = KINDS.get(code)
        if not target or not kind:
            return panel(game, party, nation)
        if kind == "build":
            return _save(game, party, user, nation, {"kind": "build", "from": target, "unit_type": "Fleet" if code == "bf" else "Army"}, place)
        return _save(game, party, user, nation, {"kind": kind, "from": place, "to": target}, place)
    if action == "su":
        helped = place_at(party, value)
        if not helped:
            return unit_panel(game, party, nation, place)
        options = legal_options(party, nation, place, "support", supported_from=helped)
        choices = ([{"label": gettext("Støtt at den holder"), "value": "hold"}] if options.get("can_hold") else [])
        choices += [{"label": gettext("Støtt flytting til %(place)s") % {"place": name(party, target)}, "value": str(number(party, target))}
                    for target in options["targets"]]
        if not choices:
            return unit_panel(game, party, nation, place, note=gettext("Denne enheten kan ikke støttes herfra."))
        return _choice_panel(game, party, nation, place, gettext("Hva skal enheten i %(place)s støttes til?") % {"place": name(party, helped)},
                             f"ea:st:{game.pk}:{token(party)}:{parts[0]}:{number(party, helped)}", choices)
    if action == "st":
        helped = place_at(party, parts[1]) if len(parts) > 1 else None
        if not helped:
            return unit_panel(game, party, nation, place)
        if value == "hold":
            return _save(game, party, user, nation, {"kind": "support_hold", "from": place, "target": helped}, place)
        target = place_at(party, value)
        return _save(game, party, user, nation, {"kind": "support_move", "from": place, "supported_from": helped, "to": target}, place)
    if action == "cu":
        army = place_at(party, value)
        if not army:
            return unit_panel(game, party, nation, place)
        options = legal_options(party, nation, place, "convoy", supported_from=army)
        if not options["targets"]:
            return unit_panel(game, party, nation, place, note=gettext("Hæren kan ikke konvoieres herfra."))
        return _choice_panel(game, party, nation, place, gettext("Hvor skal hæren fra %(place)s?") % {"place": name(party, army)},
                             f"ea:ct:{game.pk}:{token(party)}:{parts[0]}:{number(party, army)}", _targets(party, options["targets"]))
    if action == "ct":
        army, target = (place_at(party, parts[1]) if len(parts) > 1 else None), place_at(party, value)
        if not army or not target:
            return unit_panel(game, party, nation, place)
        return _save(game, party, user, nation, {"kind": "convoy", "from": place, "supported_from": army, "to": target}, place)
    return panel(game, party, nation)


def _again(game, party, user, nation, action, parts, offset):
    place = place_at(party, parts[0]) if parts else None
    if not place:
        return panel(game, party, nation)
    if action == "t":
        return _kind(game, party, user, nation, place, parts[1] if len(parts) > 1 else "", offset=offset)
    if action in {"su", "cu"}:
        return _kind(game, party, user, nation, place, "s" if action == "su" else "c", offset=offset)
    return unit_panel(game, party, nation, place)


def _kind(game, party, user, nation, place, code, *, offset=0):
    kind = KINDS.get(code)
    if not kind:
        return unit_panel(game, party, nation, place)
    if kind in {"hold", "disband", "core"}:
        return _save(game, party, user, nation, {"kind": kind, "from": place}, place)
    phase, index = token(party), number(party, place)
    if kind == "support":
        options = legal_options(party, nation, place, "support")
        units = party.position_data.get("units", {})
        choices = [{"label": f"{gettext('Flåte') if units.get(spot, {}).get('type') == 'Fleet' else gettext('Hær')} · {name(party, spot)}",
                    "value": str(number(party, spot))} for spot in options["units"]]
        if not choices:
            return unit_panel(game, party, nation, place, note=gettext("Ingen enheter kan støttes herfra."))
        return _choice_panel(game, party, nation, place, gettext("Hvilken enhet skal støttes? Du trenger ikke vite ordren dens."),
                             f"ea:su:{game.pk}:{phase}:{index}", choices, offset=offset)
    if kind == "convoy":
        options = legal_options(party, nation, place, "convoy")
        if not options["units"]:
            return unit_panel(game, party, nation, place, note=gettext("Ingen hærer kan konvoieres herfra."))
        return _choice_panel(game, party, nation, place, gettext("Hvilken hær skal konvoieres?"),
                             f"ea:cu:{game.pk}:{phase}:{index}", _targets(party, options["units"]), offset=offset)
    unit_type = {"ba": "Army", "bf": "Fleet"}.get(code, "")
    options = legal_options(party, nation, place, kind, unit_type=unit_type)
    targets = options["targets"]
    if not targets:
        return unit_panel(game, party, nation, place, note=gettext("Ingen lovlige mål for denne ordren nå."))
    if kind == "build" and len(targets) == 1:
        return _save(game, party, user, nation, {"kind": "build", "from": targets[0], "unit_type": unit_type}, place)
    question = gettext("Hvor skal enheten?") if kind != "build" else gettext("Hvilken kyst skal flåten bygges på?")
    return _choice_panel(game, party, nation, place, question, f"ea:t:{game.pk}:{phase}:{index}:{code}",
                         _targets(party, targets), offset=offset)
