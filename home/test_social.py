"""Ordinary account friendships and invitations preserve normal party admission."""
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone

from .models import Party, PartyParticipant
from .party_service import join_party
from .profiles import update_profile
from .social_models import FriendshipRequest, PartyInvitation, UserBlock
from . import social_service as social


class SocialTests(TestCase):
    def setUp(self):
        self.alice = get_user_model().objects.create_user("alice", password="test-pass")
        self.bob = get_user_model().objects.create_user("bob", email="secret-bob@example.invalid", password="test-pass")
        self.eve = get_user_model().objects.create_user("eve", password="test-pass")
        self.party = Party.objects.create(owner=self.alice, name="Vanlig parti", map_name="Kart", setup_name="Oppsett",
            geometry_snapshot={"width": 100, "height": 100},
            setup_snapshot={"nations": [{"id": "red", "name": "Rød", "color": "#aa3322"}, {"id": "blue", "name": "Blå", "color": "#2255aa"}]},
            registration_deadline=timezone.now() + timedelta(days=2), victory_sc=2)
        self.client.force_login(self.alice)

    def friendship(self):
        request = social.request_friend(self.alice, self.bob)
        social.respond_friend(self.bob, request.pk, True)

    def test_friend_request_needs_consent_and_is_idempotent(self):
        row = social.request_friend(self.alice, self.bob)
        self.assertFalse(social.are_friends(self.alice, self.bob))
        self.assertEqual(social.request_friend(self.alice, self.bob).pk, row.pk)
        with self.assertRaises(ValueError):
            social.request_friend(self.bob, self.alice)
        with self.assertRaises(ValueError):
            social.respond_friend(self.eve, row.pk, True)
        social.respond_friend(self.bob, row.pk, True)
        self.assertTrue(social.are_friends(self.alice, self.bob))
        self.assertTrue(social.are_friends(self.bob, self.alice))
        self.assertEqual(FriendshipRequest.objects.count(), 1)

    def test_decline_cooldown_remove_and_block_in_both_directions(self):
        row = social.request_friend(self.alice, self.bob)
        social.respond_friend(self.bob, row.pk, False)
        with self.assertRaises(ValueError):
            social.request_friend(self.alice, self.bob)
        FriendshipRequest.objects.filter(pk=row.pk).update(updated_at=timezone.now() - timedelta(days=2))
        row = social.request_friend(self.alice, self.bob)
        social.respond_friend(self.bob, row.pk, True)
        social.invite_to_party(self.alice, self.bob, self.party)
        social.block_contact(self.bob, self.alice)
        self.assertFalse(social.are_friends(self.alice, self.bob))
        self.assertTrue(social.contacts_blocked(self.alice, self.bob))
        self.assertEqual(PartyInvitation.objects.get().status, "cancelled")
        for user, other in ((self.alice, self.bob), (self.bob, self.alice)):
            with self.assertRaises(ValueError):
                social.request_friend(user, other)
            with self.assertRaises((ValueError, PermissionError)):
                social.invite_to_party(user, other, self.party)

    def test_remove_friend_and_unblock_do_not_silently_restore_friendship(self):
        self.friendship()
        social.remove_friend(self.bob, self.alice)
        self.assertFalse(social.are_friends(self.alice, self.bob))
        social.block_contact(self.bob, self.alice)
        UserBlock.objects.all().delete()
        self.assertFalse(social.are_friends(self.alice, self.bob))

    def test_search_display_name_username_and_excludes_email_and_blocked(self):
        update_profile(self.bob, display_name="Offentlig Bobnavn", show_presence=False)
        response = self.client.get(reverse("friends"), {"q": "Bobnavn"})
        self.assertContains(response, "Offentlig Bobnavn")
        self.assertNotContains(response, self.bob.email)
        self.assertContains(self.client.get(reverse("friends"), {"q": "bob"}), "Offentlig Bobnavn")
        social.block_contact(self.alice, self.bob)
        self.assertNotContains(self.client.get(reverse("friends"), {"q": "bob"}), "Send venneforespørsel")

    def test_invitation_opens_lobby_never_joins_assigns_or_bypasses_password(self):
        self.friendship()
        self.party.access, self.party.password_hash = "password", make_password("private-party-pass")
        self.party.save()
        row = social.invite_to_party(self.alice, self.bob, self.party)
        self.assertEqual(social.invite_to_party(self.alice, self.bob, self.party).pk, row.pk)
        self.client.force_login(self.bob)
        response = self.client.post(reverse("invitation_action", args=[row.pk]), {"action": "open"})
        self.assertRedirects(response, reverse("party_lobby", args=[self.party.pk]))
        self.assertEqual(self.party.participants.count(), 0)
        with self.assertRaisesMessage(ValueError, "Feil partipassord"):
            join_party(self.party.pk, self.bob, nation="blue")
        join_party(self.party.pk, self.bob, nation="blue", password="private-party-pass")
        self.assertEqual(self.party.participants.get().user_id, self.bob.pk)
        self.assertNotContains(self.client.get(reverse("friends")), "private-party-pass")

    def test_only_participants_or_organizer_can_invite_open_only_owner_private(self):
        self.friendship()
        with self.assertRaises(PermissionError):
            social.invite_to_party(self.bob, self.alice, self.party)
        PartyParticipant.objects.create(party=self.party, user=self.bob, nation="blue")
        self.assertTrue(social.may_invite(self.bob, self.party))
        social.invite_to_party(self.bob, self.alice, self.party)
        self.party.access = "password"
        self.party.save()
        self.assertFalse(social.may_invite(self.bob, self.party))
        with self.assertRaises(PermissionError):
            social.invite_to_party(self.bob, self.alice, self.party)

    def test_full_finished_expired_test_and_recheck_before_open(self):
        self.friendship()
        row = social.invite_to_party(self.alice, self.bob, self.party)
        PartyParticipant.objects.create(party=self.party, user=self.alice, nation="red")
        PartyParticipant.objects.create(party=self.party, user=self.eve, nation="blue")
        with self.assertRaisesMessage(ValueError, "spillerplassene"):
            social.open_invitation(self.bob, row.pk)
        self.party.participants.all().delete()
        for field, value in (("status", "finished"), ("registration_deadline", timezone.now() - timedelta(minutes=1)), ("is_test", True)):
            before = getattr(self.party, field)
            setattr(self.party, field, value)
            self.party.save()
            with self.subTest(field=field), self.assertRaises(ValueError):
                social.open_invitation(self.bob, row.pk)
            setattr(self.party, field, before)
            self.party.save()
        self.assertEqual(self.party.participants.count(), 0)

    def test_invitation_recipient_and_block_checks_on_open(self):
        self.friendship()
        row = social.invite_to_party(self.alice, self.bob, self.party)
        with self.assertRaises(ValueError):
            social.open_invitation(self.eve, row.pk)
        social.block_contact(self.bob, self.alice)
        with self.assertRaises(ValueError):
            social.open_invitation(self.bob, row.pk)

    def test_website_notifications_isolated_per_account(self):
        self.friendship()
        social.invite_to_party(self.alice, self.bob, self.party)
        social.request_friend(self.eve, self.bob)
        self.client.force_login(self.bob)
        response = self.client.get(reverse("social_notifications"))
        self.assertEqual(response.json()["friend_requests"], 1)
        self.assertEqual(response.json()["party_invitations"], 1)
        self.client.force_login(self.eve)
        self.assertEqual(self.client.get(reverse("social_notifications")).json()["party_invitations"], 0)

    def test_late_invitation_decline_still_throttles_repeat_invitation(self):
        self.friendship()
        row = social.invite_to_party(self.alice, self.bob, self.party)
        PartyInvitation.objects.filter(pk=row.pk).update(updated_at=timezone.now() - timedelta(days=3))
        self.client.force_login(self.bob)
        response = self.client.post(reverse("invitation_action", args=[row.pk]), {"action": "decline"})
        self.assertRedirects(response, reverse("friends"))
        row.refresh_from_db()
        self.assertEqual(row.status, "declined")
        self.assertGreater(row.updated_at, timezone.now() - timedelta(minutes=1))
        with self.assertRaises(ValueError):
            social.invite_to_party(self.alice, self.bob, self.party)

    def test_lobby_invite_selection_no_unavailable_party_or_private_sender(self):
        self.friendship()
        response = self.client.get(reverse("friends"), {"party": str(self.party.pk)})
        self.assertContains(response, f'value="{self.party.pk}" selected')
        self.client.force_login(self.bob)
        self.assertNotContains(self.client.get(reverse("friends")), 'name="party_id"')

    def test_post_only_csrf_and_ordinary_nonstaff_pages(self):
        self.assertEqual(self.client.get(reverse("contact_action")).status_code, 405)
        from django.test import Client
        csrf = Client(enforce_csrf_checks=True)
        csrf.force_login(self.alice)
        self.assertEqual(csrf.post(reverse("contact_action"), {"action": "request", "user_id": self.bob.pk}).status_code, 403)
        self.assertFalse(self.alice.is_staff)
        self.assertEqual(self.client.get(reverse("friends")).status_code, 200)

    def test_invalid_contact_identifiers_return_message_without_server_error(self):
        self.friendship()
        for payload in ({"action": "request", "user_id": "bad-id"},
                        {"action": "invite", "user_id": self.bob.pk, "party_id": "bad-uuid"},
                        {"action": "accept", "request_id": "bad-id"}):
            with self.subTest(payload=payload):
                self.assertEqual(self.client.post(reverse("contact_action"), payload).status_code, 302)
