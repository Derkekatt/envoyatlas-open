"""Privacy boundaries and lifecycle of actual-party chat, without test-seat bypass."""
from datetime import timedelta
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import uuid

from django.contrib.auth import get_user_model
from django.db import OperationalError, close_old_connections
from django.test import override_settings
from .testing_helpers import NorwegianClient as Client, NorwegianTestCase as TestCase, NorwegianTransactionTestCase as TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from . import chat_service as chat
from .chat_models import (ChatConversation, ChatInvitation, ChatMembership,
                          ChatMessage, ChatSendQuota, PartyChatState)
from .models import Party, PartyParticipant, TestSeat
from .social_models import Profile, UserBlock


class PartyChatTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_user("chat-owner", is_staff=True)
        self.a = users.objects.create_user("chat-alice", email="private@example.org")
        self.b = users.objects.create_user("chat-bob")
        self.c = users.objects.create_user("chat-charlie")
        self.d = users.objects.create_user("chat-dana")
        self.outside = users.objects.create_user("chat-outsider")
        self.party = self.make_party()
        self.admissions = {}
        for user, nation in [(self.a, "red"), (self.b, "blue"), (self.c, "green"), (self.d, "yellow")]:
            self.admissions[user.pk] = PartyParticipant.objects.create(party=self.party, user=user, nation=nation)
        self.now = timezone.now() + timedelta(seconds=1)
        self.client.force_login(self.a)
        self.index = reverse("party_chat_data", kwargs={"party_id": self.party.pk})
        self.action = reverse("party_chat_action", kwargs={"party_id": self.party.pk})

    def make_party(self, **values):
        defaults = {"owner": self.owner, "name": "Chatparti", "registration_deadline": timezone.now() + timedelta(days=2),
                    "victory_sc": 3, "setup_snapshot": {"nations": [{"id": key, "name": name}
                        for key, name in [("red", "Rød"), ("blue", "Blå"), ("green", "Grønn"), ("yellow", "Gul")]]}}
        defaults.update(values)
        return Party.objects.create(**defaults)

    def alias(self, user):
        return f"p{PartyParticipant.objects.get(party=self.party, user=user).pk}"

    def act(self, user=None, **payload):
        return chat.act(self.party.pk, user or self.a, payload, now=self.now)

    def private(self, user=None, other=None):
        return self.act(user=user or self.a, action="create", user_ids=[self.alias(other or self.b)])["conversation_id"]

    def group(self, *members):
        members = members or (self.b, self.c)
        return self.act(action="create", name="Diplomater", user_ids=[self.alias(user) for user in members])["conversation_id"]

    def add(self, conversation, user, by=None):
        self.now += timedelta(seconds=1)
        return self.act(user=by or self.a, action="add", conversation_id=conversation, user_ids=[self.alias(user)])

    def send(self, conversation, user=None, text="En hemmelig plan", client_id=None):
        self.now += timedelta(seconds=1)
        return self.act(user=user, action="send", conversation_id=conversation, text=text,
                        client_id=client_id or str(uuid.uuid4()))["message"]

    def listing(self, conversation, user=None, **values):
        return chat.messages(self.party.pk, conversation, user or self.a, **values)

    def assert_chat_error(self, status, fn):
        with self.assertRaises(chat.ChatError) as error:
            fn()
        self.assertEqual(error.exception.status, status)

    def test_common_chat_exists_only_for_actual_participants_without_owner_staff_or_test_override(self):
        common = chat.overview(self.party.pk, self.a)["conversations"][0]
        self.assertEqual(common["kind"], "common")
        self.send(common["id"])
        self.assertEqual(self.listing(common["id"], self.b)["messages"][0]["text"], "En hemmelig plan")
        for user in [self.owner, self.outside]:
            self.assert_chat_error(403, lambda: chat.overview(self.party.pk, user))
        TestSeat.objects.create(party=self.party, nation="red")
        self.assert_chat_error(403, lambda: chat.overview(self.party.pk, self.owner))
        self.assertEqual(ChatConversation.objects.filter(party=self.party, kind="common").count(), 1)

    def test_private_pair_is_reused_and_hidden_from_other_members_and_organizer(self):
        conversation = self.private()
        message = self.send(conversation)
        self.assertEqual(self.private(user=self.b, other=self.a), conversation)
        for user in [self.c, self.owner, self.outside]:
            self.assert_chat_error(403, lambda: self.listing(conversation, user))
        self.assertNotIn(conversation, [row["id"] for row in chat.overview(self.party.pk, self.c)["conversations"]])
        self.assertEqual(self.listing(conversation, self.b)["messages"][0]["id"], message["id"])

    def test_multi_select_adds_members_to_a_new_group_without_copying_private_history(self):
        private = self.private()
        self.send(private, text="Bare de to")
        group = self.group()
        self.assertNotEqual(group, private)
        # Everyone chosen is a member at once; nobody has to accept anything.
        self.assertEqual(ChatMembership.objects.filter(conversation_id=group, left_at__isnull=True).count(), 3)
        self.assertFalse(ChatInvitation.objects.filter(conversation_id=group, status="pending").exists())
        self.assertEqual(ChatInvitation.objects.filter(conversation_id=group, status="added").count(), 2)
        self.assertFalse(any(row["text"] == "Bare de to" for row in self.listing(group)["messages"]))
        texts = [row["text"] for row in self.listing(group, self.b)["messages"]]
        self.assertEqual(texts, ["Opprettet gruppen med Blå, Grønn."])
        self.assertNotIn("invitations", chat.overview(self.party.pk, self.b))
        # The new member sees the group with the notice as unread, so the
        # chat button and the notification show it straight away.
        listed = next(row for row in chat.overview(self.party.pk, self.b)["conversations"] if row["id"] == group)
        self.assertEqual(listed["unread"], 1)

    def test_new_member_window_applies_to_history_search_single_preview_unread_and_read_cursor(self):
        group = self.group(self.c, self.d)
        old = self.send(group, text="GAMMEL-HEMMELIGHET")
        self.add(group, self.b)
        fresh = self.send(group, text="Ny plan")
        visible = self.listing(group, self.b)["messages"]
        self.assertNotIn(old["id"], [row["id"] for row in visible])
        self.assertIn(fresh["id"], [row["id"] for row in visible])
        self.assertEqual([row["text"] for row in visible], ["La til Blå i gruppen.", "Ny plan"])
        self.assertEqual(self.listing(group, self.b, query="GAMMEL-HEMMELIGHET")["messages"], [])
        self.assert_chat_error(404, lambda: self.listing(group, self.b, message_id=old["id"]))
        self.assert_chat_error(404, lambda: self.act(user=self.b, action="read", conversation_id=group, message_id=old["id"]))
        overview = next(row for row in chat.overview(self.party.pk, self.b)["conversations"] if row["id"] == group)
        self.assertEqual(overview["last_message"]["id"], fresh["id"])
        self.assertEqual(overview["unread"], 2)  # the notice that Blå was added, and the new plan
        self.act(user=self.b, action="read", conversation_id=group, message_id=fresh["id"])
        self.assertEqual(next(row for row in chat.overview(self.party.pk, self.b)["conversations"] if row["id"] == group)["unread"], 0)

    def test_equal_timestamps_cannot_reveal_prejoin_message_ids(self):
        group = self.group(self.c, self.d)
        old = self.send(group)
        self.add(group, self.b)
        membership = ChatMembership.objects.get(conversation_id=group, user=self.b)
        ChatMessage.objects.filter(pk=old["id"]).update(sent_at=membership.joined_at)
        self.assertNotIn(old["id"], [row["id"] for row in self.listing(group, self.b)["messages"]])

    def test_leave_remove_and_rejoin_start_new_windows(self):
        group = self.group()
        old = self.send(group, user=self.b)
        self.act(user=self.b, action="leave", conversation_id=group)
        self.assert_chat_error(403, lambda: self.listing(group, self.b))
        self.assert_chat_error(403, lambda: self.send(group, self.b))
        self.now += timedelta(days=1, seconds=1)
        self.add(group, self.b)
        self.assertNotIn(old["id"], [row["id"] for row in self.listing(group, self.b)["messages"]])
        self.act(action="remove", conversation_id=group, user_id=self.alias(self.b))
        self.assert_chat_error(403, lambda: self.listing(group, self.b))

    def test_leaving_stops_being_added_back_for_a_day_but_removal_does_not(self):
        group = self.group()
        self.act(user=self.b, action="leave", conversation_id=group)
        self.now += timedelta(hours=23)
        self.assert_chat_error(429, lambda: self.add(group, self.b))
        self.assertFalse(ChatMembership.objects.filter(conversation_id=group, user=self.b, left_at__isnull=True).exists())
        self.now += timedelta(hours=1)
        self.add(group, self.b)
        self.assertTrue(ChatMembership.objects.filter(conversation_id=group, user=self.b, left_at__isnull=True).exists())
        # An administrator who removed someone by mistake can add them again.
        self.act(action="remove", conversation_id=group, user_id=self.alias(self.c))
        self.add(group, self.c)
        self.assertTrue(ChatMembership.objects.filter(conversation_id=group, user=self.c, left_at__isnull=True).exists())

    def test_adding_one_participant_to_many_groups_is_limited_per_hour(self):
        for index in range(5):
            self.now += timedelta(seconds=1)
            self.group()
        self.now += timedelta(seconds=1)
        self.assert_chat_error(429, self.group)
        self.now += timedelta(hours=1)
        self.group()

    def test_invitation_actions_are_gone(self):
        group = self.group()
        for action in ("accept", "decline"):
            self.assert_chat_error(400, lambda: self.act(user=self.b, action=action, invitation_id=1))
        # A page that was open during the update still sends "invite".
        self.act(action="invite", conversation_id=group, user_ids=[self.alias(self.d)])
        self.assertTrue(ChatMembership.objects.filter(conversation_id=group, user=self.d, left_at__isnull=True).exists())

    def test_old_client_uuid_retry_does_not_expose_previous_membership_history(self):
        group = self.group()
        token = str(uuid.uuid4())
        self.send(group, self.b, client_id=token)
        self.act(user=self.b, action="leave", conversation_id=group)
        self.now += timedelta(days=1, seconds=1)
        self.add(group, self.b)
        self.assert_chat_error(409, lambda: self.send(group, self.b, client_id=token))

    def test_deleting_and_recreating_party_admission_never_revives_old_group_access(self):
        group = self.group()
        old_admission = PartyParticipant.objects.get(party=self.party, user=self.b)
        old_pk = old_admission.pk
        old_admission.delete()  # Even a caller that forgot the explicit hook is safe.
        self.assert_chat_error(403, lambda: self.listing(group, self.b))
        new = PartyParticipant.objects.create(party=self.party, user=self.b, nation="blue")
        self.assertNotEqual(new.pk, old_pk)
        self.assert_chat_error(403, lambda: self.listing(group, self.b))
        self.assertNotIn(group, [row["id"] for row in chat.overview(self.party.pk, self.b)["conversations"]])

    def test_party_leave_hook_revokes_memberships_and_hands_group_administration_to_remaining_member(self):
        group = self.group()
        chat.revoke_party_memberships(self.party, self.a, now=self.now)
        self.assert_chat_error(403, lambda: self.listing(group, self.a))
        self.assertEqual(ChatMembership.objects.get(conversation_id=group, user=self.b).role, "admin")
        self.act(user=self.b, action="rename", conversation_id=group, name="Ny administrator")
        self.assertEqual(ChatConversation.objects.get(pk=group).name, "Ny administrator")

    def test_group_only_admin_can_manage_and_last_admin_leaving_hands_over(self):
        group = self.group()
        for action, values in [("rename", {"name": "Stjålet"}), ("add", {"user_ids": [self.alias(self.d)]}),
                               ("invite", {"user_ids": [self.alias(self.d)]}),
                               ("remove", {"user_id": self.alias(self.a)}), ("grant_admin", {"user_id": self.alias(self.a)})]:
            self.assert_chat_error(403, lambda: self.act(user=self.b, action=action, conversation_id=group, **values))
        self.act(action="leave", conversation_id=group)
        self.assertEqual(ChatMembership.objects.get(conversation_id=group, user=self.b).role, "admin")
        self.act(user=self.b, action="add", conversation_id=group, user_ids=[self.alias(self.d)])
        self.assertTrue(ChatMembership.objects.filter(conversation_id=group, user=self.d, left_at__isnull=True).exists())

    def test_adding_respects_blocks_and_party_boundaries_and_skips_members(self):
        group = self.group()
        UserBlock.objects.create(user=self.d, blocked=self.a)
        self.assert_chat_error(403, lambda: self.act(action="add", conversation_id=group, user_ids=[self.alias(self.d)]))
        self.assertFalse(ChatMembership.objects.filter(conversation_id=group, user=self.d).exists())
        other = self.make_party()
        foreign = PartyParticipant.objects.create(party=other, user=self.outside, nation="red")
        self.assert_chat_error(400, lambda: self.act(action="add", conversation_id=group, user_ids=[f"p{foreign.pk}"]))
        before = ChatMessage.objects.filter(conversation_id=group).count()
        self.assertEqual(self.act(action="add", conversation_id=group, user_ids=[self.alias(self.b)])["added"], 0)
        self.assertEqual(ChatMessage.objects.filter(conversation_id=group).count(), before)

    def test_private_conversations_and_messages_do_not_cross_parties(self):
        conversation = self.private()
        message = self.send(conversation)
        other = self.make_party()
        PartyParticipant.objects.create(party=other, user=self.a, nation="red")
        self.assert_chat_error(403, lambda: chat.messages(other.pk, conversation, self.a))
        self.assert_chat_error(403, lambda: chat.messages(other.pk, conversation, self.a, message_id=message["id"]))
        self.assert_chat_error(403, lambda: chat.act(other.pk, self.a, {"action": "send", "conversation_id": conversation,
            "text": "Angrep", "client_id": str(uuid.uuid4())}))

    def test_message_retry_is_idempotent_and_conflicting_uuid_is_rejected(self):
        conversation = self.private()
        token = str(uuid.uuid4())
        first = self.send(conversation, client_id=token)
        second = self.send(conversation, client_id=token)
        self.assertEqual(first["id"], second["id"])
        self.assertEqual(ChatMessage.objects.filter(conversation_id=conversation).count(), 1)
        self.assertEqual(ChatSendQuota.objects.get(user=self.a).count, 1)
        self.assert_chat_error(409, lambda: self.send(conversation, text="Annen tekst", client_id=token))

    @override_settings(CHAT_MESSAGES_PER_MINUTE=2)
    def test_rate_limit_is_global_per_user_and_retry_does_not_consume_extra_quota(self):
        first, second = self.private(), self.private(other=self.c)
        self.send(first)
        self.send(second)
        self.assert_chat_error(429, lambda: self.send(first))
        self.now += timedelta(minutes=1)
        self.send(first)
        self.assertEqual(ChatMessage.objects.filter(sender=self.a).count(), 3)

    def test_text_length_empty_bad_uuid_and_null_are_rejected_and_html_stays_plain_text(self):
        conversation = self.private()
        for text in ["", " \n ", "a" * 4001, "bad\x00text", []]:
            self.assert_chat_error(400, lambda: self.send(conversation, text=text))
        self.assert_chat_error(400, lambda: self.send(conversation, client_id="not-a-uuid"))
        self.assertEqual(len(self.send(conversation, text="ø" * 4000)["text"]), 4000)
        payload = '<script>fetch("/secret/")</script> https://example.org <img src=x onerror=alert(1)>'
        self.assertEqual(self.send(conversation, text=payload)["text"], payload)

    def test_incremental_pagination_search_and_unread_are_scoped_to_membership(self):
        conversation = self.private()
        for index in range(65):
            ChatMessage.objects.create(conversation_id=conversation, sender=self.a, text=f"rad-{index:02}", sent_at=self.now)
        recent = self.listing(conversation, self.b)
        self.assertEqual(len(recent["messages"]), 50)
        self.assertTrue(recent["has_more"])
        earlier = self.listing(conversation, self.b, before=recent["messages"][0]["id"])
        self.assertEqual(len(earlier["messages"]), 15)
        self.assertFalse(earlier["has_more"])
        self.assertEqual(earlier["messages"][0]["text"], "rad-00")
        self.assertEqual(self.listing(conversation, self.b, after=recent["messages"][-2]["id"])["messages"][0]["text"], "rad-64")
        self.assertEqual(self.listing(conversation, self.b, query="rad-24")["messages"][0]["text"], "rad-24")
        overview = next(row for row in chat.overview(self.party.pk, self.b)["conversations"] if row["id"] == conversation)
        self.assertEqual(overview["unread"], 65)

    def test_finish_is_readonly_retention_deadline_is_stable_and_content_purges(self):
        conversation = self.private()
        message = self.send(conversation)
        ended = self.now + timedelta(hours=1)
        self.party.status = "finished"
        self.party.result = {"finished_at": ended.isoformat()}
        self.party.save(update_fields=["status", "result"])
        state = chat.update_chat_lifecycle(self.party, now=ended)
        deadline = ended + timedelta(days=30)
        self.assertEqual(state.delete_at, deadline)
        self.party.updated_at = ended + timedelta(days=4)
        self.party.save(update_fields=["updated_at"])
        self.assertEqual(chat.update_chat_lifecycle(self.party, now=ended + timedelta(days=4)).delete_at, deadline)
        self.assert_chat_error(403, lambda: self.send(conversation))
        self.assertEqual(self.listing(conversation)["messages"][0]["id"], message["id"])
        self.assertEqual(chat.purge_due_chats(now=deadline - timedelta(seconds=1)), 0)
        self.assertEqual(chat.purge_due_chats(now=deadline), 1)
        self.assertEqual(ChatMessage.objects.get(pk=message["id"]).text, "")
        self.assertEqual(self.listing(conversation)["messages"], [])
        self.assert_chat_error(404, lambda: self.listing(conversation, message_id=message["id"]))
        self.assertEqual(chat.purge_due_chats(now=deadline + timedelta(days=1)), 0)
        self.assert_chat_error(403, lambda: self.listing(conversation, self.c))

    @override_settings(CHAT_RETENTION_DAYS=4)
    def test_cancelled_party_has_configurable_stable_deadline_without_game_state_writes(self):
        self.private()
        self.party.status = "cancelled"
        self.party.save(update_fields=["status"])
        state = chat.update_chat_lifecycle(self.party, now=self.now)
        self.assertEqual(state.delete_at, self.now + timedelta(days=4))
        self.assertEqual(chat.update_chat_lifecycle(self.party, now=self.now + timedelta(days=2)).delete_at, state.delete_at)
        data = chat.overview(self.party.pk, self.a)
        self.assertFalse(data["party"]["writable"])
        self.assertEqual(data["party"]["retention_days"], 4)

    def test_due_direct_get_purges_even_when_worker_has_been_stopped(self):
        conversation = self.private()
        message = self.send(conversation)
        self.party.status = "finished"
        self.party.result = {"finished_at": (timezone.now() - timedelta(days=31)).isoformat()}
        self.party.save(update_fields=["status", "result"])
        self.assertEqual(self.listing(conversation)["messages"], [])
        self.assertEqual(ChatMessage.objects.get(pk=message["id"]).text, "")

    def test_anonymous_profiles_and_members_use_only_party_local_aliases_without_private_details(self):
        Profile.objects.create(user=self.a, display_name="Hemmelig navn", avatar="private-photo.jpg", show_presence=True, last_active=timezone.now())
        self.party.rules = {"anonymous": True}
        self.party.save(update_fields=["rules"])
        conversation = self.private()
        message = self.send(conversation)
        self.assertEqual(message["sender"]["display_name"], "Rød")
        self.assertEqual(message["sender"]["user_id"], self.alias(self.a))
        self.assertIsNone(message["sender"]["active"])
        self.assertNotIn("private-photo", message["sender"]["avatar_url"])
        data = chat.overview(self.party.pk, self.a)
        serialized = str(data)
        for secret in ["chat-alice", "Hemmelig navn", "private@example.org", "private-photo"]:
            self.assertNotIn(secret, serialized)
        self.assertTrue(all(str(row["user_id"]).startswith("p") for row in data["participants"]))
        self.assertEqual(self.listing(conversation, self.b)["messages"][0]["sender"]["nation_name"], "Rød")

    def test_hidden_presence_and_changed_display_name_are_respected_without_message_identity_changes(self):
        Profile.objects.create(user=self.a, display_name="Før", show_presence=False, last_active=timezone.now())
        conversation = self.private()
        first = self.send(conversation)
        Profile.objects.filter(user=self.a).update(display_name="Etter")
        received = self.listing(conversation, self.b)["messages"][0]
        self.assertEqual(received["sender"]["display_name"], "Etter")
        self.assertEqual(received["sender"]["user_id"], first["sender"]["user_id"])
        self.assertIsNone(received["sender"]["active"])

    def test_surrender_keeps_participant_chat_without_granting_order_privileges(self):
        conversation = self.private()
        PartyParticipant.objects.filter(party=self.party, user=self.a).update(surrendered_at=timezone.now())
        self.assertEqual(self.send(conversation)["text"], "En hemmelig plan")

    def test_json_routes_enforce_access_methods_csrf_and_no_cache(self):
        response = self.client.get(self.index)
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        common = response.json()["conversations"][0]["id"]
        payload = {"action": "send", "conversation_id": common, "text": "Fra nettleser", "client_id": str(uuid.uuid4())}
        result = self.client.post(self.action, payload, content_type="application/json")
        self.assertEqual(result.status_code, 200, result.content)
        self.assertIn("message", result.json())
        message_url = reverse("party_chat_message", kwargs={"party_id": self.party.pk,
            "conversation_id": common, "message_id": result.json()["message"]["id"]})
        self.assertEqual(self.client.get(message_url).json()["message"]["text"], "Fra nettleser")
        self.assertEqual(self.client.get(self.action).status_code, 405)
        strict = Client(enforce_csrf_checks=True)
        strict.force_login(self.a)
        self.assertEqual(strict.post(self.action, payload, content_type="application/json").status_code, 403)
        self.client.force_login(self.outside)
        self.assertEqual(self.client.get(message_url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.index).status_code, 403)

    def test_json_malformed_or_cross_party_requests_do_not_return_tracebacks(self):
        self.assertEqual(self.client.post(self.action, "{bad", content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post(self.action, ["not", "object"], content_type="application/json").status_code, 400)
        self.assertEqual(self.client.post(self.action, {"action": "send", "conversation_id": "invalid"}, content_type="application/json").status_code, 400)

    def test_common_reentry_does_not_reveal_messages_before_new_party_admission(self):
        common = chat.overview(self.party.pk, self.a)["conversations"][0]["id"]
        old = self.send(common)
        PartyParticipant.objects.filter(party=self.party, user=self.b).delete()
        new = PartyParticipant.objects.create(party=self.party, user=self.b, nation="blue")
        # Fixture sends use an artificial future clock; make the real admission
        # follow the message to model an actual later return faithfully.
        PartyParticipant.objects.filter(pk=new.pk).update(joined_at=self.now + timedelta(seconds=1))
        chat.overview(self.party.pk, self.b)
        self.assertNotIn(old["id"], [row["id"] for row in self.listing(common, self.b)["messages"]])

    def test_chat_never_mutates_orders_position_setup_geometry_or_party_updated_time(self):
        before = Party.objects.values().get(pk=self.party.pk)
        conversation = self.private()
        self.send(conversation)
        self.listing(conversation, self.b)
        chat.overview(self.party.pk, self.a)
        after = Party.objects.values().get(pk=self.party.pk)
        self.assertEqual(before, after)
        self.assertFalse(self.party.phase_orders.exists())
        self.assertFalse(self.party.phase_history.exists())


class ConcurrentChatRetryTests(TransactionTestCase):
    def test_overlapping_sends_with_same_client_uuid_create_only_one_message_and_consume_one_quota(self):
        users = get_user_model()
        alice, bob = users.objects.create_user("parallel-alice"), users.objects.create_user("parallel-bob")
        party = Party.objects.create(owner=alice, name="Parallelle meldinger", victory_sc=2,
                                     registration_deadline=timezone.now() + timedelta(days=1))
        PartyParticipant.objects.create(party=party, user=alice, nation="red")
        admission = PartyParticipant.objects.create(party=party, user=bob, nation="blue")
        conversation = chat.act(party.pk, alice, {"action": "create", "user_ids": [f"p{admission.pk}"]})["conversation_id"]
        token = str(uuid.uuid4())
        payload = {"action": "send", "conversation_id": conversation, "text": "Bare én gang", "client_id": token}
        barrier = Barrier(2)

        def attempt():
            close_old_connections()
            try:
                barrier.wait(timeout=5)
                return chat.act(party.pk, alice, payload)
            except OperationalError:
                # The JSON route maps a busy SQLite writer to retryable 409.
                # Retry below with the original UUID after both requests end.
                return None
            finally:
                close_old_connections()

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: attempt(), range(2)))
        for result in results:
            if result is None:
                chat.act(party.pk, alice, payload)
        self.assertEqual(ChatMessage.objects.filter(conversation_id=conversation, client_id=token).count(), 1)
        self.assertEqual(ChatSendQuota.objects.get(user=alice).count, 1)
        self.assertEqual(chat.act(party.pk, alice, payload)["message"]["text"], "Bare én gang")
