"""Administrator-only sandboxes use real parties and the shared phase pipeline."""
from copy import deepcopy
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from .gameplay import lock_party
from .models import Party, PartyEvent, TestInitialState, TestSeat
from .setup_service import export_setup, suggested_start_units_mode


def require_admin(user):
    if not (user.is_authenticated and user.is_active and user.is_staff):
        raise PermissionError("Bare administrator kan opprette eller bruke testpartier.")


def new_private_party(user, setup, *, name, start_units_mode=None):
    """A party outside every ordinary list, frozen from a setup and not started.

    Used by the administrator's test games and by the practice games against
    the computer (practice.py).
    """
    from .party_service import _validate_party_setup
    from .party_rules import default_rules, validate_rules
    mode = start_units_mode if start_units_mode is not None else suggested_start_units_mode(setup.setup_data)
    if mode not in {"setup", "players"}:
        raise ValueError("Velg ferdige enheter eller spillernes valg av hær/flåte.")
    data = _validate_party_setup(setup.setup_data, setup.map_rules, player_units=mode == "players")
    party_rules = default_rules(setup.map_rules, data)
    party_rules["start_units"]["mode"] = mode
    validate_rules(party_rules, setup.map_rules, data)
    from .engine_runtime import initialize_position
    rules = export_setup(data, setup.map_rules, setup_id=str(setup.id), require_ready=mode != "players")
    initialize_position(setup.map_rules, rules)
    return Party.objects.create(owner=user, name=name[:100],
        is_test=True, map_name=setup.map_name, setup_name=setup.name,
        map_snapshot=deepcopy(setup.map_rules), geometry_snapshot=deepcopy(setup.map_geometry),
        setup_snapshot=deepcopy(data), setup_rules=deepcopy(rules),
        registration_deadline=timezone.now() + timedelta(days=365), victory_sc=max(1,
            sum(bool(region.get("supply_center")) for region in setup.map_rules["regions"]) // 2 + 1),
        rules=party_rules)


def create_test_game(user, setup, *, name="", start_units_mode=None):
    require_admin(user)
    with transaction.atomic():
        party = new_private_party(user, setup, name=name.strip() or "TESTPARTI – " + setup.name, start_units_mode=start_units_mode)
        snapshot = {field: deepcopy(getattr(party, field)) for field in (
            "map_snapshot", "geometry_snapshot", "setup_snapshot", "setup_rules", "rules")}
        TestInitialState.objects.create(party=party, snapshot=snapshot)
        PartyEvent.objects.create(party=party, kind="test_created", message="Separat TESTPARTI opprettet fra låst startoppsett.")
        return party


def clone_test_game(user, source):
    """Copy frozen party rules to exercise alternative starts and victory alone."""
    require_admin(user)
    from types import SimpleNamespace
    setup = SimpleNamespace(setup_data=source.setup_snapshot, map_rules=source.map_snapshot, id=source.id,
        map_name=source.map_name, map_geometry=source.geometry_snapshot, name=source.setup_name)
    # Keep the existing clone path: active player-choice parties may have
    # frozen start places different from their current owned home centers.
    # These temporary choices preserve that configuration in the test copy;
    # start_party still opens the real StartUnits phase and clears the units.
    data = deepcopy(setup.setup_data)
    if source.rules.get("start_units", {}).get("mode") == "players":
        from .party_rules import deterministic_units
        data["units"] = [unit for nation in data["nations"] for unit in deterministic_units(source, nation["id"])]
        setup.setup_data = data
    with transaction.atomic():
        party = create_test_game(user, setup, name="TESTPARTI – " + source.name)
        for field in ("rules", "movement_days", "retreat_hours", "build_hours", "assignment", "victory_sc", "start_year"):
            setattr(party, field, deepcopy(getattr(source, field)))
        party.save()
        original = party.test_initial_state
        original.snapshot["rules"] = deepcopy(party.rules)
        original.snapshot["start_year"] = party.start_year
        original.save(update_fields=["snapshot"])
        return party


def fill_test_seats(party_id, user):
    require_admin(user)
    with transaction.atomic():
        party = lock_party(party_id)
        if not party.is_test or party.status != "waiting":
            raise ValueError("Testplasser kan bare fylles i et ventende testparti.")
        real = set(party.participants.exclude(nation=None).values_list("nation", flat=True))
        for nation in party.setup_snapshot.get("nations", []):
            if nation["id"] not in real:
                TestSeat.objects.get_or_create(party=party, nation=nation["id"])
        PartyEvent.objects.create(party=party, kind="test_seats", message="Ledige land er fylt med testplasser uten brukerkontoer.")
        return party


def reset_test_game(party_id, user, *, confirmed=False):
    require_admin(user)
    if not confirmed:
        raise ValueError("Bekreft omstart fra den låste starttilstanden.")
    with transaction.atomic():
        party = lock_party(party_id)
        if not party.is_test:
            raise PermissionError("Vanlige partier kan ikke startes på nytt med testverktøy.")
        for field, value in party.test_initial_state.snapshot.items():
            setattr(party, field, deepcopy(value))
        party.status, party.result, party.position_data = "waiting", {}, {}
        party.phase_meta, party.start_selections = {}, {}
        party.territories, party.movement_count = {}, 0
        party.started_at, party.phase_deadline = None, None
        party.phase_orders.all().delete()
        party.phase_history.all().delete()
        party.participants.all().delete()
        party.test_seats.all().delete()
        party.save()
        PartyEvent.objects.create(party=party, kind="test_reset", message="Administrator bekreftet omstart fra den låste starttilstanden.")
        return party


def expire_test_deadline(party_id, user):
    require_admin(user)
    with transaction.atomic():
        party = lock_party(party_id)
        if not party.is_test or party.status != "running" or party.result.get("finished_at"):
            raise ValueError("Bare en aktiv testfase kan få utløpt frist.")
        party.phase_deadline = timezone.now() - timedelta(seconds=1)
        party.save(update_fields=["phase_deadline", "updated_at"])
        PartyEvent.objects.create(party=party, kind="test_expire", message="Fristen er satt i fortiden for testing av vanlig bakgrunnsbehandling.")
        return party


def surrender_test_nation(party_id, user, nation, *, confirmed=False):
    require_admin(user)
    if not confirmed:
        raise ValueError("Bekreft uttrykkelig at dette testlandet skal overgi seg.")
    with transaction.atomic():
        party = lock_party(party_id)
        if not party.is_test or party.status != "running":
            raise ValueError("Overgivelse krever et aktivt testparti.")
        seat = party.test_seats.filter(nation=nation, surrendered_at__isnull=True).first()
        if seat is None:
            raise ValueError("Velg en aktiv testplass.")
        seat.surrendered_at = timezone.now()
        seat.save(update_fields=["surrendered_at"])
        from .gameplay import phase_key
        party.phase_orders.filter(phase_key=phase_key(party), nation=nation).delete()
        party.start_selections.pop(nation, None)
        from .party_rules import evaluate_victory
        evaluate_victory(party, check_surrender=True)
        party.save(update_fields=["status", "result", "phase_deadline", "start_selections", "updated_at"])
        PartyEvent.objects.create(party=party, kind="test_surrender", message="Administrator bekreftet uttrykkelig overgivelse for " + nation)
        return party
