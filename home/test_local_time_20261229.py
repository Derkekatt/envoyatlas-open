"""Times in the reader's own time (29 December 2026, home/local_time.py).

The browser does the last step; scripts/check_local_time_20261229.py tests that
in New York, Tokyo and Oslo. Here: what the server sends, and what it accepts.
"""
from datetime import datetime, timedelta, timezone as fixed_zones
from pathlib import Path
import re
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core import mail
from django.urls import reverse
from django.utils import timezone, translation

from . import chat_service, notifications
from . import test_parties as fixtures
from .game_master import extend_deadline
from .gameplay import phase_key
from .local_time import OwnTimeInput, instant, norwegian_with_offset, notice_times, time_tag
from .models import Party, PartyDraft
from .notification_models import Notification, NotificationSettings
from .party_forms import PartySettingsForm
from .party_service import join_party, open_registration, save_draft_settings, settings_initial, start_party
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase, NorwegianTestCase as TestCase

WINTER = datetime(2026, 12, 29, 16, 0, tzinfo=fixed_zones.utc)
SUMMER = datetime(2027, 7, 1, 16, 30, tzinfo=fixed_zones.utc)
HOME = Path(settings.BASE_DIR) / "home"
# Read by the site's administrator only, who is in Norway.
ADMINISTRATOR = {"report_detail.html", "report_evidence.html", "report_list.html", "site_email_settings.html", "support_admin_case.html"}


class TextTests(SimpleTestCase):
    def test_a_page_says_whose_time_it_is_until_the_browser_has_changed_it(self):
        self.assertEqual(time_tag(WINTER), '<time datetime="2026-12-29T16:00:00Z" data-local-time="labelled">29.12.2026 17:00 (norsk tid)</time>')
        self.assertEqual(time_tag(SUMMER, label=False), '<time datetime="2027-07-01T16:30:00Z" data-local-time="plain">01.07.2027 18:30</time>')
        with translation.override("en-gb"):
            self.assertIn(">29.12.2026 17:00 (Norwegian time)<", time_tag(WINTER))
        for nothing in (None, "", "not a time"):
            self.assertEqual(time_tag(nothing), "")

    def test_an_email_gives_the_distance_from_utc(self):
        self.assertEqual(norwegian_with_offset(WINTER), "29.12.2026 17:00 (norsk tid, UTC+1)")
        self.assertEqual(norwegian_with_offset(SUMMER), "01.07.2027 18:30 (norsk tid, UTC+2)")
        with translation.override("en-gb"):
            self.assertEqual(norwegian_with_offset(WINTER), "29.12.2026 17:00 (Norwegian time, UTC+1)")

    def test_the_time_in_a_stored_notice_is_found(self):
        for text in ("Spillederen forlenget fristen. Ny frist: 29.12.2026 17:00 (Europe/Oslo).",
                     "The game master extended the deadline. New deadline: 29.12.2026 17:00 (Europe/Oslo)."):
            self.assertEqual(notice_times(text), [{"text": "29.12.2026 17:00 (Europe/Oslo)", "at": "2026-12-29T16:00:00Z"}])
        for text in ("", None, "Partiet har startet.", "29.12.2026 17:00", "99.99.2026 17:00 (Europe/Oslo)"):
            self.assertEqual(notice_times(text), [])

    def test_no_page_writes_a_fixed_time_zone(self):
        for path in sorted((HOME / "templates" / "home").glob("*.html")):
            page = path.read_text(encoding="utf-8")
            self.assertNotIn("Europe/Oslo", page, path.name)
            if path.name not in ADMINISTRATOR:
                self.assertNotRegex(page, r"date:.d\.m\.Y H:i", f"{path.name}: use {{% local_time %}}")
        for path in sorted((HOME / "static" / "home").glob("*.js")):
            self.assertNotIn("Europe/Oslo", path.read_text(encoding="utf-8"), path.name)


class FieldTests(SimpleTestCase):
    """The deadline an organiser writes: the browser sends the moment itself."""

    def field(self, value):
        return OwnTimeInput().render("registration_deadline", value)

    def test_the_field_holds_norwegian_time_and_the_moment(self):
        for value in (WINTER, timezone.localtime(WINTER), "2026-12-29T16:00:00Z", "2026-12-29T16:00:00.000Z", "2026-12-29T17:00", "2026-12-29 17:00"):
            html = self.field(value)
            self.assertIn('type="datetime-local"', html)
            self.assertIn('value="2026-12-29T17:00"', html, value)
            self.assertIn('data-local-input="2026-12-29T16:00:00Z"', html, value)
        self.assertIn('data-local-input=""', self.field(None))
        self.assertIn('data-local-input=""', self.field("2026-02-31T17:00"))

    def test_the_form_takes_a_moment_and_a_norwegian_wall_clock(self):
        wall = (timezone.localtime(timezone.now()) + timedelta(days=3)).replace(second=0, microsecond=0)
        for sent in (instant(wall), wall.astimezone(fixed_zones.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z"),
                     wall.strftime("%Y-%m-%dT%H:%M"), wall.strftime("%Y-%m-%d %H:%M"), wall):
            form = PartySettingsForm(fixtures.settings_data(registration_deadline=sent))
            self.assertTrue(form.is_valid(), (sent, form.errors))
            self.assertEqual(form.cleaned_data["registration_deadline"], wall, sent)
        for wrong in ("", "i morgen", "2026-02-31T17:00:00Z"):
            self.assertIn("registration_deadline", PartySettingsForm(fixtures.settings_data(registration_deadline=wrong)).errors)

    def test_the_label_says_norwegian_time_in_both_languages(self):
        self.assertEqual(str(PartySettingsForm.base_fields["registration_deadline"].label), "Påmeldingsfrist (norsk tid)")
        with translation.override("en-gb"):
            self.assertEqual(str(PartySettingsForm.base_fields["registration_deadline"].label), "Registration deadline (Norwegian time)")


class GameTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("time-owner", password="Account-password")
        cls.alice = users.create_user("time-alice", "alice@example.test", "Account-password")
        cls.bob = users.create_user("time-bob", password="Account-password")
        cls.source, cls.setup = fixtures.fixture_setup(cls.owner, region_count=4, nation_count=2)

    def draft(self, **changes):
        form = PartySettingsForm(fixtures.settings_data(**changes), board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertTrue(form.is_valid(), form.errors)
        draft = PartyDraft.objects.create(owner=self.owner, map_template=self.source, setup=self.setup, step=4)
        save_draft_settings(draft, form.cleaned_data)
        draft.save()
        return draft

    def running(self, **changes):
        party = open_registration(self.draft(**changes).pk, self.owner)
        join_party(party.pk, self.alice, nation="country0")
        join_party(party.pk, self.bob, nation="country1")
        return start_party(party.pk, self.owner)

    def page(self, name, *args, user=None, query="", language="nb"):
        self.client.force_login(user or self.owner)
        response = self.client.get(reverse(name, args=args) + query, HTTP_ACCEPT_LANGUAGE=language)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_making_a_game(self):
        draft = self.draft()
        deadline = settings_initial(draft)["registration_deadline"]
        field = self.page("party_wizard", draft.pk, query="?step=3")
        self.assertIn(f'data-local-input="{instant(deadline)}"', field)
        self.assertIn(timezone.localtime(deadline).strftime('value="%Y-%m-%dT%H:%M"'), field)
        self.assertIn("Påmeldingsfrist (norsk tid)", field)
        self.assertIn("Hver spiller ser fristene i sin egen tid.", field)
        self.assertInHTML(time_tag(deadline), self.page("party_wizard", draft.pk, query="?step=4"))

    def test_a_deadline_in_the_past_comes_back_as_it_was_written(self):
        draft = self.draft()
        draft.step = 3
        draft.save()
        self.client.force_login(self.owner)
        past = (timezone.now() - timedelta(days=1)).replace(second=0, microsecond=0)
        response = self.client.post(reverse("party_wizard", args=[draft.pk]) + "?step=3", {
            **fixtures.settings_data(registration_deadline=instant(past)), "step": "3", "action": "next"})
        page = response.content.decode()
        self.assertIn("Påmeldingsfristen må ligge fram i tid", page)
        self.assertIn(f'data-local-input="{instant(past)}"', page)
        self.assertIn(timezone.localtime(past).strftime('value="%Y-%m-%dT%H:%M"'), page)

    def test_the_lobby_and_the_game_page(self):
        party = self.running(game_master=True)
        for language, label in (("nb", "norsk tid"), ("en-gb", "Norwegian time")):
            page = self.page("party_lobby", party.pk, language=language)
            shown = timezone.localtime(party.phase_deadline).strftime("%d.%m.%Y %H:%M")
            tag = f'<time datetime="{instant(party.phase_deadline)}" data-local-time="labelled">{shown} ({label})</time>'
            self.assertEqual(page.count(tag), 2)  # the deadline, and what the game master can extend
            self.assertIn(f'datetime="{instant(party.registration_deadline)}"', page)
        self.assertIn("DEADLINE · YOUR TIME", self.page("party_play", party.pk, user=self.alice, language="en-gb"))
        orders = self.page("party_play", party.pk, user=self.alice, query="?view=orders")
        self.assertIn(time_tag(party.phase_deadline), orders)
        # The file that changes the times comes before every file that uses it.
        scripts = re.findall(r'<script src="[^"]*/home/([a-z-]+)', orders)
        self.assertLess(scripts.index("local-time"), min(map(scripts.index, ("language-selector", "party-settings"))))

    def test_a_notice_in_the_chat_carries_the_moment(self):
        party = self.running(game_master=True)
        extended = extend_deadline(party.pk, self.owner, amount=1, unit="days", expected_phase=phase_key(party))
        common = next(row for row in chat_service.overview(party.pk, self.alice)["conversations"] if row["kind"] == "common")
        shown = timezone.localtime(extended.phase_deadline).strftime("%d.%m.%Y %H:%M (Europe/Oslo)")
        self.assertIn(shown, common["last_message"]["text"])
        # A notice is written in whole minutes.
        self.assertEqual(common["last_message"]["times"], [{"text": shown, "at": instant(extended.phase_deadline.replace(second=0))}])
        chat_service.act(party.pk, self.alice, {"action": "send", "conversation_id": common["id"], "text": f"Husk {shown}",
                                                "client_id": "11111111-1111-4111-8111-111111111111"})
        common = next(row for row in chat_service.overview(party.pk, self.bob)["conversations"] if row["kind"] == "common")
        self.assertNotIn("times", common["last_message"])  # what a player wrote is never changed

    def test_push_email_and_discord(self):
        party = Party.objects.get(pk=self.running().pk)
        NotificationSettings.objects.create(user=self.alice, language="en-gb", choices={"game_start": {"email": True, "push": True}})
        notifications.detect_party_events(timezone.now())
        written = timezone.localtime(party.phase_deadline).strftime("%d.%m.%Y %H:%M") + (
            " (Norwegian time, UTC+%d)" % (timezone.localtime(party.phase_deadline).utcoffset() / timedelta(hours=1)))
        with patch("home.notifications.send_push", return_value="sent") as push, \
             patch("home.notifications.send_email", return_value="sent") as email, patch("home.notifications._email_allowed", return_value=True):
            notifications.deliver(timezone.now())
        payload = next(call.args[1] for call in push.call_args_list if call.args[0] == self.alice)
        self.assertIn(written, payload["body"])
        self.assertEqual((payload["language"], payload["deadline"]),
                         ("en-gb", {"text": written, "at": instant(party.phase_deadline), "label": "(your time)"}))
        self.assertIn(written, next(call.args[2] for call in email.call_args_list if call.args[0] == self.alice))
        self.assertEqual(mail.outbox, [])
        notice = Notification.objects.filter(user=self.alice, kind="game_start").first()
        self.assertIn("Frist: <t:1>.", notifications.render(notice, lambda deadline: "<t:1>")[1])

    def test_a_notice_without_a_deadline_is_sent_as_before(self):
        row = Notification.objects.create(user=self.alice, kind="social", key="x", data={"sender": self.bob.pk}, send_after=timezone.now())
        with patch("home.notifications.send_push", return_value="sent") as push, patch("home.notifications.send_email", return_value="sent"):
            notifications.deliver(timezone.now())
        self.assertEqual(set(push.call_args.args[1]), {"title", "body", "url", "tag"})
        self.assertEqual(push.call_args.args[1]["tag"], row.kind)
