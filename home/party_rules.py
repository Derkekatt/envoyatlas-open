"""Party-specific start rules and victory, independent of reusable templates."""
from django.utils.translation import gettext, gettext_lazy, ngettext
from collections import Counter
from copy import deepcopy
from datetime import timedelta

from django.utils import timezone

from .setup_service import home_nations, homes_by_nation


def inherited_start_configuration(board, setup):
    """Read fixed start places from the reusable setup; never edit that setup.

    Explicit units define its start locations and count. Setups prepared for
    player-selected unit types can leave units empty and use their owned home
    centers instead. A named fleet coast still occupies its base province.
    """
    settings, homes = {}, homes_by_nation(setup)
    for nation in setup.get("nations", []):
        nation_id = nation["id"]
        units = [unit for unit in setup.get("units", []) if unit.get("nation") == nation_id]
        if units:
            allowed = sorted(unit["region"].split("/")[0] for unit in units)
        else:
            allowed = sorted(region for region in homes[nation_id] if setup.get("supply_centers", {}).get(region) == nation_id)
        settings[nation_id] = {"count": len(allowed), "allowed": allowed}
    return settings


def default_rules(board, setup):
    centers = sum(bool(region.get("supply_center")) for region in board.get("regions", []))
    settings = inherited_start_configuration(board, setup)
    return {"start_units": {"mode": "setup", "hours": 48, "nations": settings},
            # «Overgivelse» is on for new parties (16 December 2026); parties
            # saved before that keep their own stored choice.
            "victory": {"sc": centers // 2 + 1 if centers else None,
                        "territories": None, "full": False, "movement_limit": None, "surrender": True},
            "phase": {"early_finish": False},
            # Off by default: see home/inactivity.py.
            "inactivity": {"surrender_after": None},
            # The organiser leads without playing (home/game_master.py).
            "game_master": {"enabled": False},
            # The game master says who wins the battles (home/battles.py).
            "battles": {"enabled": False},
            # A minimum commitment score to join (home/commitment.py).
            "commitment": {"minimum": None},
            "variants": {"coring": False},
            # The chat shows countries instead of names, and «press» says who
            # may write to whom (home/chat_service.py, PRESS_MODES below).
            "chat": {"anonymous": False, "press": "full"},
            # May the organiser start the party by hand? Automatic starts are
            # Party.start_mode ("full", "at" or "full+at"); see start_triggers.
            "start": {"organizer": True},
            # Fog of war: "territory", "units" or None (home/fog.py).
            "fog": {"mode": None},
            # Who may take over a country its player left (home/substitutes.py).
            # New parties allow it; party_rules makes older parties "off".
            "substitutes": {"mode": "open"},
            # The computer in seats nobody took (home/computer_seats.py). Off
            # unless the organiser asks for it; "nations" is added at the start.
            "computer": {"enabled": False, "level": "normal"},
            "auto": {"minimum": 2, "unfilled": "wait"}}


def party_rules(party):
    # Of the map, only the number of centres is used, and only when no victory
    # threshold is stored. The map can be megabytes, and the game worker asks
    # for the rules of every waiting party every ten seconds.
    victory = party.rules.get("victory")
    settled = not party.rules or isinstance(victory, dict) and "sc" in victory
    defaults = default_rules({} if settled else party.map_snapshot, party.setup_snapshot)
    for section, value in party.rules.items():
        if section in defaults and isinstance(value, dict):
            defaults[section].update(deepcopy(value))
    if isinstance(party.rules.get("timers"), dict):
        defaults["timers"] = deepcopy(party.rules["timers"])
    if getattr(party, "status", None) == "waiting":
        defaults["start_units"]["nations"] = inherited_start_configuration({}, party.setup_snapshot)
    # Preserve the old majority threshold on parties created before rule selection.
    if not party.rules:
        defaults["victory"]["sc"] = party.victory_sc
        defaults["victory"]["surrender"] = False
    # Parties saved before substitutes existed (21 December 2026) never told
    # their players that the chat follows the country: no substitutes there.
    if not isinstance(party.rules.get("substitutes"), dict):
        defaults["substitutes"] = {"mode": "off"}
    return defaults


def validate_rules(rules, board, setup):
    regions = {r["id"]: r for r in board.get("regions", [])}
    land = {key for key, value in regions.items() if value["terrain"] in {"land", "coast"}}
    centers = {key for key, value in regions.items() if value.get("supply_center")}
    nations = {nation["id"] for nation in setup.get("nations", [])}
    variants = rules.get("variants", {})
    if not isinstance(variants, dict) or type(variants.get("coring", False)) is not bool:
        raise ValueError(gettext('Coring må være slått av eller på.'))
    if type(variants.get("imperial", False)) is not bool or (variants.get("imperial") and not variants.get("coring")):
        raise ValueError(gettext('Imperial Diplomacy-reglene krever at coring er slått på.'))
    if type(variants.get("build_anywhere", False)) is not bool or (variants.get("build_anywhere") and variants.get("coring")):
        raise ValueError(gettext('«Bygg hvor som helst» kan ikke kombineres med coring eller Imperial Diplomacy.'))
    chat = rules.get("chat", {})
    if not isinstance(chat, dict) or type(chat.get("anonymous", False)) is not bool:
        raise ValueError(gettext('Anonym chat må være slått av eller på.'))
    if chat.get("press", "full") not in PRESS_MODES:
        raise ValueError(gettext('Velg hvordan spillerne kan sende meldinger: full, privat, offentlig eller ingen chat.'))
    start = rules.get("start", {})
    if not isinstance(start, dict) or type(start.get("organizer", True)) is not bool:
        raise ValueError(gettext('Velg om arrangøren kan starte partiet selv.'))
    from .fog import MODES
    fog = rules.get("fog", {})
    if not isinstance(fog, dict) or fog.get("mode") not in (None, *MODES):
        raise ValueError(gettext('Velg en gyldig variant av tåke i krigen.'))
    from .substitutes import MODES as SUBSTITUTE_MODES
    substitutes = rules.get("substitutes", {})
    if not isinstance(substitutes, dict) or substitutes.get("mode", "off") not in SUBSTITUTE_MODES:
        raise ValueError(gettext('Velg om andre kan ta over et land som spilleren har forlatt.'))
    from .computer_seats import validate_rule
    validate_rule(rules, nations)
    if not isinstance(rules.get("phase", {}).get("early_finish", False), bool):
        raise ValueError(gettext('Tidlig faseavslutning må være slått av eller på.'))
    inactivity = rules.get("inactivity", {})
    limit = inactivity.get("surrender_after") if isinstance(inactivity, dict) else False
    if limit is not None and (isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20):
        raise ValueError(gettext('Automatisk overgivelse må være av, eller gjelde etter 1–20 bevegelsesrunder uten ordre.'))
    game_master = rules.get("game_master", {})
    if not isinstance(game_master, dict) or type(game_master.get("enabled", False)) is not bool:
        raise ValueError(gettext('Spilleder må være slått av eller på.'))
    from .battles import validate_rule as validate_battles
    validate_battles(rules)
    commitment = rules.get("commitment", {})
    minimum = commitment.get("minimum") if isinstance(commitment, dict) else False
    if minimum is not None and (isinstance(minimum, bool) or not isinstance(minimum, int) or not 1 <= minimum <= 100):
        raise ValueError(gettext('Kravet til engasjement må være av, eller mellom 1 og 100.'))
    victory = rules["victory"]
    if not any(value for value in victory.values()):
        raise ValueError(gettext('Velg minst ett seierskrav. Flere valg betyr at ett av dem er nok.'))
    for field, limit, label in (("sc", len(centers), "SC"), ("territories", len(land), gettext("territorier"))):
        value = victory.get(field)
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= limit):
            raise ValueError((gettext('Seierskravet for %(label)s må være mellom 1 og %(limit)s på dette kartet.') % {'label': label, 'limit': limit}))
    if victory.get("movement_limit") is not None and not 1 <= victory["movement_limit"] <= 10000:
        raise ValueError(gettext('Bevegelsesgrensen må være mellom 1 og 10 000 fullførte bevegelsesfaser.'))
    minimum = rules["auto"].get("minimum", 2)
    if not 2 <= minimum <= len(nations):
        raise ValueError((gettext('Minste deltakerantall må være mellom 2 og %(value1)s.') % {'value1': len(nations)}))
    start = rules["start_units"]
    # Party settings cannot redefine the reusable setup's places or counts.
    # This also ignores stale fields posted from an older settings page.
    start["nations"] = inherited_start_configuration(board, setup)
    if start.get("mode") != "players":
        return rules
    occupied = set()
    for nation_data in setup.get("nations", []):
        nation = nation_data["id"]
        label = nation_data.get("name", nation)
        item = start["nations"][nation]
        allowed = item.get("allowed", [])
        count = item.get("count", 0)
        owned = sum(owner == nation for owner in setup.get("supply_centers", {}).values())
        if len(allowed) != len(set(allowed)) or not set(allowed).issubset(land):
            raise ValueError((gettext('%(label)s: startoppsettet må angi forskjellige land-/kystregioner som startsteder. En forhåndsplassert sjøflåte krever at partiet bruker enhetene fra startoppsettet.') % {'label': label}))
        if not count:
            raise ValueError((gettext('%(label)s mangler startsteder i startoppsettet. Plasser startenheter der, eller tildel landet minst ett hjemmesenter som landet også eier ved start.') % {'label': label}))
        if count > owned:
            raise ValueError((gettext('%(label)s har %(count)s startenheter i startoppsettet, men bare %(owned)s eide SC. Tilpass startoppsettet før spillerne velger enhetstype.') % {'label': label, 'count': count, 'owned': owned}))
        if set(allowed) & occupied:
            raise ValueError((gettext('%(label)s: en startregion brukes også av et annet land. Rett dette i startoppsettet.') % {'label': label}))
        occupied.update(allowed)
    return rules


def validate_start_selection(party, nation, units):
    from .setup_service import validate_setup
    rules = party_rules(party)["start_units"]
    config = rules["nations"].get(nation)
    if not config or not isinstance(units, list) or len(units) != config["count"]:
        raise ValueError((gettext('Velg nøyaktig %(value1)s startenheter for landet.') % {'value1': config['count'] if config else 0}))
    candidate = deepcopy(party.setup_snapshot)
    candidate["units"] = []
    for unit in units:
        if not isinstance(unit, dict) or unit.get("nation", nation) != nation:
            raise ValueError(gettext('Du kan bare velge startenheter for landet du styrer.'))
        location = unit.get("region", "")
        if location.split("/")[0] not in config["allowed"]:
            raise ValueError(gettext('Enheten må plasseres på et av landets tillatte startsteder.'))
        if unit.get("type") == "Fleet" and next((r["terrain"] for r in party.map_snapshot["regions"] if r["id"] == location.split("/")[0]), "land") != "coast":
            raise ValueError(gettext('En startflåte må plasseres på en gyldig kyst, ikke i sjø eller innland.'))
        candidate["units"].append({"region": location, "nation": nation, "type": unit.get("type")})
    normalized = validate_setup(candidate, party.map_snapshot)
    return normalized["units"]


def deterministic_units(party, nation):
    item = party_rules(party)["start_units"]["nations"][nation]
    return [{"nation": nation, "region": region, "type": "Army"}
            for region in sorted(item["allowed"])[:item["count"]]]


def resolve_start_units(party, *, now=None):
    """Called under the phase processor's party lock; one transition only."""
    if party.status != "running" or party.position_data.get("phase", {}).get("type") != "StartUnits":
        raise ValueError(gettext('Partiet er ikke i fasen for valg av startenheter.'))
    now = now or timezone.now()
    units, defaults = [], []
    for nation in party.setup_rules["nations"]:
        selected = party.start_selections.get(nation)
        if selected is None:
            selected = deterministic_units(party, nation)
            defaults.append(nation)
        units.extend(validate_start_selection(party, nation, selected))
    from .engine_runtime import initialize_position
    actual = deepcopy(party.setup_rules)
    actual["units"] = units
    position = initialize_position(party.map_snapshot, actual)
    party.setup_rules = actual
    party.setup_snapshot = deepcopy(party.setup_snapshot)
    party.setup_snapshot["units"] = deepcopy(units)
    party.position_data = position
    from .party_timing import phase_duration
    party.phase_deadline = now + phase_duration(party, "Movement")
    log_event(party, "start_units_resolved", now, default_nations=defaults)
    party.save(update_fields=["setup_rules", "setup_snapshot", "position_data", "phase_deadline", "result", "updated_at"])
    return party


def log_event(party, event, now=None, **details):
    party.result = deepcopy(party.result)
    party.result.setdefault("events", []).append({"event": event, "at": (now or timezone.now()).isoformat(), **details})


def _finish(party, winners, condition, now):
    party.status = "finished"
    party.phase_deadline = None
    party.result = {**party.result, "winners": sorted(winners), "condition": condition,
                    "finished_at": now.isoformat(), "movement_count": party.movement_count}
    from .chat_service import update_chat_lifecycle
    update_chat_lifecycle(party, now=now)
    return True


def _on_the_board(party):
    """Countries with a unit or a supply centre left."""
    position = party.position_data
    return {unit["nation"] for key in ("units", "dislodged") for unit in position.get(key, {}).values()} | set(position.get("supply_centers", {}).values())


def evaluate_victory(party, *, check_sc=False, check_territories=False, check_limit=False, check_surrender=False, now=None):
    if party.status != "running":
        return party.status == "finished"
    now = now or timezone.now()
    rules = party_rules(party)["victory"]
    nations = set(party.setup_rules.get("nations", []))
    surrendered = set(party.participants.filter(surrendered_at__isnull=False).values_list("nation", flat=True))
    if party.is_test:
        surrendered.update(party.test_seats.filter(surrendered_at__isnull=False).values_list("nation", flat=True))
    active = nations - surrendered
    sc = Counter(party.position_data.get("supply_centers", {}).values())
    land = {r["id"] for r in party.map_snapshot["regions"] if r["terrain"] in {"land", "coast"}}
    ownership = Counter(owner for place, owner in party.territories.items() if place in land)
    centers = {r["id"] for r in party.map_snapshot["regions"] if r.get("supply_center")}
    # The computer (home/computer_seats.py) can win, but it is nobody's opponent
    # when everyone else has surrendered, and it never plays on alone.
    from .computer_seats import computer_nations
    computers = computer_nations(party)
    people = active - computers
    alone = bool(computers) and not people & _on_the_board(party)
    winners, conditions = set(), []
    if check_sc and rules.get("sc"):
        qualified = {n for n in active if sc[n] >= rules["sc"]}
        if qualified:
            winners.update(qualified)
            conditions.append("sc")
    if check_territories and rules.get("territories"):
        qualified = {n for n in active if ownership[n] >= rules["territories"]}
        if qualified:
            winners.update(qualified)
            conditions.append("territories")
    if check_sc and check_territories and rules.get("full"):
        qualified = {n for n in active if all(party.territories.get(r) == n for r in land)
                     and all(party.position_data.get("supply_centers", {}).get(r) == n for r in centers)}
        if qualified:
            winners.update(qualified)
            conditions.append("full")
    if check_limit and rules.get("movement_limit") and party.movement_count >= rules["movement_limit"]:
        if active:
            top = max(sc[n] for n in active)
            winners.update(n for n in active if sc[n] == top)
        conditions.append("movement_limit")
    if check_surrender and rules.get("surrender") and len(people) <= 1 and not alone:
        winners.update(people)
        conditions.append("surrender")
    if check_surrender and alone and not conditions:
        conditions.append("computer")
    if conditions:
        return _finish(party, winners, "+".join(conditions), now)
    return False


def record_phase_result(party, *, previous_phase, now=None):
    """Record actual occupation, defer victory until necessary retreats finish."""
    if party.status != "running":
        return party.status == "finished"
    previous_type = previous_phase.get("type")
    next_phase = party.position_data.get("phase", {})
    if previous_type == "Movement":
        party.movement_count += 1
    if previous_type in {"Movement", "Retreat"}:
        land = {r["id"] for r in party.map_snapshot["regions"] if r["terrain"] in {"land", "coast"}}
        for location, unit in party.position_data.get("units", {}).items():
            base = location.split("/")[0]
            if base in land:
                party.territories[base] = unit["nation"]
    if next_phase.get("type") == "Retreat":
        return False
    completed = previous_type in {"Movement", "Retreat"}
    autumn = completed and previous_phase.get("season") == "Fall"
    # GoDip uses Fall in bridge phases; tolerate Autumn in older snapshots.
    autumn = autumn or (completed and previous_phase.get("season") == "Autumn")
    return evaluate_victory(party, check_sc=autumn, check_territories=completed,
                            check_limit=completed, check_surrender=True, now=now)


def inactivity_label(limit):
    """The automatic surrender rule in words (home/inactivity.py)."""
    if not limit:
        return gettext('Av')
    return ngettext('Overgir seg automatisk etter %(count)s bevegelsesrunde uten ordre',
                    'Overgir seg automatisk etter %(count)s bevegelsesrunder på rad uten ordre', limit) % {'count': limit}


def commitment_label(minimum):
    """The join requirement in words (home/commitment.py)."""
    if not minimum:
        return gettext('Ingen krav')
    return gettext('Minst %(minimum)s av 100') % {'minimum': minimum}


def victory_description(party):
    from .gameplay import controls_every_country
    victory = party_rules(party)["victory"]
    if controls_every_country(party) and not any(value for key, value in victory.items() if key != "surrender"):
        # The player chose to play on after the end (practice.continue_practice).
        return [gettext('Ingen seierskrav. Du bestemmer selv når partiet er ferdig.')]
    return describe_victory(victory)


def ruleset_info(rules):
    """Name and plain explanation of the selected rule set for players."""
    variants = rules.get("variants") if isinstance(rules.get("variants"), dict) else {}
    if variants.get("build_anywhere"):
        return {"key": "anywhere", "label": gettext('Bygg hvor som helst'),
                "description": gettext('Et land kan bygge i alle ledige forsyningssentre det eier, ikke bare i hjemmesentrene. Bygging krever fortsatt flere eide SC enn enheter. Ellers gjelder de offisielle reglene.')}
    if variants.get("coring") and variants.get("imperial"):
        return {"key": "imperial", "label": gettext('Imperial Diplomacy'),
                "description": gettext('Coring er på, og et land som fullfører coring på et senter, tar over byggeretten der fra alle andre land – også fra hjemlandet. Ellers gjelder de offisielle reglene.')}
    if variants.get("coring"):
        return {"key": "coring", "label": gettext('Vanlig Diplomacy med coring'),
                "description": gettext('Et land kan gjøre et eid senter til ekstra byggesenter med coring i to bevegelsesfaser på rad. Hjemmesentrene beholdes.')}
    return {"key": "standard", "label": gettext('Vanlig Diplomacy'),
            "description": gettext('Offisielle regler: bygg bare i egne, ledige hjemmesentre. Et senter skifter eier når en enhet står der etter høsten.')}


def shared_homes(party, rules):
    """[(countries, centres)] for the rules page: the home centres that several countries have.

    Empty when a country can build in every centre it owns.
    """
    setup, groups = party.setup_snapshot or {}, {}
    if (rules.get("variants") or {}).get("build_anywhere") or not setup.get("shared_homes"):
        return []
    places = {region["id"]: region.get("name") or region["id"] for region in party.map_snapshot.get("regions", [])}
    for region_id in setup["shared_homes"]:
        sharing = home_nations(setup, region_id)
        names = ", ".join(nation["name"] for nation in setup["nations"] if nation["id"] in sharing)
        groups.setdefault(names, []).append(places.get(region_id, region_id))
    return [(names, ", ".join(sorted(centres, key=str.casefold))) for names, centres in sorted(groups.items())]


def shared_homes_text(party, rules, *, separator=" · ", room=400):
    """The same as plain text, «Suez, Cairo (Red, Blue)». Discord has little room, so a long list ends with «…»."""
    groups = [f"{centres} ({countries})" for countries, centres in shared_homes(party, rules)]
    text = separator.join(groups)
    while len(text) > room and len(groups) > 1:
        groups.pop()
        text = separator.join([*groups, "…"])
    return text if len(text) <= room else text[:room - 1] + "…"


FOG_LABELS = {
    None: (gettext_lazy('Av'), gettext_lazy('Alle ser hele kartet.')),
    "territory": (gettext_lazy('Egne områder og naboene deres'),
                  gettext_lazy('Du ser land- og kystområdene landet ditt kontrollerer, områdene som grenser til dem, og enhetene dine med områdene rundt dem.')),
    "units": (gettext_lazy('Bare rundt enhetene dine'),
              gettext_lazy('Du ser bare områdene der du har en enhet, og områdene som grenser til dem.')),
}


def fog_info(rules):
    """Label and explanation of the fog-of-war choice for players."""
    from .fog import fog_mode
    mode = fog_mode(rules)
    label, description = FOG_LABELS[mode]
    if mode:
        description = str(description) + " " + gettext('Dine egne enheter og forsyningssentre ser du alltid. Antall SC per land er synlig for alle. Tilskuere ser ikke stillingen før partiet er ferdig, og da vises hele kartet for alle.')
    return {"key": mode or "off", "label": str(label), "description": str(description)}


PRESS_MODES = ("full", "private", "public", "none")


def press_mode(rules):
    """Who may write to whom in the party chat; "full" for older parties."""
    chat = rules.get("chat") if isinstance(rules, dict) else None
    press = chat.get("press", "full") if isinstance(chat, dict) else "full"
    return press if press in PRESS_MODES else "full"


PRESS_LABELS = {
    "full": (gettext_lazy('Full press'), gettext_lazy('Både private og offentlige meldinger er tillatt. Dette er det vanligste.')),
    "private": (gettext_lazy('Private press'), gettext_lazy('Spillerne kan sende hemmelige meldinger til hverandre én og én. Det er da man kan inngå skjulte allianser, lyve og forråde hverandre bak ryggen til de andre. Dette er den klassiske måten å spille Diplomacy på.')),
    "public": (gettext_lazy('Public press'), gettext_lazy('Alle meldinger er synlige for alle spillerne, som i en felles chat. Ingen hemmelige avtaler er mulig, så alt forhandles åpent.')),
    "none": (gettext_lazy('No press (gunboat)'), gettext_lazy('Ingen kommunikasjon i det hele tatt. Man spiller bare ut fra trekkene.')),
}


def press_info(rules):
    """Label and explanation of the chat choice («press») for players."""
    press = press_mode(rules)
    label, description = PRESS_LABELS[press]
    return {"key": press, "label": str(label), "description": str(description)}


# The ways a waiting party can start. Any combination may be chosen; the
# party starts at the first one that happens.
START_TRIGGERS = ("manual", "full", "at")
START_LABELS = {
    "manual": gettext_lazy('når arrangøren starter det'),
    "full": gettext_lazy('automatisk når alle land har en spiller'),
    "at": gettext_lazy('automatisk ved påmeldingsfristen'),
}


def start_mode_value(triggers):
    """The Party.start_mode column holds only the automatic starts."""
    return "+".join(trigger for trigger in ("full", "at") if trigger in triggers) or "manual"


def triggers_from(start_mode, organizer=True):
    """Start choices from the stored column and the organiser rule.

    Before 16 December 2026 an organiser could always start by hand, so a
    party without the rule keeps that. A party that starts only by hand
    always keeps the organiser's start, or it could never begin.
    """
    automatic = {part for part in str(start_mode or "").split("+") if part in {"full", "at"}}
    return ({"manual"} if organizer or not automatic else set()) | automatic


def start_triggers(party):
    start = (party.rules or {}).get("start")
    organizer = start.get("organizer", True) is not False if isinstance(start, dict) else True
    return triggers_from(party.start_mode, organizer)


def start_labels(triggers):
    """The chosen start ways in the fixed order, as short phrases."""
    from django.utils.text import capfirst
    return [str(capfirst(START_LABELS[trigger])) for trigger in START_TRIGGERS if trigger in triggers]


def chat_info(rules):
    anonymous = isinstance(rules.get("chat"), dict) and rules["chat"].get("anonymous") is True
    if anonymous:
        return {"key": "anonymous", "label": gettext('Anonym'),
                "description": gettext('I chatten vises avsenderen bare med landet sitt. Navn, profilbilde og profilmerker skjules der.')}
    return {"key": "names", "label": gettext('Med navn'), "description": gettext('I chatten vises spillernes navn sammen med landet.')}


def victory_short(rules):
    """Compact victory summary for catalogue cards."""
    victory, parts = rules.get("victory", {}), []
    if victory.get("sc"):
        parts.append(gettext('%(sc)s SC') % {'sc': victory['sc']})
    if victory.get("territories"):
        parts.append(gettext('%(territories)s territorier') % {'territories': victory['territories']})
    if victory.get("full"):
        parts.append(gettext('full kontroll'))
    if victory.get("movement_limit"):
        parts.append(gettext('flest SC etter %(limit)s runder') % {'limit': victory['movement_limit']})
    if victory.get("surrender"):
        parts.append(gettext('overgivelse'))
    return " / ".join(parts)


def describe_victory(rules):
    rows = []
    if rules.get("sc"):
        rows.append((gettext('Minst %(sc)s SC – etter høstens eierskapsoppdatering og retrett') % {'sc': rules['sc']}))
    if rules.get("territories"):
        rows.append((gettext('Minst %(territories)s land-/kystterritorier – etter bevegelse og retrett') % {'territories': rules['territories']}))
    if rules.get("full"):
        rows.append(gettext('Alle land-/kystterritorier og alle SC – etter høstens oppdatering og retrett'))
    if rules.get("movement_limit"):
        rows.append((gettext('Flest SC etter %(movement_limit)s bevegelsesfaser – tilhørende retrett/høstoppdatering fullføres først') % {'movement_limit': rules['movement_limit']}))
    if rules.get("surrender"):
        rows.append(gettext('Alle andre aktive spillere har uttrykkelig overgitt seg'))
    return rows
