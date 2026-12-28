"""Coasts are re-attached when the shore part under them gets a new ID.

Found on 14 December 2026 in a map on the PC: after a neighbouring sea
changed, one shore part of Tarraconensis and of Macedonia got a new ID. The
old coasts («East», «Vest») had no shore, the new parts had no coast, and
«Beregn forslag på nytt» could not fix it.
"""
from copy import deepcopy
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse

from .coast_repair import repair_stale_coasts
from .connections import recompute_connections, set_region_coasts
from .map_validation import validation_report
from .models import MapTemplate
from .test_connections import report_by_id, split_port
from .test_godip_export import topology_from_shapes
from .testing_helpers import NorwegianTestCase as TestCase


def codes(data, region_id):
    return {item["code"] for item in data["connection_state"]["conflicts"] if item.get("region_id") == region_id}


class CoastRepairTests(TestCase):
    def setUp(self):
        shapes, data, _ = split_port()
        self.geometry = topology_from_shapes(shapes, width=30, height=30)
        components = report_by_id(data, self.geometry)["port"]["coast_components"]
        self.north = next(item["id"] for item in components if item["sea_ids"] == ["north_sea"])
        self.south = next(item["id"] for item in components if item["sea_ids"] == ["south_sea"])
        self.data = set_region_coasts(data, self.geometry, "port", ["north", "south"],
                                      {self.north: "north", self.south: "south"}, names={"north": "Nordkyst", "south": "Sørkyst"})

    def stale(self, *keys):
        # What a border or terrain change does: the part keeps its place, but
        # its ID changes, so the saved assignment points to nothing.
        data = deepcopy(self.data)
        assignments = data["connection_state"]["coast_assignments"]["port"]
        for key in keys:
            assignments["shore-old-" + key[-6:]] = assignments.pop(key)
        return recompute_connections(data, self.geometry)

    def test_a_coast_that_lost_its_shore_part_takes_over_the_new_part(self):
        data = self.stale(self.south)
        self.assertIn("stale_coast_components", codes(data, "port"))
        self.assertFalse(validation_report(data, self.geometry)["valid"])
        repaired = repair_stale_coasts(data, self.geometry)
        self.assertEqual([item["region_id"] for item in repaired], ["port"])
        data = recompute_connections(data, self.geometry)
        port = next(region for region in data["regions"] if region["id"] == "port")
        self.assertEqual(port["coasts"], ["north", "south"])
        self.assertEqual(port["coast_names"], {"north": "Nordkyst", "south": "Sørkyst"})
        self.assertEqual(data["connection_state"]["coast_assignments"]["port"], {self.north: "north", self.south: "south"})
        self.assertEqual(codes(data, "port"), set())
        self.assertTrue(validation_report(data, self.geometry)["valid"])

    def test_several_changed_parts_are_left_for_the_author(self):
        # A moved or rescaled map changes every part at once: the author
        # decides, as before, so no name can end up on the wrong shore.
        data = self.stale(self.north, self.south)
        before = deepcopy(data)
        self.assertEqual(repair_stale_coasts(data, self.geometry), [])
        self.assertEqual(data, before)

    def test_a_stale_part_inside_an_existing_coast_is_only_cleaned_up(self):
        data = deepcopy(self.data)
        data["connection_state"]["coast_assignments"]["port"]["shore-gone"] = "north"
        data = recompute_connections(data, self.geometry)
        self.assertIn("stale_coast_components", codes(data, "port"))
        repaired = repair_stale_coasts(data, self.geometry)
        self.assertEqual(repaired[0]["assignments"], {self.north: "north", self.south: "south"})
        self.assertEqual(codes(recompute_connections(data, self.geometry), "port"), set())

    def test_unclear_cases_are_left_for_the_author(self):
        def unchanged(data):
            before = deepcopy(data)
            self.assertEqual(repair_stale_coasts(data, self.geometry), [])
            self.assertEqual(data, before)
        # A coast with no shore left would have to be removed.
        data = deepcopy(self.data)
        data["regions"][0]["coasts"] = ["north", "south", "extra"]
        data["connection_state"]["coast_assignments"]["port"]["shore-gone"] = "extra"
        unchanged(data)
        # Two coasts lost their shore, but only one part is new.
        data = self.stale(self.south)
        data["regions"][0]["coasts"] = ["north", "south", "extra"]
        unchanged(data)
        # The author joined all shores into one plain coast.
        data = self.stale(self.south)
        data["connection_state"].setdefault("coast_groups", {})["port"] = {"": sorted([self.north, self.south])}
        unchanged(data)
        # One coast spans two separate shores (a confirmed canal).
        data = self.stale(self.south)
        data["connection_state"]["coast_assignments"]["port"] = {self.north: "north", self.south: "north", "shore-old": "south"}
        unchanged(data)
        # An island part that could belong to either coast.
        data = self.stale(self.south)
        with patch("home.coast_repair.logical_coast_groups", return_value={"groups": [[self.north], [self.south]], "ambiguous": [self.south]}):
            unchanged(data)

    def test_a_correct_map_is_not_touched(self):
        data = deepcopy(self.data)
        before = deepcopy(data)
        self.assertEqual(repair_stale_coasts(data, self.geometry), [])
        self.assertEqual(data, before)


class CoastRepairEditorTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("coast-repair-author")
        self.client.force_login(self.owner)
        shapes, data, _ = split_port()
        self.geometry = topology_from_shapes(shapes, width=30, height=30)
        self.board = MapTemplate.objects.create(owner=self.owner, name="Coast repair fixture", map_data=data,
            geometry_data=self.geometry, editor_state={"step": 4, "import_accepted": True})
        self.assertEqual(self.save().status_code, 200)  # Step 4 gives the port two coasts.
        self.board.refresh_from_db()
        assignments = self.board.map_data["connection_state"]["coast_assignments"]["port"]
        self.expected = dict(assignments)
        stale = deepcopy(self.board.map_data)
        moved = next(key for key, value in assignments.items() if value == "kyst2")
        stale["connection_state"]["coast_assignments"]["port"]["shore-old-part"] = stale["connection_state"]["coast_assignments"]["port"].pop(moved)
        stale = recompute_connections(stale, self.geometry)
        self.assertIn("stale_coast_components", codes(stale, "port"))
        MapTemplate.objects.filter(pk=self.board.pk).update(map_data=stale)

    def save(self):
        self.board.refresh_from_db()
        return self.client.post(reverse("wizard_save", kwargs={"map_id": self.board.id}), {
            "revision": self.board.map_data["version"], "step": 4, "selected_region_id": "port",
            "changes": [], "ui": {}}, content_type="application/json")

    def test_recalculate_button_reattaches_the_coasts(self):
        self.board.refresh_from_db()
        version = self.board.map_data["version"]
        response = self.client.post(reverse("map_connections", kwargs={"map_id": self.board.id}),
                                    {"revision": version, "action": "recompute"}, content_type="application/json")
        self.assertEqual(response.status_code, 200, response.content)
        payload = response.json()
        self.assertEqual([item["region_id"] for item in payload["repaired_coasts"]], ["port"])
        self.assertIn("Port: kystdelene er koblet", payload["repaired_coasts"][0]["message"])
        self.assertEqual(payload["graph"]["conflicts"], [])
        self.assertIn("port", payload["coast_display"])
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data["version"], version + 1)
        self.assertEqual(self.board.map_data["connection_state"]["coast_assignments"]["port"], self.expected)

    def test_the_next_save_in_the_editor_reattaches_the_coasts(self):
        response = self.save()
        self.assertEqual(response.status_code, 200, response.content)
        self.board.refresh_from_db()
        self.assertEqual(self.board.map_data["connection_state"]["coast_assignments"]["port"], self.expected)
        self.assertEqual(codes(self.board.map_data, "port"), set())
        self.assertEqual([item["region_id"] for item in response.json()["coast_proposals"]], ["port"])

    def test_the_message_is_in_english_for_english_users(self):
        self.client.cookies["django_language"] = "en-gb"
        self.board.refresh_from_db()
        response = self.client.post(reverse("map_connections", kwargs={"map_id": self.board.id}),
                                    {"revision": self.board.map_data["version"], "action": "recompute"},
                                    content_type="application/json", HTTP_ACCEPT_LANGUAGE="en-gb")
        self.assertEqual(response.status_code, 200, response.content)
        self.assertIn("the coastline parts have been reattached", response.json()["repaired_coasts"][0]["message"])
