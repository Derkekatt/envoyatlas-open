"""Notifications by e-mail and push, and the site as an app (8 December 2026)."""
from datetime import timedelta
import json
import uuid
from unittest.mock import patch

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from django.contrib.auth import get_user_model
from django.core import mail
from django.conf import settings
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone

from . import notifications
from . import social_service as social
from . import test_parties as fixtures
from .account_models import AccountRateLimit, AccountSecurity
from .chat_service import act, overview
from .gameplay import phase_key
from .gameplay_models import PartyOrder, PhaseRecord
from .models import PartyDraft
from .notification_models import Notification, NotificationMarker, NotificationSettings, PushSubscription
from .party_forms import PartySettingsForm
from .party_service import join_party, open_registration, save_draft_settings, start_party
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase, NorwegianTestCase as TestCase
from .web_push import allowed_endpoint, b64url, b64url_decode, encrypt, generate_vapid_keys, private_key_from_b64, public_bytes, vapid_authorization

PRIVATE, PUBLIC = generate_vapid_keys()
PUSH = override_settings(WEBPUSH_PUBLIC_KEY=PUBLIC, WEBPUSH_PRIVATE_KEY=PRIVATE)
ENDPOINT = "https://fcm.googleapis.com/fcm/send/fixture-device"


def device_keys():
    key = ec.generate_private_key(ec.SECP256R1())
    return b64url(public_bytes(key)), b64url(b"0123456789abcdef")


class WebPushTests(SimpleTestCase):
    def test_encryption_matches_the_rfc_8291_example(self):
        server = private_key_from_b64("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw")
        body = encrypt(b"When I grow up, I want to be a watermelon",
                       "BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRpkNtoIAiw4",
                       "BTBZMqHH6r4Tts7J_aSIgg", salt=b64url_decode("DGv6ra1nlYgDCS1FRnbzlw"), server_key=server)
        self.assertEqual(b64url(body), "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")

    def test_vapid_token_is_signed_by_the_site_key_for_the_push_service(self):
        header = vapid_authorization(ENDPOINT, now=1_800_000_000, private_key=PRIVATE, public_key=PUBLIC)
        token = header.split("t=")[1].split(",")[0]
        self.assertTrue(header.endswith("k=" + PUBLIC))
        head, claims, signature = token.split(".")
        self.assertEqual(json.loads(b64url_decode(claims)), {"aud": "https://fcm.googleapis.com", "exp": 1_800_043_200,
                                                              "sub": "mailto:support@envoyatlas.site"})
        raw = b64url_decode(signature)
        public = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), b64url_decode(PUBLIC))
        public.verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                      f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))

    def test_only_the_browsers_push_services_are_contacted(self):
        for url in (ENDPOINT, "https://updates.push.services.mozilla.com/wpush/v2/x", "https://web.push.apple.com/x",
                    "https://wns2-par02p.notify.windows.com/w/?token=x"):
            self.assertTrue(allowed_endpoint(url), url)
        for url in ("http://fcm.googleapis.com/x", "https://evil.example/x", "https://fcm.googleapis.com.evil.example/x",
                    "https://user:pass@fcm.googleapis.com/x", "https://fcm.googleapis.com:8443/x", "", None):
            self.assertFalse(allowed_endpoint(url), url)

    def test_reminder_comes_a_sixth_of_the_phase_before_within_limits(self):
        self.assertEqual(notifications.reminder_window(timedelta(hours=24)), timedelta(hours=3))
        self.assertEqual(notifications.reminder_window(timedelta(hours=6)), timedelta(hours=1))
        self.assertEqual(notifications.reminder_window(timedelta(minutes=30)), timedelta(minutes=10))


class Fixture(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("note-owner", email="owner@example.test", password="Account-password")
        cls.alice = users.create_user("note-alice", email="alice@example.test", password="Account-password")
        cls.bob = users.create_user("note-bob", email="bob@example.test", password="Account-password")
        for user in (cls.owner, cls.alice, cls.bob):
            AccountSecurity.objects.create(user=user, email_verified_at=timezone.now())
        cls.source, cls.setup = fixtures.fixture_setup(cls.owner, region_count=4, nation_count=2)

    def running(self):
        values = fixtures.settings_data(movement_duration=24, movement_unit="hours", retreat_duration=24,
                                        retreat_unit="hours", build_duration=24, build_unit="hours")
        form = PartySettingsForm(values, board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertTrue(form.is_valid(), form.errors)
        draft = PartyDraft.objects.create(owner=self.owner, map_template=self.source, setup=self.setup, step=4)
        save_draft_settings(draft, form.cleaned_data)
        draft.save()
        party = open_registration(draft.pk, self.owner)
        join_party(party.pk, self.alice, nation="country0")
        join_party(party.pk, self.bob, nation="country1")
        return start_party(party.pk, self.owner)

    def kinds(self, user=None):
        rows = Notification.objects.all() if user is None else Notification.objects.filter(user=user)
        return sorted((row.user.username, row.kind) for row in rows)


class PartyEventTests(Fixture):
    def test_a_started_game_notifies_each_player_once(self):
        party = self.running()
        now = timezone.now()
        notifications.detect_party_events(now)
        notifications.detect_party_events(now)
        self.assertEqual(self.kinds(), [("note-alice", "game_start"), ("note-bob", "game_start")])

    def test_old_phases_are_never_notified_when_the_system_is_switched_on(self):
        party = self.running()
        notifications.detect_party_events(party.started_at + timedelta(hours=2))
        self.assertEqual(self.kinds(), [])

    def test_a_new_phase_goes_to_the_players_who_must_act(self):
        party = self.running()
        notifications.detect_party_events(timezone.now())
        Notification.objects.all().delete()
        party.position_data = {**party.position_data, "phase": {"year": 1901, "season": "Fall", "type": "Movement"}}
        party.save(update_fields=["position_data"])
        PhaseRecord.objects.create(party=party, phase_key="previous", before={}, after={}, orders=[])
        notifications.detect_party_events(timezone.now())
        expected = sorted(("note-" + name, "new_phase") for name, nation in (("alice", "country0"), ("bob", "country1"))
                          if any(unit["nation"] == nation for unit in party.position_data["units"].values()))
        self.assertEqual(self.kinds(), expected)
        self.assertTrue(all(row.data["phase_key"] == phase_key(party) for row in Notification.objects.all()))

    def test_a_finished_game_notifies_everyone_once(self):
        party = self.running()
        party.status = "finished"
        party.result = {**party.result, "winners": ["country0"], "finished_at": timezone.now().isoformat()}
        party.save()
        notifications.detect_party_events(timezone.now())
        notifications.detect_party_events(timezone.now())
        self.assertEqual(self.kinds(), [("note-alice", "game_end"), ("note-bob", "game_end")])

    def test_the_deadline_reminder_goes_only_to_players_missing_orders(self):
        party = self.running()
        now = timezone.now()
        party.started_at = now - timedelta(hours=22)
        party.phase_deadline = now + timedelta(hours=2)
        party.save(update_fields=["started_at", "phase_deadline"])
        key = phase_key(party)
        for province, unit in party.position_data["units"].items():
            if unit["nation"] == "country0":
                PartyOrder.objects.create(party=party, phase_key=key, province=province, nation="country0",
                                          order={"kind": "hold", "from": province}, submitted_by=self.alice)
        notifications.schedule_deadline_reminders(now)
        notifications.schedule_deadline_reminders(now)
        self.assertEqual(self.kinds(), [("note-bob", "deadline")])

    def test_no_reminder_before_the_window(self):
        party = self.running()
        now = timezone.now()
        party.phase_deadline = now + timedelta(hours=20)
        party.save(update_fields=["phase_deadline"])
        notifications.schedule_deadline_reminders(now)
        self.assertEqual(self.kinds(), [])
        self.assertFalse(NotificationMarker.objects.exists())


@PUSH
class DeliveryTests(Fixture):
    def setUp(self):
        mail.outbox = []

    def test_email_and_push_follow_the_persons_choices_and_language(self):
        party = self.running()
        PushSubscription.objects.create(user=self.alice, endpoint=ENDPOINT, p256dh=device_keys()[0], auth=device_keys()[1])
        NotificationSettings.objects.create(user=self.bob, language="en-gb",
                                            choices={"game_start": {"email": True, "push": False}})
        notifications.detect_party_events(timezone.now())
        with patch("home.web_push.send", return_value=201) as push:
            notifications.deliver(timezone.now())
        self.assertEqual(push.call_count, 1)
        message = push.call_args.args[3]
        self.assertEqual(message["title"], f"«{party.name}» har startet")
        self.assertEqual(message["url"], reverse("party_play", args=[party.pk]))
        subjects = {item.to[0]: item.subject for item in mail.outbox}
        self.assertEqual(subjects["alice@example.test"], f"«{party.name}» har startet")
        self.assertEqual(subjects["bob@example.test"], f"‘{party.name}’ has started")
        bob = next(item for item in mail.outbox if item.to == ["bob@example.test"])
        self.assertRegex(bob.body, r"\(Norwegian time, UTC\+[12]\)")
        from django.conf import settings
        self.assertTrue(bob.body.split("\n\n")[1].startswith(settings.ACCOUNT_SITE_URL.rstrip("/") + "/parties/"))
        self.assertIn(reverse("account_notifications"), bob.body)
        statuses = dict(Notification.objects.values_list("user__username", "push_status"))
        self.assertEqual(statuses, {"note-alice": "sent", "note-bob": "off"})

    def test_no_email_to_an_unconfirmed_address_or_when_turned_off(self):
        self.running()
        AccountSecurity.objects.filter(user=self.alice).update(email_verified_at=None)
        NotificationSettings.objects.create(user=self.bob, choices={"game_start": {"email": False, "push": True}})
        notifications.detect_party_events(timezone.now())
        notifications.deliver(timezone.now())
        self.assertEqual(mail.outbox, [])
        self.assertEqual(set(Notification.objects.values_list("email_status", flat=True)), {"off"})

    def test_emails_over_the_hourly_limit_wait_for_the_next_hour(self):
        # A game with a hundred countries uses up the hour when it starts.
        self.running()
        for user, end in ((self.alice, "a"), (self.bob, "b")):
            PushSubscription.objects.create(user=user, endpoint=ENDPOINT + end, p256dh=device_keys()[0], auth=device_keys()[1])
        notifications.detect_party_events(timezone.now())
        now = timezone.now()
        with override_settings(NOTIFICATION_EMAILS_PER_HOUR=1), patch("home.web_push.send", return_value=201) as push:
            notifications.deliver(now)
            self.assertEqual((len(mail.outbox), push.call_count), (1, 2))
            waiting = Notification.objects.get(email_status="waiting")
            self.assertEqual((waiting.processed_at, waiting.push_status), (None, "sent"))
            notifications.deliver(now + timedelta(minutes=30))
            self.assertEqual(len(mail.outbox), 1)
            AccountRateLimit.objects.update(reset_at=now)  # the hour is over
            notifications.deliver(now + timedelta(minutes=61))
        # Everyone got one e-mail, and nobody a second push message.
        self.assertEqual(sorted(item.to[0] for item in mail.outbox), ["alice@example.test", "bob@example.test"])
        self.assertEqual(push.call_count, 2)
        waiting.refresh_from_db()
        self.assertEqual((waiting.email_status, waiting.push_status), ("sent", "sent"))
        self.assertIsNotNone(waiting.processed_at)

    def test_an_email_that_never_gets_room_is_given_up_after_six_hours(self):
        self.running()
        notifications.detect_party_events(timezone.now())
        now = timezone.now()
        with patch("home.account_security.consume_limit", return_value=False):
            notifications.deliver(now)
            self.assertEqual(set(Notification.objects.values_list("email_status", "processed_at")), {("waiting", None)})
            notifications.deliver(now + timedelta(hours=7))
        self.assertEqual(set(Notification.objects.values_list("email_status", flat=True)), {"limited"})
        self.assertFalse(Notification.objects.filter(processed_at__isnull=True).exists())
        self.assertEqual(mail.outbox, [])

    def test_a_reminder_that_waited_is_dropped_when_the_orders_have_come(self):
        party = self.running()
        key = phase_key(party)
        mine = [province for province, unit in party.position_data["units"].items() if unit["nation"] == "country0"]
        row = notifications.enqueue(self.alice, "deadline", "waited", party=party,
                                    data={"phase_key": key, "given": 0, "needed": len(mine)})
        self.assertTrue(notifications.still_relevant(row))
        for province in mine:
            PartyOrder.objects.create(party=party, phase_key=key, province=province, nation="country0",
                                      order={"kind": "hold", "from": province}, submitted_by=self.alice)
        self.assertFalse(notifications.still_relevant(row))
        PartyOrder.objects.all().delete()
        party.phase_meta = {**party.phase_meta, "readiness": {"phase_key": key, "nations": {"country0": "now"}}}
        self.assertFalse(notifications.still_relevant(row))

    def test_withdrawn_devices_are_removed_and_failing_ones_counted(self):
        PushSubscription.objects.create(user=self.alice, endpoint=ENDPOINT, p256dh=device_keys()[0], auth=device_keys()[1])
        PushSubscription.objects.create(user=self.alice, endpoint=ENDPOINT + "2", p256dh=device_keys()[0], auth=device_keys()[1])
        with patch("home.web_push.send", side_effect=lambda endpoint, *args, **kwargs: 410 if endpoint == ENDPOINT else 500):
            status = notifications.send_push(self.alice, {"title": "x", "body": "y", "url": "/"}, now=timezone.now())
        self.assertEqual(status, "failed")
        self.assertEqual(list(PushSubscription.objects.values_list("endpoint", "failures")), [(ENDPOINT + "2", 1)])

    def test_a_notice_about_an_old_phase_is_skipped(self):
        party = self.running()
        row = notifications.enqueue(self.alice, "new_phase", "old", party=party, data={"phase_key": "an-earlier-phase"})
        notifications.deliver(timezone.now())
        row.refresh_from_db()
        self.assertEqual((row.email_status, row.push_status), ("skipped", "skipped"))

    def test_chat_is_notified_only_if_unread_after_two_minutes_and_never_with_its_text(self):
        party = self.running()
        common = next(item for item in overview(party.pk, self.alice)["conversations"] if item["kind"] == "common")
        overview(party.pk, self.bob)
        now = timezone.now()
        act(party.pk, self.alice, {"action": "send", "conversation_id": common["id"], "text": "Hemmelig plan mot Bob",
                                   "client_id": str(uuid.uuid4())}, now=now)
        row = Notification.objects.get(kind="chat")
        self.assertEqual(row.user, self.bob)
        self.assertEqual(row.send_after, now + timedelta(minutes=2))
        notifications.deliver(now + timedelta(minutes=1))
        self.assertIsNone(Notification.objects.get(pk=row.pk).processed_at)
        PushSubscription.objects.create(user=self.bob, endpoint=ENDPOINT, p256dh=device_keys()[0], auth=device_keys()[1])
        with patch("home.web_push.send", return_value=201) as push:
            notifications.deliver(now + timedelta(minutes=3))
        message = push.call_args.args[3]
        self.assertNotIn("Hemmelig", json.dumps(message, ensure_ascii=False))
        self.assertEqual(message["url"], reverse("party_chat", args=[party.pk]))
        from .chat_models import ChatMembership, ChatMessage
        # More messages before Bob reads: still one notice for the whole streak.
        act(party.pk, self.alice, {"action": "send", "conversation_id": common["id"], "text": "Og en til",
                                   "client_id": str(uuid.uuid4())}, now=now)
        self.assertEqual(Notification.objects.filter(kind="chat").count(), 1)
        # After Bob has read, a new message starts a new streak; read in time, it is skipped.
        latest = ChatMessage.objects.filter(conversation_id=common["id"]).latest("pk").pk
        ChatMembership.objects.filter(user=self.bob, conversation_id=common["id"]).update(last_read_id=latest)
        act(party.pk, self.alice, {"action": "send", "conversation_id": common["id"], "text": "Svar?",
                                   "client_id": str(uuid.uuid4())}, now=now)
        second = Notification.objects.filter(kind="chat").exclude(pk=row.pk).get()
        ChatMembership.objects.filter(user=self.bob, conversation_id=common["id"]).update(last_read_id=10 ** 9)
        notifications.deliver(now + timedelta(minutes=5))
        second.refresh_from_db()
        self.assertEqual(second.push_status, "skipped")

    def test_friend_requests_and_invitations(self):
        social.request_friend(self.alice, self.bob)
        self.assertEqual(self.kinds(self.bob), [("note-bob", "social")])
        title, text, path = notifications.render(Notification.objects.get(user=self.bob))
        self.assertEqual(title, "Ny venneforespørsel")
        self.assertIn("note-alice", text)
        self.assertEqual(path, reverse("friends"))

    def test_old_notices_are_deleted_after_thirty_days(self):
        old = notifications.enqueue(self.alice, "social", "old-one")
        Notification.objects.filter(pk=old.pk).update(created_at=timezone.now() - timedelta(days=31))
        notifications.enqueue(self.alice, "social", "new-one")
        notifications.purge(timezone.now())
        self.assertEqual(list(Notification.objects.values_list("key", flat=True)), ["new-one"])


@PUSH
class NotificationPageTests(Fixture):
    def test_choices_are_saved_and_shown(self):
        self.client.force_login(self.alice)
        page = self.client.get(reverse("account_notifications"))
        self.assertContains(page, 'name="new_phase-push" aria-label=')
        self.assertContains(page, PUBLIC)
        response = self.client.post(reverse("account_notifications"), {"deadline-email": "on", "new_phase-push": "on"})
        self.assertRedirects(response, reverse("account_notifications"))
        choices = notifications.choices_for(self.alice)
        # Without a linked Discord account the page has no Discord column, so
        # the Discord choices keep their defaults (8 December 2026, Discord bot).
        self.assertEqual(choices["deadline"], {"email": True, "push": False, "discord": True})
        self.assertEqual(choices["new_phase"], {"email": False, "push": True, "discord": True})
        self.assertEqual(choices["game_start"], {"email": False, "push": False, "discord": True})
        self.assertNotContains(page, 'name="new_phase-discord"')

    def test_devices_subscribe_only_with_real_push_services_and_valid_keys(self):
        self.client.force_login(self.alice)
        p256dh, auth = device_keys()
        url = reverse("push_subscribe")
        for body in ({"endpoint": "https://evil.example/x", "keys": {"p256dh": p256dh, "auth": auth}},
                     {"endpoint": ENDPOINT, "keys": {"p256dh": "short", "auth": auth}}, {"endpoint": ENDPOINT}, []):
            with self.subTest(body=body):
                self.assertEqual(self.client.post(url, body, content_type="application/json").status_code, 400)
        response = self.client.post(url, {"endpoint": ENDPOINT, "keys": {"p256dh": p256dh, "auth": auth}},
                                    content_type="application/json", HTTP_USER_AGENT="Mozilla/5.0 (Linux; Android 15) Chrome/140.0")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(PushSubscription.objects.get().label, "Chrome på Android")
        # The same browser later used by another account moves with the login.
        self.client.force_login(self.bob)
        self.client.post(url, {"endpoint": ENDPOINT, "keys": {"p256dh": p256dh, "auth": auth}}, content_type="application/json")
        self.assertEqual(PushSubscription.objects.get().user, self.bob)
        with patch("home.web_push.send", return_value=201):
            self.assertEqual(self.client.post(reverse("push_test")).status_code, 200)
        self.client.post(reverse("push_remove"), {"endpoint": ENDPOINT}, content_type="application/json")
        self.assertFalse(PushSubscription.objects.exists())
        self.assertEqual(self.client.post(reverse("push_test")).status_code, 400)

    @override_settings(WEBPUSH_PUBLIC_KEY="", WEBPUSH_PRIVATE_KEY="")
    def test_without_keys_push_is_off_and_email_still_works(self):
        self.client.force_login(self.alice)
        self.assertContains(self.client.get(reverse("account_notifications")), "E-post virker.")
        p256dh, auth = device_keys()
        response = self.client.post(reverse("push_subscribe"), {"endpoint": ENDPOINT, "keys": {"p256dh": p256dh, "auth": auth}},
                                    content_type="application/json")
        self.assertEqual(response.status_code, 503)

    def test_manifest_and_service_worker_are_public_even_for_unconfirmed_accounts(self):
        AccountSecurity.objects.filter(user=self.alice).update(email_verified_at=None)
        self.client.force_login(self.alice)
        manifest = self.client.get("/manifest.webmanifest")
        self.assertEqual(manifest.status_code, 200)
        self.assertEqual(manifest["Content-Type"], "application/manifest+json")
        data = json.loads(manifest.content)
        self.assertEqual((data["name"], data["display"], data["start_url"]), ("EnvoyAtlas", "standalone", "/?source=app"))
        self.assertEqual({icon["sizes"] for icon in data["icons"]}, {"192x192", "512x512"})
        worker = self.client.get("/sw.js")
        self.assertEqual(worker.status_code, 200)
        self.assertEqual(worker["Content-Type"], "application/javascript")
        self.assertEqual(worker["Cache-Control"], "no-cache")
        self.assertIn('addEventListener("push"', worker.content.decode())
        home = self.client.get(reverse("home"))
        self.assertContains(home, 'rel="manifest" href="/manifest.webmanifest"')

    def test_privacy_policy_explains_notifications_and_googles_limited_use(self):
        page = self.client.get(reverse("info_privacy")).content.decode()
        self.assertIn("Limited Use requirements", page)
        self.assertIn("push-tjeneste", page)
        # Updated for the notifications on 8 December 2026, or later (Støtt oss: 12 December).
        self.assertGreaterEqual(settings.LEGAL_PRIVACY_UPDATED, "2026-12-08")
        self.assertIn("Sist oppdatert", page)


class AppBannerTests(Fixture):
    def test_front_page_tells_about_the_app_and_links_to_the_guide(self):
        page = self.client.get(reverse("home"))
        self.assertContains(page, "data-app-banner hidden")
        self.assertContains(page, "EnvoyAtlas finnes som app")
        self.assertContains(page, reverse("info_guide") + "#varsler-app")
        self.assertContains(page, "app-banner.js")

    def test_the_guide_explains_notifications_and_the_app_in_both_languages(self):
        page = self.client.get(reverse("info_guide"))
        self.assertContains(page, 'id="varsler-app"')
        self.assertContains(page, "Legg til på Hjem-skjerm")
        self.assertContains(page, reverse("account_notifications"))
        from django.conf import settings
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        english = self.client.get(reverse("info_guide"))
        self.assertContains(english, "Notifications and the app on your phone")
        self.assertContains(english, "Add to Home Screen")
        self.assertContains(self.client.get(reverse("home")), "EnvoyAtlas is available as an app")
