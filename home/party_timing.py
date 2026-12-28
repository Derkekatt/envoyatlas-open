"""Minute-level phase timers with backwards-compatible day/hour snapshots."""
from django.utils.translation import gettext, gettext_lazy
from datetime import timedelta

UNITS = {"minutes": 60, "hours": 3600, "days": 86400}
DEFAULT_SECONDS = {"movement": 7 * 86400, "retreat": 48 * 3600, "build": 48 * 3600, "start_units": 48 * 3600}
LEGACY = {"movement": ("movement_days", 86400, 7), "retreat": ("retreat_hours", 3600, 48),
          "build": ("build_hours", 3600, 48), "start_units": ("start_units_hours", 3600, 48)}


def duration_input(seconds):
    for unit in ("days", "hours", "minutes"):
        if seconds % UNITS[unit] == 0:
            return seconds // UNITS[unit], unit
    return seconds, "seconds"


def duration_fields(timers):
    values = {}
    for phase, seconds in timers.items():
        if phase in DEFAULT_SECONDS and type(seconds) is int and seconds >= 60:
            amount, unit = duration_input(seconds)
            if unit in UNITS:
                values[phase + "_duration"], values[phase + "_unit"] = amount, unit
    return values


def phase_duration(party, kind):
    phase = {"Movement": "movement", "Retreat": "retreat", "Adjustment": "build", "StartUnits": "start_units"}.get(kind, kind)
    if phase not in DEFAULT_SECONDS:
        raise ValueError(gettext('Ukjent spillfase for fristen.'))
    seconds = (party.rules or {}).get("timers", {}).get(phase)
    if type(seconds) is int and seconds > 0:
        return timedelta(seconds=seconds)
    field, multiplier, default = LEGACY[phase]
    value = getattr(party, field, default)
    if phase == "start_units":
        value = (party.rules or {}).get("start_units", {}).get("hours", value)
    return timedelta(seconds=value * multiplier)


def duration_labels(party):
    singular = {"days": gettext('dag'), "hours": gettext('time'), "minutes": gettext('minutt'), "seconds": gettext('sekund')}
    plural = {"days": gettext('dager'), "hours": gettext('timer'), "minutes": gettext('minutter'), "seconds": gettext('sekunder')}
    result = {}
    for phase in DEFAULT_SECONDS:
        amount, unit = duration_input(int(phase_duration(party, phase).total_seconds()))
        result[phase] = f"{amount} {(singular if amount == 1 else plural)[unit]}"
    return result


def settings_timing_initial(initial):
    """Fill UI values from canonical timers or untouched legacy settings."""
    from types import SimpleNamespace
    party = SimpleNamespace(rules=initial.get("rules", {}), **{field: initial.get(field, default) for field, _, default in LEGACY.values()})
    timers = {phase: int(phase_duration(party, phase).total_seconds()) for phase in DEFAULT_SECONDS}
    values = duration_fields(timers)
    for phase in DEFAULT_SECONDS:
        try:
            amount = int(initial.get(phase + "_duration", ""))
        except (ValueError, TypeError):
            continue
        unit = initial.get(phase + "_unit")
        if unit in UNITS and 60 <= amount * UNITS[unit] <= 365 * 86400:
            values[phase + "_duration"], values[phase + "_unit"] = amount, unit
    return values
