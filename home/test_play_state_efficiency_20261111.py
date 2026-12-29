"""Static map loaded once, compact state polled (measured 11 Nov 2026).

Every 15-second poll used to rebuild and resend the full locked map: about
1.09 MB and 220-290 ms server time for the Europe map, mostly a deepcopy of
the party and repeated geometry work. These tests lock the replacement:
a cacheable static map, a geometry-free compact state carrying the same game
information, ETag/304 for idle polls, and the unchanged full format for
older open pages.
"""
import gzip
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.urls import reverse

from .gameplay import phase_key
from .party_service import join_party, open_registration, start_party
from .play_screen import map_fingerprint, static_map_key
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianTestCase as TestCase

GAME_FIELDS = ("party", "nation", "orders", "start", "readiness", "history", "current_phase", "leaderboard",
               "order_kinds", "coring", "adjustment", "history_view", "result", "newest_movement_record")


def without_clock(phase):
    return {key: value for key, value in phase.items() if key != "server_now"}


class PlayStateEfficiencyTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.organiser = users.objects.create_user("efficiency-organiser")
        self.alice = users.objects.create_user("efficiency-alice")
        self.bob = users.objects.create_user("efficiency-bob")
        self.outsider = users.objects.create_user("efficiency-outsider")
        self.board, self.setup = fixture_setup(self.organiser, region_count=4, nation_count=2)
        party = open_registration(fixture_draft(self.organiser, self.board, self.setup).pk, self.organiser)
        join_party(party.pk, self.alice, nation="country0")
        join_party(party.pk, self.bob, nation="country1")
        self.party = start_party(party.pk, self.organiser)
        self.data_url = reverse("play_data", kwargs={"party_id": self.party.pk})
        self.map_url = reverse("play_map", kwargs={"party_id": self.party.pk})
        self.action_url = reverse("play_action", kwargs={"party_id": self.party.pk})
        self.client.force_login(self.alice)

    def static(self):
        return json.loads(self.client.get(self.map_url, {"v": static_map_key(self.party)}).content)

    def test_static_map_is_private_cacheable_compressed_and_free_of_game_state(self):
        fingerprint = map_fingerprint(self.party)
        # The version is the map content and the language (15 December 2026).
        response = self.client.get(self.map_url, {"v": static_map_key(self.party)}, HTTP_ACCEPT_ENCODING="gzip, br")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Encoding"], "gzip")
        self.assertIn("immutable", response["Cache-Control"])
        self.assertIn("private", response["Cache-Control"])
        payload = json.loads(gzip.decompress(response.content))
        self.assertEqual(payload["fingerprint"], fingerprint)
        self.assertTrue(all(region.get("path") for region in payload["map"]["regions"]))
        self.assertTrue(payload["locations"])
        self.assertIn("warnings", payload)
        for key in ("units", "orders", "supply_centers", "phase", "leaderboard"):
            self.assertNotIn(key, payload)
        for region in payload["map"]["regions"]:
            self.assertFalse({"occupier", "sc_owner_name", "unit_label"} & set(region))
        plain = self.client.get(self.map_url, {"v": "stale"})
        self.assertNotIn("Content-Encoding", plain)
        self.assertEqual(plain["Cache-Control"], "private, no-cache")
        self.assertEqual(json.loads(plain.content), payload)
        self.assertEqual(self.client.get(self.map_url, HTTP_IF_NONE_MATCH=response["ETag"]).status_code, 304)
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(self.map_url).status_code, 403)
        self.client.logout()
        self.assertEqual(self.client.get(self.map_url).status_code, 302)

    def test_compact_state_has_the_same_game_information_without_geometry(self):
        full = self.client.get(self.data_url).json()
        with patch("home.play_screen.location_geometry", side_effect=AssertionError("geometry in compact state")), \
                patch("home.play_screen.map_preview", side_effect=AssertionError("preview in compact state")), \
                patch("home.connections.coast_audit", side_effect=AssertionError("map audit in compact state")):
            response = self.client.get(self.data_url, {"format": "state"})
        self.assertEqual(response.status_code, 200, response.content)
        compact = response.json()
        self.assertNotIn(b'"path"', response.content)
        self.assertEqual(compact["format"], "state")
        for key in ("map", "locations", "warnings"):
            self.assertNotIn(key, compact)
        for key in GAME_FIELDS:
            self.assertEqual(compact[key] if key != "current_phase" else without_clock(compact[key]),
                             full[key] if key != "current_phase" else without_clock(full[key]), key)
        self.assertEqual(without_clock(compact["phase"]), without_clock(full["phase"]))
        geometry = ("x", "y", "name")
        self.assertEqual(compact["units"], [{key: value for key, value in unit.items() if key not in geometry} for unit in full["units"]])
        self.assertEqual(compact["sources"], [{key: value for key, value in item.items() if key not in ("x", "y")} for item in full["sources"]])
        # Static defaults plus compact overrides give exactly the full colours.
        static = {region["id"]: region for region in self.static()["map"]["regions"]}
        for region in full["map"]["regions"]:
            merged = {**static[region["id"]], **compact["regions"].get(region["id"], {})}
            for key in ("fill", "sc_color", "occupier", "occupier_color", "sc_owner_name"):
                self.assertEqual(merged.get(key), region.get(key), (region["id"], key))

    def test_idle_polls_get_304_until_the_state_changes(self):
        first = self.client.get(self.data_url, {"format": "state"})
        etag = first["ETag"]
        self.assertEqual(self.client.get(self.data_url, {"format": "state"}, HTTP_IF_NONE_MATCH=etag).status_code, 304)
        saved = self.client.post(self.action_url, {"action": "save", "phase_key": phase_key(self.party), "format": "state",
                                                   "order": {"kind": "move", "from": "r0", "to": "r1"}}, content_type="application/json")
        self.assertEqual(saved.status_code, 200, saved.content)
        self.assertEqual(saved.json()["data"]["format"], "state")
        self.assertNotIn("map", saved.json()["data"])
        changed = self.client.get(self.data_url, {"format": "state"}, HTTP_IF_NONE_MATCH=etag)
        self.assertEqual(changed.status_code, 200)
        self.assertNotEqual(changed["ETag"], etag)
        self.assertEqual(changed.json()["orders"][0]["order"]["to"], "r1")

    def test_public_spectator_polls_are_cached_compressed_and_revalidated(self):
        from .spectator_service import spectator_data
        self.party.public_spectators = True
        self.party.save(update_fields=["public_spectators"])
        self.client.logout()  # anonymous public viewer
        url = reverse("spectator_data", kwargs={"party_id": self.party.pk})
        first = self.client.get(url, HTTP_ACCEPT_ENCODING="gzip")
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first["Content-Encoding"], "gzip")
        self.assertEqual(first["Cache-Control"], "private, no-cache")
        self.assertEqual(json.loads(gzip.decompress(first.content)), json.loads(json.dumps(spectator_data(self.party))))
        # The locked map's geometry is cached: no new preview for later polls.
        with patch("home.spectator_service.map_preview", side_effect=AssertionError("static map rebuilt")):
            again = self.client.get(url, HTTP_IF_NONE_MATCH=first["ETag"])
        self.assertEqual(again.status_code, 304)
        self.party.position_data["units"] = {"r1": {"nation": "country0", "type": "Army"}, "r2": {"nation": "country1", "type": "Army"}}
        self.party.save(update_fields=["position_data", "updated_at"])  # Both, as when a phase is processed.
        changed = self.client.get(url, HTTP_IF_NONE_MATCH=first["ETag"])
        self.assertEqual(changed.status_code, 200)
        self.assertNotEqual(changed["ETag"], first["ETag"])

    def test_older_pages_keep_the_full_format_and_new_pages_get_a_versioned_map(self):
        legacy = self.client.post(self.action_url, {"action": "ready", "ready": True, "phase_key": phase_key(self.party)},
                                  content_type="application/json")
        self.assertEqual(legacy.status_code, 200, legacy.content)
        self.assertIn("map", legacy.json()["data"])
        self.assertIn("locations", legacy.json()["data"])
        page = self.client.get(reverse("party_play", kwargs={"party_id": self.party.pk}))
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context["play_bootstrap"]["map_url"].endswith("?v=" + map_fingerprint(self.party) + "-nb"))
