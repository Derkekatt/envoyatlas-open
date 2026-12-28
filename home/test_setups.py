"""Reusable setups: neutral ownership, coast placement and isolated snapshots."""
from copy import deepcopy
import json
import tempfile
from unittest import skipUnless
from unittest.mock import patch
import uuid

import cv2
import numpy as np
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely.geometry import box

from .connections import recompute_connections
from .image_import import build_topology
from .map_snapshots import snapshot_map
from .models import MapImportDraft, MapTemplate, StartSetup
from .setup_service import empty_setup, export_setup, setup_counts, setup_issues, validate_setup
from .test_godip_export import GO


def board_fixture():
    return {"schema_version": 1, "id": "3a0dfd11-8244-42d0-bab7-e9ab605ab0cf", "version": 3,
            "regions": [{"id": "a", "name": "Vestland", "terrain": "coast", "supply_center": True,
                         "coasts": ["north", "south"]},
                        {"id": "b", "name": "Innland", "terrain": "land", "supply_center": True},
                        {"id": "sea", "name": "Havet", "terrain": "sea", "supply_center": False}],
            "connections": []}


def small_setup():
    return {"schema_version": 1,
            "nations": [{"id": "red", "name": "Rød", "color": "#b84a48"},
                        {"id": "blue", "name": "Blå", "color": "#4675ab"}],
            "territories": {"a": "blue"}, "supply_centers": {"a": "red", "b": "blue"},
            "homes": {"a": "blue", "b": "red"},
            "units": [{"region": "a/north", "nation": "red", "type": "Fleet"},
                      {"region": "b", "nation": "blue", "type": "Army"}]}


class SetupValidationTests(SimpleTestCase):
    def test_ownership_home_and_unit_are_separate_and_input_unchanged(self):
        data, board = small_setup(), board_fixture()
        before = deepcopy(data)
        self.assertEqual(validate_setup(data, board, require_ready=True), data)
        exported = export_setup(data, board, setup_id="31ac52a7-1234-5678-abcd-012345678901")
        self.assertEqual(exported["homes"], {"red": ["b"], "blue": ["a"]})
        self.assertEqual(exported["supply_centers"], {"a": "red", "b": "blue"})
        self.assertNotIn("territories", exported)
        self.assertEqual(data, before)

    def test_neutral_sc_does_not_inherit_home_owner_in_export(self):
        data = small_setup()
        del data["supply_centers"]["a"]
        exported = export_setup(data, board_fixture(), setup_id="neutral-test", require_ready=False)
        self.assertEqual(exported["supply_centers"]["a"], "Neutral")
        self.assertEqual(exported["homes"]["blue"], ["a"])
        self.assertEqual(validate_setup(empty_setup(), board_fixture()), empty_setup())
        self.assertTrue(setup_issues(empty_setup(), board_fixture()))

    def test_army_sea_and_coast_codes_and_fleet_wrong_location_are_rejected(self):
        for unit in ({"region": "sea", "nation": "red", "type": "Army"},
                     {"region": "a/north", "nation": "red", "type": "Army"},
                     {"region": "b", "nation": "red", "type": "Fleet"},
                     {"region": "a", "nation": "red", "type": "Fleet"},
                     {"region": "a/unknown", "nation": "red", "type": "Fleet"},
                     {"region": "sea/north", "nation": "red", "type": "Fleet"}):
            data = small_setup()
            data["units"] = [unit]
            with self.subTest(unit=unit), self.assertRaises(ValueError):
                validate_setup(data, board_fixture())

    def test_second_unit_on_other_coast_of_same_province_is_rejected(self):
        data = small_setup()
        data["units"].append({"region": "a/south", "nation": "blue", "type": "Fleet"})
        with self.assertRaisesMessage(ValueError, "høyst én"):
            validate_setup(data, board_fixture())

    def test_army_on_base_coast_and_fleet_in_sea_are_valid(self):
        data = small_setup()
        data["units"] = [{"region": "a", "nation": "red", "type": "Army"},
                         {"region": "sea", "nation": "blue", "type": "Fleet"}]
        self.assertEqual(validate_setup(data, board_fixture(), require_ready=True), data)

    def test_unknown_country_and_sc_in_non_sc_are_rejected(self):
        for field, assignment in (("homes", {"sea": "red"}), ("supply_centers", {"b": "unknown"}),
                                  ("territories", {"missing": "red"})):
            data = small_setup()
            data[field] = assignment
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_setup(data, board_fixture())


class SetupWorkflowTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(username="setup-owner", password="test-pass-setup")
        self.other = get_user_model().objects.create_user(username="other-owner", password="test-pass-setup")
        self.client.force_login(self.user)
        shapes = {"a": box(0, 0, 50, 100), "b": box(50, 0, 100, 100)}
        geometry = build_topology(100, 100, [{"id": region_id, "polygons": [[list(shape.exterior.coords)]],
                                             "center": [shape.centroid.x, shape.centroid.y], "area_pixels": shape.area}
                                            for region_id, shape in shapes.items()])
        rules = board_fixture()
        rules["regions"] = [{"id": key, "name": key, "terrain": "land", "supply_center": True} for key in shapes]
        rules = recompute_connections(rules, geometry)
        self.map = MapTemplate.objects.create(id=rules["id"], owner=self.user, name="Låst grunnkart",
                                              map_data=rules, geometry_data=geometry)
        self.setup = StartSetup.objects.create(owner=self.user, map_template=self.map, name="Første utkast",
                                                setup_data=empty_setup(), **snapshot_map(self.map))

    def save(self, data, **extra):
        return self.client.post(reverse("setup_save", kwargs={"setup_id": self.setup.id}),
                                {"revision": self.setup.revision, "name": self.setup.name, "setup_data": data, **extra},
                                content_type="application/json")

    def test_create_save_reload_and_copy_preserve_source_map_and_original(self):
        map_before = deepcopy(self.map.map_data)
        response = self.client.post(reverse("setup_create"), {"map_id": self.map.id, "name": "Et annet oppsett"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(StartSetup.objects.count(), 2)
        data = small_setup()
        data["units"][0].update(region="a", type="Army")
        saved = self.save(data)
        self.assertEqual(saved.status_code, 200, saved.content)
        self.setup.refresh_from_db()
        self.assertEqual(self.setup.setup_data, data)
        self.assertEqual(saved.json()["counts"]["red"]["homes"], 1)
        editor = self.client.get(reverse("setup_editor", kwargs={"setup_id": self.setup.id}))
        self.assertContains(editor, "region-unit-coast")
        copied = self.client.post(reverse("setup_copy", kwargs={"setup_id": self.setup.id}))
        self.assertEqual(copied.status_code, 302)
        clone = StartSetup.objects.exclude(id__in=[self.setup.id]).order_by("-created_at").first()
        self.assertEqual(clone.setup_data, data)
        clone.setup_data["nations"][0]["name"] = "Endret kopi"
        clone.save()
        self.setup.refresh_from_db()
        self.assertEqual(self.setup.setup_data["nations"][0]["name"], "Rød")
        self.map.refresh_from_db()
        self.assertEqual(self.map.map_data, map_before)

    def test_source_map_change_keeps_frozen_geometry_rules_and_warns(self):
        before = deepcopy(self.setup.map_rules)
        self.map.map_data["version"] += 1
        self.map.map_data["regions"][0]["name"] = "Endret grunnkart"
        self.map.save()
        self.setup.refresh_from_db()
        self.assertEqual(self.setup.map_rules, before)
        editor = self.client.get(reverse("setup_editor", kwargs={"setup_id": self.setup.id}))
        self.assertContains(editor, "Kartmalen har en annen versjon nå")

    def test_save_that_loses_revision_race_cannot_overwrite_newer_work(self):
        def update_after_read(data, rules):
            result = validate_setup(data, rules)
            StartSetup.objects.filter(id=self.setup.id).update(name="Nyere arbeid i annen fane", revision=2)
            return result
        with patch("home.setup_views.validate_setup", side_effect=update_after_read):
            response = self.save(empty_setup(), name="Mitt arbeid i første fane")
        self.assertEqual(response.status_code, 409)
        self.setup.refresh_from_db()
        self.assertEqual(self.setup.name, "Nyere arbeid i annen fane")
        self.assertEqual(self.setup.revision, 2)

    def test_stale_revision_and_missing_removal_confirmation_are_rejected(self):
        data = small_setup()
        data["units"][0].update(region="a", type="Army")
        self.assertEqual(self.save(data).status_code, 200)
        self.assertEqual(self.save(empty_setup()).status_code, 409)
        self.setup.refresh_from_db()
        rejected = self.save(empty_setup())
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(rejected.json()["removed_nations"][0]["counts"]["units"], 1)
        self.assertEqual(self.save(empty_setup(), confirm_removed_nations=["red", "blue"]).status_code, 200)
        self.setup.refresh_from_db()
        self.assertEqual(self.setup.setup_data, empty_setup())

    def test_other_account_cannot_read_save_copy_or_export_owned_setup(self):
        self.client.force_login(self.other)
        for name, method in (("setup_editor", "get"), ("setup_save", "post"),
                             ("setup_copy", "post"), ("setup_export", "get"),
                             ("setup_5d", "get"), ("setup_5d_download", "get"), ("setup_diplomacygm", "get"), ("setup_diplomacygm_download", "get")):
            response = getattr(self.client, method)(reverse(name, kwargs={"setup_id": self.setup.id}),
                                                    data=json.dumps({}) if method == "post" else None,
                                                    content_type="application/json")
            self.assertEqual(response.status_code, 404, name)
        private_map = self.client.post(reverse("setup_create"), {"map_id": self.map.id, "name": "Tyveri"})
        self.assertEqual(private_map.status_code, 404)

    def test_external_return_url_is_not_used(self):
        response = self.client.post(reverse("setup_create") + "?next=https://example.org/private", {
            "map_id": self.map.id, "name": "Trygt utkast"})
        self.assertEqual(response.status_code, 302)
        self.assertNotIn("example.org", response.url)


class EditorLargeSetupTests(TestCase):
    """An actual imported editor board supports both 32 and two countries."""
    def setUp(self):
        media = tempfile.TemporaryDirectory(prefix="diplomacy-setup-media-")
        self.addCleanup(media.cleanup)
        settings = override_settings(MEDIA_ROOT=media.name)
        settings.enable()
        self.addCleanup(settings.disable)
        self.user = get_user_model().objects.create_user(username="large-setup-owner")
        self.client.force_login(self.user)
        created = self.client.post(reverse("map_create"), {"name": "Editorens 32 regioner"})
        self.assertEqual(created.status_code, 302)
        self.map = MapTemplate.objects.get(owner=self.user)
        image = np.full((160, 320), 255, np.uint8)
        for x in range(40, 320, 40):
            cv2.line(image, (x, 0), (x, 159), 0, 2)
        for y in range(40, 160, 40):
            cv2.line(image, (0, y), (319, y), 0, 2)
        source = cv2.imencode(".png", image)[1].tobytes()
        preview = self.client.post(reverse("image_import_preview", kwargs={"map_id": self.map.id}), {
            "image": SimpleUploadedFile("32-regions.png", source, content_type="image/png"),
            "line_threshold": "90", "minimum_area": "15", "detail_tolerance": "0", "border_limit": "16"})
        self.assertEqual(preview.status_code, 302)
        draft = MapImportDraft.objects.get(map_template=self.map)
        self.assertEqual(len(draft.preview_data["regions"]), 32)
        self.assertEqual(self.client.post(reverse("accept_image_import", kwargs={"map_id": self.map.id, "draft_id": draft.id}),
                                         {"confirm_replace": "on"}).status_code, 302)
        self.map.refresh_from_db()
        saved = self.client.post(reverse("wizard_save", kwargs={"map_id": self.map.id}), {
            "revision": self.map.map_data["version"], "step": 3, "selected_region_id": "", "ui": {},
            "changes": [{"id": item["id"], "supply_center": True, "region_kind": "land", "coast_override": "auto"}
                        for item in self.map.map_data["regions"]]}, content_type="application/json")
        self.assertEqual(saved.status_code, 200, saved.content)
        self.map.refresh_from_db()

    def create_setup(self, number):
        created = self.client.post(reverse("setup_create"), {"map_id": self.map.id, "name": f"Oppsett med {number} land"})
        self.assertEqual(created.status_code, 302, created.content)
        setup = StartSetup.objects.get(name=f"Oppsett med {number} land")
        data = empty_setup()
        for index, region in enumerate(setup.map_rules["regions"][:number]):
            nation_id = f"nation-{index:02}"
            data["nations"].append({"id": nation_id, "name": f"Land {index + 1}", "color": "#4675ab"})
            for field in ("territories", "supply_centers", "homes"):
                data[field][region["id"]] = nation_id
            data["units"].append({"region": region["id"], "nation": nation_id, "type": "Army"})
        saved = self.client.post(reverse("setup_save", kwargs={"setup_id": setup.id}), {
            "revision": 1, "name": setup.name, "setup_data": data}, content_type="application/json")
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(saved.json()["issues"], [])
        setup.refresh_from_db()
        return setup

    def test_more_than_30_and_smaller_setup_on_same_frozen_editor_map(self):
        large, small = self.create_setup(32), self.create_setup(2)
        self.assertEqual(large.map_rules, small.map_rules)
        self.assertEqual(len(export_setup(large)["nations"]), 32)
        self.assertEqual(len(export_setup(small)["nations"]), 2)
        self.assertEqual(len(setup_counts(large.setup_data)), 32)
        neutral = [region for region, owner in export_setup(small)["supply_centers"].items() if owner == "Neutral"]
        self.assertEqual(len(neutral), 30)

    @skipUnless(GO, "Go is needed for the editor/setup engine integration.")
    def test_actual_editor_map_and_32_country_setup_initialize_in_godip(self):
        from .engine_runtime import initialize_position
        for number in (32, 2):
            with self.subTest(countries=number):
                setup = self.create_setup(number)
                position = initialize_position(setup.map_rules, export_setup(setup))
                self.assertEqual(position["phase"], {"year": 1901, "season": "Spring", "type": "Movement"})
                self.assertEqual(len(position["units"]), number)
                self.assertEqual(len(position["supply_centers"]), 32)
