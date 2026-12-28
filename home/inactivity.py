"""Automatic surrender after a number of movement rounds without any action.

The organiser chooses the limit when creating the party; it is off by default
and locked when the party starts. A player acts in a phase by saving at least
one order, saving start units or pressing ready ("Jeg er klar" also counts
when every unit should simply hold). A movement phase in which the player had
units and did none of this counts as one missed round. Any action in any phase
resets the count. Retreat and build phases without action neither count nor
reset, so a quiet winter never costs a round.

When the count reaches the limit, the player surrenders right after that
phase has been processed (their units held in it), exactly as if they had
surrendered themselves: same rules, and nobody waits for them afterwards.
The counts live in ``Party.phase_meta["inactivity"]`` (country -> rounds).
"""
from copy import deepcopy

from django.utils.translation import gettext_noop

LIMIT_MIN, LIMIT_MAX = 1, 20


def inactivity_limit(party):
    """The chosen number of rounds, or None when the rule is off."""
    if getattr(party, "is_test", False):
        return None
    from .party_rules import party_rules
    value = party_rules(party).get("inactivity", {}).get("surrender_after")
    if isinstance(value, bool) or not isinstance(value, int) or not LIMIT_MIN <= value <= LIMIT_MAX:
        return None
    return value


def missed_rounds(party, nation):
    """Movement rounds in a row without action, for one country (0 if none)."""
    value = (party.phase_meta or {}).get("inactivity", {}).get(nation, 0)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def phase_activity(party, key):
    """Who had to act and who acted in the phase about to be processed.

    Call under the party lock, before the phase is resolved (orders and
    readiness for ``key`` are still there). Used for the missed-round count
    here and for commitment (home/commitment.py). ``must_act`` is only filled
    for movement rounds: countries with units that are still playing.
    """
    from .gameplay import _active_nations, phase_action_nations
    phase = party.position_data.get("phase", {}).get("type")
    active = _active_nations(party)
    must_act = phase_action_nations(party) & active if phase == "Movement" else set()
    acted = set(party.phase_orders.filter(phase_key=key).values_list("nation", flat=True))
    readiness = party.phase_meta.get("readiness", {})
    if readiness.get("phase_key") == key:
        acted.update(readiness.get("nations", {}))
    if phase == "StartUnits":
        acted.update(party.start_selections)
    return {"phase": phase, "active": active, "must_act": must_act, "acted": acted}


def record_phase_activity(party, activity):
    """Update the missed-round counts from ``phase_activity`` (under the lock).

    Returns the countries that have reached the limit; surrender them with
    ``surrender_inactive`` once the phase has been processed.
    """
    limit = inactivity_limit(party)
    if not limit or party.status != "running":
        return []
    active, must_act, acted = activity["active"], activity["must_act"], activity["acted"]
    counts = {nation: missed_rounds(party, nation) for nation in active}
    for nation in active:
        if nation in acted:
            counts[nation] = 0
        elif nation in must_act:
            counts[nation] += 1
    party.phase_meta = deepcopy(party.phase_meta)
    party.phase_meta["inactivity"] = {nation: value for nation, value in sorted(counts.items()) if value}
    return sorted(nation for nation, value in counts.items() if value >= limit)


def surrender_inactive(party, nations, *, now):
    """Surrender the countries that reached the limit (under the party lock).

    The caller saves ``party_service.SURRENDER_FIELDS``. Each surrender is also
    announced in the party's events and the common chat, so the other players
    know why the country stopped playing.
    """
    limit = inactivity_limit(party)
    if not limit or not nations:
        return []
    from .party_service import apply_surrender, post_party_notice
    names = {row["id"]: row.get("name", row["id"]) for row in party.setup_snapshot.get("nations", [])}
    done = []
    for participant in party.participants.filter(nation__in=nations, surrendered_at__isnull=True).order_by("nation"):
        if party.status != "running":
            break
        apply_surrender(party, participant, now=now, cause="inactivity", rounds=limit)
        name = names.get(participant.nation, participant.nation)
        text = (gettext_noop('%(nation)s overga seg automatisk etter én bevegelsesrunde uten ordre.') % {"nation": name}
                if limit == 1 else
                gettext_noop('%(nation)s overga seg automatisk etter %(rounds)s bevegelsesrunder på rad uten ordre.') % {"nation": name, "rounds": limit})
        post_party_notice(party, "auto_surrender", text, now=now)
        done.append(participant.nation)
    party.phase_meta = deepcopy(party.phase_meta)
    party.phase_meta["inactivity"] = {nation: value for nation, value in party.phase_meta.get("inactivity", {}).items() if nation not in done}
    return done
