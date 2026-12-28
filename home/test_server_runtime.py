"""Beta deployment limits, proxy trust, private job status and liveness."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
import tempfile
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.exceptions import ImproperlyConfigured
from django.core.files.base import ContentFile
from django.db import DatabaseError
from django.http import HttpResponse
from django.test import Client, RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from config.database_settings import build_database_settings
from config.runtime_settings import build_runtime_settings
from .health_views import healthz
from .map_job_models import MapJob
from .models import MapTemplate
from .resource_limits import BudgetedFileSystemStorage, MediaQuotaExceeded, media_owner
from .runtime_middleware import TrustedProxyMiddleware
from .testing_helpers import NorwegianTestCase as TestCase, NorwegianSimpleTestCase as SimpleTestCase


class RuntimeConfigurationTests(SimpleTestCase):
    def test_peer_needs_explicit_socket_and_does_not_need_a_password(self):
        env = {"DJANGO_PG_AUTH": "peer", "DJANGO_PGHOST": "/var/run/postgresql",
               "DJANGO_PGDATABASE": "envoyatlas_beta", "DJANGO_PGUSER": "envoyatlas_beta"}
        result = build_database_settings(env, ".", debug=False)["default"]
        self.assertEqual(result["PASSWORD"], "")
        self.assertEqual(result["HOST"], "/var/run/postgresql")
        self.assertEqual(result["OPTIONS"]["sslmode"], "disable")
        for host in ("127.0.0.1", "db.invalid", "relative/socket", "/var/../tmp", r"C:\socket"):
            with self.subTest(host=host), self.assertRaises(ImproperlyConfigured):
                build_database_settings({**env, "DJANGO_PGHOST": host}, ".", debug=False)

    def test_public_queue_cannot_be_disabled_or_have_unbounded_values(self):
        base = Path(__file__).resolve().parent.parent
        self.assertTrue(build_runtime_settings({}, base, debug=False)["MAP_JOBS_ENABLED"])
        self.assertFalse(build_runtime_settings({}, base, debug=True)["MAP_JOBS_ENABLED"])
        for invalid in ({"DJANGO_MAP_JOBS_ENABLED": "0"}, {"DJANGO_MAP_JOB_MAX_WAITING": "0"},
                        {"DJANGO_MAP_JOB_TIMEOUT_SECONDS": "999999"}, {"DJANGO_USER_MEDIA_QUOTA_MIB": "invalid"}):
            with self.subTest(invalid=invalid), self.assertRaises(ImproperlyConfigured):
                build_runtime_settings(invalid, base, debug=False)

    @override_settings(TRUSTED_PROXY_CIDRS=["127.0.0.1/32", "::1/128"])
    def test_only_real_proxy_may_replace_client_ip_for_rate_limits(self):
        middleware = TrustedProxyMiddleware(lambda request: HttpResponse(request.META["REMOTE_ADDR"]))
        factory = RequestFactory()
        direct = factory.get("/", REMOTE_ADDR="198.51.100.9", HTTP_X_REAL_IP="192.0.2.5")
        self.assertEqual(middleware(direct).content, b"198.51.100.9")
        proxy = factory.get("/", REMOTE_ADDR="127.0.0.1", HTTP_X_REAL_IP="192.0.2.5", HTTP_X_FORWARDED_FOR="spoofed")
        self.assertEqual(middleware(proxy).content, b"192.0.2.5")
        bad = factory.get("/", REMOTE_ADDR="127.0.0.1", HTTP_X_REAL_IP="192.0.2.5, attacker")
        self.assertEqual(middleware(bad).status_code, 400)

    def test_health_does_not_expose_database_exception(self):
        request = RequestFactory().get("/healthz/")
        with patch("home.health_views.connection") as database:
            database.cursor.side_effect = DatabaseError("private-config-fixture")
            response = healthz(request)
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.content, b"unavailable\n")


@override_settings(MEDIA_QUOTA_BYTES=100, USER_MEDIA_QUOTA_BYTES=60)
class MediaStorageLimitTests(TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.storage = BudgetedFileSystemStorage(location=self.directory.name)
        self.user = get_user_model().objects.create_user("quota-owner")

    def test_user_quota_is_enforced_even_before_database_reference_is_saved(self):
        with media_owner(self.user.pk):
            self.storage.save("map_sources/first.png", ContentFile(b"x" * 40))
            with self.assertRaises(MediaQuotaExceeded):
                self.storage.save("map_sources/second.png", ContentFile(b"x" * 30))
        self.assertFalse(self.storage.exists("map_sources/second.png"))

    def test_preexisting_shared_source_is_counted_without_a_ledger(self):
        path = Path(self.directory.name) / "map_sources" / "legacy.png"
        path.parent.mkdir()
        path.write_bytes(b"x" * 40)
        MapTemplate.objects.create(name="Legacy source", owner=self.user, source_image="map_sources/legacy.png")
        MapTemplate.objects.create(name="Shared source", owner=self.user, source_image="map_sources/legacy.png")
        with media_owner(self.user.pk):
            self.storage.save("map_sources/second.png", ContentFile(b"x" * 20))
            with self.assertRaises(MediaQuotaExceeded):
                self.storage.save("map_sources/third.png", ContentFile(b"x"))

    def test_site_quota_covers_files_without_an_owner(self):
        self.storage.save("instruction_videos/legacy.mp4", ContentFile(b"x" * 90))
        with self.assertRaises(MediaQuotaExceeded):
            self.storage.save("map_sources/too-large.png", ContentFile(b"x" * 11))

    def test_threaded_saves_cannot_both_pass_a_shared_site_limit(self):
        def attempt(index):
            try:
                self.storage.save(f"map_sources/{index}.png", ContentFile(b"x" * 70))
            except MediaQuotaExceeded:
                return False
            return True
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(attempt, (1, 2))), 1)

    def test_corrupt_quota_metadata_fails_closed(self):
        (Path(self.directory.name) / ".upload-owners.json").write_text("broken", encoding="utf-8")
        with self.assertRaises(MediaQuotaExceeded):
            self.storage.save("map_sources/new.png", ContentFile(b"x"))


@override_settings(DEBUG=True, MAP_JOBS_ENABLED=True)
class PrivateMapJobStatusTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("job-owner")
        self.other = get_user_model().objects.create_user("job-other")
        self.board = MapTemplate.objects.create(name="User-written map name", owner=self.owner)
        self.job = MapJob.objects.create(owner=self.owner, map_template=self.board, kind="repair",
            base_fingerprint="a" * 64, expires_at=timezone.now() + timedelta(hours=1))
        self.url = reverse("map_job_status", kwargs={"map_id": self.board.pk, "job_id": self.job.pk})

    def test_status_requires_owner_and_preserves_user_content_in_both_languages(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.other)
        self.assertIn(self.client.get(self.url).status_code, (403, 404))
        self.client.force_login(self.owner)
        for language, title in (("nb", "Kartberegning"), ("en-gb", "Map processing")):
            with self.subTest(language=language):
                response = self.client.get(self.url, HTTP_ACCEPT_LANGUAGE=language)
                self.assertContains(response, title)
                self.assertContains(response, "User-written map name")
                self.assertIn("no-store", response["Cache-Control"])

    def test_json_is_minimal_and_cancel_is_csrf_post_only(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.url, HTTP_ACCEPT="application/json")
        payload = response.json()
        self.assertEqual(payload["status"], "queued")
        self.assertEqual(payload["position"], 1)
        self.assertNotIn("parameters", payload)
        self.assertNotIn("input_image", payload)
        cancel = reverse("map_job_cancel", kwargs={"map_id": self.board.pk, "job_id": self.job.pk})
        self.assertEqual(self.client.get(cancel).status_code, 405)
        self.assertEqual(self.client.post(cancel).status_code, 302)
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, "cancelled")

    def test_running_job_does_not_offer_cancellation_it_cannot_perform(self):
        self.job.status = "running"
        self.job.save(update_fields=["status"])
        self.client.force_login(self.owner)
        self.assertFalse(self.client.get(self.url, HTTP_ACCEPT="application/json").json()["can_cancel"])

    def test_csrf_is_required_to_cancel_a_job(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.owner)
        cancel = reverse("map_job_cancel", kwargs={"map_id": self.board.pk, "job_id": self.job.pk})
        self.assertEqual(client.post(cancel).status_code, 403)
        self.job.refresh_from_db()
        self.assertEqual(self.job.status, "queued")

    @override_settings(ENFORCE_WRITE_LIMITS=True, WRITE_REQUESTS_PER_MINUTE=1)
    def test_write_limit_is_shared_but_read_polling_is_not_counted(self):
        self.client.force_login(self.owner)
        cancel = reverse("map_job_cancel", kwargs={"map_id": self.board.pk, "job_id": self.job.pk})
        self.assertEqual(self.client.post(cancel).status_code, 302)
        response = self.client.post(cancel, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response["Retry-After"], "60")
        self.assertIn("ett minutt", response.json()["error"])
        self.assertEqual(self.client.get(self.url, HTTP_ACCEPT="application/json").status_code, 200)


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
                   SYSTEM_EMAILS_PER_HOUR=2, SYSTEM_EMAILS_PER_RECIPIENT_HOUR=1)
class SharedAbuseLimitTests(TestCase):
    def test_mail_is_bounded_across_flows_without_bypassing_second_factors(self):
        from .site_email import send_system_mail
        send_system_mail("Fixture", "Fixture", ["fixture@example.invalid"], sensitive=True)
        with self.assertRaisesMessage(ValueError, "E-postgrensen"):
            send_system_mail("Fixture", "Fixture", ["fixture@example.invalid"], sensitive=True)
        self.assertEqual(len(mail.outbox), 1)

    @override_settings(REGISTRATIONS_PER_HOUR=1)
    def test_registration_site_limit_does_not_create_a_partial_account(self):
        from .account_security import create_registered_user
        create_registered_user(username="one-fixture", password=None)
        with self.assertRaises(ValueError):
            create_registered_user(username="two-fixture", password=None)
        self.assertFalse(get_user_model().objects.filter(username="two-fixture").exists())

    def test_health_and_beta_label_work_without_disabling_registration_or_spectators(self):
        self.assertEqual(self.client.get(reverse("healthz")).status_code, 200)
        with override_settings(SITE_BETA=True):
            page = self.client.get(reverse("login"))
        self.assertContains(page, "beta-badge")
        self.assertContains(page, reverse("register"))
