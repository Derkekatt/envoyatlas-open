"""Exercise the path from a reusable editor setup to isolated locked parties."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import timedelta
from threading import Barrier
from unittest.mock import patch
import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password
from django.db import IntegrityError, OperationalError, close_old_connections
from .testing_helpers import NorwegianTestCase as TestCase, NorwegianTransactionTestCase as TransactionTestCase
from django.urls import reverse
from django.utils import timezone
from shapely.geometry import box

from .connections import recompute_connections
from .models import MapTemplate, Party, PartyDraft, PartyParticipant, StartSetup
from .party_forms import PartySettingsForm
from .party_service import (adapt_party, adaptation_details, cancel_party, join_party, leave_party,
                            open_registration, save_draft_settings, start_party, update_settings)
from .setup_service import export_setup
from .test_godip_export import topology_from_shapes


def fixture_setup(owner, *, region_count=31, nation_count=31, source=None, nation_prefix="country"):
    if source is None:
        map_id = uuid.uuid4()
        regions = [{"id": f"r{i}", "name": f"Region {i}", "terrain": "land", "supply_center": True,
                    "region_kind": "land", "coast_override": "inland"} for i in range(region_count)]
        geometry = topology_from_shapes({region["id"]: box(i * 10, 0, (i + 1) * 10, 10) for i, region in enumerate(regions)}, region_count * 10, 10)
        data = recompute_connections({"schema_version": 1, "id": str(map_id), "version": 1, "regions": regions, "connections": []}, geometry)
        source = MapTemplate.objects.create(id=map_id, owner=owner, name="Editorgrunnkart", map_data=data, geometry_data=geometry)
    from .map_snapshots import snapshot_map
    data = {"schema_version": 1, "nations": [{"id": f"{nation_prefix}{i}", "name": f"Land {i}", "color": "#336699"} for i in range(nation_count)],
            "territories": {}, "supply_centers": {}, "homes": {}, "units": []}
    for i in range(nation_count):
        region, nation = f"r{i}", f"{nation_prefix}{i}"
        for field in ("territories", "supply_centers", "homes"):
            data[field][region] = nation
        data["units"].append({"region": region, "nation": nation, "type": "Army"})
    setup = StartSetup.objects.create(owner=owner, map_template=source, name=f"Oppsett {nation_count}", setup_data=data, **snapshot_map(source))
    return source, setup


def settings_data(**changes):
    data = {"name": "Skolepartiet", "description": "Et prøveparti", "access": "open", "party_password": "",
            "assignment": "choose", "movement_days": 7, "retreat_hours": 48, "build_hours": 48,
            "registration_deadline": timezone.now() + timedelta(days=2), "start_mode": "manual"}
    data.update(changes)
    return data


def fixture_draft(owner, source, setup, **changes):
    draft = PartyDraft.objects.create(owner=owner, map_template=source, setup=setup, step=4)
    form = PartySettingsForm(settings_data(**changes))
    assert form.is_valid(), form.errors
    save_draft_settings(draft, form.cleaned_data)
    draft.save()
    return draft


class PartyWorkflowTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("arrangor", password="testpassword")
        self.alice = get_user_model().objects.create_user("alice", password="testpassword")
        self.bob = get_user_model().objects.create_user("bob", password="testpassword")
        self.source, self.small = fixture_setup(self.owner, nation_count=2)
        self.client.force_login(self.owner)

    def party(self, setup=None, **changes):
        draft = fixture_draft(self.owner, self.source, setup or self.small, **changes)
        return open_registration(draft.pk, self.owner)

    def test_31_and_small_setup_same_editor_map_initialize_without_phase_advance(self):
        # This is the real bridge, not a mocked engine: >30 nations supported.
        _, large = fixture_setup(self.owner, source=self.source, nation_count=31)
        party = self.party(large)
        self.assertEqual(len(party.setup_rules["nations"]), 31)
        from .engine_runtime import initialize_position
        for setup in (large, self.small):
            position = initialize_position(setup.map_rules, export_setup(setup))
            self.assertEqual(position["phase"], {"year": 1901, "season": "Spring", "type": "Movement"})
            self.assertEqual(len(position["units"]), len(setup.setup_data["nations"]))
        self.assertEqual(party.victory_sc, 16)
        self.assertFalse(party.position_data)

    def test_password_hash_admission_one_slot_and_independent_parties(self):
        party = self.party(access="password", party_password="venner-passord")
        second = self.party()
        self.assertNotEqual(party.password_hash, "venner-passord")
        self.assertTrue(check_password("venner-passord", party.password_hash))
        with self.assertRaisesMessage(ValueError, "Feil partipassord"):
            join_party(party.pk, self.alice, nation="country0", password="feil")
        self.assertEqual(party.participants.count(), 0)
        join_party(party.pk, self.alice, nation="country0", password="venner-passord")
        join_party(second.pk, self.alice, nation="country1")
        original_seat = party.participants.get(user=self.alice)
        retried = join_party(party.pk, self.alice, nation="country1", password="venner-passord")
        self.assertEqual(retried.pk, original_seat.pk)
        self.assertEqual(retried.nation, "country0")
        self.assertEqual(party.participants.filter(user=self.alice).count(), 1)
        with self.assertRaisesMessage(ValueError, "allerede valgt"):
            join_party(party.pk, self.bob, nation="country0", password="venner-passord")
        self.assertEqual(list(second.participants.values_list("nation", flat=True)), ["country1"])

    def test_frozen_map_setup_and_idempotent_open_preserve_source_edits(self):
        draft = fixture_draft(self.owner, self.source, self.small)
        party = open_registration(draft.pk, self.owner)
        frozen = deepcopy((party.map_snapshot, party.geometry_snapshot, party.setup_snapshot, party.setup_rules))
        self.source.map_data["regions"][0]["name"] = "Endret etter opprettelse"
        self.source.map_data["version"] += 1
        self.source.save()
        self.small.setup_data["nations"][0]["name"] = "Endret landnavn"
        self.small.save()
        party.refresh_from_db()
        self.assertEqual(frozen, (party.map_snapshot, party.geometry_snapshot, party.setup_snapshot, party.setup_rules))
        self.assertEqual(open_registration(draft.pk, self.owner).pk, party.pk)
        self.assertEqual(Party.objects.count(), 1)

    def test_late_wizard_post_after_open_cannot_erase_opened_marker_or_create_second_party(self):
        draft = fixture_draft(self.owner, self.source, self.small)
        party = open_registration(draft.pk, self.owner)
        frozen = deepcopy((party.map_snapshot, party.setup_snapshot))
        wizard = reverse("party_wizard", kwargs={"draft_id": draft.pk})
        _, other = fixture_setup(self.owner, nation_count=2)
        response = self.client.post(wizard, {"step": 1, "action": "next", "map_template": str(other.map_template_id)})
        self.assertRedirects(response, reverse("party_lobby", kwargs={"party_id": party.pk}), fetch_redirect_response=False)
        values = settings_data(name="Forsøk fra gammel fane")
        values.update(step=3, action="save")
        self.client.post(wizard, values)
        self.client.post(wizard, {"step": 4, "action": "create"})
        draft.refresh_from_db()
        party.refresh_from_db()
        self.assertEqual(draft.settings_data["_opened_party_id"], str(party.pk))
        self.assertEqual(Party.objects.count(), 1)
        self.assertEqual(frozen, (party.map_snapshot, party.setup_snapshot))

    def test_only_owner_changes_settings_or_starts_and_password_is_no_admin(self):
        party = self.party(access="password", party_password="venner-passord")
        join_party(party.pk, self.alice, nation="country0", password="venner-passord")
        self.client.force_login(self.alice)
        for name in ("party_settings", "party_start", "party_cancel", "party_adapt"):
            response = self.client.post(reverse(name, kwargs={"party_id": party.pk}), settings_data())
            self.assertEqual(response.status_code, 403)
        with self.assertRaises(PermissionError):
            update_settings(party.pk, self.alice, settings_data())
        self.assertEqual(self.client.get(reverse("party_wizard", kwargs={"draft_id": fixture_draft(self.owner, self.source, self.small).pk})).status_code, 404)

    def test_full_manual_start_actual_deadline_random_assignments_and_states_isolated(self):
        party, second = self.party(assignment="random"), self.party()
        join_party(party.pk, self.alice, nation="ignored")
        self.assertIsNone(party.participants.get().nation)
        with self.assertRaisesMessage(ValueError, "Alle 2 spillerplassene"):
            start_party(party.pk, self.owner)
        join_party(party.pk, self.bob)
        # A full party can start after the registration deadline; an incomplete
        # one cannot. The phase deadline starts at actual initialization time.
        party.registration_deadline = timezone.now() - timedelta(hours=1)
        party.save(update_fields=["registration_deadline"])
        before = timezone.now()
        started = start_party(party.pk, self.owner)
        self.assertEqual(started.position_data["phase"]["type"], "Movement")
        self.assertGreaterEqual(started.started_at, before)
        self.assertEqual(started.phase_deadline, started.started_at + timedelta(days=7))
        self.assertEqual(set(started.participants.values_list("nation", flat=True)), {"country0", "country1"})
        second.refresh_from_db()
        self.assertEqual(second.status, "waiting")
        self.assertFalse(second.position_data)
        with self.assertRaisesMessage(ValueError, "Påmeldingen er stengt"):
            join_party(started.pk, self.owner)

    def test_expiry_requires_extension_and_keeps_setup_country_count(self):
        party = self.party()
        party.registration_deadline = timezone.now() - timedelta(hours=1)
        party.save(update_fields=["registration_deadline"])
        with self.assertRaisesMessage(ValueError, "Påmeldingsfristen er utløpt"):
            join_party(party.pk, self.alice, nation="country0")
        with self.assertRaises(ValueError):
            start_party(party.pk, self.owner)
        updated, errors = update_settings(party.pk, self.owner, settings_data(registration_deadline=timezone.now() + timedelta(days=3)))
        self.assertIsNone(errors)
        join_party(updated.pk, self.alice, nation="country0")
        with self.assertRaisesMessage(ValueError, "Landfordeling kan ikke endres"):
            update_settings(party.pk, self.owner, settings_data(assignment="random"))
        leave_party(party.pk, self.alice)
        self.assertEqual(party.participants.count(), 0)
        cancel_party(party.pk, self.owner)
        party.refresh_from_db()
        self.assertEqual(party.status, "cancelled")
        self.assertEqual(len(party.setup_snapshot["nations"]), 2)

    def test_wizard_save_back_reload_keeps_partial_fields_without_plaintext_secret(self):
        response = self.client.get(reverse("party_create"))
        draft = PartyDraft.objects.latest("created_at")
        wizard = reverse("party_wizard", kwargs={"draft_id": draft.pk})
        self.client.post(wizard, {"step": 1, "action": "next", "map_template": str(self.source.pk)})
        self.client.post(wizard, {"step": 2, "action": "next", "setup": str(self.small.pk)})
        partial = settings_data(name="", access="password", party_password="bevar-hemmelig", registration_deadline="")
        partial.update(step=3, action="previous", description="Bevar denne teksten")
        self.assertEqual(self.client.post(wizard, partial).status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.step, 2)
        self.assertEqual(draft.settings_data["description"], "Bevar denne teksten")
        self.assertTrue(check_password("bevar-hemmelig", draft.password_hash))
        self.assertNotIn("bevar-hemmelig", str(draft.settings_data))
        self.assertEqual(self.client.get(wizard + "?step=3").status_code, 200)
        valid = settings_data(name="Lagret prøve", access="password", party_password="")
        valid.update(step=3, action="next")
        self.assertEqual(self.client.post(wizard, valid).status_code, 302)
        self.assertEqual(self.client.get(wizard).status_code, 200)
        self.assertEqual(self.client.post(wizard, {"step": 4, "action": "create"}).status_code, 302)
        party = Party.objects.latest("created_at")
        self.assertEqual(party.name, "Lagret prøve")
        self.assertTrue(check_password("bevar-hemmelig", party.password_hash))

    def test_owner_can_preview_and_confirm_adaptation_only_preserving_occupied_country_ids(self):
        party = self.party()
        join_party(party.pk, self.alice, nation="country0")
        _, adapted = fixture_setup(self.owner, source=self.source, nation_count=3)
        endpoint = reverse("party_adapt", kwargs={"party_id": party.pk})
        response = self.client.post(endpoint, {"action": "preview", "setup": str(adapted.pk)})
        self.assertEqual(response.status_code, 200)
        token = response.context["adapt_token"]
        party.refresh_from_db()
        self.assertEqual(len(party.setup_snapshot["nations"]), 2)
        self.assertEqual(self.client.post(endpoint, {"action": "confirm", "adapt_token": token, "confirm": "yes"}).status_code, 302)
        party.refresh_from_db()
        self.assertEqual(len(party.setup_snapshot["nations"]), 3)
        self.assertEqual(party.participants.get().nation, "country0")
        self.assertEqual(party.map_snapshot, adapted.map_rules)
        _, removed = fixture_setup(self.owner, source=self.source, nation_count=2, nation_prefix="other")
        with self.assertRaisesMessage(ValueError, "fjerner et land"):
            adaptation_details(party, removed)

    def test_stale_adaptation_preview_rejected_after_new_join_and_different_map_blocked(self):
        party = self.party()
        _, adapted = fixture_setup(self.owner, source=self.source, nation_count=3)
        stale = party.admission_revision
        join_party(party.pk, self.alice, nation="country0")
        with self.assertRaisesMessage(ValueError, "etter forhåndsvisningen"):
            adapt_party(party.pk, self.owner, adapted.pk, party_revision=stale, setup_revision=adapted.revision)
        _, other = fixture_setup(self.owner, nation_count=2)
        with self.assertRaisesMessage(ValueError, "samme låste kartversjon"):
            adaptation_details(party, other)
        party.refresh_from_db()
        self.assertEqual(len(party.setup_snapshot["nations"]), 2)

    def test_concurrent_database_errors_return_user_message_and_not_server_error(self):
        party = self.party()
        self.client.force_login(self.alice)
        with patch("home.party_service.join_party", side_effect=OperationalError("database is locked")):
            response = self.client.post(reverse("party_join", kwargs={"party_id": party.pk}), {"nation": "country0"}, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "En annen påmelding eller endring skjer samtidig")

    def test_automatic_start_and_unbounded_phase_duration_are_rejected(self):
        self.assertFalse(PartySettingsForm(settings_data(start_mode="automatic")).is_valid())
        self.assertFalse(PartySettingsForm(settings_data(movement_days=10 ** 20)).is_valid())
        self.client.logout()
        self.assertEqual(self.client.get(reverse("party_create")).status_code, 302)


class AdmissionConcurrencyTests(TransactionTestCase):
    def test_simultaneous_last_country_claim_leaves_exactly_one_participant(self):
        owner = get_user_model().objects.create_user("organizer")
        source, setup = fixture_setup(owner, nation_count=2)
        party = open_registration(fixture_draft(owner, source, setup).pk, owner)
        first = get_user_model().objects.create_user("first")
        users = [get_user_model().objects.create_user("contender1"), get_user_model().objects.create_user("contender2")]
        join_party(party.pk, first, nation="country0")
        barrier = Barrier(2)

        def attempt(user):
            close_old_connections()
            barrier.wait(timeout=5)
            try:
                join_party(party.pk, user, nation="country1")
            except (ValueError, IntegrityError, OperationalError):
                return False
            finally:
                close_old_connections()
            return True

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(attempt, users))
        self.assertEqual(sum(outcomes), 1)
        self.assertEqual(party.participants.count(), 2)
        self.assertEqual(party.participants.filter(nation="country1").count(), 1)
