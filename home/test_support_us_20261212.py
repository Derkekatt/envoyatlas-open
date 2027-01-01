"""«Støtt oss» (12 December 2026): the Buy Me a Coffee link, the menu button,
the support page and thanking supporters with the tag and the frame.
Ordinary test databases and fixture users only; nothing is paid anywhere."""
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.test import override_settings
from django.urls import reverse

from .cosmetics import CosmeticError, FRAME, equip, item
from .cosmetics_models import UserCosmetic
from .profiles import public_profile
from .site_email import email_configuration
from .support_models import SiteEmailConfiguration
from .support_us import SUPPORTER_ITEMS, clean_support_url, is_supporter, save_support_url, support_url, supporters, thank, unthank
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from .testing_helpers import VerifiedAdminClient

LINK = "https://buymeacoffee.com/envoyatlas-test"
STATIC = Path(settings.BASE_DIR) / "home" / "static" / "home"


def make_users():
    model = get_user_model()
    admin = model.objects.create_superuser("s12-admin", password="x-pass-1234")
    alice = model.objects.create_user("s12-alice", password="x-pass-1234")
    bob = model.objects.create_user("s12-bob", password="x-pass-1234")
    return admin, alice, bob


class LinkTests(SimpleTestCase):
    def test_only_plain_https_addresses_are_accepted(self):
        self.assertEqual(clean_support_url(""), "")
        self.assertEqual(clean_support_url("  " + LINK + " "), LINK)
        for bad in ("http://buymeacoffee.com/x", "buymeacoffee.com/x", "javascript:alert(1)", "https://user:pw@buymeacoffee.com/x",
                    "https://" + "a" * 300 + ".com", "ftp://buymeacoffee.com/x"):
            with self.assertRaises(ValidationError, msg=bad):
                clean_support_url(bad)

    def test_the_supporter_frame_is_in_the_catalogue_with_a_style_rule(self):
        frame = item("frame-supporter", FRAME)
        self.assertIsNotNone(frame)
        css = (STATIC / "cosmetics.css").read_text(encoding="utf-8")
        self.assertIn('[data-frame="frame-supporter"]', css)
        for key in SUPPORTER_ITEMS:
            self.assertIsNotNone(item(key), key)


class SavedLinkTests(TestCase):
    def setUp(self):
        self.admin, self.alice, self.bob = make_users()

    def test_without_a_link_the_button_is_hidden_and_support_is_not_available(self):
        self.assertEqual(support_url(), "")
        page = self.client.get(reverse("info_donate"))
        self.assertContains(page, "Støttebetaling er ikke tilgjengelig ennå")
        self.assertNotContains(page, "nav-support-us")
        self.assertNotContains(page, "data-support-coffee")
        self.assertNotContains(self.client.get(reverse("home")), "nav-support-us")

    def test_saving_creates_the_site_row_from_todays_values_and_keeps_mail_as_it_was(self):
        before = email_configuration()
        self.assertFalse(SiteEmailConfiguration.objects.exists())
        self.assertEqual(save_support_url(self.admin, LINK), LINK)
        row = SiteEmailConfiguration.objects.get()
        self.assertEqual((row.site_name, row.from_email, row.from_name, row.support_url),
                         (before.site_name, before.from_email, before.from_name, LINK))
        # An existing row keeps its other values.
        SiteEmailConfiguration.objects.filter(pk=1).update(site_name="Eget navn", reply_to_email="svar@example.com")
        save_support_url(self.admin, "")
        row.refresh_from_db()
        self.assertEqual((row.site_name, row.reply_to_email, row.support_url), ("Eget navn", "svar@example.com", ""))

    def test_with_a_link_the_menu_shows_it_and_the_page_sends_visitors_to_buy_me_a_coffee(self):
        save_support_url(self.admin, LINK)
        home = self.client.get(reverse("home")).content.decode()
        self.assertIn('class="nav-support-us" href="%s"' % reverse("info_donate"), home)
        page = self.client.get(reverse("info_donate"))
        self.assertContains(page, f'href="{LINK}" target="_blank" rel="noopener noreferrer" data-support-coffee')
        self.assertContains(page, "Skriv brukernavnet ditt på EnvoyAtlas i meldingen.")
        self.assertContains(page, "Ingen betalingsopplysninger samles inn her")
        self.assertNotContains(page, "Støttebetaling er ikke tilgjengelig ennå")
        # The support desk link in the info menu is still the support desk.
        self.assertContains(page, 'href="%s"' % reverse("support_home"))
        self.client.force_login(self.alice)
        mine = self.client.get(reverse("info_donate"))
        self.assertContains(mine, '<strong class="support-us-username" data-support-username>s12-alice</strong>', html=False)
        self.assertNotContains(mine, "Takk for at du støtter EnvoyAtlas!")

    def test_a_broken_saved_value_is_treated_as_no_link(self):
        SiteEmailConfiguration.objects.create(support_url="http://ikke-https.example/x")
        self.assertEqual(support_url(), "")
        self.assertNotContains(self.client.get(reverse("home")), "nav-support-us")

    def test_english(self):
        save_support_url(self.admin, LINK)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        text = self.client.get(reverse("info_donate"), HTTP_ACCEPT_LANGUAGE="en-gb").content.decode()
        self.assertIn("Support us on Buy Me a Coffee", text)
        self.assertIn("What you get as thanks", text)
        self.assertIn("Supporter frame", text)


# Without the pioneer frame for new accounts (home/early_thanks.py), so only the items given here count.
@override_settings(PIONEER_FRAME_UNTIL=None)
class ThanksTests(TestCase):
    def setUp(self):
        self.admin, self.alice, self.bob = make_users()

    def test_thanks_gives_both_items_from_support_and_the_user_chooses_to_show_them(self):
        self.assertEqual(thank(self.admin, self.alice, note="BMC 12.12"), list(SUPPORTER_ITEMS))
        rows = UserCosmetic.objects.filter(user=self.alice).order_by("key")
        self.assertEqual([(row.key, row.source, row.note, row.granted_by_id) for row in rows],
                         [("frame-supporter", "support", "BMC 12.12", self.admin.pk), ("tag-supporter", "support", "BMC 12.12", self.admin.pk)])
        self.assertTrue(is_supporter(self.alice))
        # Nothing is shown before the user chooses.
        self.assertEqual(public_profile(get_user_model().objects.get(pk=self.alice.pk))["frame"], "")
        equip(self.alice, {"frame": "frame-supporter", "tag": "tag-supporter"})
        shown = public_profile(get_user_model().objects.get(pk=self.alice.pk))
        self.assertEqual((shown["frame"], shown["tag"], shown["tag_label"]), ("frame-supporter", "tag-supporter", "Støttespiller"))
        with self.assertRaises(CosmeticError):
            thank(self.admin, self.alice)

    def test_thanks_only_adds_what_is_missing_and_unthank_takes_both_off(self):
        from .cosmetics import grant
        grant(self.admin, self.bob, "tag-supporter")
        self.assertEqual(thank(self.admin, self.bob), ["frame-supporter"])
        equip(self.bob, {"frame": "frame-supporter", "tag": "tag-supporter"})
        self.assertEqual(sorted(unthank(self.admin, self.bob)), sorted(SUPPORTER_ITEMS))
        shown = public_profile(get_user_model().objects.get(pk=self.bob.pk))
        self.assertEqual((shown["frame"], shown["tag"]), ("", ""))
        with self.assertRaises(CosmeticError):
            unthank(self.admin, self.bob)

    def test_only_administrators_thank(self):
        with self.assertRaises(CosmeticError):
            thank(self.alice, self.bob)
        self.assertFalse(is_supporter(self.bob))

    def test_supporters_list_one_row_per_user(self):
        thank(self.admin, self.alice)
        thank(self.admin, self.bob)
        listed = supporters()
        self.assertEqual([entry["user"].pk for entry in listed], [self.bob.pk, self.alice.pk])
        self.assertEqual(sorted(listed[0]["keys"]), sorted(SUPPORTER_ITEMS))

    def test_the_account_page_and_support_page_thank_the_supporter(self):
        save_support_url(self.admin, LINK)
        thank(self.admin, self.alice)
        self.client.force_login(self.alice)
        account = self.client.get(reverse("account"))
        self.assertContains(account, "account-supporter-thanks")
        self.assertContains(account, 'value="frame-supporter"')
        self.assertContains(self.client.get(reverse("info_donate")), "Takk for at du støtter EnvoyAtlas!")
        self.client.force_login(self.bob)
        self.assertNotContains(self.client.get(reverse("account")), "account-supporter-thanks")


# Without the pioneer frame for new accounts (home/early_thanks.py), so only the items given here count.
@override_settings(PIONEER_FRAME_UNTIL=None)
class AdministrationPageTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        self.admin, self.alice, self.bob = make_users()
        self.url = reverse("moderation_support_us")

    def test_only_administrators_open_the_page(self):
        self.assertEqual(self.client.get(self.url).status_code, 302)
        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.post(self.url, {"action": "link", "url": LINK}).status_code, 403)
        self.assertEqual(support_url(), "")
        self.client.force_login(self.admin)
        page = self.client.get(self.url)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Ingen lenke er satt.")
        self.assertContains(self.client.get(reverse("moderation_dashboard")), 'href="%s"' % self.url)

    def test_saving_and_removing_the_link(self):
        self.client.force_login(self.admin)
        bad = self.client.post(self.url, {"action": "link", "url": "http://buymeacoffee.com/x"})
        self.assertEqual(bad.status_code, 400)
        self.assertContains(bad, "Skriv en hel adresse som begynner med https://", status_code=400)
        self.assertEqual(support_url(), "")
        saved = self.client.post(self.url, {"action": "link", "url": LINK}, follow=True)
        self.assertContains(saved, "Lenken er lagret.")
        self.assertEqual(support_url(), LINK)
        self.assertContains(saved, "nav-support-us")
        removed = self.client.post(self.url, {"action": "link", "url": ""}, follow=True)
        self.assertContains(removed, "Lenken er fjernet.")
        self.assertEqual(support_url(), "")

    def test_search_thank_and_remove(self):
        self.client.force_login(self.admin)
        found = self.client.get(self.url, {"q": "s12-ali"})
        self.assertContains(found, 'name="user_id" value="%s"' % self.alice.pk)
        given = self.client.post(self.url, {"action": "thank", "user_id": self.alice.pk, "note": "BMC", "q": "s12 ali"})
        self.assertEqual(given.status_code, 302)
        self.assertEqual(given["Location"], self.url + "?q=s12+ali")
        self.assertTrue(is_supporter(self.alice))
        page = self.client.get(self.url, {"q": "s12-ali"})
        self.assertContains(page, "Har fått merket og rammen")
        self.assertContains(page, "data-supporters")
        again = self.client.post(self.url, {"action": "thank", "user_id": self.alice.pk}, follow=True)
        self.assertContains(again, "Brukeren har allerede merket og rammen for støttespillere.")
        self.client.post(self.url, {"action": "unthank", "user_id": self.alice.pk})
        self.assertFalse(is_supporter(self.alice))

    def test_bad_requests(self):
        self.client.force_login(self.admin)
        self.assertEqual(self.client.post(self.url, {"action": "nope"}).status_code, 400)
        self.assertEqual(self.client.post(self.url, {"action": "thank", "user_id": "abc"}).status_code, 400)
        self.assertEqual(self.client.post(self.url, {"action": "thank", "user_id": "999999"}).status_code, 404)


class PrivacyTests(TestCase):
    def test_the_privacy_page_names_buy_me_a_coffee_on_both_languages(self):
        page = self.client.get(reverse("info_privacy"))
        self.assertContains(page, "skjer betalingen hos Buy Me a Coffee")
        self.assertGreaterEqual(settings.LEGAL_PRIVACY_UPDATED, "2026-12-12")
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        english = self.client.get(reverse("info_privacy"), HTTP_ACCEPT_LANGUAGE="en-gb")
        self.assertContains(english, "payment takes place at Buy Me a Coffee")
