"""Every setup entry can confirm the existing safe map-completion preview."""
from copy import deepcopy
from unittest.mock import patch
import uuid

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from shapely.geometry import box

from .connections import recompute_connections
from . import map_validation
from .map_symbols import geometry_analysis, geometry_properties
from .models import MapTemplate, MapVersion, StartSetup
from .test_godip_export import topology_from_shapes


class SetupCompletionTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("oppsett-kart-eier")
        self.other = get_user_model().objects.create_user("oppsett-annen")
        self.client.force_login(self.owner)
        geometry = topology_from_shapes({"west": box(0, 0, 40, 100), "main": box(40, 0, 60, 100),
                                         "east": box(60, 0, 100, 100)})
        geometry_properties(geometry, "main")["sc_position"] = {"x": 50, "y": 35}
        map_id = uuid.uuid4()
        data = {"schema_version": 1, "id": str(map_id), "version": 1,
                "regions": [{"id": "west", "name": "Vestsjø", "terrain": "sea", "supply_center": False},
                            {"id": "main", "name": "Halvøya", "terrain": "coast", "supply_center": True},
                            {"id": "east", "name": "Østsjø", "terrain": "sea", "supply_center": False}],
                "connections": []}
        self.board = MapTemplate.objects.create(id=map_id, owner=self.owner, name="Kart med to kyster",
            map_data=recompute_connections(data, geometry), geometry_data=geometry)
        self.url = reverse("setup_create")

    def preview(self, board=None):
        return self.client.get(self.url + f"?map={(board or self.board).id}")

    def confirm(self, preview, **changes):
        context = preview.context["map_preflight"]
        payload = {"map_id": context["map_id"], "name": "Mitt nye oppsett", "action": "complete",
                   "preview_map": context["map_id"], "map_revision": context["revision"],
                   "map_fingerprint": context["fingerprint"]}
        payload.update(changes)
        return self.client.post(self.url, payload)

    def test_selected_draft_preview_and_confirmation_preserve_map_details(self):
        before = deepcopy((self.board.map_data, self.board.geometry_data))
        preview = self.preview()
        self.assertContains(preview, "Fullfør kart og opprett utkast")
        self.assertContains(preview, "Vestsjø")
        self.assertContains(preview, "Østsjø")
        self.assertTrue(preview.context["map_preflight"]["report"]["valid"])
        self.assertEqual(preview.context["map_preflight"]["fleet_count"], 2)
        self.board.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data), before)
        self.assertFalse(MapVersion.objects.exists())
        self.assertFalse(StartSetup.objects.exists())
        with patch("home.map_validation.prepare_completion", wraps=map_validation.prepare_completion) as validation:
            created = self.confirm(preview)
        self.assertEqual(created.status_code, 302, created.content)
        self.assertEqual(validation.call_count, 1)
        approved, setup = MapVersion.objects.get(), StartSetup.objects.get()
        self.assertEqual(setup.map_rules, approved.map_rules)
        self.assertEqual(geometry_analysis(setup.map_geometry).shapes, geometry_analysis(before[1]).shapes)
        self.assertEqual(geometry_properties(setup.map_geometry, "main")["sc_position"], {"x": 50, "y": 35})
        self.board.refresh_from_db()
        self.assertEqual(self.board.geometry_data, before[1])
        for region in self.board.map_data["regions"]:
            original = next(item for item in before[0]["regions"] if item["id"] == region["id"])
            self.assertEqual({key: region[key] for key in original}, original)
        self.assertEqual(len(approved.map_rules["regions"][1]["coasts"]), 2)
        reloaded = self.client.get(created.url)
        self.assertEqual(reloaded.status_code, 200)
        self.assertContains(reloaded, "Mitt nye oppsett")

    def test_generic_entry_shows_confirmation_instead_of_raw_export_errors(self):
        response = self.client.post(self.url, {"map_id": str(self.board.id), "name": "Behold dette navnet"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Kontroll av Kart med to kyster")
        self.assertContains(response, 'value="Behold dette navnet"')
        self.assertNotContains(response, "Forbindelsene må avklares før kartet kan brukes")
        self.assertEqual(len(response.context["map_preflight"]["coast_proposals"]), 1)
        self.assertFalse(StartSetup.objects.exists())
        self.assertFalse(MapVersion.objects.exists())
        self.assertEqual(self.confirm(response).status_code, 302)

    def test_stale_preview_rejects_geometry_change_even_with_same_revision(self):
        preview = self.preview()
        geometry_properties(self.board.geometry_data, "main")["sc_position"] = {"x": 50, "y": 70}
        self.board.save(update_fields=["geometry_data"])
        response = self.confirm(preview)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "endret siden forhåndskontrollen")
        self.assertFalse(MapVersion.objects.exists())
        self.assertFalse(StartSetup.objects.exists())
        self.assertEqual(self.confirm(response).status_code, 302)
        self.assertEqual(geometry_properties(StartSetup.objects.get().map_geometry, "main")["sc_position"],
                         {"x": 50, "y": 70})

    def test_named_coast_conflicts_remain_blocked_and_named(self):
        self.board.map_data["regions"][1]["coasts"] = ["west", "east"]
        self.board.save(update_fields=["map_data"])
        preview = self.preview()
        self.assertFalse(preview.context["map_preflight"]["report"]["valid"])
        self.assertContains(preview, "Halvøya:")
        self.assertContains(preview, "Kontroller og fullfør i kartredigereren")
        response = self.confirm(preview)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(StartSetup.objects.exists())
        self.assertFalse(MapVersion.objects.exists())

    def test_shared_map_can_be_read_but_cannot_be_approved_by_other_account(self):
        self.board.is_shared = True
        self.board.save(update_fields=["is_shared"])
        self.client.force_login(self.other)
        preview = self.preview()
        self.assertFalse(preview.context["map_preflight"]["can_complete"])
        self.assertContains(preview, "Lag egen kopi")
        response = self.confirm(preview)
        self.assertContains(response, "Bare kartets eier")
        self.assertFalse(MapVersion.objects.exists())
        self.assertFalse(StartSetup.objects.exists())

    def test_approval_rolls_back_if_setup_creation_fails(self):
        preview = self.preview()
        before = deepcopy(self.board.map_data)
        with patch("home.setup_views.StartSetup.objects.create", side_effect=ValueError("Opprettelse mislyktes")):
            response = self.confirm(preview)
        self.assertContains(response, "Opprettelse mislyktes")
        self.assertFalse(MapVersion.objects.exists())
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data, before)

    def test_finished_snapshot_is_used_without_version_despite_newer_invalid_draft(self):
        self.assertEqual(self.confirm(self.preview()).status_code, 302)
        approved = MapVersion.objects.get()
        self.board.refresh_from_db()
        self.board.map_data["version"] += 1
        self.board.map_data["regions"][1]["name"] = "Nytt uferdig navn"
        self.board.geometry_data = topology_from_shapes({"main": box(40, 0, 60, 100)})
        self.board.save(update_fields=["map_data", "geometry_data"])
        response = self.client.post(self.url, {"map_id": str(self.board.id), "name": "På ferdig versjon"})
        self.assertEqual(response.status_code, 302, response.content)
        self.assertEqual(StartSetup.objects.get(name="På ferdig versjon").map_rules, approved.map_rules)
        self.assertIsNone(self.preview().context["map_preflight"])

    def test_post_selection_wins_over_original_map_query_and_preview_never_creates(self):
        second_id = uuid.uuid4()
        data = deepcopy(self.board.map_data)
        data["id"] = str(second_id)
        second = MapTemplate.objects.create(id=second_id, owner=self.owner, name="Et annet kart",
            map_data=data, geometry_data=deepcopy(self.board.geometry_data))
        response = self.client.post(self.url + f"?map={self.board.id}&version=123", {
            "map_id": str(second.id), "name": "", "action": "preview"})
        self.assertEqual(response.context["selected_map"], str(second.id))
        self.assertContains(response, "Kontroll av Et annet kart")
        self.assertFalse(StartSetup.objects.exists())
        self.assertFalse(MapVersion.objects.exists())
        changed = self.confirm(self.preview(), map_id=str(second.id))
        self.assertContains(changed, "Du har valgt et annet kart")
        self.assertFalse(MapVersion.objects.exists())
        self.assertEqual(self.confirm(changed).status_code, 302)
        self.assertEqual(MapVersion.objects.get().map_template_id, second.id)
