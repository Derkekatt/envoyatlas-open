"""The order ring round of 22 November 2026.

- Orders are chosen with separate buttons around the unit on the map, not a
  box that covered the map; the targets are then clicked on the map.
- The supply centre mark has a thinner ring and a soft hairline, and
  hovering it shows "SC", the province and its owner.
- The guide in the info menu explains how to play.

The browser behaviour itself is checked in Edge by
scripts/check_order_ring_20261122.py; these tests cover the served pages,
texts and scripts.
"""
import json
import re
from pathlib import Path

from django.conf import settings
from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from django.urls import reverse

from .test_parties import fixture_setup
from .test_round_20261118_chat_inactive import GameMixin
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase

ROOT = Path(__file__).resolve().parents[1]
STATIC = ROOT / "home/static/home"
TEMPLATES = ROOT / "home/templates/home"


class OrderRingScriptTests(SimpleTestCase):
    def setUp(self):
        self.script = (STATIC / "play-screen.js").read_text(encoding="utf-8")

    def test_the_box_over_the_map_is_replaced_by_buttons_around_the_unit(self):
        for name in ("function ringPlan()", "function renderRing(", "function positionRing(", "function hintPlan()", "function renderHint()",
                     "function closeRing()", "function cancelGuide()", "function saveSupportHold()"):
            self.assertIn(name, self.script)
        # The old box copied the side panel's controls into the map.
        for gone in ("function renderPopup", "function positionPopup", "container.cloneNode(true)", "previewSupport", "data-confirm-support"):
            self.assertNotIn(gone, self.script)
        self.assertIn('class: "play-ring-button"', self.script)
        # Fixed order clockwise from the top.
        self.assertIn('const order = ["hold", "move", "support", "move_via_convoy", "convoy", "retreat", "core", "disband", "build"];', self.script)

    def test_support_to_hold_is_a_second_click_on_the_supported_unit(self):
        self.assertIn('if (guide.kind === "support" && guide.supported_from && state.options.stage === "target" && (unit?.location === guide.supported_from', self.script)
        self.assertIn('order: {kind: "support_hold", from: state.selected, target: guide.supported_from}', self.script)
        self.assertIn('order: {kind: "support_move", from: state.selected, supported_from: guide.supported_from, to: id}', self.script)

    def test_the_ring_moves_the_map_at_the_edge_and_avoids_the_zoom_buttons(self):
        self.assertIn("positionRing({pan: opening})", self.script)
        self.assertIn('frame.querySelector(".play-map-toolbar [role=group]")', self.script)

    def test_redrawn_units_get_the_current_zoom_size_at_once(self):
        # Before, a redraw (for example selecting a unit) drew units at the
        # natural size until the next zoom; zoomed in they grew too large.
        draw = self.script[self.script.index("function drawMap()"):self.script.index("function usefulKinds(")]
        self.assertIn("updateUnitScale();\n        updateSupplyCentreScale();\n        positionRing();", draw)

    def test_escape_steps_back_then_closes(self):
        self.assertIn('if (state.guide && state.guide.stage !== "build_type") { const refocus', self.script)
        self.assertIn("closeRing();", self.script)

    def test_styles_for_the_ring_and_the_step_line(self):
        style = (STATIC / "play-screen.css").read_text(encoding="utf-8")
        self.assertIn(".play-ring-button {", style)
        self.assertIn(".play-map-hint {", style)
        self.assertIn("@media (pointer: coarse) { .play-ring-button { min-height: 42px;", style)
        self.assertIn("@media (prefers-reduced-motion: reduce) { .play-ring-button { animation: none; } }", style)
        self.assertNotIn(".play-map-command {", style)
        theme = (STATIC / "theme.css").read_text(encoding="utf-8")
        self.assertIn('html[data-theme="dark"] .play-ring-button[data-tone=support]', theme)
        self.assertNotIn(".play-map-command", theme)


class SupplyCentreMarkTests(SimpleTestCase):
    def test_thinner_ring_and_soft_hairline_everywhere(self):
        self.assertIn('<circle class="sc-star-halo" r="12"/><circle class="sc-star" r="9.2"/>', (TEMPLATES / "map_sc_star.html").read_text(encoding="utf-8"))
        for name in ("play-screen.js", "spectator.js", "map-editor.js"):
            script = (STATIC / name).read_text(encoding="utf-8")
            self.assertNotIn("7.2", script, name)
            self.assertIn("9.2", script, name)
        style = (STATIC / "style.css").read_text(encoding="utf-8")
        self.assertIn(".sc-star-halo { fill: var(--sc-ring, #ffffff); stroke: #1c2723; stroke-opacity: .6; stroke-width: .75; vector-effect: non-scaling-stroke; }", style)
        # The dragged or focused mark in the map editor keeps a strong outline.
        self.assertIn("stroke: #f2a516; stroke-opacity: 1; stroke-width: 4;", style)

    def test_hovering_a_mark_shows_sc_and_its_owner(self):
        labels = (STATIC / "map-labels.js").read_text(encoding="utf-8")
        self.assertIn("function supplyTip(region)", labels)
        self.assertIn('gettext("SC · %(region)s")', labels)
        self.assertIn('gettext("Eier: %(owner)s")', labels)
        self.assertIn('gettext("Nøytralt – ingen eier ennå")', labels)
        self.assertIn("function hoverSupply(svg, x, y)", labels)
        self.assertIn("window.mapSymbols = {LIMITS, natural, pixels: symbolPixels, supplyTip, ", labels)
        for name in ("play-screen.js", "spectator.js"):
            self.assertIn('"data-sc-tip": window.mapSymbols?.supplyTip?.(', (STATIC / name).read_text(encoding="utf-8"), name)

    def test_the_label_script_runs_once_per_page(self):
        labels = (STATIC / "map-labels.js").read_text(encoding="utf-8")
        self.assertIn("if (window.mapRegionLabels) return;", labels)
        # The spectator page loaded it a second time; the two copies hid each other's tooltips.
        self.assertNotIn("home/map-labels.js", (TEMPLATES / "spectator_detail.html").read_text(encoding="utf-8"))


class GuidePageTests(TestCase):
    def test_guide_explains_how_to_play_with_contents(self):
        page = self.client.get(reverse("info_guide")).content.decode()
        ids = re.findall(r'<h2 id="([a-z-]+)">', page)
        self.assertEqual(ids, ["maal", "brettet", "runden", "ordrene", "gi-ordre", "konflikter", "retrett-bygging", "resultat", "diplomati", "kart-partier", "varsler-app"])
        for anchor in ids:
            self.assertIn(f'<a href="#{anchor}">', page)
        for text in ("Knapper med det enheten kan gjøre, dukker opp rundt den.", "klikk den samme enheten igjen for å støtte at den holder",
                     "Hold musen over merket for å se hvem som eier det.", "Det kalles stand-off.", "Et helt parti kan vare gjennom mange spillår."):
            self.assertIn(text, page)
        self.assertEqual(page.count('class="guide-ring-button"'), 4)
        self.assertIn('<circle class="sc-star-halo" r="12"/><circle class="sc-star" r="9.2"/>', page)

    def test_guide_in_british_english(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        page = self.client.get(reverse("info_guide"), HTTP_ACCEPT_LANGUAGE="en-gb").content.decode()
        for text in ("How to give orders on the map", "Who wins a conflict?", "This is called a standoff.", "Buttons with what the unit can do appear around it.",
                     "Hold the mouse over the mark to see who owns it.", "‘Move via convoy’"):
            self.assertIn(text, page)
        for norwegian in ("Slik gir du ordre", "Klikk ", "Hvem vinner"):
            self.assertNotIn(norwegian, page)

    def test_new_browser_texts_are_in_the_english_catalogue(self):
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        catalogue = self.client.get(reverse("javascript-catalog"), HTTP_ACCEPT_LANGUAGE="en-gb").content.decode()
        for english in ("Saved: %(order)s", "Owner: %(owner)s", "Neutral – no owner yet", "Delete order", "Click a highlighted province on the map.",
                        "Click where the unit should move, or click it again to support it in holding."):
            # The catalogue writes characters such as the dash as \u escapes.
            self.assertIn(json.dumps(english)[1:-1], catalogue)


class PlayPageTests(GameMixin, TestCase):
    def setUp(self):
        model = get_user_model()
        self.owner, self.alice, self.bob = (model.objects.create_user(f"r22-{name}") for name in ("owner", "alice", "bob"))
        self.board, self.setup = fixture_setup(self.owner, region_count=6, nation_count=3)

    def test_play_page_has_the_ring_the_step_line_and_the_guide_link(self):
        party = self.game(self.board, self.setup, [(self.alice, "country0"), (self.bob, "country1")], public_spectators=True)
        self.client.force_login(self.alice)
        page = self.client.get(reverse("party_play", kwargs={"party_id": party.pk})).content.decode()
        self.assertIn('<div id="play-map-command" class="play-ring" hidden role="group"', page)
        self.assertIn('<div id="play-map-hint" class="play-map-hint" hidden>', page)
        self.assertNotIn("play-map-command\" class=\"play-map-command", page)
        self.assertIn(f'<a href="{reverse("info_guide")}#gi-ordre">Les hele veiledningen for spillet</a>', page)
        self.assertIn("Knapper med det enheten kan gjøre, dukker opp rundt den.", page)
        # The legend shows the real mark instead of a star.
        self.assertIn('<svg class="play-legend-sc"', page)
        self.assertNotIn("<b>★</b>", page)
        self.assertEqual(page.count("home/map-labels.js"), 1)
        spectators = self.client.get(reverse("spectator_detail", kwargs={"party_id": party.pk})).content.decode()
        self.assertEqual(spectators.count("home/map-labels.js"), 1)
        self.assertIn("Hold musen over en SC for å se hvem som eier den.", spectators)

    def test_owner_names_reach_the_browser_for_the_tooltip(self):
        party = self.game(self.board, self.setup, [(self.alice, "country0"), (self.bob, "country1")])
        self.client.force_login(self.alice)
        data = self.client.get(reverse("play_data", kwargs={"party_id": party.pk})).json()
        data = data.get("data", data)
        owned = [region for region in data["map"]["regions"] if region.get("supply_center") and region.get("sc_owner_name")]
        self.assertTrue(owned)
        self.assertEqual({region["sc_owner_name"] for region in owned} >= {"Land 0"}, True)

    def test_party_preview_renders_the_thinner_mark(self):
        from .party_views import map_preview
        from .test_godip_export import topology_from_shapes
        from shapely.geometry import box
        preview = map_preview({"regions": [{"id": "a", "name": "A", "terrain": "coast", "supply_center": True}]}, topology_from_shapes({"a": box(0, 0, 100, 100)}))
        self.assertIn('r="9.2"', render_to_string("home/party_map_preview.html", {"preview": preview}))
