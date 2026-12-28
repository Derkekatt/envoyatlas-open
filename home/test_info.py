"""Help navigation, safe administrator publishing and genuinely disabled payment."""
from tempfile import TemporaryDirectory

from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction
from django.test import override_settings
from .testing_helpers import NorwegianClient as Client, NorwegianTestCase as TestCase
from django.urls import reverse

from .info_models import HelpVideo
from .info_video_service import MAX_VIDEO_BYTES, validate_video_upload
from .testing_helpers import VerifiedAdminClient, close_response


MP4 = b"\x00\x00\x00\x18ftypisom\x00\x00\x00\x00isommp42" + b"\x00\x00\x00\x10mdat" + bytes(range(128))
WEBM = b"\x1a\x45\xdf\xa3\x8b\x42\x82\x84webm" + b"\x00" * 128


class InfoTests(TestCase):
    client_class = VerifiedAdminClient

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.media = TemporaryDirectory(prefix="envoyatlas-info-tests-")
        cls.media_settings = override_settings(MEDIA_ROOT=cls.media.name)
        cls.media_settings.enable()

    @classmethod
    def tearDownClass(cls):
        cls.media_settings.disable()
        cls.media.cleanup()
        super().tearDownClass()

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.admin = users.create_superuser("video-administrator", "", "Test-Only-Password-920")
        cls.player = users.create_user("video-player")
        cls.staff = users.create_user("video-staff", is_staff=True)
        # The explicit test helper completes password and email-code fixtures;
        # endpoint tests still execute the ordinary authorization middleware.
        client = VerifiedAdminClient()
        client.force_login(cls.admin)
        client.force_login(cls.staff)

    def payload(self, **changes):
        values = {"title": "Giving orders", "description": "A clear description", "category": "playing",
                  "display_order": 10, "source": "link", "external_url": "https://example.org/video", "published": "on"}
        values.update(changes)
        return values

    def video(self, **changes):
        values = {"title": "Published video", "external_url": "https://example.org/video", "published": True}
        values.update(changes)
        return HelpVideo.objects.create(**values)

    def upload_video(self, *, published=True):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("info_video_create"), self.payload(source="upload", external_url="",
            upload=SimpleUploadedFile("private-original-name.mp4", MP4, content_type="video/mp4"),
            published="on" if published else ""))
        self.assertEqual(response.status_code, 302)
        return HelpVideo.objects.latest("created_at")

    def test_info_hub_has_five_working_destinations_and_preserves_support(self):
        response = self.client.get(reverse("info_home"))
        for route in ("support_home", "info_reporting", "info_guide", "info_videos", "info_donate"):
            self.assertContains(response, reverse(route))
            self.assertEqual(self.client.get(reverse(route)).status_code, 200)
        self.assertContains(response, '>Info</a>')
        self.assertContains(self.client.get(reverse("info_guide")), "helt parti")
        self.assertContains(self.client.get(reverse("support_home")), "Info og hjelp")

    def test_empty_video_list_is_explained_without_fake_player(self):
        response = self.client.get(reverse("info_videos"))
        self.assertContains(response, "Ingen videoer publisert ennå")
        self.assertNotContains(response, "<video")

    def test_guest_player_and_staff_cannot_manage_publish_or_delete(self):
        video = self.video(published=False)
        paths = [reverse("info_videos_manage"), reverse("info_video_create"),
                 reverse("info_video_edit", args=[video.pk]), reverse("info_video_delete", args=[video.pk])]
        for path in paths:
            self.assertEqual(self.client.get(path).status_code, 302)
        for user in (self.player, self.staff):
            self.client.force_login(user)
            for path in paths:
                self.assertEqual(self.client.get(path).status_code, 403)
                self.assertEqual(self.client.post(path, self.payload()).status_code, 403)
        self.assertEqual(HelpVideo.objects.count(), 1)

    def test_administrator_can_create_edit_publish_and_unpublish_links(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("info_video_create"), self.payload(published=""))
        self.assertEqual(response.status_code, 302)
        video = HelpVideo.objects.get()
        self.assertFalse(video.published)
        self.assertContains(self.client.get(reverse("info_videos_manage")), "Privat utkast")
        self.assertNotContains(self.client.get(reverse("info_videos")), video.title)
        self.client.post(reverse("info_video_edit", args=[video.pk]), self.payload(title="Published tutorial"))
        self.assertContains(self.client.get(reverse("info_videos")), "Published tutorial")
        self.client.post(reverse("info_video_edit", args=[video.pk]), self.payload(published=""))
        self.assertNotContains(self.client.get(reverse("info_videos")), "Published tutorial")

    def test_public_video_order_and_category_filter(self):
        self.video(title="Later", display_order=20, category="playing")
        self.video(title="First", display_order=1, category="maps")
        self.video(title="PRIVATE-DRAFT-DO-NOT-LEAK", display_order=0, published=False)
        response = self.client.get(reverse("info_videos"))
        content = response.content.decode()
        self.assertLess(content.index("First"), content.index("Later"))
        self.assertNotContains(response, "PRIVATE-DRAFT-DO-NOT-LEAK")
        filtered = self.client.get(reverse("info_videos"), {"category": "playing"})
        self.assertContains(filtered, "Later")
        self.assertNotContains(filtered, "First")

    def test_html_is_escaped_and_external_video_is_plain_link(self):
        self.video(title="<script>alert(1)</script>", description='<iframe src="https://evil.invalid"></iframe>')
        response = self.client.get(reverse("info_videos"))
        self.assertContains(response, "&lt;script&gt;")
        self.assertNotContains(response, "<iframe")
        self.assertNotContains(response, "<script>alert")
        self.assertContains(response, 'rel="noopener noreferrer"')
        self.assertContains(response, 'href="https://example.org/video"')

    def test_unsafe_link_schemes_credentials_and_embed_html_rejected(self):
        self.client.force_login(self.admin)
        for value in ("javascript:alert(1)", "data:text/html,hi", "file:///C:/secret", "https://u:p@example.org/video", '<iframe src="https://example.org"></iframe>'):
            response = self.client.post(reverse("info_video_create"), self.payload(external_url=value))
            self.assertEqual(response.status_code, 400, value)
        self.assertFalse(HelpVideo.objects.exists())

    def test_unsafe_legacy_link_not_rendered_even_if_form_was_bypassed(self):
        self.video(external_url="javascript:alert(1)")
        response = self.client.get(reverse("info_videos"))
        self.assertNotContains(response, "javascript:")

    def test_upload_validates_extension_content_and_size(self):
        self.client.force_login(self.admin)
        for name, content in (("bad.mp4", b"<html>attack</html>"), ("bad.html", MP4),
                              ("bad.webm", MP4), ("empty.mp4", b"")):
            response = self.client.post(reverse("info_video_create"), self.payload(source="upload", external_url="",
                upload=SimpleUploadedFile(name, content)))
            self.assertEqual(response.status_code, 400, name)
        too_large = SimpleUploadedFile("large.mp4", MP4)
        too_large.size = MAX_VIDEO_BYTES + 1
        with self.assertRaises(ValidationError):
            validate_video_upload(too_large)
        self.assertEqual(validate_video_upload(SimpleUploadedFile("fine.webm", WEBM)), "video/webm")
        self.assertFalse(HelpVideo.objects.exists())

    def test_link_and_upload_cannot_both_be_used(self):
        self.client.force_login(self.admin)
        response = self.client.post(reverse("info_video_create"), self.payload(
            upload=SimpleUploadedFile("fine.mp4", MP4)))
        self.assertEqual(response.status_code, 400)
        self.assertFalse(HelpVideo.objects.exists())
        with self.assertRaises(IntegrityError), transaction.atomic():
            self.video(file="instruction_videos/both.mp4")

    def test_upload_renamed_and_overview_preloads_nothing(self):
        video = self.upload_video()
        self.assertTrue(video.file.name.startswith("instruction_videos/"))
        self.assertNotIn("private-original-name", video.file.name)
        self.assertEqual(video.file_size, len(MP4))
        self.assertEqual(video.file_mime, "video/mp4")
        self.client.logout()
        response = self.client.get(reverse("info_videos"))
        self.assertContains(response, 'preload="none"')
        self.assertContains(response, "controls")
        self.assertNotContains(response, "autoplay")
        self.assertNotContains(response, "/media/instruction_videos/")

    def test_unpublished_video_file_is_private_even_with_known_id_and_filename(self):
        video = self.upload_video(published=False)
        url = reverse("info_video_file", args=[video.pk])
        self.client.logout()
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.head(url).status_code, 404)
        self.assertEqual(self.client.get("/media/" + video.file.name).status_code, 404)
        self.client.force_login(self.player)
        self.assertEqual(self.client.get(url, HTTP_RANGE="bytes=0-10").status_code, 404)
        self.client.force_login(self.admin)
        response = self.client.get(url)
        self.assertEqual(b"".join(response.streaming_content), MP4)
        close_response(response)

    def test_stream_range_head_and_invalid_ranges(self):
        video = self.upload_video()
        self.client.logout()
        url = reverse("info_video_file", args=[video.pk])
        for header, wanted in (("bytes=4-11", MP4[4:12]), ("bytes=-7", MP4[-7:]), ("bytes=8-", MP4[8:])):
            response = self.client.get(url, HTTP_RANGE=header)
            self.assertEqual(response.status_code, 206)
            self.assertEqual(int(response["Content-Length"]), len(wanted))
            self.assertEqual(b"".join(response.streaming_content), wanted)
            self.assertEqual(response["X-Content-Type-Options"], "nosniff")
            close_response(response)
        response = self.client.head(url, HTTP_RANGE="bytes=4-11")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.content, b"")
        self.assertEqual(response["Content-Length"], str(len(MP4)))
        for invalid in ("bytes=9999-", "bytes=20-10", "bytes=-0", "bytes=0-1,4-5", "invalid"):
            response = self.client.get(url, HTTP_RANGE=invalid)
            self.assertEqual(response.status_code, 416)
            self.assertEqual(response["Content-Range"], f"bytes */{len(MP4)}")

    def test_missing_storage_file_returns_404(self):
        video = self.video(external_url="", file="instruction_videos/missing.mp4", file_mime="video/mp4")
        self.assertEqual(self.client.get(reverse("info_video_file", args=[video.pk])).status_code, 404)

    def test_replacing_file_with_link_and_deleting_video_removes_old_files(self):
        video = self.upload_video()
        name, storage = video.file.name, video.file.storage
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.post(reverse("info_video_edit", args=[video.pk]), self.payload())
        self.assertEqual(response.status_code, 302)
        self.assertFalse(storage.exists(name))
        video.refresh_from_db()
        self.assertFalse(video.file)
        other = self.upload_video()
        name = other.file.name
        delete_url = reverse("info_video_delete", args=[other.pk])
        self.assertEqual(self.client.get(delete_url).status_code, 200)
        self.assertTrue(HelpVideo.objects.filter(pk=other.pk).exists())
        self.assertEqual(self.client.post(delete_url, {"confirm": "wrong"}).status_code, 400)
        with self.captureOnCommitCallbacks(execute=True):
            self.assertEqual(self.client.post(delete_url, {"confirm": str(other.pk)}).status_code, 302)
        self.assertFalse(storage.exists(name))
        self.assertFalse(HelpVideo.objects.filter(pk=other.pk).exists())

    def test_edit_without_new_upload_retains_current_video(self):
        video = self.upload_video()
        name = video.file.name
        response = self.client.post(reverse("info_video_edit", args=[video.pk]), self.payload(
            source="upload", external_url="", title="Updated title"))
        self.assertEqual(response.status_code, 302)
        video.refresh_from_db()
        self.assertEqual(video.file.name, name)
        self.assertEqual(video.title, "Updated title")

    def test_csrf_protects_administrator_changes(self):
        client = VerifiedAdminClient(enforce_csrf_checks=True)
        client.force_login(self.admin)
        self.assertEqual(client.post(reverse("info_video_create"), self.payload()).status_code, 403)
        self.assertFalse(HelpVideo.objects.exists())

    def test_unverified_old_administrator_session_cannot_manage_videos(self):
        client = Client()
        client.force_login(self.admin)
        response = client.get(reverse("info_videos_manage"))
        self.assertEqual(response.status_code, 302)
        self.assertEqual(reverse("account_email_two_factor_verify"), response.url)

    def test_donations_are_disabled_even_with_future_flag_and_preview_is_private(self):
        for enabled in (False, True):
            with self.settings(SUPPORT_PAYMENTS_ENABLED=enabled):
                response = self.client.get(reverse("info_donate"))
                self.assertContains(response, "Støttebetaling er ikke tilgjengelig ennå")
                self.assertNotContains(response, 'name="card')
                # The shared header now contains the language selector. The
                # support page itself must still offer no payment form.
                content = response.content.decode(response.charset)
                self.assertIn("<main", content)
                main_content = content.split("<main", 1)[1].split("</main>", 1)[0]
                self.assertNotIn("<form", main_content)
                self.assertNotContains(response, "Betal nå")
        preview = reverse("info_thanks_preview")
        self.assertEqual(self.client.get(preview).status_code, 302)
        self.client.force_login(self.player)
        self.assertEqual(self.client.get(preview).status_code, 403)
        self.client.force_login(self.admin)
        response = self.client.get(preview)
        self.assertContains(response, "FORHÅNDSVISNING")
        self.assertContains(response, "Ingen betaling er gjennomført eller bekreftet")
        self.assertIn("no-store", response["Cache-Control"])

    def test_footer_is_in_normal_document_flow(self):
        response = self.client.get(reverse("info_home"))
        content = response.content.decode()
        self.assertIn('class="site-support-footer"', content)
        self.assertLess(content.index("</main>"), content.index('class="site-support-footer"'))
