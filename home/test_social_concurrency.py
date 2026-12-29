"""Concurrent ordinary requests must not crash when SQLite has another writer."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event, Timer
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import OperationalError, close_old_connections, connection, transaction
from .testing_helpers import NorwegianTransactionTestCase as TransactionTestCase
from django.urls import reverse
from django.utils import timezone

from .social_models import FriendshipRequest, Profile


class SocialConcurrencyTests(TransactionTestCase):
    def setUp(self):
        self.alice = get_user_model().objects.create_user("concurrent-alice")
        self.bob = get_user_model().objects.create_user("concurrent-bob")
        self.request = FriendshipRequest.objects.create(sender=self.alice, recipient=self.bob)
        Profile.objects.create(user=self.alice)
        self.client.force_login(self.bob)

    def test_accept_during_another_database_write_succeeds_without_duplicate(self):
        if connection.vendor != "sqlite":
            self.skipTest("SQLite-specific writer contention regression")
        locked, release = Event(), Event()

        def writer():
            close_old_connections()
            try:
                with transaction.atomic():
                    Profile.objects.filter(user_id=self.alice.pk).update(last_active=timezone.now())
                    locked.set()
                    if not release.wait(5):
                        raise AssertionError("The request did not reach the contended write")
            finally:
                close_old_connections()

        timers = []
        def after_first_write_attempt(execute, sql, params, many, context):
            # A transaction asks for the writer as it begins (config/database_settings.py).
            if sql == "BEGIN IMMEDIATE" and not timers:
                timer = Timer(.12, release.set)
                timers.append(timer)
                timer.start()
            return execute(sql, params, many, context)

        with ThreadPoolExecutor(max_workers=1) as pool:
            job = pool.submit(writer)
            self.assertTrue(locked.wait(5))
            try:
                with connection.execute_wrapper(after_first_write_attempt):
                    response = self.client.post(reverse("contact_action"), {"action": "accept", "request_id": self.request.pk})
            finally:
                release.set()
                for timer in timers:
                    timer.join()
                job.result(timeout=5)
        self.assertEqual(response.status_code, 302)
        self.request.refresh_from_db()
        self.assertEqual(self.request.status, "accepted")
        self.assertEqual(FriendshipRequest.objects.count(), 1)

    def test_busy_contact_returns_retry_message_and_keeps_pending_request(self):
        with patch("home.social_service.respond_friend", side_effect=OperationalError("database is locked")):
            response = self.client.post(reverse("contact_action"), {"action": "accept", "request_id": self.request.pk}, follow=True)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Last vennelisten på nytt")
        self.assertNotContains(response, "OperationalError")
        self.request.refresh_from_db()
        self.assertEqual(self.request.status, "pending")

    def test_busy_presence_is_retryable_without_a_debug_error_page(self):
        with patch("home.social_views.heartbeat", side_effect=OperationalError("database is locked")):
            response = self.client.post(reverse("social_presence"))
        self.assertEqual(response.status_code, 409)
        self.assertTrue(response.json()["retryable"])
