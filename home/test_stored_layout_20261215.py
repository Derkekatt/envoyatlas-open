"""Stored map pictures, and huge maps drawn by the map worker (15 December 2026)."""
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, override_settings
from django.urls import reverse
from django.utils import timezone, translation

from .models import Party, StoredMapLayout
from .party_service import join_party, open_registration, start_party
from .party_views import TERRAIN_FILLS, map_preview, region_colours
from .play_screen import map_fingerprint
from .stored_layout import (LayoutPending, clear_memory, compute_layout, defer_heavy, layout_fingerprint, layout_modules,
                            layout_version, queue_layout, static_layout, unpack)
from .stored_layout_queue import (MAX_ATTEMPTS, claim_layout, draw_claimed_layout, finish_layout_attempt,
                                  queue_active_layouts, tidy_layouts)
from .test_coast_names import coast_board
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianTestCase as TestCase


def old_map_preview(board, geometry, setup_data=None, *, game_view=False):
    """party_views.map_preview as it was before the stored layout (origin/main, 15 December 2026)."""
    from .map_symbols import geometry_analysis, svg_region_context, symbol_context, unique_border_path
    from .coast_names import coast_display_context
    from .map_display_layout import display_anchor_context, display_positions
    analysis = geometry_analysis(geometry)
    symbols = symbol_context(geometry, board.get("regions", []), analysis=analysis)
    data = setup_data or {}
    colors = {nation["id"]: nation["color"] for nation in data.get("nations", [])}
    units = {unit["region"].split("/")[0]: unit for unit in data.get("units", [])}
    territories, homes = data.get("territories", {}), data.get("homes", {})
    colours = region_colours(board.get("regions", []), data, game_view=game_view)
    coasts = coast_display_context(board, geometry)
    anchors = display_anchor_context(board, geometry, analysis=analysis, coast_display=coasts)
    sizes, layout = display_positions(board.get("regions", []), analysis, symbols, anchors,
                                      width=geometry.get("width"), height=geometry.get("height"))
    regions = svg_region_context(geometry, board.get("regions", []), analysis=analysis,
                                 obstacles={region_id: item["obstacles"] for region_id, item in layout.items()})
    for region in regions:
        region.update(symbols.get(region["id"], {}))
        placed = layout.get(region["id"], {}).get("sc")
        if placed:
            region["sc_x"], region["sc_y"] = placed
        unit = units.get(region["id"])
        region.update(colours.get(region["id"], {"fill": TERRAIN_FILLS.get(region["terrain"], "#ccc"), "sc_color": "#fff"}))
        region["coast_labels"] = [{"code": code, **item} for code, item in coasts.get(region["id"], {}).items()]
        anchor = anchors.get(unit["region"] if unit else region["id"], {})
        region["unit_x"] = anchor.get("fleet_x", anchor.get("x")) if unit and unit["type"] == "Fleet" and "/" not in unit["region"] else anchor.get("x")
        region["unit_y"] = anchor.get("fleet_y", anchor.get("y")) if unit and unit["type"] == "Fleet" and "/" not in unit["region"] else anchor.get("y")
        region["unit_label"] = "H" if unit and unit["type"] == "Army" else "F" if unit else ""
        region["unit_color"] = colors.get(unit["nation"], "#333") if unit else "#333"
        region["sc_color"] = colors.get(data.get("supply_centers", {}).get(region["id"]), "#fff")
        if not game_view:
            region["nation"] = (territories.get(region["id"]) or homes.get(region["id"])
                                or (unit["nation"] if unit else "") or "")
    return {"regions": regions, "width": geometry["width"], "height": geometry["height"],
            "border_path": unique_border_path(geometry, analysis=analysis), "symbol_sizes": sizes}


def as_json(value):
    return json.loads(json.dumps(value, ensure_ascii=False))


class StoredLayoutTests(TestCase):
    def setUp(self):
        clear_memory()
        self.addCleanup(clear_memory)
        self.owner = get_user_model().objects.create_user("stored-layout-owner")
        self.source, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.board, self.geometry = self.setup.map_rules, self.setup.map_geometry

    def test_pictures_are_identical_to_the_old_computation(self):
        coasts, coast_geometry, _ = coast_board()
        coast_data = {"nations": [{"id": "red", "name": "Red", "color": "#ab342d"}],
                      "territories": {"port": "red"}, "supply_centers": {"port": "red"},
                      "units": [{"region": "port/south", "type": "Fleet", "nation": "red"}]}
        for board, geometry, data in ((self.board, self.geometry, self.setup.setup_data), (coasts, coast_geometry, coast_data)):
            for language in ("nb", "en-gb"):
                for game_view in (False, True):
                    with self.subTest(language=language, game_view=game_view), translation.override(language):
                        expected = as_json(old_map_preview(board, geometry, data, game_view=game_view))
                        clear_memory()
                        self.assertEqual(map_preview(board, geometry, data, game_view=game_view), expected)
                        clear_memory()
                        # Now read from the database.
                        self.assertEqual(map_preview(board, geometry, data, game_view=game_view), expected)

    def test_a_layout_is_computed_once_per_language_and_then_read(self):
        with patch("home.stored_layout.compute_layout", wraps=compute_layout) as computed:
            first = static_layout(self.board, self.geometry)
            clear_memory()
            second = static_layout(self.board, self.geometry)
            third = static_layout(self.board, self.geometry)
        self.assertEqual(computed.call_count, 1)
        self.assertEqual(first, second)
        self.assertEqual(second, third)
        third["regions"].clear()
        self.assertTrue(static_layout(self.board, self.geometry)["regions"], "every caller gets its own copy")
        row = StoredMapLayout.objects.get()
        self.assertEqual((row.state, row.heavy, row.language, row.fingerprint),
                         (StoredMapLayout.READY, False, "nb", layout_fingerprint(self.board, self.geometry)))
        self.assertEqual(bytes(row.source), b"")
        with translation.override("en-gb"):
            static_layout(self.board, self.geometry)
        self.assertEqual(set(StoredMapLayout.objects.values_list("language", flat=True)), {"nb", "en-gb"})

    def test_the_key_does_not_depend_on_the_order_of_json_keys(self):
        # PostgreSQL returns JSON keys in its own order: a party just created in
        # memory and the same party read again must share one stored picture.
        def turned(value):
            if isinstance(value, dict):
                return {key: turned(value[key]) for key in reversed(list(value))}
            if isinstance(value, list):
                return [turned(item) for item in value]
            return value
        board, geometry = turned(self.board), turned(self.geometry)
        self.assertNotEqual(json.dumps([board, geometry]), json.dumps([self.board, self.geometry]))
        self.assertEqual(layout_fingerprint(board, geometry), layout_fingerprint(self.board, self.geometry))
        with patch("home.stored_layout.compute_layout", wraps=compute_layout) as computed:
            static_layout(self.board, self.geometry)
            clear_memory()
            static_layout(board, geometry)
        self.assertEqual(computed.call_count, 1)
        # ...while other content gets another key.
        changed = json.loads(json.dumps(self.board))
        changed["regions"][0]["name"] = "Et annet navn"
        self.assertNotEqual(layout_fingerprint(changed, self.geometry), layout_fingerprint(self.board, self.geometry))
        # Number and text keys in one object cannot be sorted, but give the key
        # the database would give: as JSON they are all text.
        self.assertEqual(layout_fingerprint({1: "a", "b": 2}, {}), layout_fingerprint({"1": "a", "b": 2}, {}))

    def test_the_version_follows_the_layout_code_and_its_texts(self):
        modules = layout_modules()
        for name in ("stored_layout", "map_symbols", "coast_names", "connections", "map_display_layout", "map_layout",
                     "heavy_maps", "map_thumbnails"):
            self.assertIn(name, modules)
        # Pages, models and the worker do not change a picture; a new release
        # with other code there keeps the stored pictures.
        for name in ("models", "party_views", "party_catalog", "play_screen", "stored_layout_queue", "spectator_service", "views"):
            self.assertNotIn(name, modules)
        self.assertNotEqual(layout_version("nb"), layout_version("en-gb"))

    def test_a_huge_map_in_a_web_request_waits_for_the_map_worker(self):
        token = defer_heavy.set(True)
        try:
            with patch("home.heavy_maps.is_heavy", return_value=True), \
                    patch("home.stored_layout.compute_layout", side_effect=AssertionError("computed in a web request")):
                for _ in range(2):
                    with self.assertRaises(LayoutPending) as caught:
                        static_layout(self.board, self.geometry)
                    self.assertEqual((caught.exception.state, caught.exception.language), (StoredMapLayout.PENDING, "nb"))
        finally:
            defer_heavy.reset(token)
        row = StoredMapLayout.objects.get()
        self.assertEqual((row.state, row.heavy), (StoredMapLayout.PENDING, True))
        self.assertEqual(unpack(bytes(row.source)), as_json([self.board, self.geometry]))
        # Scripts, workers and Discord jobs are not web requests: they compute it.
        with patch("home.heavy_maps.is_heavy", return_value=True):
            static_layout(self.board, self.geometry)
        row.refresh_from_db()
        self.assertEqual(row.state, StoredMapLayout.READY)
        self.assertEqual(bytes(row.source), b"")

    def test_the_map_worker_draws_every_language(self):
        fingerprint = layout_fingerprint(self.board, self.geometry)
        self.assertTrue(queue_layout(fingerprint, "nb", layout_version("nb"), self.board, self.geometry))
        self.assertFalse(queue_layout(fingerprint, "nb", layout_version("nb"), self.board, self.geometry))
        pk = claim_layout()
        self.assertEqual(StoredMapLayout.objects.filter(pk=pk).values_list("state", "attempts").get(), (StoredMapLayout.RUNNING, 1))
        self.assertIsNone(claim_layout())
        draw_claimed_layout(pk)
        finish_layout_attempt(pk)
        rows = {row.language: row for row in StoredMapLayout.objects.all()}
        self.assertEqual(set(rows), {"nb", "en-gb"})
        for language, row in rows.items():
            self.assertEqual(row.state, StoredMapLayout.READY)
            with translation.override(language):
                self.assertEqual(unpack(bytes(row.data)), as_json(compute_layout(self.board, self.geometry)))

    def test_a_picture_asked_for_by_another_release_is_dropped(self):
        fingerprint = layout_fingerprint(self.board, self.geometry)
        queue_layout(fingerprint, "nb", "0" * 32, self.board, self.geometry)
        draw_claimed_layout(claim_layout())
        self.assertFalse(StoredMapLayout.objects.exists())

    def test_failed_attempts_are_retried_then_paused(self):
        fingerprint = layout_fingerprint(self.board, self.geometry)
        queue_layout(fingerprint, "nb", layout_version("nb"), self.board, self.geometry)
        for attempt in range(1, MAX_ATTEMPTS + 1):
            pk = claim_layout()
            self.assertIsNotNone(pk)
            finish_layout_attempt(pk, "timeout")
            expected = StoredMapLayout.FAILED if attempt == MAX_ATTEMPTS else StoredMapLayout.PENDING
            self.assertEqual(StoredMapLayout.objects.get(pk=pk).state, expected)
        self.assertIsNone(claim_layout())
        self.assertEqual(StoredMapLayout.objects.get().error, "timeout")
        # After a few hours it is tried again from the start.
        StoredMapLayout.objects.update(updated_at=timezone.now() - timedelta(hours=7))
        tidy_layouts(force=True)
        self.assertEqual(StoredMapLayout.objects.values_list("state", "attempts").get(), (StoredMapLayout.PENDING, 0))

    def test_tidy_forgets_old_and_unused_pictures_and_restarts_interrupted_ones(self):
        fingerprint = layout_fingerprint(self.board, self.geometry)
        version = layout_version("nb")
        now = timezone.now()
        def row(language, row_version, state, **values):
            return StoredMapLayout.objects.create(fingerprint=fingerprint, language=language, version=row_version, state=state, **values)
        current = row("nb", version, StoredMapLayout.READY, data=b"x")
        old_code = row("nb", "1" * 32, StoredMapLayout.READY, data=b"x")
        unused = row("en-gb", layout_version("en-gb"), StoredMapLayout.READY, data=b"x")
        interrupted = StoredMapLayout.objects.create(fingerprint="f" * 32, language="nb", version=version,
                                                     state=StoredMapLayout.RUNNING, attempts=1, source=b"x")
        StoredMapLayout.objects.filter(pk=unused.pk).update(used_at=now - timedelta(days=60))
        StoredMapLayout.objects.filter(pk=interrupted.pk).update(updated_at=now - timedelta(hours=2))
        tidy_layouts(force=True)
        self.assertEqual(set(StoredMapLayout.objects.values_list("pk", flat=True)), {current.pk, interrupted.pk})
        self.assertEqual(StoredMapLayout.objects.get(pk=interrupted.pk).state, StoredMapLayout.PENDING)
        self.assertNotEqual(old_code.version, version)

    def test_worker_start_queues_the_huge_maps_of_current_parties(self):
        party = open_registration(fixture_draft(self.owner, self.source, self.setup).pk, self.owner)
        with patch("home.heavy_maps.is_heavy", return_value=True):
            self.assertEqual(queue_active_layouts(), 1)
            self.assertEqual(queue_active_layouts(), 0)
        row = StoredMapLayout.objects.get()
        self.assertEqual((row.fingerprint, row.state), (map_fingerprint(party), StoredMapLayout.PENDING))
        Party.objects.filter(pk=party.pk).update(status="cancelled")
        StoredMapLayout.objects.all().delete()
        with patch("home.heavy_maps.is_heavy", return_value=True):
            self.assertEqual(queue_active_layouts(), 0)
        # Ordinary maps are drawn when first shown, not queued.
        Party.objects.filter(pk=party.pk).update(status="waiting")
        self.assertEqual(queue_active_layouts(), 0)


@override_settings(MAP_LAYOUT_BACKGROUND=True)
class HugeMapPageTests(TestCase):
    """Pages with a huge map the map worker has not drawn yet."""

    def setUp(self):
        clear_memory()
        self.addCleanup(clear_memory)
        users = get_user_model()
        self.owner = users.objects.create_user("huge-map-owner")
        self.player = users.objects.create_user("huge-map-player")
        self.source, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.party = open_registration(fixture_draft(self.owner, self.source, self.setup).pk, self.owner)
        self.client.force_login(self.owner)
        heavy = patch("home.heavy_maps.is_heavy", return_value=True)
        heavy.start()
        self.addCleanup(heavy.stop)

    def no_computing(self):
        return patch("home.stored_layout.compute_layout", side_effect=AssertionError("a web request computed a huge map"))

    def draw(self):
        pk = claim_layout()
        self.assertIsNotNone(pk)
        draw_claimed_layout(pk)
        clear_memory()

    def test_lobby_shows_drawing_message_until_the_map_worker_is_done(self):
        lobby = reverse("party_lobby", kwargs={"party_id": self.party.pk})
        with self.no_computing():
            page = self.client.get(lobby)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Kartet tegnes")
        self.assertContains(page, "map-layout-pending.js")
        self.assertNotContains(page, 'class="party-map-preview"')
        status_url = reverse("map_layout_status", kwargs={"fingerprint": map_fingerprint(self.party), "language": "nb"})
        self.assertContains(page, f'data-map-layout-status="{status_url}"')
        self.assertContains(page, "data-map-layout-reload")
        self.assertEqual(self.client.get(status_url).json(), {"state": StoredMapLayout.PENDING})
        self.draw()
        self.assertEqual(self.client.get(status_url).json(), {"state": StoredMapLayout.READY})
        with self.no_computing():
            page = self.client.get(lobby)
        self.assertContains(page, 'class="party-map-preview"')
        self.assertNotContains(page, "data-map-layout-status")

    def test_english_page_says_the_same_in_english(self):
        lobby = reverse("party_lobby", kwargs={"party_id": self.party.pk})
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        with self.no_computing():
            page = self.client.get(lobby)
        self.assertContains(page, "Drawing the map")
        self.assertContains(page, reverse("map_layout_status", kwargs={"fingerprint": map_fingerprint(self.party), "language": "en-gb"}))

    def test_play_screen_map_answers_202_until_drawn(self):
        join_party(self.party.pk, self.player, nation="country0")
        join_party(self.party.pk, get_user_model().objects.create_user("huge-map-second"), nation="country1")
        party = start_party(self.party.pk, self.owner)
        self.client.force_login(self.player)
        url = reverse("play_map", kwargs={"party_id": party.pk})
        with self.no_computing():
            page = self.client.get(reverse("party_play", kwargs={"party_id": party.pk}))
            self.assertEqual(page.status_code, 200)
            response = self.client.get(url)
        self.assertEqual(response.status_code, 202)
        self.assertEqual(response["Cache-Control"], "no-store")
        self.assertTrue(response.json()["pending"])
        self.assertIn("Kartet tegnes", response.json()["error"])
        self.draw()
        with self.no_computing():
            response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        self.assertTrue(json.loads(response.content)["map"]["regions"])

    def test_other_pages_get_the_drawing_page_or_json(self):
        Party.objects.filter(pk=self.party.pk).update(public_spectators=True)
        address = reverse("spectator_data", kwargs={"party_id": self.party.pk})
        with self.no_computing():
            page = self.client.get(address, HTTP_ACCEPT="text/html")
            data = self.client.get(address)
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, "Kartet tegnes")
        self.assertEqual(page["Cache-Control"], "no-store")
        self.assertEqual(data.status_code, 202)
        self.assertTrue(data.json()["pending"])

    def test_the_page_for_watching_a_game_opens_before_its_map_is_drawn(self):
        Party.objects.filter(pk=self.party.pk).update(public_spectators=True)
        with self.no_computing():
            page = self.client.get(reverse("spectator_detail", kwargs={"party_id": self.party.pk}), HTTP_ACCEPT="text/html")
        self.assertContains(page, 'id="spectator-map"')
        self.assertContains(page, "Henter spillet")
        self.assertNotContains(page, "Kartet tegnes")

    def test_game_cards_wait_for_the_map_worker_too(self):
        def card():
            page = self.client.get(reverse("party_find"))
            return next(row for row in page.context["parties"] if row.pk == self.party.pk)
        self.client.force_login(self.player)
        with self.no_computing():
            self.assertIsNone(card().catalog_preview)
        self.draw()
        with self.no_computing():
            preview = card().catalog_preview
        self.assertTrue(preview["regions"])
        with self.no_computing():
            self.assertEqual(card().catalog_preview, preview)

    def test_a_failed_picture_says_so(self):
        lobby = reverse("party_lobby", kwargs={"party_id": self.party.pk})
        with self.no_computing():
            self.client.get(lobby)
        StoredMapLayout.objects.update(state=StoredMapLayout.FAILED)
        with self.no_computing():
            page = self.client.get(lobby)
        self.assertContains(page, "Kartet kunne ikke tegnes akkurat nå")
        self.assertContains(page, "data-map-layout-failed")

    def test_status_address_accepts_only_known_keys(self):
        fingerprint = map_fingerprint(self.party)
        self.assertEqual(self.client.get(reverse("map_layout_status", kwargs={"fingerprint": fingerprint, "language": "nb"})).json(),
                         {"state": "missing"})
        for key in ({"fingerprint": fingerprint, "language": "de"}, {"fingerprint": "x" * 32, "language": "nb"},
                    {"fingerprint": fingerprint[:-1], "language": "nb"}):
            self.assertEqual(self.client.get(reverse("map_layout_status", kwargs=key)).status_code, 404)


class LayoutWorkerProcessTests(SimpleTestCase):
    def test_real_worker_child_draws_a_queued_picture_in_a_temporary_database(self):
        script = r'''
import json, sys
from pathlib import Path
import django
django.setup()
from django.db import connections
from django.core.management import call_command
from django.test import override_settings
from django.contrib.auth import get_user_model
root = Path(sys.argv[1])
database = connections.databases["default"].copy()
database["NAME"] = str(root / "isolated.sqlite3")
connections["default"].close()
del connections["default"]
connections.databases["default"] = database
call_command("migrate", verbosity=0, interactive=False)
from home.test_parties import fixture_setup
from home.map_job_worker import worker_tick
from home.models import StoredMapLayout
from home.stored_layout import layout_fingerprint, layout_version, queue_layout
owner = get_user_model().objects.create_user("temporary-layout-owner")
board, setup = fixture_setup(owner, region_count=3, nation_count=2)
queue_layout(layout_fingerprint(setup.map_rules, setup.map_geometry), "nb", layout_version("nb"), setup.map_rules, setup.map_geometry)
with override_settings(MAP_JOB_LOCK_PATH=root/"shared.lock", MAP_WORKER_HEARTBEAT_PATH=root/"heartbeat", MAP_LAYOUT_TIMEOUT_SECONDS=60):
    worker_tick()
print(json.dumps(sorted(StoredMapLayout.objects.values_list("language", "state", "attempts"))))
'''
        with TemporaryDirectory() as folder:
            environment = os.environ.copy()
            environment.update(DJANGO_SETTINGS_MODULE="config.settings", DJANGO_SECRET_KEY="isolated-layout-test-key-" + "x" * 60,
                DJANGO_DEBUG="1", DJANGO_DATABASE_ENGINE="sqlite", DJANGO_LOCAL_ADMIN_2FA_BYPASS="0",
                DJANGO_EMAIL_BACKEND="django.core.mail.backends.dummy.EmailBackend", DJANGO_EMAIL_EXTERNAL_DELIVERY="0",
                DJANGO_EMAIL_TWO_FACTOR_ENABLED="0", DJANGO_MEDIA_ROOT=str(Path(folder) / "media"))
            result = subprocess.run([sys.executable, "-c", script, folder], cwd=settings.BASE_DIR,
                env=environment, capture_output=True, text=True, timeout=120)
        self.assertEqual(result.returncode, 0, "Isolated layout worker fixture failed (no live database was used).")
        self.assertEqual(json.loads(result.stdout.strip().splitlines()[-1]),
                         [["en-gb", StoredMapLayout.READY, 0], ["nb", StoredMapLayout.READY, 1]])
