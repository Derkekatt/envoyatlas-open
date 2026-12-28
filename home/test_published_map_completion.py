"""Approved map copies/publications remain usable without a starting setup."""
from copy import deepcopy
from unittest.mock import patch
import uuid

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import translation
from shapely.geometry import box

from .map_access import published_map_view
from .map_completion import complete_map, completion_state
from .map_snapshots import snapshot_map
from .map_symbols import geometry_properties
from .models import MapTemplate, MapVersion, StartSetup
from .test_godip_export import topology_from_shapes
from .testing_helpers import NorwegianTestCase as TestCase


class PublishedMapCompletionTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_user("finished-map-owner")
        self.other = users.objects.create_user("finished-map-player")
        self.client.force_login(self.owner)
        map_id = uuid.uuid4()
        geometry = topology_from_shapes({"west": box(0, 0, 40, 100),
            "main": box(40, 0, 60, 100), "east": box(60, 0, 100, 100)})
        geometry_properties(geometry, "main")["sc_position"] = {"x": 50, "y": 35}
        self.board = MapTemplate.objects.create(id=map_id, owner=self.owner, name="Ferdig halvøy",
            map_data={"schema_version": 1, "id": str(map_id), "version": 1,
                "regions": [{"id": "west", "name": "Vestsjø", "terrain": "sea", "supply_center": False},
                    {"id": "main", "name": "Halvøya", "terrain": "coast", "supply_center": True},
                    {"id": "east", "name": "Østsjø", "terrain": "sea", "supply_center": False}],
                "connections": []}, geometry_data=geometry)

    def approve(self):
        self.board, _, _, _ = complete_map(self.board.pk, self.board.map_data["version"])
        return self.board.approved_versions.first()

    def publish(self):
        response = self.client.post(reverse("map_share", args=[self.board.pk]), {"shared": "yes"})
        self.assertEqual(response.status_code, 302)
        self.board.refresh_from_db()

    def copy(self, user):
        self.client.force_login(user)
        response = self.client.post(reverse("map_copy", args=[self.board.pk]))
        self.assertEqual(response.status_code, 302)
        return MapTemplate.objects.exclude(pk=self.board.pk).get(owner=user)

    def create_setup(self, board, name):
        response = self.client.post(reverse("setup_create"), {"map_id": str(board.pk),
            "name": name, "action": "create"})
        self.assertEqual(response.status_code, 302, response.content)
        setup = StartSetup.objects.get(name=name)
        self.assertEqual(self.client.get(response.url).status_code, 200)
        return setup

    def test_owner_copy_of_current_approved_map_keeps_approval_and_all_editor_metadata(self):
        approved = self.approve()
        source = deepcopy((self.board.map_data, self.board.geometry_data, approved.map_rules))
        copied = self.copy(self.owner)
        frozen = copied.approved_versions.get()
        self.assertTrue(completion_state(copied)["current"])
        self.assertEqual(copied.geometry_data, source[1])
        self.assertEqual(copied.map_data["regions"], source[0]["regions"])
        self.assertEqual(copied.map_data["connection_state"], source[0]["connection_state"])
        expected = deepcopy(source[2])
        expected.update(id=str(copied.pk), version=1)
        self.assertEqual(frozen.map_rules, expected)
        setup = self.create_setup(copied, "Oppsett fra ferdig kopi")
        self.assertEqual(setup.map_rules, expected)
        self.assertEqual(geometry_properties(setup.map_geometry, "main")["sc_position"], {"x": 50, "y": 35})
        self.board.refresh_from_db()
        approved.refresh_from_db()
        self.assertEqual((self.board.map_data, self.board.geometry_data, approved.map_rules), source)

    def test_other_player_copy_inherits_published_approval_without_new_private_edits(self):
        self.approve()
        self.publish()
        publication = deepcopy(self.board.published_data)
        self.board.map_data["version"] += 1
        self.board.map_data["regions"][1]["name"] = "Privat senere navn"
        self.board.geometry_data = topology_from_shapes({"main": box(40, 0, 60, 100)})
        self.board.save(update_fields=["map_data", "geometry_data"])
        copied = self.copy(self.other)
        self.assertTrue(completion_state(copied)["current"])
        self.assertEqual(copied.geometry_data, publication["geometry_data"])
        self.assertEqual(copied.map_data["regions"], publication["map_data"]["regions"])
        self.assertFalse(copied.source_image)
        setup = self.create_setup(copied, "Publisert kopi kan brukes")
        self.assertEqual(setup.map_rules["regions"], publication["map_rules"]["regions"])
        self.board.refresh_from_db()
        self.assertEqual(self.board.published_data, publication)
        self.assertEqual(self.board.map_data["regions"][1]["name"], "Privat senere navn")

    def test_new_private_draft_copy_does_not_inherit_older_approval(self):
        self.approve()
        self.board.map_data["version"] += 1
        self.board.map_data["regions"][1]["name"] = "Ny uavklart redigering"
        self.board.geometry_data = topology_from_shapes({"main": box(40, 0, 60, 100)})
        self.board.save(update_fields=["map_data", "geometry_data"])
        copied = self.copy(self.owner)
        self.assertEqual(copied.map_data["regions"], self.board.map_data["regions"])
        self.assertEqual(copied.geometry_data, self.board.geometry_data)
        self.assertFalse(copied.approved_versions.exists())
        self.assertFalse(completion_state(copied)["current"])

    def test_unfinished_publication_does_not_inherit_later_unpublished_approval(self):
        self.publish()
        self.assertFalse(self.board.published_data["completed"])
        self.approve()
        copied = self.copy(self.other)
        self.assertFalse(copied.approved_versions.exists())
        self.assertFalse(completion_state(copied)["current"])

    def test_publication_retains_approved_engine_graph_without_recalculation(self):
        approved = self.approve()
        self.publish()
        self.assertEqual(self.board.published_data["map_rules"], approved.map_rules)
        from django.test import RequestFactory
        request = RequestFactory().get("/")
        request.user = self.other
        public = published_map_view(request, self.board)
        with patch("home.connections.recompute_connections", side_effect=AssertionError("Frozen graph must not be regenerated")):
            snapshot = snapshot_map(public)
        self.assertEqual(snapshot["map_rules"], approved.map_rules)

    def test_legacy_approved_publication_and_its_copy_keep_resolved_graph(self):
        approved = self.approve()
        self.publish()
        self.board.published_data.pop("map_rules")
        self.board.save(update_fields=["published_data"])
        from django.test import RequestFactory
        request = RequestFactory().get("/")
        request.user = self.other
        public = published_map_view(request, self.board)
        with patch("home.connections.recompute_connections", side_effect=AssertionError("Frozen graph must not be regenerated")):
            self.assertEqual(snapshot_map(public)["map_rules"], approved.map_rules)
        copied = self.copy(self.other)
        expected = deepcopy(approved.map_rules)
        expected.update(id=str(copied.pk), version=1)
        self.assertEqual(copied.approved_versions.get().map_rules, expected)

    def test_owner_and_other_player_create_setup_directly_from_approved_publication_in_both_languages(self):
        approved = self.approve()
        self.publish()
        publication = deepcopy(self.board.published_data)
        for language in ("nb", "en-gb"):
            for user in (self.owner, self.other):
                with self.subTest(language=language, user=user.username), translation.override(language):
                    self.client.force_login(user)
                    self.client.cookies["django_language"] = language
                    page = self.client.get(reverse("setup_create"), {"map": str(self.board.pk)})
                    self.assertIsNone(page.context["map_preflight"])
                    self.assertEqual(page.context["selected_version"], str(approved.version))
                    setup = self.create_setup(self.board, f"{language}-{user.username}")
                    # Both users get exactly the approved rules; no private map copy is made.
                    expected = deepcopy(approved.map_rules)
                    self.assertEqual(setup.map_template_id, self.board.pk)
                    self.assertEqual(setup.map_rules, expected)
                    self.assertEqual(setup.setup_data["nations"], [])
        self.board.refresh_from_db()
        self.assertEqual(self.board.published_data, publication)
        self.assertEqual(self.board.approved_versions.count(), 1)

    def test_another_map_link_does_not_reuse_previous_pickers_map_version(self):
        approved = self.approve()
        self.client.post(reverse("setup_create"), {"choose_map": str(self.board.pk), "name": "Bevar navnet"})
        other_id = uuid.uuid4()
        data = deepcopy(self.board.map_data)
        data.update(id=str(other_id), version=20)
        other = MapTemplate.objects.create(id=other_id, owner=self.owner, name="Et annet ferdig kart",
            map_data=data, geometry_data=deepcopy(self.board.geometry_data))
        other, _, _, _ = complete_map(other.pk, 20)
        self.assertNotEqual(other.map_data["version"], approved.version)
        response = self.client.get(reverse("setup_create"), {"map": str(other.pk)})
        self.assertEqual(response.context["selected_map"], str(other.pk))
        self.assertEqual(response.context["selected_version"], str(other.map_data["version"]))
        self.assertIsNone(response.context["map_preflight"])
        self.assertEqual(response.context["form_name"], "Bevar navnet")
        setup = self.create_setup(other, "Fra en annen kartlenke")
        self.assertEqual(setup.map_rules, other.approved_versions.get().map_rules)

    def test_unfinished_map_link_gets_preflight_instead_of_another_maps_approval(self):
        self.approve()
        self.client.post(reverse("setup_create"), {"choose_map": str(self.board.pk)})
        other_id = uuid.uuid4()
        data = deepcopy(self.board.map_data)
        data.update(id=str(other_id), version=20)
        unfinished = MapTemplate.objects.create(id=other_id, owner=self.owner, name="Uferdig kart",
            map_data=data, geometry_data=topology_from_shapes({"main": box(40, 0, 60, 100)}))
        response = self.client.get(reverse("setup_create"), {"map": str(unfinished.pk)})
        self.assertEqual(response.context["selected_version"], "")
        self.assertEqual(response.context["map_preflight"]["map_id"], str(unfinished.pk))
        self.assertFalse(response.context["map_preflight"]["report"]["valid"])
        self.assertContains(response, 'id="setup-complete" class="button button-primary" type="button" disabled')

    def test_confirmed_single_coast_survives_owner_copy_publication_and_other_player_setup(self):
        from .coast_merge import plan_coast_merge
        self.approve()
        coasts = self.board.map_data["regions"][1]["coasts"]
        self.assertEqual(len(coasts), 2)
        plan = plan_coast_merge(self.board.map_data, self.board.geometry_data, "main", coasts, coasts[0])
        self.assertTrue(plan["summary"]["can_apply"], plan["summary"])
        self.board.map_data = plan["map_data"]
        self.board.map_data["version"] += 1
        self.board.geometry_data = plan["geometry_data"]
        self.board.save(update_fields=["map_data", "geometry_data"])
        approved = self.approve()
        self.assertEqual(approved.map_data["regions"][1]["coasts"], [])
        self.publish()
        for user in (self.owner, self.other):
            with self.subTest(user=user.username):
                copied = self.copy(user)
                self.assertTrue(completion_state(copied)["current"])
                self.assertEqual(copied.map_data["regions"][1]["coasts"], [])
                self.assertEqual(copied.map_data["connection_state"]["coast_groups"],
                    approved.map_data["connection_state"]["coast_groups"])
                self.client.force_login(user)
                setup = self.create_setup(self.board, "Én kyst " + user.username)
                self.assertEqual(setup.map_rules["regions"][1].get("coasts", []), [])
                self.assertEqual(setup.map_rules["connections"], approved.map_rules["connections"])
