"""Cosmetic calendar only; engine phases and counters always remain unchanged."""
from copy import deepcopy


def display_phase(party, phase):
    result = deepcopy(phase or {})
    if isinstance(result.get("year"), int):
        result["year"] += int(getattr(party, "start_year", 1901)) - 1901
    return result
