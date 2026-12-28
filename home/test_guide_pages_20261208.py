"""The help pages of 8 December 2026.

- «Kom i gang» (getting started) goes through the basics with pictures.
- «Situasjoner» lists situations; each one shows the board before, with the
  orders and after, as played by GoDip (scripts/guide/capture_situations.py).
- «Kartverkstedet» goes through the six steps of the map workshop.
- The front page has a «Slik spiller du» button to getting started.
- A dislodged unit is drawn beside the unit that took its place.

Every page has a short explanation and a more detailed one, in Norwegian and
British English, and every picture it refers to exists.
"""
import re
from pathlib import Path

from django.conf import settings
from django.contrib.staticfiles import finders
from django.urls import reverse

from .guide_content import GETTING_STARTED, SITUATION_GROUPS, SITUATIONS, STAGES, WORKSHOP
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase

ROOT = Path(__file__).resolve().parents[1]


def english(client):
    client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
    return {"HTTP_ACCEPT_LANGUAGE": "en-gb"}


class GuideContentTests(SimpleTestCase):
    def test_every_picture_exists_and_has_the_stated_size(self):
        import cv2
        for step in GETTING_STARTED + WORKSHOP:
            if not step["picture"]:
                continue
            for language in ("nb", "en"):
                path = finders.find(f"home/guide/{step['picture']}-{language}.webp")
                self.assertTrue(path, (step["anchor"], language))
                height, width = cv2.imread(path).shape[:2]
                self.assertEqual((width, height), (step["width"], step["height"]), step["picture"])
        for item in SITUATIONS:
            self.assertEqual(list(item["captions"])[:3], ["before", "orders", "after"], item["slug"])
            for stage in item["captions"]:
                self.assertIn(stage, STAGES)
                self.assertTrue(finders.find(f"home/guide/situation-{item['slug']}-{stage}.webp"), (item["slug"], stage))

    def test_situations_cover_moves_support_and_dislodging(self):
        slugs = [item["slug"] for item in SITUATIONS]
        self.assertEqual(len(slugs), len(set(slugs)))
        for slug in ("move", "bounce", "support-move", "dislodge", "support-hold", "cut-support", "support-not-cut",
                     "head-to-head", "follow", "own-unit", "convoy", "retreat", "build"):
            self.assertIn(slug, slugs)
        groups = {key for key, _label in SITUATION_GROUPS}
        self.assertTrue(all(item["group"] in groups for item in SITUATIONS))
        self.assertTrue(all(item["easy"] and len(item["detail"]) >= 2 for item in SITUATIONS))

    def test_the_workshop_guide_follows_the_six_steps(self):
        anchors = [step["anchor"] for step in WORKSHOP]
        self.assertEqual(anchors, ["oversikt", "steg-1", "steg-2", "steg-3", "steg-4", "steg-5", "steg-6", "startoppsett"])
        self.assertEqual([step["picture"] for step in WORKSHOP if step["picture"]], [f"workshop-step{n}" for n in range(1, 7)])

    def test_a_dislodged_unit_is_drawn_beside_the_attacker(self):
        script = (ROOT / "home/static/home/play-screen.js").read_text(encoding="utf-8")
        self.assertIn("const DISLODGED_OFFSET = {x: 15, y: 11};", script)
        self.assertIn("translate(${DISLODGED_OFFSET.x} ${DISLODGED_OFFSET.y})", script)


class GuidePagesTests(TestCase):
    def test_getting_started_has_short_and_detailed_explanations_with_pictures(self):
        page = self.client.get(reverse("info_getting_started")).content.decode()
        ids = re.findall(r'<h2 id="([a-z-]+)">', page)
        self.assertEqual(ids, [step["anchor"] for step in GETTING_STARTED] + ["next-heading"])
        for step in GETTING_STARTED:
            self.assertIn(f'<a href="#{step["anchor"]}">', page)
        self.assertEqual(page.count('class="guide-box guide-easy"'), len(GETTING_STARTED))
        self.assertEqual(page.count("<summary>Mer detaljert</summary>"), len(GETTING_STARTED))
        self.assertIn("home/guide/start-ring-nb.webp", page)
        self.assertNotIn("-en.webp", page)
        self.assertIn("Klikker du den samme enheten igjen, støtter du at den holder.", page)
        self.assertIn(reverse("info_situations"), page)

    def test_getting_started_in_british_english_uses_english_pictures(self):
        page = self.client.get(reverse("info_getting_started"), **english(self.client)).content.decode()
        for text in ("How to play Diplomacy on EnvoyAtlas", "Give orders with the buttons around the unit", "In short", "In more detail",
                     "press ‘Support’ and click the unit you want to support", "‘I'm ready’"):
            self.assertIn(text, page.replace("&#x27;", "'"))
        self.assertIn("home/guide/start-ring-en.webp", page)
        self.assertNotIn("-nb.webp", page)
        for norwegian in ("Kort forklart", "Mer detaljert", "Klikk ", "Slik spiller du"):
            self.assertNotIn(norwegian, page)

    def test_situation_list_groups_every_situation(self):
        page = self.client.get(reverse("info_situations")).content.decode()
        for item in SITUATIONS:
            self.assertIn(reverse("info_situation", kwargs={"slug": item["slug"]}), page)
            self.assertIn(f"home/guide/situation-{item['slug']}-orders.webp", page)
        for _key, label in SITUATION_GROUPS:
            self.assertIn(f"<h2>{label}</h2>", page)

    def test_a_situation_shows_before_orders_and_after_with_neighbours(self):
        page = self.client.get(reverse("info_situation", kwargs={"slug": "dislodge"})).content.decode()
        self.assertIn("<h1>Slå ut en enhet</h1>", page)
        for stage in ("before", "orders", "after", "live"):
            self.assertIn(f"home/guide/situation-dislodge-{stage}.webp", page)
        self.assertIn("Munich angriper Tyrolia med støtte fra Bohemia: styrke 2 mot 1.", page)
        self.assertIn(reverse("info_situation", kwargs={"slug": "support-move"}), page)
        self.assertIn(reverse("info_situation", kwargs={"slug": "support-hold"}), page)
        first = self.client.get(reverse("info_situation", kwargs={"slug": SITUATIONS[0]["slug"]})).content.decode()
        self.assertNotIn("← ", first)

    def test_a_situation_in_british_english(self):
        page = self.client.get(reverse("info_situation", kwargs={"slug": "cut-support"}), **english(self.client)).content.decode()
        for text in ("<h1>Cut support</h1>", "In short", "In more detail", "Before", "Orders and outcomes", "After",
                     "Italy attacks Bohemia from Vienna."):
            self.assertIn(text, page)
        for norwegian in ("Kuttet støtte", "Kort forklart", "Italia angriper"):
            self.assertNotIn(norwegian, page)

    def test_unknown_situation_is_not_found(self):
        self.assertEqual(self.client.get("/info/situations/not-a-situation/").status_code, 404)

    def test_workshop_guide_in_both_languages(self):
        page = self.client.get(reverse("info_workshop_guide")).content.decode()
        self.assertEqual(re.findall(r'<h2 id="([a-z0-9-]+)">', page), [step["anchor"] for step in WORKSHOP])
        for number in range(1, 7):
            self.assertIn(f"home/guide/workshop-step{number}-nb.webp", page)
        self.assertIn("«Mørkhetsgrense»", page)
        self.assertIn(reverse("workshop"), page)
        page = self.client.get(reverse("info_workshop_guide"), **english(self.client)).content.decode()
        for text in ("How to make your own map", "Step 3: Land, sea and coast", "‘Darkness threshold’", "Open the map workshop"):
            self.assertIn(text, page)
        self.assertIn("home/guide/workshop-step6-en.webp", page)

    def test_front_page_and_info_menu_link_to_the_guides(self):
        page = self.client.get(reverse("home")).content.decode()
        self.assertRegex(page, r'id="landing-how-to-play" class="button button-secondary" href="' + re.escape(reverse("info_getting_started")) + '">Slik spiller du</a>')
        english_page = self.client.get(reverse("home"), **english(self.client)).content.decode()
        self.assertIn(">How to play</a>", english_page)
        info = self.client.get(reverse("info_guide")).content.decode()
        for name in ("info_getting_started", "info_situations", "info_workshop_guide"):
            self.assertIn(f'href="{reverse(name)}"', info)

    def test_sitemap_lists_the_new_pages(self):
        text = self.client.get("/sitemap.xml", HTTP_HOST="localhost").content.decode()
        for path in ("/info/getting-started/", "/info/situations/", "/info/map-workshop/"):
            self.assertIn(path + "</loc>", text)
