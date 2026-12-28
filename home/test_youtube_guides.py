"""YouTube URL-only publishing, safe click-to-load presentation and permissions."""
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import SimpleTestCase
from django.urls import reverse

from .info_models import HelpVideo
from .info_video_service import validate_video_url, validate_youtube_url, youtube_video_id
from .testing_helpers import NorwegianTestCase as TestCase, VerifiedAdminClient


VIDEO_ID = "aB3dE5gH7_-"
CANONICAL = "https://www.youtube.com/watch?v=" + VIDEO_ID


class YouTubeURLTests(SimpleTestCase):
    def test_supported_urls_are_normalised_without_network_or_tracking_parameters(self):
        urls = ["https://youtube.com/watch?v=" + VIDEO_ID,
                "https://www.youtube.com/watch?v=" + VIDEO_ID + "&list=not-used&feature=share&t=30#ignored",
                "https://m.youtube.com/watch?v=" + VIDEO_ID,
                "https://youtu.be/" + VIDEO_ID + "?si=tracking",
                "http://www.youtu.be/" + VIDEO_ID + "/",
                "https://www.youtube.com/shorts/" + VIDEO_ID,
                "https://youtube.com/live/" + VIDEO_ID + "/",
                "https://www.youtube.com/embed/" + VIDEO_ID]
        for url in urls:
            with self.subTest(url=url):
                self.assertEqual(validate_youtube_url(url), CANONICAL)
                self.assertEqual(validate_video_url(url), CANONICAL)
                self.assertEqual(youtube_video_id(url), VIDEO_ID)

    def test_spoofed_hosts_userinfo_ports_invalid_ids_and_html_never_become_players(self):
        urls = ["https://www.youtube.com.evil.invalid/watch?v=" + VIDEO_ID,
                "https://notyoutube.com/watch?v=" + VIDEO_ID,
                "https://youtu.be.evil.invalid/" + VIDEO_ID,
                "https://youtube.com@evil.invalid/watch?v=" + VIDEO_ID,
                "https://evil.invalid@youtube.com/watch?v=" + VIDEO_ID,
                "https://youtube.com:444/watch?v=" + VIDEO_ID,
                "https://youtube.com:443/watch?v=" + VIDEO_ID,
                "https://youtube.com./watch?v=" + VIDEO_ID,
                "https://www.youtube.com/watch?v=short",
                "https://youtu.be/" + VIDEO_ID + "extra",
                "https://youtu.be/" + VIDEO_ID + "/unexpected",
                "https://youtube.com/watch?v=" + VIDEO_ID + "&v=anotherID11",
                "https://youtube.com/playlist?list=" + VIDEO_ID,
                "https://youtube.com/channel/" + VIDEO_ID,
                "https://youtube.com/embed/%61B3dE5gH7_-",
                "javascript:alert(1)", "file:///C:/secret", "//youtube.com/watch?v=" + VIDEO_ID,
                '<iframe src="https://youtube.com/embed/' + VIDEO_ID + '"></iframe>']
        for url in urls:
            with self.subTest(url=url), self.assertRaises(ValidationError):
                validate_youtube_url(url)

    def test_other_services_remain_safe_plain_links_without_automatic_embedding(self):
        self.assertIsNone(youtube_video_id("https://example.org/video"))
        self.assertEqual(validate_video_url("https://example.org/video"), "https://example.org/video")


class YouTubeGuideTests(TestCase):
    client_class = VerifiedAdminClient

    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser("guide-admin", "", "test-only-guide-password")
        cls.player = get_user_model().objects.create_user("guide-player")

    def setUp(self):
        self.client.force_login(self.admin)
        self.create = reverse("info_video_create")

    def test_url_only_can_publish_with_optional_title_category_and_order_defaults(self):
        response = self.client.post(self.create, {"external_url": "https://youtu.be/" + VIDEO_ID, "action": "publish"})
        self.assertEqual(response.status_code, 302)
        video = HelpVideo.objects.get()
        self.assertEqual(video.external_url, CANONICAL)
        self.assertEqual((video.title, video.category, video.display_order), ("YouTube", "getting_started", 0))
        self.assertTrue(video.published)
        self.assertFalse(video.file)

    def test_preview_does_not_save_and_published_video_can_be_saved_as_draft(self):
        data = {"external_url": CANONICAL, "title": "Min egen guide", "action": "preview"}
        response = self.client.post(self.create, data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-youtube-player")
        self.assertContains(response, "Min egen guide")
        self.assertNotContains(response, "<iframe")
        self.assertFalse(HelpVideo.objects.exists())
        self.client.post(self.create, {**data, "action": "publish"})
        video = HelpVideo.objects.get()
        response = self.client.post(reverse("info_video_edit", args=[video.pk]), {**data, "action": "draft"})
        self.assertEqual(response.status_code, 302)
        video.refresh_from_db()
        self.assertFalse(video.published)
        self.client.logout()
        self.assertNotContains(self.client.get(reverse("info_videos")), "Min egen guide")

    def test_invalid_or_non_youtube_default_url_is_not_saved(self):
        for url in ("https://youtube.com/watch?v=bad", "https://youtube.com.evil.invalid/watch?v=" + VIDEO_ID):
            with self.subTest(url=url):
                self.assertEqual(self.client.post(self.create, {"external_url": url, "action": "publish"}).status_code, 400)
        self.assertFalse(HelpVideo.objects.exists())

    def test_public_page_has_safe_link_and_consent_button_with_no_remote_resource(self):
        video = HelpVideo.objects.create(title="<script>My title</script>", published=True,
            external_url="https://youtu.be/" + VIDEO_ID + "?si=tracking")
        self.client.logout()
        response = self.client.get(reverse("info_videos"))
        self.assertContains(response, 'data-youtube-id="' + VIDEO_ID + '"')
        self.assertContains(response, 'href="' + CANONICAL + '"')
        self.assertContains(response, 'rel="noopener noreferrer"')
        self.assertContains(response, "Vis YouTube-spiller")
        self.assertContains(response, "&lt;script&gt;My title&lt;/script&gt;")
        self.assertNotContains(response, "<script>My title")
        self.assertNotContains(response, "<iframe")
        self.assertNotContains(response, 'src="https://')
        self.assertNotContains(response, "youtube-nocookie.com")
        self.assertNotContains(response, "si=tracking")
        video.refresh_from_db()
        self.assertEqual(video.external_url, "https://youtu.be/" + VIDEO_ID + "?si=tracking")

    def test_unsafe_youtube_legacy_rows_are_not_embedded_or_linked(self):
        HelpVideo.objects.create(title="Bad old link", published=True, external_url="https://youtube.com/watch?v=bad")
        response = self.client.get(reverse("info_videos"))
        self.assertNotContains(response, "data-youtube-player")
        self.assertNotContains(response, "watch?v=bad")

    def test_player_cannot_publish_with_plain_or_spoofed_administrator_post(self):
        self.client.force_login(self.player)
        self.assertEqual(self.client.post(self.create, {"external_url": CANONICAL, "action": "publish"}).status_code, 403)
        self.assertFalse(HelpVideo.objects.exists())

    def test_form_and_player_use_selected_language_without_translating_authored_title(self):
        HelpVideo.objects.create(title="Egen tittel", published=True, external_url=CANONICAL)
        for lang, publish, play, preview in (("nb", "Publiser video", "Vis YouTube-spiller", "Forhåndsvis YouTube-lenke"),
                                            ("en-gb", "Publish video", "Load YouTube player", "Preview YouTube link")):
            with self.subTest(lang=lang):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = lang
                page = self.client.get(self.create)
                self.assertContains(page, publish)
                self.assertContains(page, preview)
                public = self.client.get(reverse("info_videos"))
                self.assertContains(public, play)
                self.assertContains(public, "Egen tittel")
                self.assertNotContains(public, "Load YouTube player" if lang == "nb" else "Vis YouTube-spiller")
