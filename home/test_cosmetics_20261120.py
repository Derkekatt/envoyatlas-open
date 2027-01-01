"""Cosmetics base system (requested 20 November 2026): profile frames, tags
and country patterns. Ordinary test databases and fixture users only."""
import re
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import override_settings
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from .account_deletion import delete_account
from .chat_service import _profile as chat_profile
from .cosmetics import (FRAME, ITEMS, KINDS, PATTERN, TAG, CosmeticError, equip, grant, item, nation_skins, owned,
                        pattern_payload, revoke, shade)
from .cosmetics_models import UserCosmetic
from .models import Party
from .play_screen import screen_data
from .profiles import public_profile
from .social_models import Profile
from .spectator_service import spectator_data
from .test_parties import fixture_setup
from .test_round_20261118_chat_inactive import GameMixin
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from .testing_helpers import VerifiedAdminClient

STATIC = Path(settings.BASE_DIR) / "home" / "static" / "home"
TEMPLATES = Path(settings.BASE_DIR) / "home" / "templates" / "home"


def shown(user):
    # A fresh user: the test's own instance keeps its first loaded profile.
    return public_profile(get_user_model().objects.get(pk=user.pk))


def make_users(*names, admin=None):
    model = get_user_model()
    users = [model.objects.create_user(f"c20-{name}", password="x-pass-1234") for name in names]
    if admin:
        users.insert(0, model.objects.create_superuser(f"c20-{admin}", password="x-pass-1234"))
    return users


class RegistryTests(SimpleTestCase):
    def test_items_are_well_formed(self):
        keys = [entry.key for entry in ITEMS]
        self.assertEqual(len(keys), len(set(keys)))
        for entry in ITEMS:
            self.assertIn(entry.kind, KINDS)
            self.assertTrue(entry.key.startswith(entry.kind + "-"), entry.key)
            self.assertLessEqual(len(entry.key), 64)
            if entry.kind == TAG:
                self.assertTrue(str(entry.label))
            if entry.kind == PATTERN:
                size, rotate, path = entry.tile
                self.assertGreater(size, 0)
                self.assertRegex(path, r"^[MLHVACZmlhvacz0-9 .,-]+$")
        self.assertIsNone(item("frame-gold", TAG))
        self.assertEqual(item("tag-vip", TAG).key, "tag-vip")

    def test_names_and_tags_exist_in_both_languages(self):
        self.assertEqual(str(item("tag-supporter").label), "Støttespiller")
        with override("en-gb"):
            self.assertEqual(str(item("tag-supporter").label), "Supporter")
            self.assertEqual(str(item("frame-gold").name), "Gold frame")
            self.assertEqual(str(item("pattern-dots").name), "Dots")

    def test_every_frame_and_tag_has_a_style(self):
        css = (STATIC / "cosmetics.css").read_text(encoding="utf-8")
        for entry in ITEMS:
            if entry.kind == FRAME:
                self.assertIn(f'[data-frame="{entry.key}"]', css)
            if entry.kind == TAG:
                self.assertIn(f'[data-tag="{entry.key}"]', css)

    def test_the_pattern_is_the_country_colour_a_little_lighter_or_darker(self):
        self.assertEqual(shade("#2f6db5"), "#5891d4")          # dark blue: lighter
        self.assertEqual(shade("#e6c229"), "#b39515")          # yellow: darker
        self.assertEqual(shade("#2f6db5", "darker"), "#204b7c")
        self.assertEqual(shade("#ffffff"), "#dbdbdb")
        self.assertEqual(shade("#000000"), "#242424")
        self.assertEqual(shade("#abc"), shade("#aabbcc"))
        for bad in ("", None, "red", "rgb(1,2,3)", "#12345", "#1234567"):
            self.assertIsNone(shade(bad))
        payload = pattern_payload("pattern-stripes", "#336699")
        self.assertEqual(set(payload), {"key", "color", "size", "rotate", "d"})
        self.assertIsNone(pattern_payload("frame-gold", "#336699"))
        self.assertIsNone(pattern_payload("pattern-stripes", "not a colour"))


# Without the pioneer frame for new accounts (home/early_thanks.py), so only the items given here count.
@override_settings(PIONEER_FRAME_UNTIL=None)
class GrantAndEquipTests(TestCase):
    def setUp(self):
        self.admin, self.alice, self.bob = make_users("alice", "bob", admin="admin")

    def test_only_administrators_give_and_take_back(self):
        with self.assertRaisesMessage(CosmeticError, "Bare administratorer"):
            grant(self.alice, self.bob, "tag-vip")
        grant(self.admin, self.bob, "tag-vip")
        with self.assertRaisesMessage(CosmeticError, "Bare administratorer"):
            revoke(self.alice, self.bob, "tag-vip")
        self.assertTrue(UserCosmetic.objects.filter(user=self.bob, key="tag-vip").exists())

    def test_grant_checks_the_item_and_the_account(self):
        with self.assertRaisesMessage(CosmeticError, "Ukjent"):
            grant(self.admin, self.alice, "frame-unknown")
        row = grant(self.admin, self.alice, "frame-gold", note="  Takk for testingen  ")
        self.assertEqual((row.source, row.note, row.granted_by), ("admin", "Takk for testingen", self.admin))
        with self.assertRaisesMessage(CosmeticError, "allerede"):
            grant(self.admin, self.alice, "frame-gold")
        self.bob.is_active = False
        self.bob.save()
        with self.assertRaisesMessage(CosmeticError, "slettet eller deaktivert"):
            grant(self.admin, self.bob, "frame-gold")

    def test_a_given_item_is_shown_only_when_the_user_chooses_it(self):
        grant(self.admin, self.alice, "frame-gold")
        grant(self.admin, self.alice, "tag-vip")
        self.assertEqual((shown(self.alice)["frame"], shown(self.alice)["tag"]), ("", ""))
        self.assertEqual([entry.key for entry in owned(self.alice)[FRAME]], ["frame-gold"])
        equip(self.alice, {"frame": "frame-gold", "tag": "tag-vip"})
        profile = shown(self.alice)
        self.assertEqual((profile["frame"], profile["tag"], profile["tag_label"]), ("frame-gold", "tag-vip", "VIP"))
        equip(self.alice, {"frame": ""})
        self.assertEqual(shown(self.alice)["frame"], "")
        self.assertEqual(shown(self.alice)["tag"], "tag-vip")

    def test_only_owned_items_of_the_right_kind(self):
        grant(self.admin, self.alice, "frame-gold")
        with self.assertRaisesMessage(CosmeticError, "eier"):
            equip(self.alice, {"frame": "frame-silver"})
        with self.assertRaisesMessage(CosmeticError, "Ukjent"):
            equip(self.alice, {"tag": "frame-gold"})
        with self.assertRaisesMessage(CosmeticError, "Ukjent"):
            equip(self.alice, {"colour": "frame-gold"})
        # Nothing was changed by the refused choices.
        self.assertFalse(Profile.objects.filter(user=self.alice).exclude(frame="").exists())

    def test_taking_back_also_takes_it_off(self):
        grant(self.admin, self.alice, "pattern-dots")
        equip(self.alice, {"pattern": "pattern-dots"})
        revoke(self.admin, self.alice, "pattern-dots")
        self.assertEqual(Profile.objects.get(user=self.alice).pattern, "")
        self.assertFalse(UserCosmetic.objects.filter(user=self.alice).exists())
        with self.assertRaisesMessage(CosmeticError, "har ikke"):
            revoke(self.admin, self.alice, "pattern-dots")

    def test_hidden_for_anonymous_parties_deleted_accounts_and_removed_items(self):
        grant(self.admin, self.alice, "frame-gold")
        grant(self.admin, self.alice, "tag-vip")
        equip(self.alice, {"frame": "frame-gold", "tag": "tag-vip"})
        party = Party.objects.create(owner=self.bob, name="Anonymt", victory_sc=3, rules={"anonymous": True},
                                     registration_deadline=timezone.now() + timedelta(days=2),
                                     setup_snapshot={"nations": [{"id": "red", "name": "Rød", "color": "#aa0000"}]})
        anonymous = public_profile(get_user_model().objects.get(pk=self.alice.pk), party=party, nation="red")
        self.assertEqual((anonymous["frame"], anonymous["tag"], anonymous["tag_label"]), ("", "", ""))
        # An item later removed from the code is never shown.
        Profile.objects.filter(user=self.alice).update(frame="frame-removed-later")
        self.assertEqual(shown(self.alice)["frame"], "")
        self.assertEqual(shown(self.alice)["tag"], "tag-vip")
        delete_account(self.alice)
        self.assertEqual(shown(self.alice)["tag"], "")
        self.assertFalse(UserCosmetic.objects.filter(user=self.alice).exists())
        self.assertEqual((Profile.objects.get(user=self.alice).frame, Profile.objects.get(user=self.alice).tag), ("", ""))

    def test_the_database_default_keeps_older_code_working(self):
        # A rolled-back release does not know the new columns; the database fills them.
        for name in ("frame", "tag", "pattern"):
            self.assertEqual(Profile._meta.get_field(name).db_default, "")


# Without the pioneer frame for new accounts (home/early_thanks.py), so only the items given here count.
@override_settings(PIONEER_FRAME_UNTIL=None)
class AccountPageTests(TestCase):
    def setUp(self):
        self.admin, self.alice = make_users("alice", admin="admin")
        self.client.force_login(self.alice)

    def test_without_items(self):
        response = self.client.get(reverse("account"))
        self.assertContains(response, 'id="cosmetics"')
        self.assertContains(response, "Du har ingen kosmetikk ennå")
        self.assertNotContains(response, 'name="frame"')

    def test_choose_and_show(self):
        grant(self.admin, self.alice, "frame-silver")
        grant(self.admin, self.alice, "tag-beta")
        grant(self.admin, self.alice, "pattern-grid")
        page = self.client.get(reverse("account")).content.decode()
        self.assertIn('value="frame-silver"', page)
        self.assertNotIn('value="frame-gold"', page)
        self.assertIn('class="cosmetic-pattern-preview"', page)
        response = self.client.post(reverse("account_cosmetics"), {"frame": "frame-silver", "tag": "tag-beta", "pattern": "pattern-grid"})
        self.assertRedirects(response, reverse("account") + "#cosmetics", fetch_redirect_response=False)
        profile = Profile.objects.get(user=self.alice)
        self.assertEqual((profile.frame, profile.tag, profile.pattern), ("frame-silver", "tag-beta", "pattern-grid"))
        page = self.client.get(reverse("account")).content.decode()
        self.assertRegex(page, r'<span class="avatar-frame" data-frame="frame-silver"><img id="profile-preview-image" class="social-avatar"')
        self.assertIn('data-tag="tag-beta">Betatester</span>', page)
        self.assertRegex(page, r'<input type="radio" name="frame" value="frame-silver" checked>')
        # A kind that is left out of the form keeps its choice.
        self.client.post(reverse("account_cosmetics"), {"tag": ""})
        profile.refresh_from_db()
        self.assertEqual((profile.frame, profile.tag, profile.pattern), ("frame-silver", "", "pattern-grid"))

    def test_refused_choice(self):
        response = self.client.post(reverse("account_cosmetics"), {"frame": "frame-gold"}, follow=True)
        self.assertContains(response, "Du kan bare velge kosmetikk du eier.")
        self.assertEqual(Profile.objects.get(user=self.alice).frame, "")
        self.assertEqual(self.client.get(reverse("account_cosmetics")).status_code, 405)
        self.client.logout()
        self.assertEqual(self.client.post(reverse("account_cosmetics"), {"frame": ""}).status_code, 302)

    def test_english(self):
        grant(self.admin, self.alice, "tag-supporter")
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        page = self.client.get(reverse("account"))
        self.assertContains(page, "Cosmetics")
        self.assertContains(page, "Supporter")
        self.assertContains(page, "Save choice")

    def test_the_privacy_page_mentions_cosmetics_and_commitment(self):
        page = self.client.get(reverse("info_privacy"))
        self.assertContains(page, "kosmetikk du har fått og valgt å vise (profilramme, merke, landmønster, tropper og SC-punkt)")
        self.assertContains(page, "engasjementspoengene dine")
        self.assertContains(page, "kosmetikken du har valgt å vise")
        self.assertEqual(str(page.context["privacy_updated"]), settings.LEGAL_PRIVACY_UPDATED)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        self.assertContains(self.client.get(reverse("info_privacy")), "cosmetics you have been given and chosen to show")


# Without the pioneer frame for new accounts (home/early_thanks.py), so only the items given here count.
@override_settings(PIONEER_FRAME_UNTIL=None)
class AdministratorPageTests(TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        self.admin, self.alice, self.moderator = make_users("alice", "moderator", admin="admin")
        self.moderator.is_staff = True
        self.moderator.save()
        self.moderator.user_permissions.add(Permission.objects.get(codename="review_report"))

    def test_only_superusers(self):
        for user in (self.alice, self.moderator):
            self.client.force_login(user)
            self.assertEqual(self.client.get(reverse("moderation_cosmetics")).status_code, 403)
            url = reverse("moderation_user_cosmetics", args=[self.alice.pk])
            self.assertEqual(self.client.post(url, {"action": "grant", "key": "tag-vip"}).status_code, 403)
        self.assertFalse(UserCosmetic.objects.exists())

    def test_give_and_take_back(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get(reverse("moderation_dashboard")), reverse("moderation_cosmetics"))
        search = self.client.get(reverse("moderation_cosmetics"), {"q": "c20-ali"})
        self.assertContains(search, reverse("moderation_user_cosmetics", args=[self.alice.pk]))
        self.assertContains(search, 'data-cosmetic-key="pattern-stripes"')
        url = reverse("moderation_user_cosmetics", args=[self.alice.pk])
        self.assertContains(self.client.get(url), "Brukeren eier ingen kosmetikk.")
        response = self.client.post(url, {"action": "grant", "key": "tag-vip", "note": "Beta"})
        self.assertRedirects(response, url, fetch_redirect_response=False)
        row = UserCosmetic.objects.get(user=self.alice)
        self.assertEqual((row.key, row.note, row.granted_by), ("tag-vip", "Beta", self.admin))
        page = self.client.get(url)
        self.assertContains(page, 'data-owned-cosmetic="tag-vip"')
        self.assertNotContains(page, '<option value="tag-vip"')
        self.assertContains(self.client.get(reverse("moderation_cosmetics")), "c20-alice")
        equip(self.alice, {"tag": "tag-vip"})
        response = self.client.post(url, {"action": "revoke", "key": "tag-vip"})
        self.assertRedirects(response, url, fetch_redirect_response=False)
        self.assertFalse(UserCosmetic.objects.exists())
        self.assertEqual(Profile.objects.get(user=self.alice).tag, "")

    def test_refusals(self):
        self.client.force_login(self.admin)
        url = reverse("moderation_user_cosmetics", args=[self.alice.pk])
        self.assertEqual(self.client.post(url, {"action": "steal"}).status_code, 400)
        self.assertEqual(self.client.post(url, {"action": "grant", "key": "frame-unknown"}).status_code, 400)
        self.assertContains(self.client.post(url, {"action": "revoke", "key": "frame-gold"}), "Brukeren har ikke denne kosmetikken.", status_code=400)
        self.alice.is_active = False
        self.alice.save()
        self.assertContains(self.client.post(url, {"action": "grant", "key": "frame-gold"}), "slettet eller deaktivert", status_code=400)
        self.assertFalse(UserCosmetic.objects.exists())


# Without the pioneer frame for new accounts (home/early_thanks.py), so only the items given here count.
@override_settings(PIONEER_FRAME_UNTIL=None)
class DisplayTests(GameMixin, TestCase):
    def setUp(self):
        self.admin, self.owner, self.alice, self.bob = make_users("owner", "alice", "bob", admin="admin")
        for key in ("frame-gold", "tag-vip", "pattern-stripes"):
            grant(self.admin, self.alice, key)
        equip(self.alice, {"frame": "frame-gold", "tag": "tag-vip", "pattern": "pattern-stripes"})
        self.board, self.setup = fixture_setup(self.owner, region_count=6, nation_count=3)

    def start(self, **changes):
        return self.game(self.board, self.setup, [(self.alice, "country0"), (self.bob, "country1")], **changes)

    def test_profile_pages_lobby_and_chat(self):
        party = self.start()
        self.client.force_login(self.bob)
        frame = '<span class="avatar-frame" data-frame="frame-gold"><img class="social-avatar"'
        tag = 'data-tag="tag-vip">VIP</span>'
        for url in (reverse("party_lobby", kwargs={"party_id": party.pk}) + "?info=1", reverse("player_profile", args=[self.alice.pk]),
                    reverse("friends") + "?q=c20-alice"):
            page = self.client.get(url).content.decode()
            self.assertIn(frame, page, url)
            self.assertIn(tag, page, url)
        person = chat_profile(party, get_user_model().objects.get(pk=self.alice.pk), "country0")
        self.assertEqual((person["frame"], person["tag"], person["tag_label"]), ("frame-gold", "tag-vip", "VIP"))
        script = (STATIC / "party-chat.js").read_text(encoding="utf-8")
        self.assertIn("avatar-frame chat-avatar-frame", script)
        self.assertIn("function badges(person, target)", script)

    def test_the_country_pattern_on_the_game_map(self):
        party = self.start()
        for compact in (True, False):
            data = screen_data(party, "country1", compact=compact)
            self.assertEqual(set(data["skins"]), {"country0"})
            skin = data["skins"]["country0"]
            self.assertEqual((skin["key"], skin["color"]), ("pattern-stripes", shade("#336699")))
            regions = data["regions"] if compact else {region["id"]: region for region in data["map"]["regions"]}
            self.assertEqual(regions["r0"]["fill_nation"], "country0")
            self.assertEqual(regions["r1"]["fill_nation"], "country1")
            self.assertNotIn("fill_nation", regions.get("r5", {}))
        spectator = spectator_data(party)
        self.assertEqual(set(spectator["skins"]), {"country0"})
        self.assertEqual(next(region for region in spectator["map"]["regions"] if region["id"] == "r0")["fill_nation"], "country0")
        # Choosing another pattern changes the polled state (new ETag hash).
        grant(self.admin, self.alice, "pattern-dots")
        equip(self.alice, {"pattern": "pattern-dots"})
        self.assertEqual(nation_skins(party)["country0"]["key"], "pattern-dots")
        equip(self.alice, {"pattern": ""})
        self.assertEqual(nation_skins(party), {})

    def test_no_patterns_in_anonymous_parties(self):
        party = self.start()
        party.rules = {**party.rules, "anonymous": True}
        party.save(update_fields=["rules"])
        self.assertEqual(nation_skins(party), {})
        self.assertEqual(screen_data(party, "country1", compact=True)["skins"], {})

    def test_the_map_scripts(self):
        script = (STATIC / "map-skins.js").read_text(encoding="utf-8")
        self.assertIn("window.mapSkins = {layer, unit, centre}", script)
        self.assertIn('"pointer-events": "none"', script)
        self.assertIn("window.mapSkins.layer(defs, data.map.regions, data.skins", (STATIC / "play-screen.js").read_text(encoding="utf-8"))
        self.assertIn("window.mapSkins.layer(defs, data.map.regions, data.skins", (STATIC / "spectator.js").read_text(encoding="utf-8"))
        for name in ("gameplay.html", "spectator_detail.html"):
            template = (TEMPLATES / name).read_text(encoding="utf-8")
            self.assertRegex(template, r"map-skins\.js' %}\" defer></script><script src=\"{% static 'home/(play-screen|spectator)\.js")
        self.assertIn(".map-skin", (STATIC / "theme.css").read_text(encoding="utf-8"))
        party = self.start()
        self.client.force_login(self.alice)
        page = self.client.get(reverse("party_play", kwargs={"party_id": party.pk})).content.decode()
        self.assertLess(page.index("map-skins"), page.index("play-screen.js"))
        self.assertTrue(re.search(r"cosmetics\.css", page))
