"""Administrasjon → Statistikk (16 December 2026).

- One sum per day of pages opened, and how many of them by someone logged in.
  No IP address, cookie, page address or user is stored, so the privacy
  policy stays true. Robots, scripts, prefetching, administrators and
  moderators are not counted, and nor is the PC map program.
- The page shows only sums: online now (only those who show it), signed-in
  users, accounts, page views and parties (not test parties), and a table of
  the last 30 days. Only superusers may open it.
"""
from datetime import timedelta
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.http import HttpResponse, JsonResponse
from django.test import RequestFactory, override_settings
from django.urls import reverse
from django.utils import timezone

from . import site_stats
from .models import Party
from .site_stats import count_page_view, counts_as_page_view, overview
from .site_stats_models import DailyPageViews
from .social_models import Profile
from .testing_helpers import NorwegianClient, VerifiedAdminClient
from .testing_helpers import NorwegianTestCase as TestCase

BROWSER = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"


def today():
    return timezone.localdate(timezone.now(), timezone=timezone.get_default_timezone())


def sums():
    row = DailyPageViews.objects.filter(day=today()).first()
    return (row.pages, row.signed_in) if row else (0, 0)


class CountingRuleTests(TestCase):
    def setUp(self):
        users = get_user_model().objects
        self.alice = users.create_user("s16-alice", password="x-pass-1234")
        self.factory = RequestFactory()

    def open(self, client=None, path=None, **headers):
        return (client or self.client).get(path or reverse("home"), HTTP_USER_AGENT=headers.pop("agent", BROWSER), **headers)

    def test_an_ordinary_page_is_counted_with_nothing_personal(self):
        self.assertEqual(self.open().status_code, 200)
        self.assertEqual(sums(), (1, 0))
        self.client.force_login(self.alice)
        self.open()
        self.open(path=reverse("info_about"))
        self.assertEqual(sums(), (3, 2))
        # The table has a day and two numbers, nothing else.
        self.assertEqual({field.name for field in DailyPageViews._meta.get_fields()}, {"day", "pages", "signed_in"})
        self.assertEqual(DailyPageViews.objects.count(), 1)

    def test_scripts_robots_prefetching_and_errors_are_not_counted(self):
        self.open(agent="")
        for robot in ("Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)", "facebookexternalhit/1.1",
                      "Mozilla/5.0 (compatible; Discordbot/2.0)", "curl/8.5.0", "python-requests/2.32",
                      "Mozilla/5.0 HeadlessChrome/131.0", "Mozilla/5.0+(compatible; UptimeRobot/2.0; http://www.uptimerobot.com/)"):
            self.open(agent=robot)
        self.open(HTTP_SEC_FETCH_MODE="cors")
        self.open(HTTP_SEC_PURPOSE="prefetch;prerender")
        self.open(HTTP_PURPOSE="prefetch")
        self.open(HTTP_X_REQUESTED_WITH="XMLHttpRequest")
        self.assertEqual(self.open(path="/finnes-ikke-s16/").status_code, 404)
        self.client.post(reverse("home"), HTTP_USER_AGENT=BROWSER)
        self.open(path="/healthz/")
        self.assertEqual(sums(), (0, 0))
        # A browser that opens a page normally sends navigate.
        self.open(HTTP_SEC_FETCH_MODE="navigate", HTTP_SEC_FETCH_DEST="document")
        self.assertEqual(sums(), (1, 0))

    def test_only_html_pages_outside_the_administration(self):
        def rule(path="/", response=None, **headers):
            request = self.factory.get(path, HTTP_USER_AGENT=BROWSER, **headers)
            return counts_as_page_view(request, response or HttpResponse("<p>x</p>"))
        self.assertTrue(rule())
        self.assertFalse(rule(response=JsonResponse({"ok": True})))
        self.assertFalse(rule(response=HttpResponse(b"x", content_type="image/png")))
        self.assertFalse(rule(response=HttpResponse(status=302)))
        for path in ("/admin/", "/moderation/statistics/", "/static/home/site.css", "/media/x.png", "/cosmetic-art/1/"):
            self.assertFalse(rule(path), path)
        with override_settings(DESKTOP_WORKSHOP=True):
            self.assertFalse(rule())

    def test_administrators_and_moderators_are_not_counted(self):
        users = get_user_model().objects
        for user in (users.create_superuser("s16-admin", password="x-pass-1234"),
                     users.create_user("s16-moderator", password="x-pass-1234", is_staff=True)):
            client = VerifiedAdminClient()
            client.force_login(user)
            self.assertEqual(self.open(client).status_code, 200)
        self.assertEqual(sums(), (0, 0))

    @override_settings(DESKTOP_WORKSHOP=True)
    def test_the_pc_map_program_counts_nothing(self):
        self.open()
        self.assertEqual(DailyPageViews.objects.count(), 0)

    def test_a_failing_counter_never_breaks_a_page(self):
        with patch.object(site_stats, "count_page_view", side_effect=RuntimeError("broken")):
            self.assertEqual(self.open().status_code, 200)
        self.assertEqual(sums(), (0, 0))


class CounterTests(TestCase):
    def test_sums_add_up_and_old_days_are_deleted_on_a_new_day(self):
        day = today()
        DailyPageViews.objects.create(day=day - timedelta(days=site_stats.KEEP_DAYS + 1), pages=5)
        DailyPageViews.objects.create(day=day - timedelta(days=site_stats.KEEP_DAYS - 1), pages=7)
        count_page_view(False, day=day)
        count_page_view(True, day=day)
        count_page_view(True, day=day)
        self.assertEqual(sums(), (3, 2))
        self.assertEqual(sorted(DailyPageViews.objects.values_list("pages", flat=True)), [3, 7])


class OverviewTests(TestCase):
    def setUp(self):
        self.users = get_user_model().objects
        self.now = timezone.now()

    def user(self, name, *, shows=True, active=None, login=None, joined=None, is_active=True):
        user = self.users.create_user(name, is_active=is_active)
        Profile.objects.update_or_create(user=user, defaults={"show_presence": shows, "last_active": active})
        changes = {key: value for key, value in (("last_login", login), ("date_joined", joined)) if value}
        if changes:
            self.users.filter(pk=user.pk).update(**changes)
        return user

    def party(self, name, owner, *, status="waiting", is_test=False, created=None):
        party = Party.objects.create(owner=owner, name=name, status=status, is_test=is_test, victory_sc=3,
                                     registration_deadline=self.now + timedelta(days=2),
                                     setup_snapshot={"nations": [{"id": "red", "name": "Rød"}, {"id": "blue", "name": "Blå"}]})
        if created:
            Party.objects.filter(pk=party.pk).update(created_at=created)
        return party

    def test_online_counts_only_those_who_show_it(self):
        self.user("s16-shown", active=self.now - timedelta(minutes=1))
        self.user("s16-hidden", shows=False, active=self.now)
        self.user("s16-earlier", active=self.now - timedelta(minutes=10))
        self.user("s16-deleted", active=self.now, is_active=False)
        stats = overview(now=self.now)
        self.assertEqual(stats["online"], 1)
        self.assertEqual(stats["online_minutes"], 3)

    def test_signed_in_users_accounts_and_new_accounts(self):
        old = self.now - timedelta(days=60)
        self.user("s16-login", login=self.now - timedelta(hours=2), joined=old)
        self.user("s16-active", active=self.now - timedelta(hours=3), joined=old)
        self.user("s16-hidden-active", shows=False, active=self.now - timedelta(hours=3), joined=old)
        self.user("s16-last-week", login=self.now - timedelta(days=3), joined=self.now - timedelta(days=3))
        self.user("s16-new")
        self.user("s16-gone", is_active=False, joined=self.now - timedelta(days=10), login=self.now)
        stats = overview(now=self.now)
        self.assertEqual((stats["active_day"], stats["active_week"]), (2, 3))
        self.assertEqual(stats["accounts"], 5)
        self.assertEqual((stats["new_today"], stats["new_week"], stats["new_month"]), (1, 2, 3))
        rows = {row["day"]: row for row in stats["rows"]}
        self.assertEqual(rows[today()]["new_accounts"], 1)
        self.assertEqual(rows[today() - timedelta(days=3)]["new_accounts"], 1)

    def test_parties_leave_out_test_parties(self):
        owner = self.user("s16-owner")
        self.party("Venter", owner)
        self.party("Pågår", owner, status="running", created=self.now - timedelta(days=10))
        self.party("Ferdig", owner, status="finished", created=self.now - timedelta(days=40))
        self.party("Test", owner, status="running", is_test=True)
        stats = overview(now=self.now)
        self.assertEqual((stats["parties_waiting"], stats["parties_running"]), (1, 1))
        self.assertEqual((stats["parties_new_week"], stats["parties_new_month"]), (1, 2))
        self.assertEqual(sum(row["new_parties"] for row in stats["rows"]), 2)

    def test_page_view_sums_and_the_table(self):
        day = today()
        stats = overview(now=self.now)
        self.assertIsNone(stats["counting_since"])
        self.assertEqual((stats["views_today"], stats["most_pages"]), ({"pages": 0, "signed_in": 0}, 1))
        for back, pages, signed_in in ((0, 4, 1), (3, 10, 6), (20, 2, 0), (45, 99, 9)):
            DailyPageViews.objects.create(day=day - timedelta(days=back), pages=pages, signed_in=signed_in)
        stats = overview(now=self.now)
        self.assertEqual(stats["views_today"], {"pages": 4, "signed_in": 1})
        self.assertEqual(stats["views_week"], {"pages": 14, "signed_in": 7})
        self.assertEqual(stats["views_month"], {"pages": 16, "signed_in": 7})
        self.assertEqual(stats["counting_since"], day - timedelta(days=45))
        self.assertEqual(len(stats["rows"]), 30)
        self.assertEqual(stats["rows"][0]["day"], day)
        self.assertEqual([row["pages"] for row in stats["rows"][:4]], [4, 0, 0, 10])
        self.assertEqual(stats["most_pages"], 10)


class StatisticsPageTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        users = get_user_model().objects
        self.admin = users.create_superuser("s16-admin", password="x-pass-1234")
        self.alice = users.create_user("s16-alice-secret-name", password="x-pass-1234", email="alice-private@example.org")
        self.moderator = users.create_user("s16-moderator", password="x-pass-1234", is_staff=True)
        Profile.objects.update_or_create(user=self.alice, defaults={"show_presence": True, "last_active": timezone.now()})
        self.url = reverse("moderation_statistics")

    def test_only_administrators_open_the_page(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        for user in (self.alice, self.moderator):
            self.client.force_login(user)
            self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("moderation_dashboard")), 'href="%s"' % self.url)
        page = self.client.get(self.url)
        self.assertContains(page, "<h1>Statistikk</h1>")
        self.assertContains(page, "data-site-stats")
        self.assertContains(page, "Ingen sidevisninger er talt ennå.")
        self.assertContains(page, "Testpartier telles ikke.")
        self.assertEqual(page.content.decode().count("<meter "), 30)

    def test_the_page_shows_sums_only_in_both_languages(self):
        DailyPageViews.objects.create(day=today(), pages=12, signed_in=5)
        self.client.force_login(self.admin)
        page = self.client.get(self.url).content.decode()
        self.assertIn('<p class="site-stat-number">1</p>', page)  # Alice, who shows it, is online
        self.assertIn("Telles fra ", page)
        self.assertIn('value="12"', page)
        for private in ("s16-alice-secret-name", "alice-private@example.org", "s16-moderator"):
            self.assertNotIn(private, page)
        english = VerifiedAdminClient(HTTP_ACCEPT_LANGUAGE="en-gb")
        english.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        english.force_login(self.admin)
        page = english.get(self.url, HTTP_ACCEPT_LANGUAGE="en-gb")
        self.assertContains(page, "<h1>Statistics</h1>")
        self.assertContains(page, "Online now")
        self.assertContains(page, "Counted since ")
        self.assertContains(page, "Day by day, last 30 days")
        self.assertNotContains(page, "Sidevisninger")

    def test_opening_the_statistics_page_is_not_counted(self):
        self.client.force_login(self.admin)
        self.client.get(self.url, HTTP_USER_AGENT=BROWSER)
        self.assertEqual(DailyPageViews.objects.count(), 0)
        anonymous = NorwegianClient()
        self.assertEqual(anonymous.get(self.url, HTTP_USER_AGENT=BROWSER).status_code, 302)
        self.assertEqual(DailyPageViews.objects.count(), 0)
