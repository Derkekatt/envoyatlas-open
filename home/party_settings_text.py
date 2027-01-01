"""«Kopier innstillinger»: the main settings of a party as a short text.

Anyone who may read a party's rules (the lobby, or the admission page before
joining) can copy it, for example to show others what kind of game it is.
It holds only what the rules page already shows: no player names, no
password and nothing of the game state, and no map name where a password
game still hides the map (16 December 2026).
"""
from django.conf import settings
from django.urls import reverse
from django.utils.text import capfirst
from django.utils.translation import gettext, ngettext


def settings_text(party, rules=None, *, show_map=True):
    from .party_rules import (START_LABELS, START_TRIGGERS, chat_info, fog_info, party_rules, press_info,
                              ruleset_info, shared_homes_text, start_triggers, victory_short)
    from .party_timing import duration_labels
    from .substitutes import substitutes_info
    rules = rules or party_rules(party)
    press = press_info(rules)
    chat = press["label"]
    if press["key"] != "none":
        chat += " · " + (gettext('anonym') if chat_info(rules)["key"] == "anonymous" else gettext('med navn'))
    durations = duration_labels(party)
    nations = len(party.setup_snapshot.get("nations", []))
    triggers = start_triggers(party)
    ways = " / ".join(str(START_LABELS[trigger]) for trigger in START_TRIGGERS if trigger in triggers)
    lines = [
        gettext('«%(name)s» på EnvoyAtlas') % {"name": party.name},
        (gettext('Kart: %(map)s · %(setup)s · spillbare land: %(count)s')
         % {"map": party.map_name, "setup": party.setup_name, "count": nations}) if show_map else
        gettext('Spillbare land: %(count)s') % {"count": nations},
        gettext('Chat: %(chat)s') % {"chat": chat},
        gettext('Byggeregler: %(rule)s') % {"rule": ruleset_info(rules)["label"]},
        gettext('Tåke i krigen: %(fog)s') % {"fog": fog_info(rules)["label"]},
        gettext('Innbyttere: %(substitutes)s') % {"substitutes": substitutes_info(rules)["label"]},
        gettext('Seier: %(victory)s') % {"victory": capfirst(victory_short(rules))},
        gettext('Tid per fase: %(movement)s til ordre, %(retreat)s til retrett, %(build)s til bygging')
        % {"movement": durations["movement"], "retreat": durations["retreat"], "build": durations["build"]},
        gettext('Start: %(ways)s') % {"ways": capfirst(ways)},
        gettext('Adgang: %(access)s · %(assignment)s') % {
            "access": gettext('passordbeskyttet') if party.access == "password" else gettext('åpent'),
            "assignment": gettext('land fordeles tilfeldig') if party.assignment == "random" else gettext('du velger land')},
    ]
    shared = shared_homes_text(party, rules) if show_map else ""
    if shared:
        lines.append(gettext('Delte hjemmesentre: %(homes)s') % {"homes": shared})
    from .computer_seats import computer_info
    computer = computer_info(party, show_names=show_map)
    if computer["key"] == "on":
        lines.append(gettext('Datamaskinen: %(computer)s') % {"computer": computer["label"]} + " · " + computer["level"])
    if rules.get("game_master", {}).get("enabled"):
        lines.append(gettext('Har spilleder'))
    from .battles import battles_info
    if battles_info(rules)["on"]:
        lines.append(battles_info(rules)["label"])
    minimum = rules.get("commitment", {}).get("minimum")
    if minimum:
        lines.append(gettext('Krever minst %(minimum)s i engasjement') % {"minimum": minimum})
    if party.status == "waiting":
        free = max(0, nations - party.participants.count())
        lines.append(ngettext('%(free)s av %(count)s plass ledig', '%(free)s av %(count)s plasser ledige', nations)
                     % {"free": free, "count": nations})
    lines.append(settings.ACCOUNT_SITE_URL.rstrip("/") + reverse("party_lobby", kwargs={"party_id": party.pk}))
    return "\n".join(str(line) for line in lines)
