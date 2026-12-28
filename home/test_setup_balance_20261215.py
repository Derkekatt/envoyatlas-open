"""«Balanse og farger» in the setup editor, 15 December 2026.

The figures and the colour suggestion are worked out in the browser
(setup-editor.js; the real Edge check is scripts/check_setup_balance_20261215.py).
Here: the section, its texts in both languages, and the map connections the
browser counts moves on.
"""
import html
import json
import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse

from .test_map_package_20261209 import europe
from .test_map_package_setups_20261215 import add_setup
from .testing_helpers import NorwegianClient, NorwegianTestCase


class SetupBalanceTests(NorwegianTestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_user("setup-maker", password="Independent-and-long-test-password!874")
        cls.board = europe(cls.owner, approve=True)
        cls.setup = add_setup(cls.board, cls.owner, "Oppsett")

    def page(self, language):
        client = NorwegianClient()
        client.force_login(self.owner)
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
        response = client.get(reverse("setup_editor", kwargs={"setup_id": self.setup.id}), HTTP_ACCEPT_LANGUAGE=language)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_the_section_in_norwegian(self):
        page = self.page("nb")
        for text in ('<div id="setup-balance" class="setup-balance"><h3>Balanse og farger</h3>',
                     "Råd, ikke krav: hvert land bør ha minst to nøytrale SC innen to trekk",
                     '<p id="setup-balance-summary" role="status"></p><ul id="setup-balance-warnings"></ul>',
                     "<summary>Vis tallene for hvert land</summary>", '<th scope="col">Spillbart land</th>',
                     '<th scope="col">Nøytrale SC innen to trekk</th>', '<tbody id="setup-balance-rows"></tbody>',
                     ">Foreslå farger</button>"):
            self.assertIn(text, page)

    def test_the_section_in_english(self):
        page = self.page("en-gb")
        for text in ("<h3>Balance and colours</h3>",
                     "Advice, not rules: every power should have at least two neutral supply centres",
                     "<summary>Show the figures for each power</summary>", '<th scope="col">Power</th>',
                     '<th scope="col">Neutral supply centres within two moves</th>', ">Suggest colours</button>",
                     "Gives each power a colour that stands out clearly from the powers nearby."):
            self.assertIn(text, page)

    def test_the_page_carries_the_connections(self):
        # The browser counts moves on the setup's frozen map, not the live one.
        page = self.page("nb")
        found = re.search(r'<script id="setup-map-rules" type="application/json">(.*?)</script>', page, re.S)
        rules = json.loads(html.unescape(found.group(1)))
        self.assertEqual(rules["connections"], self.setup.map_rules["connections"])
        self.assertTrue(rules["connections"])
