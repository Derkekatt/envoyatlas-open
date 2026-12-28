"""Slow-request log (15 December 2026): route names only, never addresses."""
from unittest.mock import patch

from django.test import TestCase, override_settings
from django.urls import reverse


class SlowRequestLogTests(TestCase):
    @override_settings(SLOW_REQUEST_SECONDS=0)
    def test_slow_request_names_the_route_but_not_the_address(self):
        with self.assertLogs("home.slow_requests", level="WARNING") as captured:
            response = self.client.get(reverse("info_getting_started") + "?token=private-query-value")
        self.assertEqual(response.status_code, 200)
        line = "\n".join(captured.output)
        self.assertIn("route=info_getting_started", line)
        self.assertIn("method=GET", line)
        self.assertIn("status=200", line)
        self.assertNotIn("private-query-value", line)
        self.assertNotIn("getting-started", line)

    @override_settings(SLOW_REQUEST_SECONDS=60, SLOW_REQUEST_GROWTH_MIB=10**6)
    def test_normal_requests_are_not_logged(self):
        with self.assertNoLogs("home.slow_requests", level="WARNING"):
            self.client.get(reverse("info_getting_started"))

    @override_settings(SLOW_REQUEST_SECONDS=60, SLOW_REQUEST_GROWTH_MIB=100)
    def test_memory_growth_alone_is_logged(self):
        readings = iter([200, 420])
        with patch("home.slow_requests.resident_mib", side_effect=lambda: next(readings)):
            with self.assertLogs("home.slow_requests", level="WARNING") as captured:
                self.client.get(reverse("info_getting_started"))
        self.assertIn("resident=420 MiB growth=220 MiB", "\n".join(captured.output))

    @override_settings(SLOW_REQUEST_SECONDS=0)
    def test_unknown_addresses_are_logged_without_their_path(self):
        with self.assertLogs("home.slow_requests", level="WARNING") as captured:
            self.client.get("/no-such-page-secret-name/")
        line = "\n".join(captured.output)
        self.assertIn("route=unresolved", line)
        self.assertNotIn("secret-name", line)
