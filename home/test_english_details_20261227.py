"""Small faults in the English workshop, 27 December 2026.

- A shore nobody has named is called kyst1 in the map data. Readers see «Kyst 1» or «Coast 1»;
  the data, and names people wrote themselves, are never changed.
- The help texts call the button «Select multiple» by its real name, and the counts beside
  the map (selected, unnamed, unsaved) say «region» like the headings around them.
"""
import json
from pathlib import Path

import polib
from django.conf import settings
from django.utils.translation import override

from .coast_names import coast_name, location_label, shown_coast_name
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase

ROOT = Path(__file__).resolve().parents[1]


def english(domain):
    return polib.pofile(str(ROOT / "locale" / "en_GB" / "LC_MESSAGES" / f"{domain}.po"))


class UnnamedCoastTests(SimpleTestCase):
    region = {"id": "port", "name": "Port", "terrain": "coast", "coasts": ["kyst1", "kyst2"], "coast_names": {"kyst2": "Vestkyst"}}
    rules = {"regions": [region]}
    geometry = {"objects": {"regions": {"geometries": [{"id": "port", "properties": {"coast_names": {"kyst1": "kyst1", "kyst2": "Vestkyst"}}}]}}}

    def test_an_unnamed_coast_is_words_in_the_readers_language(self):
        with override("nb"):
            self.assertEqual(location_label(self.rules, self.geometry, "port/kyst1"), "Port / Kyst 1")
        with override("en-gb"):
            self.assertEqual(location_label(self.rules, self.geometry, "port/kyst1"), "Port / Coast 1")

    def test_own_names_are_never_changed(self):
        with override("en-gb"):
            self.assertEqual(location_label(self.rules, self.geometry, "port/kyst2"), "Port / Vestkyst")
            for own in ("Kyst 1", "kyst1 vest", "Østkyst1", "coast1", "kyst", ""):
                self.assertEqual(shown_coast_name(own), own)

    def test_the_stored_name_stays_the_technical_id(self):
        # coast_name goes into locked map versions: a translated name would be frozen there.
        with override("en-gb"):
            self.assertEqual(coast_name(self.region, "kyst1"), "kyst1")

    def test_the_browser_has_the_same_words(self):
        entry = english("djangojs").find("Kyst %(number)s")
        self.assertEqual(entry.msgstr, "Coast %(number)s")
        script = (Path(settings.BASE_DIR) / "home/static/home/map-labels.js").read_text(encoding="utf-8")
        self.assertIn("window.mapCoastName", script)

    def test_the_merge_review_shows_the_words_too(self):
        script = (Path(settings.BASE_DIR) / "home/static/home/map-coast-merge.js").read_text(encoding="utf-8")
        for raw in ("item => item.name).join", "removed_coasts.join"):
            self.assertNotIn(raw, script)


class StartingUnitLetterTests(SimpleTestCase):
    def test_the_letter_keeps_a_readable_size_on_a_map_from_a_big_picture(self):
        script = (Path(settings.BASE_DIR) / "home/static/home/map-labels.js").read_text(encoding="utf-8")
        self.assertIn('querySelectorAll("[data-map-unit],.setup-unit")', script)
        self.assertIn("Math.max(14, Math.min(32, 14 * scale)) / scale", script)


class WorkshopWordsTests(SimpleTestCase):
    def test_help_texts_use_the_real_name_of_the_button(self):
        button = english("django").find("Velg flere").msgstr
        for domain in ("django", "djangojs"):
            for entry in english(domain):
                if "«Velg flere»" in entry.msgid:
                    with self.subTest(text=entry.msgid):
                        self.assertIn(button, entry.msgstr)

    def test_the_counts_beside_the_map_say_region(self):
        plurals = json.loads((ROOT / "locale/contributions/javascript_plurals.json").read_text(encoding="utf-8"))
        for item in plurals:
            if "region" in item["msgid"].lower():
                with self.subTest(text=item["msgid"]):
                    self.assertNotIn("province", " ".join(item["msgstr"]).lower())

    def test_the_choice_of_no_unit_is_not_just_no(self):
        page = (Path(settings.BASE_DIR) / "home/templates/home/setup_editor.html").read_text(encoding="utf-8")
        self.assertIn('<select id="region-unit-type"><option value="">{% translate "Ingen enhet" %}</option>', page)
        self.assertEqual(english("django").find("Ingen enhet").msgstr, "No unit")
