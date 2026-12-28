"""Saved versions and saving by itself in the map workshop on the PC (16 December 2026).

The versions live in a temporary folder here, never in the PC program's real
data folder. The name table's notes are checked in Edge
(scripts/check_desktop_round2_20261216.py).
"""
import json
from pathlib import Path
import shutil
import tempfile
from unittest import mock

import cv2
import numpy as np
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import reverse

from . import desktop_versions as versions
from .image_import import build_topology
from .models import GeometryRepairDraft, MapImportDraft, MapTemplate
from .testing_helpers import NorwegianClient, NorwegianTestCase, login_local_editor, classic_board

EUROPE = classic_board("workshop_map.json")


def europe(owner, name="Europa"):
    return MapTemplate.objects.create(owner=owner, name=name, map_data=json.loads(json.dumps(EUROPE["map_data"])),
                                      geometry_data=EUROPE["geometry_data"], editor_state=dict(EUROPE["editor_state"]))


class TemporaryVersions:
    """Desktop mode with a temporary versions folder and media folder."""

    def use_temporary_versions(self):
        folder = tempfile.mkdtemp(prefix="envoyatlas-versions-")
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        self.folder = Path(folder)
        media = tempfile.mkdtemp(prefix="envoyatlas-versions-media-")
        self.addCleanup(shutil.rmtree, media, ignore_errors=True)
        override = override_settings(DESKTOP_WORKSHOP=True, DESKTOP_VERSIONS_DIR=str(self.folder / "versjoner"), MEDIA_ROOT=media)
        override.enable()
        self.addCleanup(override.disable)

    def files(self, board):
        target = self.folder / "versjoner" / str(board.pk)
        return sorted(path.name for path in target.iterdir()) if target.exists() else []


class VersionStoreTests(TemporaryVersions, NorwegianTestCase):
    def setUp(self):
        self.use_temporary_versions()
        self.board = europe(get_user_model().objects.create_user("kartmaker"))

    def test_a_version_is_written_listed_and_read_back(self):
        version_id = versions.remember(self.board, "manual", label="  Før øyene  ")
        self.assertRegex(version_id, r"^\d{8}T\d{12}Z-v\d+-manual$")
        self.assertEqual(self.files(self.board), [version_id + ".json.gz", version_id + ".meta.json"])
        [item] = versions.listing(self.board.pk)
        self.assertEqual((item["id"], item["kind"], item["label"], item["name"]), (version_id, "manual", "Før øyene", "Europa"))
        self.assertEqual(item["regions"], len(self.board.map_data["regions"]))
        content = versions.load(self.board.pk, version_id)
        self.assertEqual(content["map_data"], self.board.map_data)
        self.assertEqual(content["geometry_data"], self.board.geometry_data)
        self.assertEqual(content["editor_state"], self.board.editor_state)

    def test_the_same_map_is_not_kept_twice_and_automatic_versions_wait(self):
        self.assertIsNotNone(versions.remember(self.board, "first"))
        self.assertIsNone(versions.remember(self.board, "first"), "«first» is only for a map without versions")
        self.board.map_data["regions"][0]["name"] = "Endret"
        self.assertIsNone(versions.remember(self.board, "auto"), "an automatic version waits five minutes")
        with mock.patch.object(versions, "AUTO_INTERVAL_SECONDS", 0):
            self.assertIsNotNone(versions.remember(self.board, "auto"))
            self.assertIsNone(versions.remember(self.board, "auto"), "the same map again")
            self.assertIsNone(versions.remember(self.board, "before_edit"), "the same map again")
        self.assertIsNotNone(versions.remember(self.board, "manual"), "the user's own version is always kept")
        self.assertEqual([item["kind"] for item in versions.listing(self.board.pk)], ["manual", "auto", "first"])

    def test_old_automatic_versions_go_but_the_users_own_stay(self):
        with mock.patch.object(versions, "KEEP_AUTOMATIC", 2), mock.patch.object(versions, "KEEP_BEFORE", 1), \
                mock.patch.object(versions, "AUTO_INTERVAL_SECONDS", 0):
            own = versions.remember(self.board, "manual", label="Mitt")
            for number in range(4):
                self.board.map_data["regions"][0]["name"] = f"Navn {number}"
                versions.remember(self.board, "auto")
                self.board.map_data["regions"][1]["name"] = f"Annet {number}"
                versions.remember(self.board, "before_edit")
        listed = versions.listing(self.board.pk)
        self.assertEqual(sorted(item["kind"] for item in listed), ["auto", "auto", "before_edit", "manual"])
        self.assertIn(own, [item["id"] for item in listed])
        self.assertEqual(len(self.files(self.board)), 8)

    def test_unknown_foreign_and_broken_versions_are_refused(self):
        version_id = versions.remember(self.board, "manual")
        for bad in ("../../config/local_settings", "x", version_id + "/..", "", None):
            with self.assertRaises(versions.VersionError):
                versions.load(self.board.pk, bad)
        other = europe(self.board.owner, name="Annet")
        with self.assertRaises(versions.VersionError):
            versions.load(other.pk, version_id)
        # A file copied into another map's folder still belongs to its own map.
        target = self.folder / "versjoner" / str(other.pk)
        target.mkdir(parents=True)
        for suffix in (versions.DATA, versions.META):
            shutil.copy(self.folder / "versjoner" / str(self.board.pk) / (version_id + suffix), target)
        with self.assertRaises(versions.VersionError):
            versions.load(other.pk, version_id)
        (self.folder / "versjoner" / str(self.board.pk) / (version_id + versions.DATA)).write_bytes(b"not a gzip file")
        with self.assertRaises(versions.VersionError):
            versions.load(self.board.pk, version_id)

    def test_the_website_keeps_no_versions(self):
        with override_settings(DESKTOP_WORKSHOP=False):
            self.assertFalse(versions.enabled())
            self.assertIsNone(versions.remember(self.board, "manual"))
        with override_settings(DESKTOP_VERSIONS_DIR=""):
            self.assertIsNone(versions.remember(self.board, "manual"))
        self.assertFalse((self.folder / "versjoner").exists())


class VersionPageTests(TemporaryVersions, NorwegianTestCase):
    def setUp(self):
        self.use_temporary_versions()
        self.owner = get_user_model().objects.create_user("kartmaker")
        self.board = europe(self.owner)
        self.region = self.board.map_data["regions"][0]["id"]
        self.client = NorwegianClient()
        self.client.force_login(self.owner)

    def save(self, changes, step=4, revision=None):
        self.board.refresh_from_db()
        return self.client.post(reverse("wizard_save", args=[self.board.pk]), json.dumps({
            "step": step, "revision": self.board.map_data.get("version", 1) if revision is None else revision, "changes": changes}),
            content_type="application/json")

    def name(self, data=None):
        data = data if data is not None else self.board.map_data
        return next(region["name"] for region in data["regions"] if region["id"] == self.region)

    def test_saving_keeps_the_map_before_its_first_change_and_then_every_five_minutes(self):
        before = self.name()
        self.assertEqual(self.save([{"id": self.region, "name": "Nytt navn"}]).status_code, 200)
        [first] = versions.listing(self.board.pk)
        self.assertEqual(first["kind"], "first")
        self.assertEqual(self.name(versions.load(self.board.pk, first["id"])["map_data"]), before)
        self.assertEqual(self.save([{"id": self.region, "name": "Enda nyere"}]).status_code, 200)
        self.assertEqual(len(versions.listing(self.board.pk)), 1, "no new version within five minutes")
        with mock.patch.object(versions, "AUTO_INTERVAL_SECONDS", 0):
            self.assertEqual(self.save([{"id": self.region, "name": "Tredje"}]).status_code, 200)
            newest = versions.listing(self.board.pk)[0]
            self.assertEqual(newest["kind"], "auto")
            self.assertEqual(self.name(versions.load(self.board.pk, newest["id"])["map_data"]), "Tredje")
            count = len(versions.listing(self.board.pk))
            self.assertEqual(self.save([]).status_code, 200)
            self.assertEqual(len(versions.listing(self.board.pk)), count, "a save without changes keeps no version")

    def test_a_full_disk_never_stops_an_ordinary_save(self):
        with mock.patch.object(versions, "_write", side_effect=OSError("disk full")), \
                self.assertLogs("home.desktop_versions", level="ERROR"):
            response = self.save([{"id": self.region, "name": "Lagret likevel"}])
        self.assertEqual(response.status_code, 200)
        self.board.refresh_from_db()
        self.assertEqual(self.name(), "Lagret likevel")

    def test_the_page_lists_versions_and_keeps_one_with_a_name(self):
        response = self.client.post(reverse("map_version_create", args=[self.board.pk]), {"label": "Før øyene"}, follow=True)
        self.assertContains(response, "Kartet er lagret som versjonen «Før øyene».")
        self.assertContains(response, "Lagret av deg: «Før øyene»")
        self.assertContains(response, 'data-version-kind="manual"')
        self.assertContains(response, "Tidligere versjoner av Europa")
        self.assertContains(response, "Slik kartet er nå.")
        self.assertContains(response, "nå nettopp")
        self.assertNotContains(response, 'type="submit">Gjenopprett<', msg_prefix="the version that is the map now has nothing to restore")
        self.assertEqual(self.save([{"id": self.region, "name": "Endret etterpå"}]).status_code, 200)
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        page = self.client.get(reverse("map_versions", args=[self.board.pk]), HTTP_ACCEPT_LANGUAGE="en-gb").content.decode()
        self.assertIn("Earlier versions of Europa", page)
        self.assertIn("Saved by you: ‘Før øyene’", page)
        self.assertIn('type="submit">Restore<', page)
        self.assertNotIn("The map as it is now.", page)

    def test_restoring_brings_the_old_map_back_and_keeps_the_current_one(self):
        old = json.loads(json.dumps(self.board.map_data))
        version_id = versions.remember(self.board, "manual", label="Start")
        self.assertEqual(self.save([{"id": self.region, "name": "Ødelagt"}]).status_code, 200)
        self.board.refresh_from_db()
        self.board.editor_state["party_draft"] = "00000000-0000-0000-0000-000000000000"
        self.board.save(update_fields=["editor_state"])
        revision = self.board.map_data["version"]
        response = self.client.post(reverse("map_version_restore", args=[self.board.pk, version_id]))
        self.assertRedirects(response, reverse("map_editor", args=[self.board.pk]), fetch_redirect_response=False)
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data["regions"], old["regions"])
        self.assertEqual(self.board.map_data["version"], revision + 1, "the revision always goes up")
        self.assertEqual(self.board.map_data["id"], str(self.board.pk))
        self.assertEqual(self.board.name, "Europa")
        self.assertEqual(self.board.editor_state["party_draft"], "00000000-0000-0000-0000-000000000000")
        kept = versions.listing(self.board.pk)[0]
        self.assertEqual(kept["kind"], "before_restore")
        self.assertEqual(self.name(versions.load(self.board.pk, kept["id"])["map_data"]), "Ødelagt")
        self.assertEqual(self.save([{"id": self.region, "name": "Fra en gammel fane"}], revision=revision).status_code, 409,
                         "an editor still open on the old map cannot overwrite the restored one")
        page = self.client.get(reverse("map_editor", args=[self.board.pk])).content.decode()
        self.assertIn("Kartet er satt tilbake til versjonen fra", page)

    def test_a_missing_version_or_a_full_disk_changes_nothing(self):
        version_id = versions.remember(self.board, "manual")
        self.assertEqual(self.save([{"id": self.region, "name": "Beholdes"}]).status_code, 200)
        self.board.refresh_from_db()
        revision = self.board.map_data["version"]
        response = self.client.post(reverse("map_version_restore", args=[self.board.pk, "20261216T000000000000Z-v1-manual"]), follow=True)
        self.assertContains(response, "Denne versjonen finnes ikke lenger eller kan ikke leses. Kartet er ikke endret.")
        with mock.patch.object(versions, "_write", side_effect=OSError("disk full")):
            response = self.client.post(reverse("map_version_restore", args=[self.board.pk, version_id]), follow=True)
        self.assertContains(response, "kunne ikke tas vare på først, så det er ikke endret")
        self.board.refresh_from_db()
        self.assertEqual((self.name(), self.board.map_data["version"]), ("Beholdes", revision))

    def test_only_the_owner_and_only_on_the_pc(self):
        stranger = NorwegianClient()
        stranger.force_login(get_user_model().objects.create_user("fremmed"))
        version_id = versions.remember(self.board, "manual")
        self.assertEqual(stranger.get(reverse("map_versions", args=[self.board.pk])).status_code, 403)
        self.assertEqual(stranger.post(reverse("map_version_restore", args=[self.board.pk, version_id])).status_code, 403)
        self.assertEqual(self.client.get(reverse("map_version_restore", args=[self.board.pk, version_id])).status_code, 405)
        with override_settings(DESKTOP_WORKSHOP=False):
            self.assertEqual(self.client.get(reverse("map_versions", args=[self.board.pk])).status_code, 404)
            self.assertEqual(self.client.post(reverse("map_version_create", args=[self.board.pk])).status_code, 404)
            self.assertEqual(self.client.post(reverse("map_version_restore", args=[self.board.pk, version_id])).status_code, 404)
            page = self.client.get(reverse("map_editor", args=[self.board.pk])).content.decode()
            self.assertNotIn('id="map-versions-link"', page)
            self.assertNotIn("data-autosave-seconds", page)

    def test_the_editor_saves_by_itself_on_the_pc(self):
        page = self.client.get(reverse("map_editor", args=[self.board.pk])).content.decode()
        self.assertIn('id="map-versions-link"', page)
        self.assertIn('data-autosave-seconds="20"', page)
        self.assertIn("På PC-en lagres de også av seg selv.", page)
        self.assertIn('id="names-table-spellcheck"', page)
        with override_settings(DESKTOP_AUTOSAVE_SECONDS=0):
            self.assertNotIn("data-autosave-seconds", self.client.get(reverse("map_editor", args=[self.board.pk])).content.decode())


# The same DEBUG-only ownerless local workshop as test_geometry_views.
@override_settings(DEBUG=True)
class EditAndImportVersionTests(TemporaryVersions, NorwegianTestCase):
    def setUp(self):
        self.use_temporary_versions()
        login_local_editor(self)
        main = [[10, 10], [70, 10], [70, 70], [10, 70]]
        lake = [[25, 25], [45, 25], [45, 45], [25, 45]]
        small = [[95, 10], [115, 10], [115, 30], [95, 30]]
        outline = [[0, 0], [140, 0], [140, 90], [0, 90]]
        geometry = build_topology(140, 90, [
            {"id": "islands", "polygons": [[main, lake], [small]], "center": [35, 35], "area_pixels": 3600},
            {"id": "sea", "polygons": [[outline, main, small], [lake]], "center": [80, 75], "area_pixels": 9000},
        ])
        self.map = MapTemplate.objects.create(name="Versjonsprøve", map_data={
            "schema_version": 1, "id": "version-test", "version": 1,
            "regions": [{"id": "islands", "name": "Øyene", "terrain": "land", "supply_center": True},
                        {"id": "sea", "name": "Havet", "terrain": "sea", "supply_center": False}], "connections": [],
        }, geometry_data=geometry)
        image = np.full((90, 140), 255, dtype=np.uint8)
        for ring in (main, lake, small):
            cv2.polylines(image, [np.asarray(ring, dtype=np.int32)], True, 0, 3)
        self.map.source_image.save("islands.png", ContentFile(cv2.imencode(".png", image)[1].tobytes()))

    def test_a_region_edit_keeps_the_map_before_it(self):
        response = self.client.post(reverse("geometry_preview", kwargs={"map_id": self.map.id}),
                                    {"line_threshold": "90", "smoothing": ".5", "minimum_area": "100"})
        self.assertEqual(response.status_code, 302)
        draft = GeometryRepairDraft.objects.get(map_template=self.map)
        before = json.loads(json.dumps(self.map.map_data))
        accepted = self.client.post(reverse("geometry_accept", kwargs={"map_id": self.map.id, "draft_id": draft.id}), {"confirm_changes": "on"})
        self.assertEqual(accepted.status_code, 302)
        [kept] = versions.listing(self.map.pk)
        self.assertEqual((kept["kind"], kept["version"]), ("before_edit", 1))
        self.assertEqual(versions.load(self.map.pk, kept["id"])["map_data"], before)

    def test_an_image_import_keeps_the_old_map_and_its_image(self):
        old_image = self.map.source_image.name
        picture = np.full((120, 160), 255, dtype=np.uint8)
        cv2.line(picture, (80, 0), (80, 119), 0, 2)
        response = self.client.post(reverse("image_import_preview", kwargs={"map_id": self.map.id}), {
            "image": SimpleUploadedFile("ny.png", cv2.imencode(".png", picture)[1].tobytes(), content_type="image/png"),
            "line_threshold": "90", "minimum_area": "15", "detail_tolerance": "0", "border_limit": "16"})
        self.assertEqual(response.status_code, 302, response.content[:300])
        draft = MapImportDraft.objects.get(map_template=self.map)
        accepted = self.client.post(reverse("accept_image_import", kwargs={"map_id": self.map.id, "draft_id": draft.id}), {"confirm_replace": "on"})
        self.assertEqual(accepted.status_code, 302, accepted.content[:300])
        self.map.refresh_from_db()
        self.assertNotEqual(self.map.source_image.name, old_image)
        [kept] = versions.listing(self.map.pk)
        self.assertEqual(kept["kind"], "before_import")
        self.assertEqual([region["name"] for region in versions.load(self.map.pk, kept["id"])["map_data"]["regions"]], ["Øyene", "Havet"])
        self.assertTrue(self.map.source_image.storage.exists(old_image), "the PC keeps the old helper image")
        restored = self.client.post(reverse("map_version_restore", args=[self.map.pk, kept["id"]]))
        self.assertEqual(restored.status_code, 302)
        self.map.refresh_from_db()
        self.assertEqual([region["name"] for region in self.map.map_data["regions"]], ["Øyene", "Havet"])
        self.assertEqual(self.map.source_image.name, old_image, "the restored version gets its own helper image back")
