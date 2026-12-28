"""Official supply-centre ownership in game views (beta report, 11 Nov 2026).

A home centre occupied in spring and left again in autumn kept its owner, who
could then build there. That is the official rule, but the map coloured the
centre as the occupier's, so it looked like a bug. These tests lock the engine
rule through the full pipeline (players choose start units, as in the report)
and the clarified display: owner colour, occupation stripes and pending counts.
"""
from django.contrib.auth import get_user_model
from django.urls import reverse
from shapely.geometry import box

from .gameplay import order_sources, phase_key, process_phase, save_order
from .party_service import join_party, open_registration, start_party
from .party_views import map_preview
from .spectator_service import spectator_data
from .test_godip_export import topology_from_shapes
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianTestCase as TestCase

NORTH, SOUTH = "#bd3548", "#276db8"


class OfficialCentreOwnershipTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.organiser = users.objects.create_user("ownership-organiser")
        self.alice = users.objects.create_user("ownership-alice")
        self.bob = users.objects.create_user("ownership-bob")
        # Row r0-r1-r2-r3 of land centres: country0 home r0, country1 home r1.
        self.board, self.setup = fixture_setup(self.organiser, region_count=4, nation_count=2)
        self.setup.setup_data["nations"][0].update(name="Nordlandet", color=NORTH)
        self.setup.setup_data["nations"][1].update(name="Sørlandet", color=SOUTH)
        self.setup.save(update_fields=["setup_data"])
        draft = fixture_draft(self.organiser, self.board, self.setup, start_units_mode="players",
                              start_units_duration=2, start_units_unit="days")
        party = open_registration(draft.pk, self.organiser)
        join_party(party.pk, self.alice, nation="country0")
        join_party(party.pk, self.bob, nation="country1")
        self.party = start_party(party.pk, self.organiser)
        self.advance()  # StartUnits -> default armies on r0 and r1
        self.url = reverse("play_data", kwargs={"party_id": self.party.pk})

    def advance(self):
        self.assertTrue(process_phase(self.party.pk, now=self.party.phase_deadline))
        self.party.refresh_from_db()

    def order(self, user, nation, order):
        save_order(self.party.pk, user, nation, order, phase_key(self.party))

    def spring_occupation(self):
        self.order(self.bob, "country1", {"kind": "move", "from": "r1", "to": "r2"})
        self.order(self.alice, "country0", {"kind": "move", "from": "r0", "to": "r1"})
        self.advance()  # spring movement and its empty retreat
        self.assertEqual(self.party.position_data["phase"], {"year": 1901, "season": "Fall", "type": "Movement"})

    def view(self, user):
        self.client.force_login(user)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        data = response.json()
        return ({region["id"]: region for region in data["map"]["regions"]},
                {row["nation"]: row for row in data["leaderboard"]["rows"]})

    def test_spring_occupation_keeps_the_official_owner_and_is_shown_as_pending(self):
        self.spring_occupation()
        self.assertEqual(self.party.position_data["supply_centers"]["r1"], "country1")
        self.assertEqual(self.party.territories["r1"], "country0")  # territory control is unchanged data
        regions, rows = self.view(self.alice)
        self.assertEqual(regions["r1"]["fill"], SOUTH)  # the owner's colour, not the occupier's
        self.assertEqual((regions["r1"]["occupier"], regions["r1"]["occupier_color"]), ("country0", NORTH))
        self.assertEqual((regions["r1"]["occupier_name"], regions["r1"]["sc_owner_name"]), ("Nordlandet", "Sørlandet"))
        self.assertEqual((regions["r2"]["occupier"], regions["r2"]["sc_owner_name"]), ("country1", ""))
        self.assertNotIn("occupier", regions["r0"])
        self.assertNotIn("occupier", regions["r3"])
        self.assertEqual([rows["country0"][key] for key in ("sc", "pending_gain", "pending_loss")], [1, 1, 0])
        self.assertEqual([rows["country1"][key] for key in ("sc", "pending_gain", "pending_loss")], [1, 1, 1])
        spectated = {region["id"]: region for region in spectator_data(self.party)["map"]["regions"]}
        self.assertEqual((spectated["r1"]["fill"], spectated["r1"]["occupier_color"]), (SOUTH, NORTH))
        self.assertEqual(spectator_data(self.party)["leaderboard"]["rows"][0]["pending_gain"], 1)

    def test_unit_still_in_the_centre_after_autumn_captures_it_and_blocks_the_old_owner(self):
        self.spring_occupation()
        self.advance()  # autumn: both hold; empty autumn retreat updates ownership
        self.assertEqual(self.party.position_data["phase"]["type"], "Adjustment")
        self.assertEqual(self.party.position_data["supply_centers"]["r1"], "country0")
        self.assertNotIn("r1", order_sources(self.party, "country1"))
        regions, rows = self.view(self.bob)
        self.assertEqual(regions["r1"]["fill"], NORTH)
        self.assertNotIn("occupier", regions["r1"])
        self.assertEqual((rows["country0"]["sc"], rows["country1"]["sc"]), (2, 1))
        self.assertEqual(sum(row["pending_gain"] + row["pending_loss"] for row in rows.values()), 0)

    def test_occupier_leaving_before_the_end_of_autumn_keeps_owner_and_build_right(self):
        self.spring_occupation()
        self.order(self.alice, "country0", {"kind": "move", "from": "r1", "to": "r0"})
        self.advance()
        self.assertEqual(self.party.position_data["phase"]["type"], "Adjustment")
        self.assertEqual(self.party.position_data["supply_centers"]["r1"], "country1")
        self.assertIn("r1", order_sources(self.party, "country1"))  # official rule: still a legal build site
        regions, rows = self.view(self.bob)
        self.assertEqual(regions["r1"]["fill"], SOUTH)
        self.assertNotIn("occupier", regions["r1"])
        self.assertEqual(rows["country1"]["sc"], 2)

    def test_game_view_changes_only_centres_and_setup_previews_stay_unchanged(self):
        geometry = topology_from_shapes({"a": box(0, 0, 10, 10), "b": box(10, 0, 20, 10)}, 20, 10)
        board = {"schema_version": 1, "id": "ownership-preview", "version": 1, "connections": [],
                 "regions": [{"id": "a", "name": "A", "terrain": "land", "supply_center": True},
                             {"id": "b", "name": "B", "terrain": "land", "supply_center": False}]}
        data = {"nations": [{"id": "n1", "name": "N1", "color": "#111111"}, {"id": "n2", "name": "N2", "color": "#222222"}],
                "territories": {"a": "n2", "b": "n2"}, "supply_centers": {"a": "n1"},
                "units": [{"region": "a", "nation": "n2", "type": "Army"}, {"region": "b", "nation": "n2", "type": "Army"}]}
        setup_view = {region["id"]: region for region in map_preview(board, geometry, data)["regions"]}
        game_view = {region["id"]: region for region in map_preview(board, geometry, data, game_view=True)["regions"]}
        self.assertEqual(setup_view["a"]["fill"], "#222222")
        self.assertNotIn("occupier", setup_view["a"])
        self.assertEqual(game_view["a"]["fill"], "#111111")
        self.assertEqual((game_view["a"]["occupier"], game_view["a"]["occupier_color"]), ("n2", "#222222"))
        self.assertEqual(game_view["b"]["fill"], "#222222")  # ordinary land keeps territory colour
        self.assertNotIn("occupier", game_view["b"])
