"""Shared home centres, 29 December 2026.

A supply centre can be a home centre for several countries at once. The rule is
the usual one: only the country that owns the centre can build there, and only
when it is empty. Another country that shares it, and one that does not, must
both keep out. The builds run through the real GoDip judge.
"""
from copy import deepcopy
from random import Random
from types import SimpleNamespace
import json

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import translation
from shapely.geometry import box

from . import computer_seats
from .coring import build_homes, revoked_homes
from .export_5d import game_board
from .export_diplomacygm import bot_map
from .gameplay import _resolve, order_sources, phase_key, process_phase, save_order
from .map_package import build_package, create_map, create_setups, read_package
from .models import StartSetup
from .party_forms import PartySettingsForm
from .party_rules import inherited_start_configuration
from .party_service import _neutralized_setup, join_party, open_registration, start_party
from .party_views import map_preview
from .setup_rebase import carry_setup
from .setup_service import empty_setup, export_setup, home_nations, setup_counts, setup_issues, validate_setup
from .test_export_diplomacygm_20261228 import shared_homes
from .test_game_service import create_test_game, fill_test_seats
from .test_godip_export import topology_from_shapes
from .test_map_package_20261209 import europe
from .test_map_package_setups_20261215 import two_nations
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase

COUNTRIES = [{"id": "red", "name": "Rød", "color": "#cc1111"}, {"id": "blue", "name": "Blå", "color": "#1111cc"},
             {"id": "green", "name": "Grønn", "color": "#11aa11"}]


def war_board(sharing=("red", "blue"), owner="red"):
    """The middle ``x`` lies between three countries, and ``sharing`` have it as a home centre."""
    names = ["r1", "b1", "g1", "x", "m", "n1", "n2"]
    board = {"schema_version": 1, "id": "shared-editor", "version": 1,
             "regions": [{"id": key, "name": key.upper(), "terrain": "land", "supply_center": key != "m"} for key in names],
             "connections": [{"from": source, "to": target, "modes": ["army"]} for source, target in
                             (("x", "r1"), ("x", "b1"), ("x", "g1"), ("x", "m"), ("b1", "n1"), ("r1", "n2"))]}
    geometry = topology_from_shapes({key: box(index * 10, 0, index * 10 + 10, 10) for index, key in enumerate(names)}, 70, 10)
    own = {"r1": "red", "b1": "blue", "g1": "green"}
    data = {"schema_version": 1, "nations": deepcopy(COUNTRIES), "territories": dict(own), "homes": {**own, "x": sharing[0]},
            "shared_homes": {"x": list(sharing[1:])}, "supply_centers": {**own, **({"x": owner} if owner else {})},
            "units": [{"region": region, "nation": nation, "type": "Army"} for region, nation in own.items()]}
    return SimpleNamespace(id="shared-setup", setup_data=data, map_rules=board, map_geometry=geometry,
                           map_name="Borgerkrig", name="Låst delt oppsett")


class SetupDataTests(SimpleTestCase):
    def setUp(self):
        setup = war_board()
        self.data, self.rules = setup.setup_data, setup.map_rules

    def valid(self, **changes):
        return validate_setup({**self.data, **changes}, self.rules)

    def test_older_setups_are_stored_exactly_as_before(self):
        self.data.pop("shared_homes")
        for data in (self.data, empty_setup()):
            self.assertEqual(validate_setup(data, self.rules), data)
            self.assertNotIn("shared_homes", validate_setup(data, self.rules))
        # An empty field is the same as no sharing.
        for nothing in ({}, {"x": []}):
            self.assertNotIn("shared_homes", self.valid(shared_homes=nothing))

    def test_the_same_choices_are_always_stored_in_the_same_way(self):
        expected = {"x": ["red", "green"]}
        for others in (["red", "green"], ["green", "red"], ["green", "blue", "red", "green"]):
            data = self.valid(homes={**self.data["homes"], "x": "blue"}, shared_homes={"x": others})
            self.assertEqual((data["homes"]["x"], data["shared_homes"]), ("blue", expected))
            self.assertEqual(home_nations(data, "x"), ["blue", "red", "green"])
        # Without a first country, the first one in the list takes that place.
        homes = {region: nation for region, nation in self.data["homes"].items() if region != "x"}
        data = self.valid(homes=homes, shared_homes={"x": ["green", "red"]})
        self.assertEqual((data["homes"]["x"], data["shared_homes"]), ("green", {"x": ["red"]}))
        self.assertEqual(home_nations(data, "m"), [])

    def test_wrong_data_is_refused(self):
        blocked = deepcopy(self.rules)
        next(region for region in blocked["regions"] if region["id"] == "x")["terrain"] = "blocked"
        for shared in ([], {"x": "blue"}, {"x": {"blue": True}}, {"nowhere": ["blue"]}, {"x": ["nobody"]}, {"m": ["red", "blue"]}):
            with self.subTest(shared=shared), self.assertRaises(ValueError):
                self.valid(shared_homes=shared)
        with self.assertRaises(ValueError):
            validate_setup({**self.data, "homes": {}, "supply_centers": {}}, blocked)

    def test_a_shared_centre_counts_for_every_country_that_has_it(self):
        self.assertEqual({nation: row["homes"] for nation, row in setup_counts(self.data).items()}, {"red": 2, "blue": 2, "green": 1})
        self.assertEqual(setup_issues(self.data, self.rules), [])
        # Blue has no other home centre: fine with ready units, but it needs an owned one when the players choose.
        homes = {"r1": "red", "g1": "green", "x": "red"}
        self.assertEqual(setup_issues({**self.data, "homes": homes}, self.rules), [])
        issues = setup_issues({**self.data, "homes": homes, "units": []}, self.rules, require_units=False)
        self.assertEqual(issues, ["Blå mangler et eid hjemmesenter som startsted."])

    def test_the_engine_gets_the_centre_in_every_countrys_list(self):
        exported = export_setup(self.data, self.rules, setup_id="shared-setup")
        self.assertEqual(exported["homes"], {"red": ["r1", "x"], "blue": ["b1", "x"], "green": ["g1"]})
        self.assertEqual(exported["supply_centers"]["x"], "red")

    def test_only_the_owner_starts_in_a_shared_centre(self):
        self.data["units"] = []
        places = inherited_start_configuration(self.rules, self.data)
        self.assertEqual({nation: item["allowed"] for nation, item in places.items()}, {"red": ["r1", "x"], "blue": ["b1"], "green": ["g1"]})

    def test_a_new_map_version_keeps_the_sharing_or_says_who_loses_it(self):
        carried, report = carry_setup(self.data, self.rules, self.rules)
        self.assertEqual((carried["homes"]["x"], carried["shared_homes"], report), ("red", {"x": ["blue"]}, []))
        smaller, without_centre = deepcopy(self.rules), deepcopy(self.rules)
        smaller["regions"] = [region for region in smaller["regions"] if region["id"] != "x"]
        next(region for region in without_centre["regions"] if region["id"] == "x")["supply_center"] = False
        for rules in (smaller, without_centre):
            carried, report = carry_setup(self.data, self.rules, rules)
            self.assertNotIn("x", carried["homes"])
            self.assertNotIn("shared_homes", carried)
            self.assertEqual([row["nation"] for row in report if row["field"] == "homes"], ["Rød", "Blå"])

    def test_the_others_keep_the_centre_when_an_empty_country_becomes_neutral(self):
        party = SimpleNamespace(setup_snapshot=war_board(("red", "blue", "green")).setup_data)
        before = deepcopy(party.setup_snapshot)
        for occupied, first, others in (({"blue", "green"}, "blue", {"x": ["green"]}), ({"red", "green"}, "red", {"x": ["green"]}),
                                        ({"green"}, "green", {})):
            data, _ = _neutralized_setup(party, occupied)
            self.assertEqual((data["homes"]["x"], data.get("shared_homes", {})), (first, others))
            self.assertEqual(validate_setup(data, self.rules), data)
        self.assertEqual(party.setup_snapshot, before)

    def test_the_settings_page_counts_every_home_centre(self):
        form = PartySettingsForm(board=self.rules, setup=self.data)
        self.assertEqual([row["homes"] for row in form.neutralization_impact], [2, 2, 1])


class ExportTests(SimpleTestCase):
    """Two other games that only know one home country for each centre. test_shared_homes_discord_20261229 has the files."""
    def test_both_downloads_say_who_shares(self):
        rules, setup, layout, _ = shared_homes()
        for board, sharing in ((game_board("Canal", rules, setup, layout), "Suez (Red, Blue), Cairo (Red, Blue), Jaffa (Red, Blue)"),
                               (bot_map("Canal", rules, setup, layout), "Suez (Red, Blue), Cairo (Red, Blue), Jaffa (Red, Blue)")):
            self.assertEqual(sum(f": {sharing}. " in note for note in board.notes), 1, board.notes)

    def test_without_sharing_there_is_nothing_to_say(self):
        rules, setup, layout, _ = shared_homes()
        del setup["shared_homes"]
        board = bot_map("Canal", rules, setup, layout)
        self.assertEqual({row["id"]: row["home"] for row in board.regions}, setup["homes"])
        self.assertFalse([note for note in board.notes if "deles av flere land" in note])


class BuildTests(TestCase):
    """Whole games in the real judge. ``x`` is home for red and blue, and red's at the start."""
    def setUp(self):
        self.admin = get_user_model().objects.create_user("shared-admin", is_staff=True)

    def game(self, *, variants=None):
        party = create_test_game(self.admin, war_board())
        party.rules["variants"] = variants or {"coring": False}
        party.rules["victory"] = {"sc": None, "territories": None, "full": False, "movement_limit": 100, "surrender": False}
        party.save(update_fields=["rules"])
        fill_test_seats(party.pk, self.admin)
        return start_party(party.pk, self.admin)

    def order(self, party, nation, kind, source, **fields):
        return save_order(party.pk, self.admin, nation, {"kind": kind, "from": source, **fields}, phase_key(party), test_admin=True)

    def year(self, party, *moves, kind="move"):
        """Spring orders, a quiet autumn, and then the winter."""
        for nation, source, target in moves:
            self.order(party, nation, kind, source, to=target)
        while True:
            self.assertTrue(process_phase(party.pk, now=party.phase_deadline))
            party.refresh_from_db()
            if party.position_data["phase"]["type"] == "Adjustment":
                return

    def next_phase(self, party):
        self.assertTrue(process_phase(party.pk, now=party.phase_deadline))
        party.refresh_from_db()

    def sites(self, party):
        """Where each country may build now, according to the site."""
        return {nation: sorted(order_sources(party, nation)) for nation in ("red", "blue", "green")}

    def assertRefused(self, party, *nations):
        for nation in nations:
            with self.assertRaises(PermissionError):
                self.order(party, nation, "build", "x", unit_type="Army")

    def engine_allows(self, party):
        checked = _resolve(party, party.position_data, [{"kind": "build", "from": "x", "unit_type": "Army"}], validate=True)
        return checked["validations"]["x"] == "OK"

    def test_only_the_owner_builds_in_the_shared_centre(self):
        party = self.game()
        self.assertEqual({nation: sorted(build_homes(party, nation)) for nation in ("red", "blue", "green")},
                         {"red": ["r1", "x"], "blue": ["b1", "x"], "green": ["g1"]})
        self.year(party, ("blue", "b1", "n1"))
        # Blue has a build and x is empty, but red owns it.
        self.assertEqual(self.sites(party), {"red": ["x"], "blue": ["b1"], "green": []})
        self.assertRefused(party, "blue", "green")
        for seed in range(5):
            chosen = computer_seats.turn(party, {"red", "blue"}, "normal", rng=Random(seed))
            self.assertEqual({nation: [order["from"] for order in orders] for nation, orders in chosen.items()}, {"red": ["x"], "blue": ["b1"]})
        self.order(party, "red", "build", "x", unit_type="Army")
        self.order(party, "blue", "build", "b1", unit_type="Army")
        self.next_phase(party)
        self.assertEqual(party.position_data["units"]["x"], {"nation": "red", "type": "Army"})
        self.assertEqual(party.position_data["units"]["b1"], {"nation": "blue", "type": "Army"})

    def test_the_right_follows_the_owner_and_nobody_builds_while_it_is_occupied(self):
        party = self.game()
        self.year(party, ("blue", "b1", "x"), ("red", "r1", "n2"))
        self.assertEqual(party.position_data["supply_centers"]["x"], "blue")
        # Blue's own army stands in x.
        self.assertEqual(self.sites(party), {"red": ["r1"], "blue": ["b1"], "green": []})
        self.assertRefused(party, "red", "blue", "green")
        self.assertFalse(self.engine_allows(party))
        self.next_phase(party)
        self.year(party, ("blue", "x", "m"))
        self.assertEqual(self.sites(party), {"red": ["r1"], "blue": ["b1", "x"], "green": []})
        self.assertRefused(party, "red", "green")
        self.order(party, "blue", "build", "x", unit_type="Army")
        self.next_phase(party)
        self.assertEqual(party.position_data["units"]["x"], {"nation": "blue", "type": "Army"})

    def test_nobody_builds_while_a_third_country_holds_the_centre(self):
        party = self.game()
        self.year(party, ("green", "g1", "x"), ("red", "r1", "n2"), ("blue", "b1", "n1"))
        self.next_phase(party)
        self.year(party, ("green", "x", "m"))
        # x is empty and green's. It is no home of green, and red and blue do not own it.
        self.assertEqual(party.position_data["supply_centers"]["x"], "green")
        self.assertNotIn("x", party.position_data["units"])
        self.assertEqual(self.sites(party), {"red": ["r1"], "blue": ["b1"], "green": ["g1"]})
        self.assertRefused(party, "red", "blue", "green")
        self.assertFalse(self.engine_allows(party))

    def test_imperial_coring_takes_the_right_from_everyone_who_shared_it(self):
        party = self.game(variants={"coring": True, "imperial": True})
        self.year(party, ("green", "g1", "x"))
        self.next_phase(party)
        for _ in range(2):
            self.order(party, "green", "core", "x")
            self.next_phase(party)
        self.assertEqual(revoked_homes(party), {"red": ["x"], "blue": ["x"]})
        self.assertEqual({nation: "x" in build_homes(party, nation) for nation in ("red", "blue", "green")},
                         {"red": False, "blue": False, "green": True})


class PageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("shared-owner")
        cls.visitor = users.create_user("shared-visitor")
        cls.board, cls.setup = fixture_setup(cls.owner, region_count=6, nation_count=3)
        # r0 is Land 0's and home for two, r4 is neutral and home for all three, and so is r5.
        cls.setup.setup_data["homes"].update(r4="country2", r5="country2")
        cls.setup.setup_data["shared_homes"] = {"r0": ["country1"], "r4": ["country0", "country1"], "r5": ["country1", "country0"]}
        cls.setup.save(update_fields=["setup_data"])

    def save(self, setup, **changes):
        self.client.force_login(self.owner)
        return self.client.post(reverse("setup_save", args=[setup.pk]), json.dumps(
            {"revision": setup.revision, "name": setup.name, "setup_data": {**setup.setup_data, **changes}}), content_type="application/json")

    def test_the_editor_saves_the_sharing_and_copies_keep_it(self):
        response = self.save(self.setup, shared_homes={"r4": ["country1", "country0", "country1"]})
        self.assertEqual(response.status_code, 200, response.content)
        self.assertEqual(response.json()["setup_data"]["shared_homes"], {"r4": ["country0", "country1"]})
        self.assertEqual(response.json()["counts"]["country0"]["homes"], 2)
        self.setup.refresh_from_db()
        self.assertEqual(self.setup.setup_data["shared_homes"], {"r4": ["country0", "country1"]})
        refused = self.save(self.setup, shared_homes={"r4": ["someone"]})
        self.assertEqual((refused.status_code, refused.json()["error"]), (400, "Hjemmesenter viser til et land som ikke finnes i oppsettet."))
        self.client.post(reverse("setup_copy", args=[self.setup.pk]))
        copy = StartSetup.objects.exclude(pk=self.setup.pk).get()
        self.assertEqual(copy.setup_data, self.setup.setup_data)

    def test_the_editor_explains_the_rule_in_both_languages(self):
        self.client.force_login(self.owner)
        for language, texts in (("nb", ["Del hjemmesenteret med flere land", "dele hjemmesenter mellom flere land", "Delte hjemmesentre",
                                        "Et land kan bare bygge her når det selv eier senteret og ingen står der."]),
                                ("en-gb", ["Share the home centre with several powers", "share a home centre between several powers", "Shared home centres",
                                           "A power can only build here while it owns the centre itself and no unit stands there."])):
            with self.subTest(language=language), translation.override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                page = self.client.get(reverse("setup_editor", args=[self.setup.pk]))
                for text in texts:
                    self.assertContains(page, text)

    def test_players_see_who_shares_before_they_join(self):
        party = open_registration(fixture_draft(self.owner, self.board, self.setup).pk, self.owner)
        self.assertEqual(party.setup_snapshot["shared_homes"], {"r0": ["country1"], "r4": ["country0", "country1"], "r5": ["country0", "country1"]})
        self.assertEqual(party.setup_rules["homes"], {"country0": ["r0", "r4", "r5"], "country1": ["r0", "r1", "r4", "r5"], "country2": ["r2", "r4", "r5"]})
        self.client.force_login(self.visitor)
        for language, title, rule in (("nb", "Delte hjemmesentre", "Et land kan bare bygge der når det selv eier senteret og ingen står der."),
                                      ("en-gb", "Shared home centres", "A power can only build there while it owns the centre itself and no unit stands there.")):
            with self.subTest(language=language), translation.override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                page = self.client.get(reverse("party_lobby", args=[party.pk]))
                self.assertContains(page, f"<dt>{title}</dt>", html=True)
                self.assertContains(page, "<li><strong>Land 0, Land 1</strong>: Region 0</li>", html=True)
                self.assertContains(page, "<li><strong>Land 0, Land 1, Land 2</strong>: Region 4, Region 5</li>", html=True)
                self.assertContains(page, rule)

    def test_an_empty_country_leaves_the_shared_centre_to_the_others_at_the_start(self):
        party = open_registration(fixture_draft(self.owner, self.board, self.setup).pk, self.owner)
        for user, nation in ((self.owner, "country1"), (self.visitor, "country2")):
            join_party(party.pk, user, nation=nation)
        party.refresh_from_db()
        party = start_party(party.pk, self.owner, neutralize_unfilled=True, expected_revision=party.admission_revision)
        # Land 0 had r0. It is neutral now, and still a home centre for Land 1.
        self.assertEqual(party.position_data["supply_centers"]["r0"], "Neutral")
        self.assertEqual(party.setup_rules["homes"], {"country1": ["r0", "r1", "r4", "r5"], "country2": ["r2", "r4", "r5"]})
        self.assertEqual(party.setup_snapshot["shared_homes"], {"r4": ["country1"], "r5": ["country1"]})

    def test_no_row_when_every_owned_centre_is_a_build_site(self):
        party = open_registration(fixture_draft(self.owner, self.board, self.setup, build_rule="anywhere").pk, self.owner)
        self.client.force_login(self.visitor)
        page = self.client.get(reverse("party_lobby", args=[party.pk]))
        self.assertContains(page, 'data-ruleset="anywhere"')
        self.assertNotContains(page, "data-shared-homes")

    def test_the_join_map_marks_a_neutral_shared_centre_for_every_country(self):
        party = open_registration(fixture_draft(self.owner, self.board, self.setup).pk, self.owner)
        regions = {row["id"]: row for row in map_preview(party.map_snapshot, party.geometry_snapshot, party.setup_snapshot)["regions"]}
        self.assertEqual(regions["r4"]["shared_nations"], "country2 country0 country1")
        # r0 is somebody's land, so it only shows where that country starts.
        self.assertEqual((regions["r0"]["nation"], "shared_nations" in regions["r0"]), ("country0", False))
        self.client.force_login(self.visitor)
        self.assertContains(self.client.get(reverse("party_lobby", args=[party.pk])), 'data-shared-nations="country2 country0 country1"', count=2)

    def test_a_map_package_carries_the_sharing(self):
        source = europe(self.owner, approve=True)
        data, snapshot = two_nations(source)
        centre = next(iter(data["homes"]))
        data["shared_homes"] = {centre: ["south"]}
        StartSetup.objects.create(owner=self.owner, map_template=source, name="Delt", setup_data=data, **snapshot)
        read = read_package(build_package(source, setups_of=self.owner))
        board, _ = create_map(self.visitor, read)
        created, skipped = create_setups(self.visitor, board, read)
        self.assertEqual((created[0].setup_data, skipped), (data, []))
