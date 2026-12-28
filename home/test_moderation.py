"""Real account, catalogue and GoDip moderation boundaries."""
from copy import deepcopy
from datetime import timedelta
from unittest.mock import patch
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import uuid

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import close_old_connections
from .testing_helpers import NorwegianTestCase as TestCase, NorwegianTransactionTestCase as TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from .testing_helpers import VerifiedAdminClient
from . import chat_service as chat
from .account_models import AccountRestriction
from .account_security import active_restriction, restrict_account
from .gameplay import phase_key, process_due_parties, process_phase, save_order
from .models import Party, PartyParticipant, PhaseRecord
from .moderation_models import ModerationAction
from .moderation_service import (active_actions, active_chat_timeout, administer_party,
    guard_publication, issue_action, quarantine_content, revoke_action)
from .party_service import join_party, open_registration, start_party
from .profiles import public_profile, update_profile
from .test_parties import fixture_draft, fixture_setup


class ModerationTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model()
        self.admin = users.objects.create_superuser("moderation-admin", "", "unrelated-long-password")
        self.owner = users.objects.create_user("organizer")
        self.alice = users.objects.create_user("moderated-player")
        self.bob = users.objects.create_user("other-player")
        self.staff = users.objects.create_user("reviewer", is_staff=True)
        self.source, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.party = open_registration(fixture_draft(self.owner, self.source, self.setup).pk, self.owner)
        join_party(self.party.pk, self.alice, nation="country0")
        join_party(self.party.pk, self.bob, nation="country1")

    def issue(self, kind="chat_timeout", **kwargs):
        return issue_action(actor=self.admin, user=self.alice, kind=kind, reason="Forståelig begrunnelse",
            expires_at=timezone.now() + timedelta(hours=1), **kwargs)

    def run_party(self):
        self.party = start_party(self.party.pk, self.owner)

    def administer(self, action, key=None):
        self.party.refresh_from_db()
        return administer_party(actor=self.admin, party_id=self.party.pk, action=action,
            reason="Kontrollert administratorinngrep", expected_phase=key or phase_key(self.party),
            expected_status=self.party.status)

    def send(self, party=None):
        target = party or self.party
        common = chat.overview(target.pk, self.alice)["conversations"][0]["id"]
        return chat.act(target.pk, self.alice, {"action": "send", "conversation_id": common,
            "text": "Melding", "client_id": str(uuid.uuid4())})

    def test_party_timeout_restricts_messages_only_in_selected_party_and_allows_orders(self):
        self.issue(party=self.party)
        self.run_party()
        with self.assertRaisesMessage(chat.ChatError, "dette partiet"):
            self.send()
        save_order(self.party.pk, self.alice, "country0", {"kind": "hold", "from": "r0"}, phase_key(self.party))
        second = open_registration(fixture_draft(self.owner, self.source, self.setup, name="Et annet parti").pk, self.owner)
        join_party(second.pk, self.alice, nation="country0")
        self.assertIn("message", self.send(second))

    def test_global_timeout_expires_without_deletion_and_can_be_revoked(self):
        action = self.issue()
        with self.assertRaisesMessage(chat.ChatError, "hele nettsiden"):
            self.send()
        with patch("home.moderation_service.timezone.now", return_value=timezone.now() + timedelta(hours=2)):
            self.assertIsNone(active_chat_timeout(self.alice, self.party))
        revoke_action(actor=self.admin, action_id=action.pk, reason="Feilvurderingen er rettet.")
        self.assertIn("message", self.send())
        self.assertEqual(ModerationAction.objects.filter(reversal_of=action).count(), 1)
        self.assertTrue(ModerationAction.objects.filter(pk=action.pk).exists())

    def test_temporary_ban_old_session_support_access_and_revoke_preserve_game(self):
        self.run_party()
        saved = deepcopy((self.party.position_data, self.party.map_snapshot))
        self.client.force_login(self.alice)
        action = self.issue("suspended")
        response = self.client.get(reverse("support_home"))
        self.assertEqual(response.status_code, 200)
        response = self.client.get(reverse("party_play", kwargs={"party_id": self.party.pk}))
        self.assertEqual(response.status_code, 403)
        self.assertContains(response, "Forståelig begrunnelse", status_code=403)
        self.assertNotIn("_auth_user_id", self.client.session)
        revoke_action(actor=self.admin, action_id=action.pk, reason="Opphevet etter gjennomgang.")
        self.assertIsNone(active_restriction(self.alice))
        self.party.refresh_from_db()
        self.assertEqual((self.party.position_data, self.party.map_snapshot), saved)
        self.assertEqual(self.party.participants.count(), 2)

    def test_old_ban_cannot_clear_new_replacement_and_history_is_immutable(self):
        old = self.issue("suspended")
        newer = self.issue("banned")
        self.assertIsNotNone(old.reversal)
        with self.assertRaisesMessage(ValueError, "allerede"):
            revoke_action(actor=self.admin, action_id=old.pk, reason="Gammelt vedtak.")
        self.assertEqual(active_restriction(self.alice).kind, "banned")
        self.assertIsNone(newer.expires_at)
        old.reason = "Overskriv forsøk"
        with self.assertRaisesMessage(ValueError, "overskrives"):
            old.save()

    def test_warning_notice_visible_only_to_affected_user_and_has_no_reporter(self):
        self.issue("warning")
        self.client.force_login(self.alice)
        self.assertContains(self.client.get(reverse("moderation_notices")), "Forståelig begrunnelse")
        self.client.force_login(self.bob)
        self.assertNotContains(self.client.get(reverse("moderation_notices")), "Forståelig begrunnelse")
        self.assertIsNone(active_restriction(self.alice))

    def test_required_name_change_is_enforced_then_cleared_by_real_profile_update(self):
        self.issue("name_change")
        self.client.force_login(self.alice)
        self.assertRedirects(self.client.get(reverse("party_find")), reverse("account"))
        self.assertContains(self.client.get(reverse("account")), "krever at du velger et nytt visningsnavn")
        with self.assertRaisesMessage(ValueError, "nytt visningsnavn"):
            update_profile(self.alice, display_name=f"Spiller {self.alice.pk}", show_presence=True)
        update_profile(self.alice, display_name="Et passende nytt navn", show_presence=True)
        self.assertFalse(active_actions(kind="name_change", user=self.alice).exists())
        self.assertEqual(self.client.get(reverse("party_find")).status_code, 200)

    def test_role_badge_is_server_controlled_and_anonymous_parties_hide_it(self):
        update_profile(self.alice, display_name="Site(Admin)", show_presence=True)
        self.assertEqual(public_profile(self.alice)["role_label"], "")
        self.assertEqual(public_profile(self.admin)["role_label"], "Administrator")
        self.party.rules = {"privacy": {"anonymous": True}}
        self.assertEqual(public_profile(self.admin, party=self.party, nation="country0")["role_label"], "")

    def test_quarantine_hides_public_content_blocks_republish_and_preserves_snapshots(self):
        self.run_party()
        self.source.is_shared = True
        self.source.published_data = {"name": self.source.name, "map_data": self.source.map_data,
                                      "geometry_data": self.source.geometry_data}
        self.source.save()
        before = deepcopy((self.party.map_snapshot, self.party.setup_snapshot))
        action = quarantine_content(actor=self.admin, kind="map", target_id=self.source.pk, reason="Skjult etter vurdering.")
        self.client.force_login(self.bob)
        url = reverse("catalog_detail", kwargs={"kind": "map", "target_id": self.source.pk})
        self.assertEqual(self.client.get(url).status_code, 404)
        with self.assertRaisesMessage(ValueError, "karantene"):
            guard_publication("map", self.source.pk)
        self.client.force_login(self.owner)
        self.client.post(reverse("map_share", kwargs={"map_id": self.source.pk}), {"shared": "yes"})
        self.source.refresh_from_db()
        self.assertFalse(self.source.is_shared)
        self.assertTrue(self.source.published_data)
        self.party.refresh_from_db()
        self.assertEqual(before, (self.party.map_snapshot, self.party.setup_snapshot))
        revoke_action(actor=self.admin, action_id=action.pk, reason="Karantene omgjort.")
        self.source.refresh_from_db()
        self.assertTrue(self.source.is_shared)
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_setup_quarantine_blocks_picker_and_cannot_restore_archived_content(self):
        self.setup.is_shared = True
        self.setup.save()
        action = quarantine_content(actor=self.admin, kind="setup", target_id=self.setup.pk, reason="Publisering undersøkes.")
        from .catalog import available_setups
        self.assertFalse(available_setups(self.bob).filter(pk=self.setup.pk).exists())
        self.setup.archived_at = timezone.now()
        self.setup.save(update_fields=["archived_at"])
        revoke_action(actor=self.admin, action_id=action.pk, reason="Avsluttet.")
        self.setup.refresh_from_db()
        self.assertFalse(self.setup.is_shared)

    def test_quarantine_restore_uses_original_publication_after_private_edit_and_archive_restore(self):
        from .catalog import published_setup
        for kind, target in (("map", self.source), ("setup", self.setup)):
            target.is_shared = True
            target.published_data = ({"name": "Offentlig kartversjon", "description": "Offentlig tekst",
                "map_data": deepcopy(target.map_data), "geometry_data": deepcopy(target.geometry_data)}
                if kind == "map" else published_setup(target))
            target.save()
            frozen = deepcopy(target.published_data)
            action = quarantine_content(actor=self.admin, kind=kind, target_id=target.pk, reason="Midlertidig vurdering.")
            self.client.force_login(self.owner)
            remove = reverse("map_remove", kwargs={"map_id": target.pk}) if kind == "map" else reverse("setup_remove", kwargs={"setup_id": target.pk})
            restore = reverse("map_restore", kwargs={"map_id": target.pk}) if kind == "map" else reverse("setup_restore", kwargs={"setup_id": target.pk})
            self.assertEqual(self.client.post(remove, {"action": "archive", "confirm": "yes"}).status_code, 302)
            self.assertEqual(self.client.post(restore).status_code, 302)
            target.refresh_from_db()
            target.name = "HEMMELIG NYTT UTKAST"
            target.published_data = {}
            if kind == "map":
                target.map_data["regions"][0]["name"] = "Privat redigering"
            else:
                target.setup_data["nations"][0]["name"] = "Privat landnavn"
            target.save()
            revoke_action(actor=self.admin, action_id=action.pk, reason="Tidligere publisering godkjent.")
            target.refresh_from_db()
            self.assertEqual(target.published_data, frozen)
            self.assertTrue(target.is_shared)
            self.assertEqual(target.name, "HEMMELIG NYTT UTKAST")

    def test_quarantine_blocks_official_publication_even_when_builtin_stays_true(self):
        self.source.is_builtin = True
        self.source.save()
        action = quarantine_content(actor=self.admin, kind="map", target_id=self.source.pk, reason="Offentlig innhold vurderes.")
        self.client.force_login(self.bob)
        url = reverse("catalog_detail", kwargs={"kind": "map", "target_id": self.source.pk})
        self.assertEqual(self.client.get(url).status_code, 404)
        self.source.refresh_from_db()
        self.assertTrue(self.source.is_builtin)
        revoke_action(actor=self.admin, action_id=action.pk, reason="Godkjent publisering.")
        self.assertEqual(self.client.get(url).status_code, 200)

    def test_admin_dashboard_and_forms_require_csrf_confirmation_and_duration(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get(reverse("moderation_dashboard")).status_code, 200)
        url = reverse("moderation_user", kwargs={"user_id": self.alice.pk})
        self.assertEqual(self.client.get(url).status_code, 200)
        response = self.client.post(url, {"kind": "chat_timeout", "reason": "Ingen varighet", "confirm": "on"})
        self.assertContains(response, "Oppgi varighet")
        self.assertFalse(ModerationAction.objects.exists())
        csrf_client = VerifiedAdminClient(enforce_csrf_checks=True)
        csrf_client.force_login(self.admin)
        self.assertEqual(csrf_client.post(url, {"kind": "warning", "reason": "Ingen CSRF", "confirm": "on"}).status_code, 403)
        response = self.client.post(url, {"kind": "chat_timeout", "reason": "Tydelig begrunnelse", "confirm": "on", "duration_hours": "0.5"})
        self.assertRedirects(response, reverse("moderation_sanctions"))
        self.assertTrue(active_chat_timeout(self.alice, self.party))

    def test_ordinary_organizer_and_report_staff_cannot_perform_admin_actions(self):
        self.staff.user_permissions.add(Permission.objects.get(codename="review_report"))
        for user in (self.owner, self.alice, self.staff):
            self.client.force_login(user)
            for name, kwargs in [("moderation_sanctions", {}), ("moderation_user", {"user_id": self.alice.pk}),
                    ("moderation_party", {"party_id": self.party.pk, "action": "cancel"})]:
                self.assertEqual(self.client.get(reverse(name, kwargs=kwargs)).status_code, 403)
                self.assertEqual(self.client.post(reverse(name, kwargs=kwargs), {"confirm": "on", "reason": "Forsøk"}).status_code, 403)
            with self.assertRaises(PermissionError):
                administer_party(actor=user, party_id=self.party.pk, action="cancel", reason="Forsøk",
                    expected_phase=phase_key(self.party), expected_status=self.party.status)
        self.party.refresh_from_db()
        self.assertEqual(self.party.status, "waiting")

    def test_confirmation_is_required_and_get_does_not_mutate_or_show_secret_orders(self):
        self.run_party()
        save_order(self.party.pk, self.alice, "country0", {"kind": "move", "from": "r0", "to": "r1"}, phase_key(self.party))
        self.client.force_login(self.admin)
        url = reverse("moderation_party", kwargs={"party_id": self.party.pk, "action": "phase"})
        before = deepcopy(self.party.position_data)
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertNotIn("orders", response.context)
        self.assertFalse(ModerationAction.objects.exists())
        self.client.post(url, {"reason": "Mangler bekreftelse", "expected_phase": phase_key(self.party), "expected_status": "running"})
        self.party.refresh_from_db()
        self.assertEqual(self.party.position_data, before)

    def test_superuser_forces_real_ordinary_godip_phase_once_and_worker_does_not_repeat(self):
        self.run_party()
        original = phase_key(self.party)
        save_order(self.party.pk, self.alice, "country0", {"kind": "move", "from": "r0", "to": "r1"}, original)
        save_order(self.party.pk, self.bob, "country1", {"kind": "move", "from": "r1", "to": "r2"}, original)
        decision = self.administer("phase", original)
        self.party.refresh_from_db()
        self.assertEqual(self.party.position_data["units"]["r1"]["nation"], "country0")
        self.assertEqual(self.party.position_data["units"]["r2"]["nation"], "country1")
        self.assertEqual(PhaseRecord.objects.filter(party=self.party, phase_key=original).count(), 1)
        self.assertEqual(decision.kind, "party_phase")
        with self.assertRaisesMessage(ValueError, "endret"):
            self.administer("phase", original)
        self.assertEqual(process_due_parties()["processed"], 0)
        self.assertTrue(self.party.events.filter(kind="moderation").exists())

    def test_victory_check_follows_configured_rules_instead_of_sc_leader(self):
        self.run_party()
        self.party.rules = {**self.party.rules, "victory": {"sc": None, "territories": None,
            "movement_limit": 5, "full": False, "surrender": False}}
        self.party.position_data["supply_centers"] = {"r0": "country0", "r1": "country0", "r2": "country0"}
        self.party.save()
        decision = self.administer("victory")
        self.assertFalse(decision.details["won"])
        self.party.refresh_from_db()
        self.assertEqual(self.party.status, "running")
        self.party.movement_count = 5
        self.party.save(update_fields=["movement_count"])
        decision = self.administer("victory")
        self.assertTrue(decision.details["won"])
        self.party.refresh_from_db()
        self.assertEqual(self.party.status, "finished")
        self.assertEqual(self.party.result["winners"], ["country0"])
        self.assertEqual(self.party.result["condition"], "movement_limit")

    def test_victory_is_deferred_during_retreat(self):
        self.run_party()
        self.party.position_data["phase"]["type"] = "Retreat"
        self.party.position_data["supply_centers"] = {"r0": "country0", "r1": "country0", "r2": "country0"}
        self.party.save()
        decision = self.administer("victory")
        self.assertTrue(decision.details["pending_retreat"])
        self.assertFalse(decision.details["won"])

    def test_cancel_is_cancelled_with_reason_not_won_and_participant_event_is_recorded(self):
        self.run_party()
        saved_units = deepcopy(self.party.position_data["units"])
        self.administer("cancel")
        self.party.refresh_from_db()
        self.assertEqual(self.party.status, "cancelled")
        self.assertIsNone(self.party.phase_deadline)
        self.assertNotIn("winners", self.party.result)
        self.assertEqual(self.party.position_data["units"], saved_units)
        self.assertIn("administratorinngrep", self.party.result["cancellation_reason"])
        self.assertTrue(self.party.events.filter(kind="moderation").exists())


class ModerationConcurrencyTests(TransactionTestCase):
    def test_admin_and_deadline_worker_share_one_phase_resolution(self):
        users = get_user_model()
        admin = users.objects.create_superuser("phase-admin", "", "unrelated-long-password")
        owner = users.objects.create_user("phase-owner")
        alice, bob = users.objects.create_user("phase-alice"), users.objects.create_user("phase-bob")
        source, setup = fixture_setup(owner, region_count=4, nation_count=2)
        party = open_registration(fixture_draft(owner, source, setup).pk, owner)
        join_party(party.pk, alice, nation="country0")
        join_party(party.pk, bob, nation="country1")
        party = start_party(party.pk, owner)
        key = phase_key(party)
        Party.objects.filter(pk=party.pk).update(phase_deadline=timezone.now() - timedelta(seconds=1))
        gate = Barrier(2)

        def run(admin_action):
            close_old_connections()
            try:
                gate.wait(timeout=10)
                if admin_action:
                    try:
                        return administer_party(actor=admin, party_id=party.pk, action="phase", reason="Samtidig test",
                            expected_phase=key, expected_status="running").kind
                    except ValueError as error:
                        return str(error)
                return process_due_parties()
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(run, True)
            second = pool.submit(run, False)
            results = [first.result(timeout=30), second.result(timeout=30)]
        party.refresh_from_db()
        self.assertEqual(PhaseRecord.objects.filter(party=party, phase_key=key).count(), 1, results)
        self.assertEqual(party.movement_count, 1, results)
        self.assertNotEqual(phase_key(party), key)
        self.assertEqual(process_due_parties()["processed"], 0)

