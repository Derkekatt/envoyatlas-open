"""Minute deadlines survive wizard saves and drive real GoDip phases."""
from copy import deepcopy
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password
from .testing_helpers import NorwegianTestCase as TestCase
from django.utils import timezone

from .gameplay import process_phase
from .models import PartyDraft
from .party_forms import PartySettingsForm
from .party_service import (join_party, open_registration, save_draft_settings,
                            settings_initial, start_party, update_settings)
from .party_timing import duration_labels, phase_duration, settings_timing_initial
from . import test_parties as fixtures


class PartyMinuteTimersTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_user("minute-owner", password="Account-password")
        self.alice = users.objects.create_user("minute-alice")
        self.bob = users.objects.create_user("minute-bob")
        self.source, self.setup = fixtures.fixture_setup(self.owner, region_count=4, nation_count=2)

    def values(self, **changes):
        values = fixtures.settings_data(
            movement_duration=3, movement_unit="minutes",
            retreat_duration=1, retreat_unit="minutes",
            build_duration=2, build_unit="minutes",
            start_units_duration=5, start_units_unit="minutes",
        )
        values.update(changes)
        return values

    def form(self, values, **kwargs):
        return PartySettingsForm(values, board=self.setup.map_rules, setup=self.setup.setup_data, **kwargs)

    def draft(self, **changes):
        form = self.form(self.values(**changes))
        self.assertTrue(form.is_valid(), form.errors)
        draft = PartyDraft.objects.create(owner=self.owner, map_template=self.source, setup=self.setup, step=4)
        save_draft_settings(draft, form.cleaned_data)
        draft.save()
        return draft

    def waiting(self, **changes):
        return open_registration(self.draft(**changes).pk, self.owner)

    def running(self, **changes):
        party = self.waiting(**changes)
        join_party(party.pk, self.alice, nation="country0", password=changes.get("party_password", ""))
        join_party(party.pk, self.bob, nation="country1", password=changes.get("party_password", ""))
        now = timezone.now()
        return start_party(party.pk, self.owner, now=now), now

    def test_minute_settings_roundtrip_draft_and_actual_party(self):
        draft = self.draft()
        draft.refresh_from_db()
        self.assertEqual(draft.settings_data["rules"]["timers"], {
            "movement": 180, "retreat": 60, "build": 120, "start_units": 300,
        })
        reloaded_form = self.form(settings_initial(draft))
        self.assertTrue(reloaded_form.is_valid(), reloaded_form.errors)
        self.assertEqual(reloaded_form.cleaned_data["rules"]["timers"], draft.settings_data["rules"]["timers"])
        party = open_registration(draft.pk, self.owner)
        party.refresh_from_db()
        for phase, minutes in (("Movement", 3), ("Retreat", 1), ("Adjustment", 2), ("StartUnits", 5)):
            with self.subTest(phase=phase):
                self.assertEqual(phase_duration(party, phase), timedelta(minutes=minutes))
        self.assertEqual(duration_labels(party), {
            "movement": "3 minutter", "retreat": "1 minutt",
            "build": "2 minutter", "start_units": "5 minutter",
        })
        edit_form = self.form(settings_initial(party))
        self.assertTrue(edit_form.is_valid(), edit_form.errors)
        self.assertEqual(edit_form.cleaned_data["rules"]["timers"], party.rules["timers"])

    def test_real_engine_uses_minute_deadline_for_each_phase(self):
        party, started = self.running()
        original = deepcopy((self.source.map_data, self.setup.setup_data))
        self.assertEqual(party.position_data["phase"], {"year": 1901, "season": "Spring", "type": "Movement"})
        self.assertEqual(party.phase_deadline, started + timedelta(minutes=3))
        expected = [
            ({"year": 1901, "season": "Fall", "type": "Movement"}, 3),
            ({"year": 1902, "season": "Spring", "type": "Movement"}, 3),
        ]
        for phase, minutes in expected:
            with self.subTest(phase=phase):
                deadline = party.phase_deadline
                self.assertFalse(process_phase(party.pk, now=deadline - timedelta(microseconds=1)))
                self.assertTrue(process_phase(party.pk, now=deadline))
                party.refresh_from_db()
                self.assertEqual(party.position_data["phase"], phase)
                self.assertEqual(party.phase_deadline, deadline + timedelta(minutes=minutes))
        self.assertEqual(party.phase_history.count(), 5)
        self.source.refresh_from_db()
        self.setup.refresh_from_db()
        self.assertEqual((self.source.map_data, self.setup.setup_data), original)

    def test_player_placement_deadline_then_movement_uses_saved_minutes(self):
        party, started = self.running(start_units_mode="players")
        self.assertEqual(party.position_data["phase"]["type"], "StartUnits")
        self.assertEqual(party.phase_deadline, started + timedelta(minutes=5))
        self.assertEqual(party.position_data["units"], {})
        deadline = party.phase_deadline
        self.assertFalse(process_phase(party.pk, now=deadline - timedelta(microseconds=1)))
        self.assertTrue(process_phase(party.pk, now=deadline))
        party.refresh_from_db()
        self.assertEqual(party.position_data["phase"], {"year": 1901, "season": "Spring", "type": "Movement"})
        self.assertEqual(party.phase_deadline, deadline + timedelta(minutes=3))
        self.assertEqual(len(party.position_data["units"]), 2)
        self.assertEqual(party.phase_history.count(), 1)
        self.assertFalse(process_phase(party.pk, now=deadline))

    def test_mixed_units_and_one_minute_lower_limit(self):
        form = self.form(self.values(
            movement_duration=2, movement_unit="hours",
            retreat_duration=1, retreat_unit="days",
            build_duration=1, build_unit="minutes",
            start_units_duration=4, start_units_unit="hours",
        ))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["rules"]["timers"], {
            "movement": 7200, "retreat": 86400, "build": 60, "start_units": 14400,
        })

    def test_zero_and_invalid_unit_are_rejected_without_overwriting_saved_draft(self):
        draft = self.draft()
        before = deepcopy(draft.settings_data)
        for field in ("movement", "retreat", "build", "start_units"):
            with self.subTest(field=field):
                form = self.form(self.values(**{field + "_duration": 0}))
                self.assertFalse(form.is_valid())
                self.assertIn(field + "_duration", form.errors)
        form = self.form(self.values(movement_unit="seconds"))
        self.assertFalse(form.is_valid())
        self.assertIn("movement_unit", form.errors)
        draft.refresh_from_db()
        self.assertEqual(draft.settings_data, before)

    def test_legacy_day_hour_settings_still_initialize_identical_deadlines(self):
        initial = settings_timing_initial({"start_units_hours": 6})
        self.assertEqual((initial["start_units_duration"], initial["start_units_unit"]), (6, "hours"))
        legacy = self.form(fixtures.settings_data(movement_days=4, retreat_hours=8, build_hours=12, start_units_hours=6))
        self.assertTrue(legacy.is_valid(), legacy.errors)
        draft = PartyDraft.objects.create(owner=self.owner, map_template=self.source, setup=self.setup, step=4)
        save_draft_settings(draft, legacy.cleaned_data)
        draft.save()
        party = open_registration(draft.pk, self.owner)
        # No timer section means an already existing party, not a new UI form.
        party.rules.pop("timers", None)
        party.save(update_fields=["rules"])
        party.refresh_from_db()
        self.assertEqual(phase_duration(party, "Movement"), timedelta(days=4))
        self.assertEqual(phase_duration(party, "Retreat"), timedelta(hours=8))
        self.assertEqual(phase_duration(party, "Adjustment"), timedelta(hours=12))
        self.assertEqual(phase_duration(party, "StartUnits"), timedelta(hours=6))
        join_party(party.pk, self.alice, nation="country0")
        join_party(party.pk, self.bob, nation="country1")
        now = timezone.now()
        party = start_party(party.pk, self.owner, now=now)
        self.assertEqual(party.phase_deadline, now + timedelta(days=4))

    def test_access_menu_keeps_blank_existing_password_and_clears_hash_when_open(self):
        party = self.waiting(access="password", party_password="Game-password")
        old_hash, account_hash = party.password_hash, self.owner.password
        party, errors = update_settings(party.pk, self.owner, self.values(access="password", party_password=""))
        self.assertIsNone(errors)
        self.assertEqual(party.password_hash, old_hash)
        self.assertTrue(check_password("Game-password", party.password_hash))
        party, errors = update_settings(party.pk, self.owner, self.values(access="open", party_password=""))
        self.assertIsNone(errors)
        self.assertEqual(party.access, "open")
        self.assertEqual(party.password_hash, "")
        party.refresh_from_db()
        self.assertEqual(party.password_hash, "")
        self.assertEqual(party.rules["timers"]["movement"], 180)
        self.owner.refresh_from_db()
        self.assertEqual(self.owner.password, account_hash)

