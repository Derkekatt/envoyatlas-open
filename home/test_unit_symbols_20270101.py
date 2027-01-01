"""The shield and the sailing boat on every map (1 January 2027).

The lobby, the setup editor, the spectator page and the workshop showed the
letters H and F from the start; the game map and Discord had symbols. Now all
of them show the same symbols, in the country's colour with a white rim.
"""
import json
import re
from io import BytesIO
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.template import Context, Template
from django.urls import reverse
from PIL import Image

from .discord_map import render_data
from .party_service import open_registration
from .test_coast_names import coast_board
from .test_parties import fixture_draft, fixture_setup
from .test_round_20261118_chat_inactive import GameMixin
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from .unit_symbols import ARMY_MARK, LIGHT, NO_COUNTRY, SHAPES, SPAN, is_light, polygons, unit_symbol

ROOT = Path(settings.BASE_DIR)
STATIC = ROOT / "home" / "static" / "home"
TEMPLATES = ROOT / "home" / "templates" / "home"


def symbol(page, region):
    """The symbol (or "") of a unit in the HTML of a map."""
    found = re.search(rf'<g class="map-unit"[^>]*data-unit-region="{region}"[^>]*>(.*?</g>)', page)
    return found.group(1) if found else ""


class SymbolTests(SimpleTestCase):
    def test_an_army_is_a_shield_with_a_cross_and_a_fleet_a_boat(self):
        army, fleet = unit_symbol("Army", "#7339b9"), unit_symbol("Fleet", "#7339b9")
        self.assertEqual(army.count("<path"), 3)
        self.assertEqual(fleet.count("<path"), 2)
        for kind, drawing in (("Army", army), ("Fleet", fleet)):
            self.assertIn(f'data-unit-type="{kind}"', drawing)
            self.assertIn(f'<path class="map-unit-rim" d="{SHAPES[kind]}"/>', drawing)
            self.assertIn(f'<path class="map-unit-body" d="{SHAPES[kind]}" fill="#7339b9"/>', drawing)
        self.assertIn(f'<path class="map-unit-mark" d="{ARMY_MARK}"/>', army)
        self.assertNotIn("<text", army + fleet)

    def test_the_cross_is_dark_on_a_light_colour(self):
        for colour in ("#fff", "#f5f5dc", "#ffe066", "#edb748", "#48c6ff"):
            with self.subTest(colour=colour):
                self.assertTrue(is_light(colour))
                self.assertIn("map-unit-symbol is-light", unit_symbol("Army", colour))
        for colour in ("#7339b9", "#c0392b", "#245d9b", "#111", NO_COUNTRY, "", None, "red", "#12"):
            with self.subTest(colour=colour):
                self.assertFalse(is_light(colour))

    def test_the_template_tag_escapes_and_has_a_colour_without_a_country(self):
        page = Template("{% load unit_symbols %}{% unit_symbol kind colour %}|{% unit_symbol 'Fleet' %}").render(
            Context({"kind": "Army", "colour": '"><script>'}))
        self.assertNotIn("<script>", page)
        self.assertIn(f'fill="{NO_COUNTRY}"', page)
        self.assertIn("&quot;&gt;&lt;script&gt;", page)

    def test_the_browser_draws_the_same_shapes(self):
        script = (STATIC / "map-labels.js").read_text(encoding="utf-8")
        for text in (f'Army: "{SHAPES["Army"]}"', f'Fleet: "{SHAPES["Fleet"]}"', f'const ARMY_MARK = "{ARMY_MARK}";',
                     f"const UNIT_SPAN = {SPAN};", NO_COUNTRY, f"> {str(LIGHT).lstrip('0')};"):
            self.assertIn(text, script)
        # One place to change them: no other script or template has a copy.
        for path in [*STATIC.glob("*.js"), *TEMPLATES.glob("*.html"), ROOT / "home" / "discord_map.py"]:
            if path.name != "map-labels.js":
                text = path.read_text(encoding="utf-8")
                self.assertFalse(SHAPES["Army"] in text or SHAPES["Fleet"] in text, path.name)
        style = (STATIC / "style.css").read_text(encoding="utf-8")
        self.assertIn(".map-unit-symbol .map-unit-rim { fill: #fff; stroke: #fff;", style)
        self.assertIn(".map-unit-symbol.is-light .map-unit-mark { stroke: #172d2b; }", style)

    def test_every_map_uses_the_shared_symbol(self):
        for name in ("play-screen.js", "spectator.js", "setup-editor.js", "map-layout-editor.js"):
            self.assertIn("window.mapSymbols.unit(", (STATIC / name).read_text(encoding="utf-8"), name)
        self.assertIn("{% unit_symbol region.unit_type region.unit_color %}", (TEMPLATES / "party_map_preview.html").read_text(encoding="utf-8"))

    def test_no_letters_for_units_are_left(self):
        for path in [*STATIC.glob("*.js"), *TEMPLATES.glob("*.html")]:
            text = path.read_text(encoding="utf-8")
            with self.subTest(file=path.name):
                for letter in ('gettext("H")', "unit_label", "H = hær", "F = flåte"):
                    self.assertNotIn(letter, text)

    def test_drawn_troops_still_take_the_symbols_place(self):
        # A player's own troops (home/cosmetics.py) come first, then the usual symbol.
        for name, prefix in (("play-screen.js", "play"), ("spectator.js", "spectator")):
            script = (STATIC / name).read_text(encoding="utf-8")
            self.assertIn(f'unit.type, unit.color, "{prefix}") || window.mapSymbols.unit(unit.type, unit.color)', script)

    def test_the_symbols_get_their_size_before_the_names_are_laid_out(self):
        script = (STATIC / "map-labels.js").read_text(encoding="utf-8")
        refresh = script[script.index("    function refresh() {"):script.index("    function register(")]
        self.assertLess(refresh.index("scaleUnits(svg)"), refresh.index("prepare(label)"))


class DiscordPictureTests(SimpleTestCase):
    def picture(self, colour, kind="Army"):
        """A map of one grey province with one unit in the middle, and the unit's size in the picture."""
        data = {"map": {"width": 100, "height": 100, "border_path": "", "symbol_sizes": {"unit": 20, "sc": 7},
                        "regions": [{"path": "M0 0 L100 0 L100 100 L0 100 Z", "fill": "#808080", "name": "", "label_x": 5, "label_y": 5}]},
                "units": [{"location": "a", "x": 50, "y": 50, "type": kind, "color": colour, "nation": "n"}],
                "orders": [], "locations": [], "phase": {"type": "Movement"}}
        return Image.open(BytesIO(render_data(data, long_side=200))).convert("RGB")

    def test_the_cross_shows_on_dark_and_light_countries(self):
        for colour, shown in (("#7339b9", "light"), ("#ffe066", "dark")):
            with self.subTest(colour=colour):
                middle = self.picture(colour).getpixel((100, 54 + 100))
                self.assertTrue(min(middle) > 190 if shown == "light" else max(middle) < 110, middle)

    def test_curves_become_points_inside_the_symbol(self):
        for kind in SHAPES:
            points = [point for ring in polygons(kind) for point in ring]
            self.assertGreaterEqual(len(points), 10)
            self.assertTrue(all(abs(x) <= 9 and abs(y) <= 9 for x, y in points))
        self.assertEqual(len(polygons("Fleet")), 3)  # the hull and two sails


class PageTests(GameMixin, TestCase):
    def setUp(self):
        model = get_user_model()
        self.owner, self.alice, self.bob = (model.objects.create_user(f"symbols-{name}") for name in ("owner", "alice", "bob"))
        self.source, self.setup = fixture_setup(self.owner, region_count=6, nation_count=3)
        self.colours = {nation["id"]: nation["color"] for nation in self.setup.setup_data["nations"]}

    def get(self, name, language="nb", **arguments):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
        response = self.client.get(reverse(name, kwargs=arguments))
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def test_the_lobby_shows_each_starting_unit_as_a_symbol(self):
        party = open_registration(fixture_draft(self.owner, self.source, self.setup).pk, self.owner)
        self.client.force_login(self.owner)
        page = self.get("party_lobby", party_id=party.pk)
        for unit in self.setup.setup_data["units"]:
            drawing = symbol(page, unit["region"].split("/")[0])
            self.assertIn(f'data-unit-type="{unit["type"]}"', drawing)
            self.assertIn(f'fill="{self.colours[unit["nation"]]}"', drawing)
        self.assertEqual(page.count('class="map-unit"'), len(self.setup.setup_data["units"]))
        self.assertIn('class="map-symbol-legend"', page)
        # Another player who wants to join sees the same map.
        self.client.force_login(self.alice)
        self.assertEqual(self.get("party_lobby", party_id=party.pk).count('class="map-unit"'), len(self.setup.setup_data["units"]))

    def test_a_fleet_on_a_named_coast_is_a_boat_at_that_coast(self):
        from django.template.loader import render_to_string
        from .party_views import map_preview
        board, geometry, _ = coast_board()
        preview = map_preview(board, geometry, {"nations": [{"id": "red", "name": "Red", "color": "#ab342d"}],
                                                "units": [{"region": "port/south", "type": "Fleet", "nation": "red"}]})
        page = render_to_string("home/party_map_preview.html", {"preview": preview})
        self.assertIn('data-unit-type="Fleet"', symbol(page, "port"))
        port = next(region for region in preview["regions"] if region["id"] == "port")
        self.assertIn(f'transform="translate({port["unit_x"]} {port["unit_y"]})"', page)
        # A map where the players choose their units has none, and needs no explanation of them.
        empty = render_to_string("home/party_map_preview.html", {"preview": map_preview(board, geometry, {})})
        self.assertNotIn("map-unit", empty)
        self.assertNotIn("map-symbol-legend", empty)

    def test_the_setup_editor_has_a_place_for_a_symbol_in_every_region(self):
        self.client.force_login(self.owner)
        page = self.get("setup_editor", setup_id=self.setup.pk)
        for region in self.setup.map_rules["regions"]:
            self.assertIn(f'<g class="map-unit" data-setup-unit="{region["id"]}" data-unit-region="{region["id"]}"></g>', page)
        self.assertRegex(page, r'id="setup-map"[^>]* data-symbol-unit="\d+(\.\d+)?"')
        self.assertIn("Fargene viser hvem som eier områdene, forsyningssentrene og enhetene.", page)
        english = self.get("setup_editor", "en-gb", setup_id=self.setup.pk)
        self.assertIn("The colours show who owns the provinces, the supply centres and the units.", english)
        for text in ("</svg>Army</span>", "</svg>Fleet</span>", "</svg>Supply centre (SC)</span>"):
            self.assertIn(text, english)

    def test_the_workshop_knows_how_big_a_unit_will_be(self):
        self.client.force_login(self.owner)
        self.assertRegex(self.get("map_editor", map_id=self.source.pk), r'id="test-map-svg"[^>]* data-symbol-unit="\d+(\.\d+)?"')

    def test_the_game_and_the_spectator_page_explain_the_real_symbols(self):
        party = self.game(self.source, self.setup, [(self.alice, "country0"), (self.bob, "country1")], public_spectators=True)
        self.client.force_login(self.alice)
        page = self.get("party_play", party_id=party.pk)
        legend = page[page.index('<div class="play-legend">'):page.index('<details class="play-map-help">')]
        for kind in ("Army", "Fleet"):
            self.assertIn(f'data-unit-type="{kind}"', legend)
        self.assertNotIn("⛵", legend)
        self.client.logout()
        for language, text in (("nb", "Hold musen over en SC for å se hvem som eier den."), ("en-gb", "Hold the mouse over a supply centre to see who owns it.")):
            watching = self.get("spectator_detail", language, party_id=party.pk)
            self.assertIn(text, watching)
            self.assertIn('class="map-symbol-legend"', watching)

    def test_the_guide_shows_the_same_shield(self):
        self.assertIn(unit_symbol("Army", "#c0392b"), self.get("info_guide"))

    def test_the_game_data_still_have_no_symbols_in_the_shared_map(self):
        # The type is known from the units; the map that is stored and shared never has it.
        from .play_screen import static_map_payload
        party = self.game(self.source, self.setup, [(self.alice, "country0"), (self.bob, "country1")])
        for region in json.loads(static_map_payload(party)["body"])["map"]["regions"]:
            self.assertFalse({"unit_type", "unit_x", "unit_color"} & set(region))
