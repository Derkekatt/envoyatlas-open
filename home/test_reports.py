"""Report permissions, bounded evidence and explicit private case handling."""
from datetime import timedelta
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import OperationalError
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone

from .testing_helpers import VerifiedAdminClient
from . import chat_service as chat
from .chat_models import ChatMessage, PartyChatState
from .models import MapTemplate, Party, PartyParticipant, StartSetup
from .report_models import ModerationReport, ReportAudit, ReportEvidence, ReportNote
from .report_service import ReportError, delete_report, purge_closed_reports, submit_report, target_for, update_report


class ReportTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model()
        self.alice = users.objects.create_user("report-alice", email="private-alice@example.test")
        self.bob = users.objects.create_user("report-bob", email="private-bob@example.test")
        self.charlie = users.objects.create_user("report-charlie")
        self.admin = users.objects.create_superuser("report-admin", "private-admin@example.test", "unused-test-secret")
        self.staff = users.objects.create_user("report-staff", is_staff=True)
        self.reviewer = users.objects.create_user("report-reviewer", is_staff=True)
        self.reviewer.user_permissions.add(Permission.objects.get(content_type__app_label="home", codename="review_report"))
        self.party = Party.objects.create(owner=self.admin, name="Fortrolig parti", access="password", victory_sc=3,
            registration_deadline=timezone.now()+timedelta(days=2), setup_snapshot={"nations": [
                {"id": "a", "name": "Land A"}, {"id": "b", "name": "Land B"}, {"id": "c", "name": "Land C"}]},
            position_data={"units": {"secret-place": {"nation": "a", "type": "Army"}}})
        self.a = PartyParticipant.objects.create(party=self.party, user=self.alice, nation="a")
        self.b = PartyParticipant.objects.create(party=self.party, user=self.bob, nation="b")
        self.c = PartyParticipant.objects.create(party=self.party, user=self.charlie, nation="c")
        self.now = timezone.now()+timedelta(seconds=1)
        self.private = chat.act(self.party.pk, self.alice, {"action": "create", "user_ids": [f"p{self.b.pk}"]}, now=self.now)["conversation_id"]
        self.client.force_login(self.alice)

    def send(self, text="En konkret melding", user=None, conversation=None):
        self.now += timedelta(seconds=1)
        return chat.act(self.party.pk, user or self.bob, {"action": "send", "conversation_id": conversation or self.private,
            "text": text, "client_id": str(uuid.uuid4())}, now=self.now)["message"]["id"]

    def report(self, message=None, **overrides):
        defaults = {"user": self.alice, "kind": "message", "target_id": message or self.send(), "category": "harassment",
                    "description": "Beskrivelse av den konkrete hendelsen."}
        defaults.update(overrides)
        return submit_report(**defaults)[0]

    def test_private_message_requires_actual_membership_not_admin_or_organizer(self):
        message = self.send("Privat samtaletekst")
        url = reverse("report_create", args=["message", message])
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertNotContains(self.client.get(url), "Privat samtaletekst")
        for user in (self.charlie, self.admin, self.staff):
            self.client.force_login(user)
            self.assertEqual(self.client.get(url).status_code, 404)
            self.assertEqual(self.client.post(url, {"category": "language", "description": "Konstruert rapporttekst."}).status_code, 404)
        self.assertEqual(ModerationReport.objects.count(), 0)

    def test_message_snapshot_is_bounded_survives_message_removal_and_has_no_orders_or_email(self):
        ids = [self.send(f"Avgrenset melding {i}") for i in range(10)]
        other = chat.overview(self.party.pk, self.alice)["conversations"][0]["id"]
        self.send("ANNEN-SAMTALE-HEMMELIG", self.alice, other)
        report = self.report(ids[5])
        ChatMessage.objects.filter(pk__in=ids).delete()
        evidence = ReportEvidence.objects.get(report=report).snapshot
        self.assertEqual([row["id"] for row in evidence["messages"]], ids[3:8])
        self.assertEqual(sum(row["reported"] for row in evidence["messages"]), 1)
        serialized = str(evidence)
        for private in ["private-bob@example", "ANNEN-SAMTALE-HEMMELIG", "secret-place", "orders", "password_hash"]:
            self.assertNotIn(private, serialized)
        self.client.force_login(self.reviewer)
        response = self.client.get(reverse("moderation_report_evidence", args=[report.pk]))
        self.assertContains(response, "Avgrenset melding 5")
        self.assertEqual(response["Cache-Control"], "no-store, private")
        self.assertTrue(ReportAudit.objects.filter(case_id=report.pk, actor=self.reviewer, action="evidence_view").exists())

    def test_private_evidence_is_not_a_general_chat_search_endpoint(self):
        report = self.report()
        self.client.force_login(self.reviewer)
        response = self.client.get(reverse("moderation_report_evidence", args=[report.pk]), {"message_id": 99999, "conversation_id": uuid.uuid4()})
        self.assertContains(response, "En konkret melding")
        self.assertNotIn("conversation_id", response.context["evidence"])
        # Moderation permissions never grant ordinary access to the chat API.
        self.assertEqual(self.client.get(reverse("party_chat_messages", args=[self.party.pk, self.private])).status_code, 403)

    def test_new_member_cannot_report_or_capture_prejoin_history(self):
        group = chat.act(self.party.pk, self.alice, {"action": "create", "user_ids": [f"p{self.b.pk}", f"p{self.c.pk}"]}, now=self.now)["conversation_id"]
        # Bob is taken out, a message is written, and Bob is added back: his
        # new membership starts after that message.
        self.now += timedelta(seconds=1)
        chat.act(self.party.pk, self.alice, {"action": "remove", "conversation_id": group, "user_id": f"p{self.b.pk}"}, now=self.now)
        old = self.send("AVSLUTTET-VINDU-HEMMELIG", self.alice, group)
        self.now += timedelta(seconds=1)
        chat.act(self.party.pk, self.alice, {"action": "add", "conversation_id": group, "user_ids": [f"p{self.b.pk}"]}, now=self.now)
        current = self.send("Tilgjengelig ny melding", self.alice, group)
        with self.assertRaisesMessage(Exception, "tilgjengelige"):
            target_for(self.bob, "message", old)
        report = self.report(current, user=self.bob)
        self.assertNotIn("AVSLUTTET-VINDU-HEMMELIG", str(report.evidence.snapshot))

    def test_anonymous_player_reports_use_party_local_alias_and_preserve_identity(self):
        self.party.rules = {"privacy": {"anonymous": True}}
        self.party.save(update_fields=["rules"])
        overview = chat.overview(self.party.pk, self.alice)
        bob = next(row for row in overview["participants"] if row["user_id"] == f"p{self.b.pk}")
        self.assertIn(f"/player/p{self.b.pk}/", bob["report_url"])
        self.assertNotIn("profile_url", bob)
        self.assertNotIn("report-bob", str(bob))
        report = self.report(kind="player", target_id=f"p{self.b.pk}", party_id=self.party.pk)
        self.assertEqual(report.reported_user, self.bob)
        self.assertIn("Land B", report.target_label)
        self.assertNotIn("report-bob", str(report.evidence.snapshot))
        self.assertEqual(self.client.get(reverse("report_create", args=["player", f"p{self.b.pk}"])+f"?party={uuid.uuid4()}").status_code, 404)

    def test_public_content_reporting_rejects_own_private_archived_or_forged_ids(self):
        item = MapTemplate.objects.create(owner=self.bob, name="Publisert kart", is_shared=True,
            published_data={"name": "Publisert navn", "description": "Offentlig beskrivelse"})
        report = self.report(kind="map", target_id=item.pk, category="content")
        self.assertEqual(report.target_label, "Publisert navn")
        item.is_shared = False
        item.save(update_fields=["is_shared"])
        url = reverse("report_create", args=["map", item.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        item.is_shared = True
        item.owner = self.alice
        item.save(update_fields=["is_shared", "owner"])
        self.assertEqual(self.client.get(url).status_code, 404)
        for kind, target_id in [("map", "garbage"), ("profile", "invalid"), ("message", "0"), ("unknown", "1")]:
            self.assertEqual(self.client.get(reverse("report_create", args=[kind, target_id])).status_code, 404)

    def test_public_setup_has_its_own_report_target(self):
        item = MapTemplate.objects.create(owner=self.bob, name="Grunnkart")
        setup = StartSetup.objects.create(owner=self.bob, map_template=item, name="Offentlig startoppsett", map_name="Kart", is_shared=True)
        report = self.report(kind="setup", target_id=setup.pk, category="content")
        self.assertEqual(report.reported_user, self.bob)
        self.assertEqual(report.target_kind, "setup")

    def test_published_party_report_is_distinct_from_private_player_conduct(self):
        private_url = reverse("report_create", args=["party", self.party.pk])
        self.assertEqual(self.client.get(private_url).status_code, 404)
        player = reverse("report_create", args=["player", f"p{self.b.pk}"])+f"?party={self.party.pk}"
        self.assertEqual(self.client.get(player).status_code, 200)
        self.party.access = "open"
        self.party.save(update_fields=["access"])
        self.assertEqual(self.client.get(private_url).status_code, 200)
        report = self.report(kind="party", target_id=self.party.pk, category="content")
        self.assertEqual(report.reported_user, self.admin)

    def test_report_confirmation_is_private_and_deduplicated(self):
        message = self.send()
        url = reverse("report_create", args=["message", message])
        body = {"category": "language", "description": "Upassende konkret melding."}
        first = self.client.post(url, body)
        second = self.client.post(url, body)
        self.assertEqual(first.url, second.url)
        self.assertEqual(ModerationReport.objects.count(), 1)
        response = self.client.get(first.url)
        self.assertContains(response, "R-")
        self.client.force_login(self.bob)
        self.assertEqual(self.client.get(first.url).status_code, 404)

    def test_report_rate_limit_is_per_user_without_automatic_sanctions(self):
        for i in range(5):
            self.report(self.send(f"Hendelse {i}"))
        with self.assertRaises(ReportError) as caught:
            self.report(self.send("Neste hendelse"))
        self.assertEqual(caught.exception.status, 429)
        from .account_models import AccountRestriction
        self.assertFalse(AccountRestriction.objects.filter(user=self.bob).exists())
        self.assertEqual(ModerationReport.objects.count(), 5)

    def test_ordinary_users_staff_without_permission_and_inactive_staff_cannot_review(self):
        report = self.report()
        for user in [self.alice, self.bob, self.staff]:
            self.client.force_login(user)
            for name in ["moderation_reports", "moderation_report", "moderation_report_evidence"]:
                url = reverse(name, args=[] if name == "moderation_reports" else [report.pk])
                self.assertEqual(self.client.get(url).status_code, 403)
        self.assertFalse(ReportAudit.objects.filter(action="evidence_view").exists())

    def test_staff_permission_requires_staff_flag(self):
        self.charlie.user_permissions.add(Permission.objects.get(content_type__app_label="home", codename="review_report"))
        self.client.force_login(self.charlie)
        self.assertEqual(self.client.get(reverse("moderation_reports")).status_code, 403)

    def test_case_workflow_filters_assignment_notes_decision_and_archive(self):
        report = self.report()
        self.client.force_login(self.reviewer)
        url = reverse("moderation_report", args=[report.pk])
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(ReportAudit.objects.filter(case_id=report.pk, action="case_view").exists())
        body = {"status": "resolved", "assigned_to": self.reviewer.pk, "decision": "Saken er vurdert og avsluttet.", "note": "Kun for moderatorer", "archived": "yes"}
        self.assertEqual(self.client.post(url, body).status_code, 302)
        report.refresh_from_db()
        self.assertEqual(report.status, "resolved")
        self.assertTrue(report.archived)
        self.assertEqual(report.assigned_to, self.reviewer)
        self.assertEqual(report.notes.get().text, "Kun for moderatorer")
        listing = self.client.get(reverse("moderation_reports"), {"archive": "yes", "user": "bob", "status": "resolved", "category": "harassment", "content": "Fortrolig"})
        self.assertContains(listing, report.case_number)
        self.assertNotContains(self.client.get(reverse("moderation_reports")), report.case_number)
        self.client.force_login(self.alice)
        confirmation = self.client.get(reverse("report_received", args=[report.pk]))
        self.assertNotContains(confirmation, "Kun for moderatorer")
        self.assertNotContains(confirmation, "Saken er vurdert")

    def test_resolution_requires_reason_and_assignee_must_be_authorized(self):
        report = self.report()
        with self.assertRaises(ReportError):
            update_report(self.admin, report.pk, status="rejected")
        from django.http import Http404
        with self.assertRaises(Http404):
            update_report(self.admin, report.pk, status="reviewing", assignee=self.staff.pk)
        report.refresh_from_db()
        self.assertEqual(report.status, "new")

    def test_report_deletion_erases_separate_evidence_notes_and_personal_context(self):
        report = self.report()
        update_report(self.reviewer, report.pk, status="reviewing", note="Internt hemmelig notat")
        case_id = report.pk
        delete_report(self.reviewer, case_id)
        self.assertFalse(ModerationReport.objects.filter(pk=case_id).exists())
        self.assertFalse(ReportEvidence.objects.filter(report_id=case_id).exists())
        self.assertFalse(ReportNote.objects.filter(report_id=case_id).exists())
        audit = ReportAudit.objects.get(case_id=case_id)
        self.assertEqual((audit.action, audit.actor_id), ("deleted", self.reviewer.pk))

    def test_closed_case_retention_purges_evidence_without_purging_open_cases(self):
        old = self.report()
        ModerationReport.objects.filter(pk=old.pk).update(closed_at=timezone.now()-timedelta(days=181), status="resolved")
        current = self.report(self.send("Annen dokumentasjon"))
        self.assertEqual(purge_closed_reports(), 1)
        self.assertFalse(ReportEvidence.objects.filter(report_id=old.pk).exists())
        self.assertTrue(ModerationReport.objects.filter(pk=current.pk).exists())
        self.assertEqual(ReportAudit.objects.get(case_id=old.pk).action, "retention_deleted")

    def test_user_can_open_public_profile_and_report_name_without_email(self):
        response = self.client.get(reverse("player_profile", args=[self.bob.pk]))
        self.assertContains(response, "Rapporter profil")
        self.assertNotContains(response, self.bob.email)
        self.assertNotContains(response, "private-admin")
        report = self.report(kind="profile", target_id=self.bob.pk, category="profile")
        self.assertEqual(report.reported_user, self.bob)
        self.assertNotIn(self.bob.email, str(report.evidence.snapshot))

    def test_expired_chat_cannot_be_reported_after_message_retention(self):
        message = self.send()
        self.party.status = "finished"
        self.party.save(update_fields=["status"])
        PartyChatState.objects.update_or_create(party=self.party, defaults={"closed_at": timezone.now()-timedelta(days=31),
            "delete_at": timezone.now()-timedelta(days=1), "retention_days": 30})
        self.assertEqual(self.client.get(reverse("report_create", args=["message", message])).status_code, 404)

    def test_private_evidence_is_not_shown_if_access_log_cannot_be_saved(self):
        report = self.report(self.send("PRIVAT-BEVIS-BARE-ETTER-LOGGING"))
        self.client.force_login(self.reviewer)
        with patch("home.report_views.audit_access", side_effect=OperationalError("database is locked")):
            response = self.client.get(reverse("moderation_report_evidence", args=[report.pk]))
        self.assertEqual(response.status_code, 409)
        self.assertNotContains(response, "PRIVAT-BEVIS-BARE-ETTER-LOGGING", status_code=409)
