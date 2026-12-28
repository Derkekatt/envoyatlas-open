"""Self-service account deletion (16 November 2026)."""
from datetime import timedelta
import tempfile

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from .account_deletion import DELETED_PREFIX, delete_account, deletion_blockers, is_deleted_account
from .account_models import AccountSecurity, GoogleIdentity
from .models import MapTemplate, Party, PartyParticipant, StartSetup
from .profiles import public_profile
from .social_models import FriendshipRequest, Profile, UserBlock
from .testing_helpers import NorwegianClient, NorwegianTestCase as TestCase

PASSWORD = "Long-deletion-password-64"


class AccountDeletionTests(TestCase):
    def setUp(self):
        media = tempfile.TemporaryDirectory()
        self.addCleanup(media.cleanup)
        override = override_settings(MEDIA_ROOT=media.name)
        override.enable()
        self.addCleanup(override.disable)
        model = get_user_model()
        self.user = model.objects.create_user("leaving-player", email="leaving@example.invalid", password=PASSWORD)
        AccountSecurity.objects.create(user=self.user, email_verified_at=timezone.now(), terms_version="2026-11-16")
        self.other = model.objects.create_user("staying-player", password=PASSWORD)

    def party(self, status, *, owner=None, name="Parti"):
        return Party.objects.create(owner=owner or self.other, name=name, map_name="Kart", setup_name="Oppsett",
                                    registration_deadline=timezone.now() + timedelta(days=1), victory_sc=2,
                                    status=status, started_at=timezone.now() if status != "waiting" else None)

    def test_unfinished_parties_and_staff_rights_block_deletion_with_clear_steps(self):
        self.assertEqual(deletion_blockers(self.user), [])
        waiting = self.party("waiting", name="Venter")
        PartyParticipant.objects.create(party=waiting, user=self.user, nation="a")
        organised = self.party("waiting", owner=self.user, name="Mitt parti")
        running = self.party("running", name="Pågår")
        PartyParticipant.objects.create(party=running, user=self.user, nation="b")
        finished = self.party("finished", name="Ferdig")
        PartyParticipant.objects.create(party=finished, user=self.user, nation="c")
        texts = [item["text"] for item in deletion_blockers(self.user)]
        self.assertEqual(texts, ["Forlat partiet «Venter» før det starter.", "Avlys partiet «Mitt parti», som du arrangerer.",
                                 "Overgi deg i partiet «Pågår», eller vent til det er ferdig."])
        self.assertTrue(all(item["url"].startswith("/parties/") for item in deletion_blockers(self.user)))
        with self.assertRaisesMessage(ValueError, "kan ikke slettes ennå"):
            delete_account(self.user)
        # Leaving, cancelling and surrendering clear the list.
        waiting.participants.filter(user=self.user).delete()
        Party.objects.filter(pk=organised.pk).update(status="cancelled")
        running.participants.filter(user=self.user).update(surrendered_at=timezone.now())
        self.assertEqual(deletion_blockers(self.user), [])
        self.user.is_staff = True
        self.assertIn("Administrator", deletion_blockers(self.user)[0]["text"])

    def test_deletion_removes_personal_data_and_keeps_shared_history_anonymous(self):
        profile = Profile.objects.create(user=self.user, display_name="Ekte Navn", show_presence=True)
        profile.avatar.save("face.jpg", ContentFile(b"jpeg-bytes"))
        avatar_name = profile.avatar.name
        storage = profile.avatar.storage
        FriendshipRequest.objects.create(pair_key="pair-1", sender=self.user, recipient=self.other)
        UserBlock.objects.create(user=self.other, blocked=self.user)
        GoogleIdentity.objects.create(user=self.user, subject="google-sub-1", email="leaving@example.invalid")
        finished = self.party("finished", owner=self.user, name="Gammelt parti")
        PartyParticipant.objects.create(party=finished, user=self.user, nation="a")
        private_map = MapTemplate.objects.create(owner=self.user, name="Privat kart", map_data={})
        shared_map = MapTemplate.objects.create(owner=self.user, name="Delt kart", map_data={}, is_shared=True,
                                                published_data={"name": "Delt kart"})
        # Another player's setup on the shared map locks it: it is archived and unpublished, not deleted.
        StartSetup.objects.create(owner=self.other, map_template=shared_map, name="Annens oppsett", map_name="Delt kart")
        copy = MapTemplate.objects.create(owner=self.other, name="Kopi", map_data={},
                                          attribution={"creator": "Ekte Navn", "source_id": str(shared_map.pk)})
        with self.captureOnCommitCallbacks(execute=True):
            delete_account(self.user)
        self.user.refresh_from_db()
        self.assertTrue(self.user.username.startswith(DELETED_PREFIX))
        self.assertFalse(self.user.is_active)
        self.assertFalse(self.user.has_usable_password())
        self.assertEqual(self.user.email, "")
        self.assertTrue(is_deleted_account(self.user))
        profile.refresh_from_db()
        self.assertEqual((profile.display_name, profile.avatar.name, profile.show_presence), ("", "", False))
        self.assertFalse(storage.exists(avatar_name))
        security = AccountSecurity.objects.get(user=self.user)
        self.assertIsNotNone(security.deleted_at)
        self.assertEqual((security.terms_version, security.pending_email, security.email_verified_at), ("", "", None))
        self.assertFalse(GoogleIdentity.objects.filter(user=self.user).exists())
        self.assertFalse(FriendshipRequest.objects.exists())
        self.assertFalse(UserBlock.objects.exists())
        self.assertFalse(MapTemplate.objects.filter(pk=private_map.pk).exists())
        shared_map.refresh_from_db()
        self.assertFalse(shared_map.is_shared)
        self.assertEqual(shared_map.published_data, {})
        self.assertIsNotNone(shared_map.archived_at)
        copy.refresh_from_db()
        self.assertEqual(copy.attribution, {"creator": "", "source_id": str(shared_map.pk)})
        # The other players' game history is kept, without the name.
        self.assertTrue(PartyParticipant.objects.filter(party=finished, user=self.user).exists())
        self.assertEqual(public_profile(self.user)["display_name"], "Slettet bruker")
        self.assertIsNone(public_profile(self.user)["user_id"])
        with self.assertRaisesMessage(ValueError, "allerede slettet"):
            delete_account(self.user)

    def test_the_page_requires_username_and_password_and_signs_out_everywhere(self):
        other_device = NorwegianClient()
        other_device.force_login(self.user)
        self.client.force_login(self.user)
        page = self.client.get(reverse("account_delete"))
        self.assertContains(page, "Slett kontoen for godt")
        self.assertContains(self.client.get(reverse("account")), 'href="' + reverse("account_delete") + '"')
        url = reverse("account_delete")
        wrong_name = self.client.post(url, {"confirm_username": "someone", "current_password": PASSWORD})
        self.assertContains(wrong_name, "Brukernavnet stemmer ikke", status_code=400)
        wrong_password = self.client.post(url, {"confirm_username": "leaving-player", "current_password": "wrong"})
        self.assertContains(wrong_password, "Passordet er feil", status_code=400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)
        response = self.client.post(url, {"confirm_username": "leaving-player", "current_password": PASSWORD}, follow=True)
        self.assertRedirects(response, reverse("home"))
        self.assertContains(response, "Kontoen er slettet")
        self.user.refresh_from_db()
        self.assertFalse(self.user.is_active)
        self.assertNotIn("_auth_user_id", self.client.session)
        # The other browser is signed out too.
        self.assertEqual(other_device.get(reverse("account")).status_code, 302)
        login = Client().post(reverse("login"), {"username": "leaving-player", "password": PASSWORD})
        self.assertEqual(login.status_code, 200)

    def test_blocked_deletion_shows_the_list_and_refuses_the_post(self):
        party = self.party("running", name="Pågående parti")
        PartyParticipant.objects.create(party=party, user=self.user, nation="a")
        self.client.force_login(self.user)
        page = self.client.get(reverse("account_delete"))
        self.assertContains(page, "Gjør dette først")
        self.assertContains(page, "Overgi deg i partiet «Pågående parti»")
        self.assertNotContains(page, 'id="account-delete-form"')
        response = self.client.post(reverse("account_delete"), {"confirm_username": "leaving-player", "current_password": PASSWORD})
        self.assertEqual(response.status_code, 400)
        self.user.refresh_from_db()
        self.assertTrue(self.user.is_active)

    def test_an_account_without_password_must_confirm_with_google_first(self):
        google_user = get_user_model().objects.create_user("google-only", email="g@example.invalid", password=None)
        GoogleIdentity.objects.create(user=google_user, subject="sub-google-only", email="g@example.invalid")
        self.client.force_login(google_user)
        page = self.client.get(reverse("account_delete"))
        self.assertNotContains(page, 'name="current_password"')
        self.assertContains(page, "Tilbakestill passord")
        response = self.client.post(reverse("account_delete"), {"confirm_username": "google-only"})
        self.assertContains(response, "Bekreft med Google", status_code=400)
        google_user.refresh_from_db()
        self.assertTrue(google_user.is_active)
        session = self.client.session
        session["google_reauth"] = {"uid": str(google_user.pk), "at": timezone.now().timestamp()}
        session.save()
        response = self.client.post(reverse("account_delete"), {"confirm_username": "google-only"})
        self.assertRedirects(response, reverse("home"))
        google_user.refresh_from_db()
        self.assertFalse(google_user.is_active)
        self.assertFalse(GoogleIdentity.objects.filter(subject="sub-google-only").exists())
