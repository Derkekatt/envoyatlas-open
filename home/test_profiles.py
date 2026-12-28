"""Profiles use normal accounts, bounded images and expiring opt-in activity."""
from datetime import timedelta
from pathlib import Path
import struct
import tempfile
from types import SimpleNamespace

import cv2
import numpy as np
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone

from .profiles import heartbeat, normalized_avatar, public_profile, update_profile
from .social_models import Profile


def avatar_upload(extension=".png", size=(320, 240)):
    valid, data = cv2.imencode(extension, np.full((size[1], size[0], 3), (30, 90, 180), dtype=np.uint8))
    assert valid
    return SimpleUploadedFile("private-photo" + extension, data.tobytes(), content_type="image/png")


class ProfileTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("unchanged-login", email="private@example.invalid", password="safe-test-password")
        self.client.force_login(self.user)
        self.media = tempfile.TemporaryDirectory(prefix="diplomacy-profile-tests-")
        self.override = override_settings(MEDIA_ROOT=self.media.name)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.addCleanup(self.media.cleanup)

    def test_default_profile_and_no_private_email(self):
        value = public_profile(self.user)
        self.assertEqual(value["user_id"], self.user.pk)
        self.assertEqual(value["display_name"], "unchanged-login")
        self.assertIn("default-avatar.svg", value["avatar_url"])
        self.assertNotIn("email", value)
        response = self.client.get(reverse("account"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, self.user.email)

    def test_profile_change_preserves_login_and_preview_escapes_markup(self):
        response = self.client.post(reverse("account"), {"display_name": "<script>alert(1)</script>", "show_presence": "on"})
        self.assertRedirects(response, reverse("account"))
        self.user.refresh_from_db()
        self.assertEqual(self.user.username, "unchanged-login")
        self.assertEqual(public_profile(self.user)["display_name"], "<script>alert(1)</script>")
        response = self.client.get(reverse("account"))
        self.assertContains(response, "&lt;script&gt;")
        self.assertNotContains(response, "<script>alert(1)</script>")

    def test_invalid_profile_does_not_replace_existing(self):
        update_profile(self.user, display_name="Behold dette", show_presence=False)
        response = self.client.post(reverse("account"), {"display_name": " ", "avatar": avatar_upload()})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(Profile.objects.get(user=self.user).display_name, "Behold dette")
        self.assertFalse(list(Path(self.media.name).rglob("*.jpg")))

    def test_avatar_actual_content_reencoding_dimensions_and_cleanup(self):
        with self.captureOnCommitCallbacks(execute=True):
            first = update_profile(self.user, display_name="Navn", show_presence=True, avatar=avatar_upload()).avatar.name
        path = Path(self.media.name, first)
        self.assertTrue(path.exists())
        image = cv2.imread(str(path))
        self.assertEqual(image.shape[:2], (144, 192))
        self.assertTrue(path.read_bytes().startswith(b"\xff\xd8"))
        self.assertNotIn(b"private-photo", path.read_bytes())
        with self.captureOnCommitCallbacks(execute=True):
            second = update_profile(self.user, display_name="Navn", show_presence=True, avatar=avatar_upload(".jpg")).avatar.name
        self.assertNotEqual(first, second)
        self.assertFalse(path.exists())
        self.assertTrue(Path(self.media.name, second).exists())
        with self.captureOnCommitCallbacks(execute=True):
            update_profile(self.user, display_name="Navn", show_presence=True, remove_avatar=True)
        self.assertFalse(Path(self.media.name, second).exists())
        self.user.refresh_from_db()
        self.assertIn("default-avatar.svg", public_profile(self.user)["avatar_url"])

    def test_avatar_rejects_svg_fake_png_oversize_and_dimension_bomb(self):
        for upload in (
            SimpleUploadedFile("fake.png", b"<svg onload='attack()'/>", content_type="image/png"),
            SimpleUploadedFile("huge.png", b"x" * (2 * 1024 * 1024 + 1)),
            SimpleUploadedFile("bomb.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + struct.pack(">II", 6000, 6000)),
        ):
            with self.subTest(name=upload.name), self.assertRaises(ValueError):
                normalized_avatar(upload)

    def test_presence_is_expiring_throttled_and_hidden_without_lastseen(self):
        heartbeat(self.user)
        profile = Profile.objects.get(user=self.user)
        initial = profile.last_active
        heartbeat(self.user)
        profile.refresh_from_db()
        self.assertEqual(profile.last_active, initial)
        self.user.refresh_from_db()
        self.assertTrue(public_profile(self.user)["active"])
        Profile.objects.filter(user=self.user).update(last_active=timezone.now() - timedelta(minutes=4))
        self.user.refresh_from_db()
        self.assertFalse(public_profile(self.user)["active"])
        update_profile(self.user, display_name="Skjult", show_presence=False)
        heartbeat(self.user)
        self.user.refresh_from_db()
        self.assertIsNone(public_profile(self.user)["active"])
        self.assertIsNone(Profile.objects.get(user=self.user).last_active)
        self.assertNotIn("last_seen", public_profile(self.user))

    def test_anonymous_party_suppresses_identity_avatar_and_activity(self):
        update_profile(self.user, display_name="Privat navn", show_presence=True, avatar=avatar_upload())
        for rules in ({"anonymous": True}, {"privacy": {"hide_player_identities": True}}):
            party = SimpleNamespace(rules=rules, setup_snapshot={"nations": [{"id": "no", "name": "Norge"}]})
            value = public_profile(self.user, party=party, nation="no")
            self.assertEqual(value["display_name"], "Norge")
            self.assertIsNone(value["user_id"])
            self.assertIsNone(value["active"])
            self.assertIn("default-avatar.svg", value["avatar_url"])

    def test_presence_requires_post_login_and_csrf(self):
        from django.test import Client
        anonymous = Client(enforce_csrf_checks=True)
        self.assertEqual(anonymous.post(reverse("social_presence")).status_code, 403)
        authenticated = Client(enforce_csrf_checks=True)
        authenticated.force_login(self.user)
        self.assertEqual(authenticated.post(reverse("social_presence")).status_code, 403)
        self.assertEqual(self.client.get(reverse("social_presence")).status_code, 405)
        self.assertEqual(self.client.post(reverse("social_presence")).status_code, 200)

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_login_has_registration_link_and_registration_gives_no_staff_rights(self):
        self.client.logout()
        self.assertContains(self.client.get(reverse("login")), reverse("register"))
        response = self.client.post(reverse("register"), {"username": "ny-vanlig-spiller", "email": "ny@example.invalid", "password1": "an-independent-test-password", "password2": "an-independent-test-password", "accept_terms": "on"})
        self.assertEqual(response.status_code, 302)
        created = get_user_model().objects.get(username="ny-vanlig-spiller")
        self.assertFalse(created.is_staff)
        self.assertFalse(created.is_superuser)
