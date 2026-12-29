"""Commitment ("engasjement" in Norwegian): how reliably a player takes part.

Every account starts at 100, which is also the highest score. After each
movement round in an ordinary game, a player who had units and acted (saved
at least one order or pressed "I'm ready") gains ACTIVE points; a player who
did neither loses MISSED points. Retreats, builds and start units do not
change the score, and nor does surrendering. Surrendered players and the game
master take no part.

An organiser can require a minimum score to join a game. Administrators
(superusers) are left out of the system: their score never changes and a
minimum never stops them, so testing on their account cannot lock them out.
"""
from django.contrib.auth import get_user_model
from django.utils.translation import gettext

START = 100
MAXIMUM = 100
ACTIVE = 2
MISSED = -10


def commitment_exempt(user):
    return bool(user and user.is_authenticated and user.is_active and user.is_superuser)


def commitment_score(user):
    """The current score (0-100). Administrators always have the full score."""
    if commitment_exempt(user):
        return MAXIMUM
    if not user or not user.is_authenticated:
        return START
    from .commitment_models import CommitmentRecord
    latest = CommitmentRecord.objects.filter(user=user).order_by("-id").values_list("score", flat=True).first()
    return START if latest is None else latest


def commitment_history(user, limit=10):
    """The newest changes, with a readable round, for the account page."""
    from .commitment_models import CommitmentRecord
    from .play_screen import display_phase, phase_label
    rows = []
    records = CommitmentRecord.objects.filter(user=user).select_related("party").only(
        "phase", "party_name", "change", "score", "reason", "created_at", "party__name", "party__start_year")  # Never the maps.
    for record in records.order_by("-id")[:limit]:
        phase = display_phase(record.party, record.phase) if record.party else record.phase
        rows.append({"party": record.party.name if record.party else (record.party_name or gettext('Slettet parti')),
                     "round": phase_label(phase) if phase else "", "change": record.change, "score": record.score,
                     "reason": record.reason, "created_at": record.created_at})
    return rows


def commitment_minimum(party):
    """The organiser's required score to join, or None."""
    from .party_rules import party_rules
    value = party_rules(party).get("commitment", {}).get("minimum")
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 <= value <= MAXIMUM else None


def admission_problem(party, user):
    """Why this account may not join because of the minimum score, or ""."""
    minimum = commitment_minimum(party)
    if not minimum or commitment_exempt(user):
        return ""
    score = commitment_score(user)
    if score >= minimum:
        return ""
    return gettext('Partiet krever minst %(minimum)s i engasjement. Du har %(score)s. Engasjementet stiger når du gir ordre i partiene du er med i.') % {
        "minimum": minimum, "score": score}


def record_round(party, key, activity, *, now):
    """Update the scores for one processed movement round (under the party lock).

    ``activity`` comes from inactivity.phase_activity. One row per player and
    round; the unique constraint makes a repeated call harmless.
    """
    if party.is_test or activity.get("phase") != "Movement":
        return []
    from .commitment_models import CommitmentRecord
    participants = list(party.participants.filter(nation__in=activity["must_act"], surrendered_at__isnull=True).select_related("user"))
    users = [row.user for row in participants if not commitment_exempt(row.user)]
    if not users:
        return []
    # Lock the players' rows in one order, so two games processed at the same
    # time cannot both start from the same old score (PostgreSQL; SQLite
    # already serialises writers).
    list(get_user_model().objects.select_for_update().filter(pk__in=[user.pk for user in users]).order_by("pk").values_list("pk", flat=True))
    created = []
    for participant in participants:
        user = participant.user
        if commitment_exempt(user) or CommitmentRecord.objects.filter(user=user, party=party, phase_key=key).exists():
            continue
        acted = participant.nation in activity["acted"]
        before = commitment_score(user)
        score = max(0, min(MAXIMUM, before + (ACTIVE if acted else MISSED)))
        # The real change: an active round at 100 stays at 100 (+0).
        created.append(CommitmentRecord.objects.create(
            user=user, party=party, party_name=party.name[:100], phase_key=key,
            phase=dict(party.position_data.get("phase", {})), reason="active" if acted else "missed",
            change=score - before, score=score, created_at=now))
    return created
