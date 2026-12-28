"""Map zoom is a view-only control shared by editors and ordinary previews."""
from copy import deepcopy
from html.parser import HTMLParser

from django.conf import settings
from django.template.loader import render_to_string
from django.test import SimpleTestCase, TestCase, override_settings
from django.urls import reverse
from django.utils import translation
from shapely.geometry import Polygon

from .geometry_views import fingerprint
from .map_snapshots import snapshot_map
from .map_symbols import render_geometry, topology_shapes
from .models import GeometryRepairDraft, MapTemplate, StartSetup
from .party_views import map_preview
from .stored_layout import compute_layout
from .setup_service import empty_setup
from .test_unassigned_batch import two_holes
from .testing_helpers import login_local_editor
from .unassigned_actions import assign_candidates


class MapMarkup(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.maps = []
        self.scripts = []
        self.styles = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "svg" and "data-map-zoom" in attrs:
            self.maps.append(attrs)
        if tag == "script":
            self.scripts.append(attrs.get("src", ""))
        if tag == "link":
            self.styles.append(attrs.get("href", ""))


class MapPreviewZoomTests(SimpleTestCase):
    def test_preview_full_bounds_are_numeric_in_both_languages_and_data_is_unchanged(self):
        preview_data = two_holes()
        before = deepcopy(preview_data)
        for language in ("nb", "en-gb"):
            with self.subTest(language=language), translation.override(language):
                # Without a database: the layout is computed here, not stored (stored_layout.py).
                preview = map_preview(preview_data["map_data"], preview_data["geometry_data"],
                                      layout=compute_layout(preview_data["map_data"], preview_data["geometry_data"]))
                # A decimal dimension must not gain a locale comma or grouping.
                preview.update(width=1000.5, height=800.25)
                html = render_to_string("home/party_map_preview.html", {"preview": preview})
                markup = MapMarkup(html)
                self.assertEqual(len(markup.maps), 1)
                self.assertEqual(markup.maps[0]["viewbox"], "0 0 1000.5 800.25")
                self.assertEqual(markup.maps[0]["data-map-full-viewbox"], "0 0 1000.5 800.25")
                self.assertIn(preview_data["map_data"]["regions"][0]["name"], html)
        self.assertEqual(preview_data, before)

    def test_legacy_svg_has_original_full_bounds_without_marking_symbol_svgs(self):
        markup = MapMarkup(render_to_string("home/test_map_svg.html"))
        self.assertEqual(len(markup.maps), 1)
        self.assertEqual(markup.maps[0]["data-map-full-viewbox"], "0 0 760 460")

    def test_new_and_legacy_maps_can_decode_fallback_svg_without_changing_region_coordinates(self):
        # Fallback SVG is also parsed as XML by the data layer. An HTML-only
        # boolean attribute can render normally while breaking every new map.
        expected = {
            "northland": [(78, 78), (324, 66), (357, 174), (302, 244), (120, 234), (70, 154)],
            "heartland": [(120, 234), (302, 244), (357, 174), (480, 252), (410, 378), (182, 374), (108, 302)],
            "southland": [(357, 174), (324, 66), (558, 90), (624, 210), (480, 252)],
            "easternsea": [(558, 90), (696, 72), (720, 324), (626, 350), (624, 210)],
        }
        for board in (MapTemplate(name="New user map"), MapTemplate(
                id="38c5ef91-00fb-4e7f-88ec-ff41b4d92655", name="Legacy user map")):
            before = deepcopy((board.id, board.name, board.map_data, board.geometry_data))
            for language in ("nb", "en-gb"):
                with self.subTest(name=board.name, language=language), translation.override(language):
                    topology = render_geometry(board)
                    self.assertEqual((topology["width"], topology["height"]), (760, 460))
                    shapes = topology_shapes(topology)
                    self.assertEqual(set(shapes), set(expected))
                    for region_id, coordinates in expected.items():
                        self.assertTrue(shapes[region_id].equals_exact(Polygon(coordinates), tolerance=0))
            self.assertEqual((board.id, board.name, board.map_data, board.geometry_data), before)


@override_settings(DEBUG=True)
class MapEditorZoomTests(TestCase):
    def setUp(self):
        self.user = login_local_editor(self)
        self.preview = two_holes()
        self.board = MapTemplate.objects.create(
            owner=self.user, name="User map name stays unchanged",
            map_data=deepcopy(self.preview["map_data"]),
            geometry_data=deepcopy(self.preview["geometry_data"]),
        )
        self.draft = GeometryRepairDraft.objects.create(
            map_template=self.board,
            base_fingerprint=fingerprint(self.board),
            preview_data={"initial": self.preview, "current": deepcopy(self.preview), "operations": []},
        )
        complete = assign_candidates(self.preview, ["one", "two"], surrounding=True)
        setup_board = MapTemplate.objects.create(
            owner=self.user, name=self.board.name,
            map_data=complete["map_data"], geometry_data=complete["geometry_data"],
        )
        self.setup = StartSetup.objects.create(
            owner=self.user, map_template=setup_board, name="User setup stays unchanged",
            setup_data=empty_setup(), **snapshot_map(setup_board),
        )
        self.kwargs = {"map_id": self.board.id, "draft_id": self.draft.id}

    def assert_zoom_map(self, html, svg_id):
        markup = MapMarkup(html)
        svg = next(svg for svg in markup.maps if svg.get("id") == svg_id)
        self.assertEqual(svg["viewbox"], "0 0 100 80")
        self.assertEqual(svg["data-map-full-viewbox"], "0 0 100 80")
        self.assertEqual(sum(path.endswith("home/map-zoom.js") for path in markup.scripts), 1)
        self.assertEqual(sum(path.endswith("home/map-zoom.css") for path in markup.styles), 1)

    def test_editor_geometry_and_setup_load_controls_once_without_changing_saved_work(self):
        before = deepcopy((self.board.map_data, self.board.geometry_data,
                           self.setup.setup_data, self.setup.map_geometry, self.draft.preview_data))
        pages = (("map_editor", {"map_id": self.board.id}, "test-map-svg"),
                 ("geometry_review", self.kwargs, "geometry-preview-svg"),
                 ("setup_editor", {"setup_id": self.setup.id}, "setup-map"))
        for language in ("nb", "en-gb"):
            self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
            for name, kwargs, svg_id in pages:
                with self.subTest(language=language, page=name):
                    response = self.client.get(reverse(name, kwargs=kwargs))
                    self.assertEqual(response.status_code, 200)
                    self.assert_zoom_map(response.content.decode(), svg_id)
                    self.assertContains(response, self.board.name)
        self.board.refresh_from_db()
        self.setup.refresh_from_db()
        self.draft.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data,
                          self.setup.setup_data, self.setup.map_geometry, self.draft.preview_data), before)

    def test_updated_geometry_copy_keeps_full_map_bounds_and_does_not_save_the_board(self):
        before = deepcopy((self.board.map_data, self.board.geometry_data))
        response = self.client.post(reverse("geometry_update", kwargs=self.kwargs), {
            "draft_revision": 0, "action": "assign_surrounded", "candidate_ids": ["one"],
            "selection_mode": "candidates", "multi_select": "true",
            "selected_candidate_ids": ["one", "two"], "confirm_metadata": "on",
        }, HTTP_ACCEPT="application/json")
        self.assertEqual(response.status_code, 200)
        self.assert_zoom_map(response.json()["html"], "geometry-preview-svg")
        self.board.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data), before)
        self.draft.refresh_from_db()
        self.assertEqual(self.draft.preview_data["selection"]["candidate_ids"], ["two"])
