"""Chat integrates with normal admission/lifecycle without changing orders."""
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import OperationalError
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone

from .chat_service import act, overview
from .models import ChatMembership, PartyChatState
from .party_rules import evaluate_victory
from .party_service import cancel_party, join_party, leave_party, open_registration
from .test_parties import fixture_draft, fixture_setup


class ChatIntegrationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.alice = get_user_model().objects.create_user("chat-integration-alice")
        cls.bob = get_user_model().objects.create_user("chat-integration-bob")
        cls.carol = get_user_model().objects.create_user("chat-integration-carol")
        source, setup = fixture_setup(cls.alice, region_count=4, nation_count=3)
        draft = fixture_draft(cls.alice, source, setup)
        cls.party = open_registration(draft.pk, cls.alice)
        for i, user in enumerate([cls.alice, cls.bob, cls.carol]):
            join_party(cls.party.pk, user, nation=f"country{i}")

    def test_chat_page_and_data_have_distinct_routes_and_no_duplicate_script(self):
        self.client.force_login(self.alice)
        page = self.client.get(reverse("party_chat", kwargs={"party_id": self.party.pk}))
        self.assertEqual(page.status_code, 200)
        self.assertIn("text/html", page["Content-Type"])
        self.assertEqual(page.content.count(b'src="/static/home/party-chat.js"'), 1)
        data = self.client.get(reverse("party_chat_data", kwargs={"party_id": self.party.pk}))
        self.assertEqual(data.status_code, 200)
        self.assertIn("application/json", data["Content-Type"])

    def test_organizer_without_a_seat_never_gets_chat_component(self):
        leave_party(self.party.pk, self.alice)
        self.client.force_login(self.alice)
        lobby = self.client.get(reverse("party_lobby", kwargs={"party_id": self.party.pk}))
        self.assertEqual(lobby.status_code, 200)
        self.assertNotContains(lobby, 'id="party-chat"')
        self.assertEqual(self.client.get(reverse("party_chat", kwargs={"party_id": self.party.pk})).status_code, 403)

    def test_real_party_leave_revokes_group_and_hands_off_administration(self):
        people = {row["display_name"]: row["user_id"] for row in overview(self.party.pk, self.alice)["participants"]}
        group = act(self.party.pk, self.alice, {"action": "create", "user_ids": [people[self.bob.username], people[self.carol.username]]})["conversation_id"]
        # Added straight into the group; there is no invitation to accept.
        self.assertIn(group, [row["id"] for row in overview(self.party.pk, self.bob)["conversations"]])
        leave_party(self.party.pk, self.alice)
        self.assertIsNotNone(ChatMembership.objects.get(conversation_id=group, user=self.alice).left_at)
        self.assertEqual(ChatMembership.objects.get(conversation_id=group, user=self.bob).role, "admin")
        join_party(self.party.pk, self.alice, nation="country0")
        self.assertNotIn(group, [row["id"] for row in overview(self.party.pk, self.alice)["conversations"]])

    def test_cancel_schedules_fixed_retention_without_relying_on_updated_at(self):
        cancel_party(self.party.pk, self.alice)
        state = PartyChatState.objects.get(party=self.party)
        self.assertIsNotNone(state.closed_at)
        self.assertEqual(state.delete_at - state.closed_at, timedelta(days=state.retention_days))
        deadline = state.delete_at
        self.party.refresh_from_db()
        self.party.description = "Senere metadata endrer ikke fristen"
        self.party.save(update_fields=["description", "updated_at"])
        overview(self.party.pk, self.bob)
        state.refresh_from_db()
        self.assertEqual(state.delete_at, deadline)

    def test_victory_transition_creates_chat_deadline_at_actual_finish(self):
        self.party.status = "running"
        self.party.rules["victory"] = {"sc": 1}
        self.party.position_data = {"supply_centers": {"r0": "country0"}}
        ended = timezone.now()
        self.assertTrue(evaluate_victory(self.party, check_sc=True, now=ended))
        self.assertEqual(PartyChatState.objects.get(party=self.party).closed_at, ended)

    def test_cleanup_failure_cannot_stop_game_worker(self):
        output = StringIO()
        # This tests cleanup recovery inside TestCase's transaction; real
        # connection turnover belongs to the worker subprocess smoke test.
        with patch("home.management.commands.run_game_worker.close_old_connections"), patch(
            "home.management.commands.run_game_worker.tick_auto_starts", return_value={"started": 0, "errors": []}), patch(
            "home.management.commands.run_game_worker.process_due_parties", return_value={"processed": 0, "errors": 0}
        ) as phases, patch("home.management.commands.run_game_worker.purge_due_chats", side_effect=OperationalError("database is locked")):
            with self.assertLogs("home.management.commands.run_game_worker", level="ERROR"):
                call_command("run_game_worker", once=True, stdout=output)
        phases.assert_called_once()
        self.assertIn("chat-opprydding utsatt", output.getvalue())
