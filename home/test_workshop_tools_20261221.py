"""«Kartverktøy», 21 December 2026: one page per map workshop tool and per special situation.

- Info → Veiledninger → Kartverktøy lists every tool and situation by step, and each has its
  own page with «Kort forklart», where it is, the steps, what is good to know and «Se også».
- Beside the page is the list of all of them, with the current one marked.
- The pages exist in Norwegian and British English, with the step picture in the right
  language and mode, and the workshop and region editing link to them in a new tab.
"""
import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.staticfiles import finders
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from .account_models import AccountSecurity
from .social_models import Profile
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from .workshop_tools import GROUPS, TOOLS, grouped, neighbours, tool

ROOT = Path(__file__).resolve().parents[1]


def english(client):
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
    return {"HTTP_ACCEPT_LANGUAGE": "en-gb"}


def article(page):
    match = re.search(r'<article class="party-card info-prose guide-page tool-page">(.*?)</article>', page, re.S)
    assert match, "no article"
    return match.group(1)


def menu(page):
    match = re.search(r'<nav class="party-card tool-menu"[^>]*>(.*?)</nav>', page, re.S)
    assert match, "no tool menu"
    return match.group(1)


class ContentTests(SimpleTestCase):
    def test_every_item_is_whole(self):
        slugs = [item["slug"] for item in TOOLS]
        self.assertEqual(len(slugs), len(set(slugs)))
        self.assertEqual(len(TOOLS), 36)
        self.assertEqual(sum(item["group"] == "situations" for item in TOOLS), 12)
        groups = {key for key, _label in GROUPS}
        for item in TOOLS:
            self.assertIn(item["group"], groups, item["slug"])
            self.assertTrue(item["title"] and item["easy"] and item["steps"], item["slug"])
            self.assertTrue(item["related"], item["slug"])
            for other in item["related"]:
                self.assertIsNotNone(tool(other), (item["slug"], other))
                self.assertNotEqual(other, item["slug"])
            if item["group"] != "situations":
                self.assertTrue(item["where"], item["slug"])
        self.assertEqual([entry for _key, _label, items in grouped() for entry in items], TOOLS)

    def test_neighbours_run_through_the_whole_list(self):
        self.assertEqual(neighbours(TOOLS[0]["slug"])[0], None)
        self.assertEqual(neighbours(TOOLS[-1]["slug"])[1], None)
        self.assertEqual(neighbours(TOOLS[1]["slug"]), (TOOLS[0], TOOLS[2]))

    def test_every_text_is_translated_with_the_same_labels(self):
        """A «label» in Norwegian is a “label” in English, as many times and as on the buttons."""
        for item in TOOLS:
            texts = [item["title"], item["easy"], *item["steps"], *item["tips"]] + ([item["where"]] if item["where"] else [])
            for text in texts:
                with override("nb"):
                    norwegian = str(text)
                with override("en-gb"):
                    british = str(text)
                self.assertNotEqual(norwegian, british, norwegian)
                self.assertNotRegex(british, "[«»æøåÆØÅ]", british)
                self.assertEqual(norwegian.count("«"), british.count("“"), norwegian)

    def test_the_pictures_exist(self):
        for item in TOOLS:
            if item["picture"]:
                for variant in ("nb", "en", "nb-dark", "en-dark"):
                    self.assertTrue(finders.find(f"home/guide/{item['picture']}-{variant}.webp"), (item["slug"], variant))


class PageTests(TestCase):
    def test_the_index_lists_every_tool_by_step(self):
        page = self.client.get(reverse("info_workshop_tools")).content.decode()
        self.assertIn("<h1>Verktøyene i kartverkstedet</h1>", page)
        for _key, label in GROUPS:
            self.assertIn(str(label), page)
        for item in TOOLS:
            self.assertIn(f'href="{reverse("info_workshop_tool", kwargs={"slug": item["slug"]})}"', page)
        self.assertIn(f'href="{reverse("info_workshop_guide")}"', page)
        self.assertIn(f'href="{reverse("workshop")}"', page)

    def test_every_page_in_both_languages(self):
        for language in ("nb", "en-gb"):
            headers = english(self.client) if language == "en-gb" else {}
            if language == "nb":
                self.client.cookies.pop(settings.LANGUAGE_COOKIE_NAME, None)
            for item in TOOLS:
                url = reverse("info_workshop_tool", kwargs={"slug": item["slug"]})
                response = self.client.get(url, **headers)
                self.assertEqual(response.status_code, 200, (language, item["slug"]))
                page = response.content.decode()
                with override(language):
                    title, easy = str(item["title"]), str(item["easy"])
                    first_step = str(item["steps"][0])
                body = article(page)
                self.assertIn(f"<h1>{title}</h1>".replace("'", "&#x27;").replace('"', "&quot;"), body)
                self.assertIn(easy.replace("'", "&#x27;").replace('"', "&quot;"), body)
                self.assertIn(first_step.replace("'", "&#x27;").replace('"', "&quot;"), body)
                for other in item["related"]:
                    self.assertIn(f'href="{reverse("info_workshop_tool", kwargs={"slug": other})}"', body)
                side = menu(page)
                self.assertEqual(side.count('aria-current="page"'), 1)
                self.assertIn(f'href="{url}" aria-current="page"', side)
                self.assertEqual(side.count("<li>"), len(TOOLS))
                if language == "en-gb":
                    self.assertNotIn("«", body, item["slug"])

    def test_headings_and_pictures(self):
        page = self.client.get(reverse("info_workshop_tool", kwargs={"slug": "del-i-to"})).content.decode()
        self.assertIn("Slik gjør du det", page)
        self.assertIn("Godt å vite", page)
        self.assertIn("Se også", page)
        self.assertIn("Hvor", page)
        self.assertIn("home/guide/workshop-step2-nb.webp", page)
        situation = self.client.get(reverse("info_workshop_tool", kwargs={"slug": "kanalby"})).content.decode()
        self.assertIn("Slik løser du det", situation)
        self.assertNotIn("Slik gjør du det", situation)
        self.assertNotIn("home/guide/workshop-step", article(situation))
        british = self.client.get(reverse("info_workshop_tool", kwargs={"slug": "kanaler"}), **english(self.client)).content.decode()
        self.assertIn("How to do it", british)
        self.assertIn("home/guide/workshop-step4-en.webp", british)
        self.assertIn("Create a canal between two coasts", british)

    def test_an_unknown_tool_is_not_found(self):
        self.assertEqual(self.client.get("/info/map-workshop/tools/finnes-ikke/").status_code, 404)

    def test_the_menu_the_info_page_and_the_workshop_guide_link_here(self):
        url = reverse("info_workshop_tools")
        index = self.client.get(url).content.decode()
        nav = re.search(r'<details class="info-menu".*?</details>', index, re.S).group(0)
        self.assertIn(f'<a href="{url}" aria-current="page">Kartverktøy</a>', nav)
        self.assertIn(f'href="{url}"', self.client.get(reverse("info_home")).content.decode())
        self.assertIn(f'href="{url}"', self.client.get(reverse("info_workshop_guide")).content.decode())
        british = self.client.get(reverse("info_home"), **english(self.client)).content.decode()
        self.assertIn(">Map tools</a>", british)

    def test_the_index_is_in_the_sitemap_with_a_canonical_link(self):
        url = reverse("info_workshop_tools")
        self.assertIn(url + "</loc>", self.client.get("/sitemap.xml").content.decode())
        self.assertIn('rel="canonical"', self.client.get(url).content.decode())

    def test_the_workshop_pages_open_the_help_in_a_new_tab(self):
        editor = (ROOT / "home/templates/home/map_editor.html").read_text(encoding="utf-8")
        self.assertIn("""href="{% url 'info_workshop_tools' %}" target="_blank" rel="noopener\"""", editor)
        review = (ROOT / "home/templates/home/geometry_review.html").read_text(encoding="utf-8")
        self.assertIn("""href="{% url 'info_workshop_tool' slug='regionredigering' %}" target="_blank" rel="noopener\"""", review)


class DarkModeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        user = get_user_model().objects.create_user("tools-dark", email="tools-dark@example.test", password="Account-password")
        AccountSecurity.objects.create(user=user, email_verified_at=timezone.now())
        Profile.objects.update_or_create(user=user, defaults={"dark_mode": True})

    def test_dark_mode_shows_the_dark_picture(self):
        self.assertTrue(self.client.login(username="tools-dark", password="Account-password"))
        page = self.client.get(reverse("info_workshop_tool", kwargs={"slug": "terreng"})).content.decode()
        self.assertIn("home/guide/workshop-step3-nb-dark.webp", page)
