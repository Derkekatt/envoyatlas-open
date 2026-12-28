"""The info menu and the guide pictures, 9 December 2026.

- Everything about how to use the site is in one menu, «Veiledninger»
  (Guides): getting started, how EnvoyAtlas works, situations, the map
  workshop and the videos. The info front page groups them the same way.
- The pictures in the English guides show English names, chat and map; the
  Norwegian ones show Norwegian.
- Every picture also exists in dark mode, and a player who has chosen dark
  mode sees the dark pictures.
"""
import importlib
import re
import sys
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.urls import reverse
from django.utils import timezone

from .account_models import AccountSecurity
from .guide_content import GETTING_STARTED, SITUATIONS, WORKSHOP
from .social_models import Profile
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from .testing_helpers import classic_board

ROOT = Path(__file__).resolve().parents[1]
GUIDES = ("info_getting_started", "info_guide", "info_situations", "info_workshop_guide", "info_videos")
OTHERS = ("support_home", "info_reporting", "info_donate", "info_about", "info_privacy", "info_terms")


def english(client):
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
    return {"HTTP_ACCEPT_LANGUAGE": "en-gb"}


def subnav(page):
    match = re.search(r'<nav class="info-subnav".*?</nav>', page, re.S)
    assert match, "no info menu"
    return match.group(0)


class InfoMenuTests(TestCase):
    def test_the_guides_are_one_menu_and_the_rest_stay_links(self):
        nav = subnav(self.client.get(reverse("info_home")).content.decode())
        menu = re.search(r'<details class="info-menu" data-info-menu[^>]*>(.*?)</details>', nav, re.S)
        self.assertTrue(menu)
        self.assertIn("<summary>Veiledninger</summary>", menu.group(1))
        outside = nav.replace(menu.group(0), "")
        for name in GUIDES:
            self.assertIn(f'href="{reverse(name)}"', menu.group(1), name)
            self.assertNotIn(f'href="{reverse(name)}"', outside, name)
        for name in OTHERS + ("info_home",):
            self.assertIn(f'href="{reverse(name)}"', outside, name)
        self.assertEqual(nav.count("<details"), 1)
        self.assertIn('<script src="/static/home/info-menu.js" defer></script>', self.client.get(reverse("info_home")).content.decode())
        self.assertTrue(finders.find("home/info-menu.js"))

    def test_a_guide_page_marks_the_menu_and_itself(self):
        for name in GUIDES + ("info_situation",):
            args = ["dislodge"] if name == "info_situation" else []
            nav = subnav(self.client.get(reverse(name, args=args)).content.decode())
            self.assertIn('<details class="info-menu" data-info-menu data-section="guides">', nav, name)
            if name != "info_situation":
                self.assertIn(f'href="{reverse(name)}" aria-current="page"', nav, name)
            self.assertEqual(nav.count('aria-current="page"'), 0 if name == "info_situation" else 1, name)

    def test_other_pages_do_not_mark_the_guides(self):
        for name in OTHERS:
            response = self.client.get(reverse(name))
            if "info-subnav" not in response.content.decode():
                continue  # support has its own layout
            nav = subnav(response.content.decode())
            self.assertIn('<details class="info-menu" data-info-menu>', nav, name)
            self.assertIn(f'href="{reverse(name)}" aria-current="page"', nav, name)

    def test_the_menu_in_british_english(self):
        page = self.client.get(reverse("info_privacy"), **english(self.client)).content.decode()
        nav = subnav(page)
        for text in ("<summary>Guides</summary>", ">Getting started</a>", ">How EnvoyAtlas works</a>", ">Situations</a>",
                     ">Map workshop</a>", ">Video guides</a>", ">Contact support</a>", ">Privacy</a>"):
            self.assertIn(text, nav)
        self.assertNotIn("Veiledninger", page)

    def test_the_info_front_page_groups_the_guides(self):
        page = self.client.get(reverse("info_home")).content.decode()
        guides, rest = page.split('<h2 class="info-home-section">Hjelp og kontakt</h2>')
        guides = guides.split('<h2 class="info-home-section">Veiledninger</h2>')[1]
        for name in GUIDES:
            self.assertIn(f'class="party-card info-card" href="{reverse(name)}"', guides, name)
        for name in ("support_home", "info_reporting", "info_donate"):
            self.assertIn(f'class="party-card info-card" href="{reverse(name)}"', rest, name)
        english_page = self.client.get(reverse("info_home"), **english(self.client)).content.decode()
        for text in (">Guides</h2>", ">Help and contact</h2>", "From account to first order, step by step",
                     "How to make your own map from a picture, in six steps."):
            self.assertIn(text, english_page)


class GuidePictureTests(SimpleTestCase):
    def test_every_picture_exists_in_both_modes_with_the_same_size(self):
        import cv2
        for step in GETTING_STARTED + WORKSHOP:
            if not step["picture"]:
                continue
            for variant in ("nb", "en", "nb-dark", "en-dark"):
                path = finders.find(f"home/guide/{step['picture']}-{variant}.webp")
                self.assertTrue(path, (step["anchor"], variant))
                height, width = cv2.imread(path).shape[:2]
                self.assertEqual((width, height), (step["width"], step["height"]), (step["picture"], variant))
        for item in SITUATIONS:
            for stage in item["captions"]:
                light = finders.find(f"home/guide/situation-{item['slug']}-{stage}.webp")
                dark = finders.find(f"home/guide/situation-{item['slug']}-{stage}-dark.webp")
                self.assertTrue(light and dark, (item["slug"], stage))
                self.assertEqual(cv2.imread(light).shape, cv2.imread(dark).shape, (item["slug"], stage))

    def test_dark_pictures_are_dark_and_light_ones_light(self):
        import cv2
        # Pages turn dark; the map is only dimmed in dark mode, as on the site.
        for name, difference in (("start-find-nb", 100), ("workshop-step3-en", 100), ("start-chat-en", 100),
                                 ("situation-convoy-orders", 15)):
            light = cv2.imread(finders.find(f"home/guide/{name}.webp"), cv2.IMREAD_GRAYSCALE)
            dark = cv2.imread(finders.find(f"home/guide/{name}-dark.webp"), cv2.IMREAD_GRAYSCALE)
            self.assertGreater(light.mean(), dark.mean() + difference, name)

    def test_english_captions_name_the_regions_in_english(self):
        from django.utils import translation
        with translation.override("en-gb"):
            captions = [str(step["caption"]) for step in WORKSHOP if step["picture"]]
        text = " ".join(captions)
        for norwegian in ("Danmark", "Sverige"):
            self.assertNotIn(norwegian, text)
        self.assertIn("Denmark is selected", text)
        self.assertIn("Part of Sweden is selected", text)

    def test_the_picture_script_has_an_english_name_for_every_workshop_region(self):
        sys.path.insert(0, str(ROOT / "scripts" / "guide"))
        try:
            guide_names = importlib.import_module("guide_names")
        finally:
            sys.path.remove(str(ROOT / "scripts" / "guide"))
        data = classic_board("workshop_map.json")
        translated = guide_names.english_map(data["map_data"])
        names = [region["name"] for region in translated["regions"]]
        self.assertEqual(len(names), len(set(names)))
        self.assertNotIn("Danmark", names)
        self.assertIn("Denmark", names)
        coasts = []

        def walk(item):
            if isinstance(item, dict):
                coasts.extend(item.get("coast_names", {}).values() if isinstance(item.get("coast_names"), dict) else [])
                for value in item.values():
                    walk(value)
            elif isinstance(item, list):
                for value in item:
                    walk(value)
        walk(translated)
        self.assertTrue(coasts)
        self.assertFalse([name for name in names + coasts if re.search("[æøåÆØÅ]", name)])
        self.assertNotIn("Kyst 1", coasts)
        self.assertNotEqual(guide_names.TEXT["nb"]["chat"], guide_names.TEXT["en"]["chat"])


class GuidePicturesFollowTheModeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.dark = users.create_user("mode-dark", email="dark@example.test", password="Account-password")
        cls.light = users.create_user("mode-light", email="light@example.test", password="Account-password")
        for user, dark in ((cls.dark, True), (cls.light, False)):
            AccountSecurity.objects.create(user=user, email_verified_at=timezone.now())
            Profile.objects.update_or_create(user=user, defaults={"dark_mode": dark})

    def pages(self, **headers):
        return {
            "start": self.client.get(reverse("info_getting_started"), **headers).content.decode(),
            "workshop": self.client.get(reverse("info_workshop_guide"), **headers).content.decode(),
            "list": self.client.get(reverse("info_situations"), **headers).content.decode(),
            "one": self.client.get(reverse("info_situation", args=["convoy"]), **headers).content.decode(),
        }

    def test_dark_mode_shows_dark_pictures(self):
        self.assertTrue(self.client.login(username="mode-dark", password="Account-password"))
        pages = self.pages()
        self.assertIn('data-theme="dark"', pages["start"])
        self.assertIn("home/guide/start-ring-nb-dark.webp", pages["start"])
        self.assertIn("home/guide/workshop-step3-nb-dark.webp", pages["workshop"])
        self.assertIn("home/guide/situation-convoy-orders-dark.webp", pages["list"])
        for stage in ("before", "orders", "after"):
            self.assertIn(f"home/guide/situation-convoy-{stage}-dark.webp", pages["one"])
        english_pages = self.pages(**english(self.client))
        self.assertIn("home/guide/start-chat-en-dark.webp", english_pages["start"])
        self.assertNotIn("-nb-dark.webp", english_pages["start"])

    def test_light_mode_and_visitors_see_light_pictures(self):
        for login in (False, True):
            if login:
                self.assertTrue(self.client.login(username="mode-light", password="Account-password"))
            pages = self.pages()
            self.assertIn("home/guide/start-ring-nb.webp", pages["start"])
            self.assertIn("home/guide/situation-convoy-orders.webp", pages["list"])
            for page in pages.values():
                self.assertNotIn("-dark.webp", page)
