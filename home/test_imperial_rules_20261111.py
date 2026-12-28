"""Imperial Diplomacy rule set and visible party rules (11 Nov 2026).

Imperial coring takes a centre's build right over from every other country,
including its original home country, until that country cores it back.
Plain coring keeps original homes (locked by test_coring). Players can read
the selected rule set and every setting before joining.
"""
from copy import deepcopy
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import translation
from shapely.geometry import box

from .coring import build_homes, public_core_context, revoked_homes
from .gameplay import _resolve, order_sources, phase_key, process_phase, save_order
from .party_forms import PartySettingsForm
from .party_rules import default_rules, validate_rules
from .party_service import open_registration, start_party
from .test_game_service import create_test_game, fill_test_seats
from .test_godip_export import topology_from_shapes
from .test_parties import fixture_draft, fixture_setup, settings_data
from .testing_helpers import NorwegianTestCase as TestCase


class ImperialCoringTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_user("imperial-admin", is_staff=True)

    def game(self, *, imperial=True):
        """Centre b is blue's original home but owned and occupied by red."""
        terrains = {"a": "land", "b": "land", "c": "land", "d": "land", "e": "land", "far": "land"}
        connections = [{"from": source, "to": target, "modes": ["army"]}
                       for source, target in [("a", "b"), ("b", "c"), ("b", "d"), ("b", "e"), ("c", "d")]]
        regions = [{"id": key, "name": key.upper(), "terrain": value, "supply_center": key in {"a", "b", "c"}}
                   for key, value in terrains.items()]
        board = {"schema_version": 1, "id": "imperial-editor", "version": 1, "regions": regions, "connections": connections}
        geometry = topology_from_shapes({key: box(index * 10, 0, index * 10 + 10, 10)
                                         for index, key in enumerate(terrains)}, len(terrains) * 10, 10)
        data = {"schema_version": 1, "nations": [{"id": "red", "name": "Rød", "color": "#cc1111"},
                                                     {"id": "blue", "name": "Blå", "color": "#1111cc"}],
                "territories": {"a": "red", "b": "red", "c": "blue"}, "homes": {"a": "red", "b": "blue", "c": "blue"},
                "supply_centers": {"a": "red", "b": "red", "c": "blue"},
                "units": [{"region": "b", "nation": "red", "type": "Army"}, {"region": "c", "nation": "blue", "type": "Army"}]}
        setup = SimpleNamespace(id="imperial-setup", setup_data=data, map_rules=board, map_geometry=geometry,
                                map_name="Imperialprøve", name="Låst imperialoppsett")
        party = create_test_game(self.admin, setup)
        party.rules["variants"] = {"coring": True, "imperial": imperial}
        party.rules["victory"] = {"sc": None, "territories": None, "full": False, "movement_limit": 100, "surrender": False}
        party.save(update_fields=["rules"])
        fill_test_seats(party.pk, self.admin)
        return start_party(party.pk, self.admin)

    def order(self, party, nation, kind, source, **fields):
        save_order(party.pk, self.admin, nation, {"kind": kind, "from": source, **fields}, phase_key(party), test_admin=True)

    def advance(self, party):
        self.assertTrue(process_phase(party.pk, now=party.phase_deadline))
        party.refresh_from_db()

    def core_twice(self, party, nation, source):
        for _ in range(2):
            self.order(party, nation, "core", source)
            self.advance(party)

    def test_completed_core_takes_over_the_original_home_build_right(self):
        party = self.game()
        self.core_twice(party, "red", "b")
        self.assertEqual(public_core_context(party)["completed"], {"red": ["b"]})
        self.assertEqual(revoked_homes(party), {"blue": ["b"]})
        self.assertTrue(public_core_context(party)["imperial"])
        self.assertNotIn("b", build_homes(party, "blue"))
        # Blue owns b again and it is empty: still no build right in Imperial.
        party.position_data["phase"] = {"year": 1902, "season": "Fall", "type": "Adjustment"}
        party.position_data["supply_centers"]["b"] = "blue"
        party.position_data["units"]["far"] = party.position_data["units"].pop("b")
        self.assertNotIn("b", order_sources(party, "blue"))
        checked = _resolve(party, party.position_data, [{"kind": "build", "from": "b", "unit_type": "Army"}], validate=True)
        self.assertNotEqual(checked["validations"]["b"], "OK")  # the engine enforces it too
        # The taker keeps its earned right when it owns the centre.
        party.position_data["supply_centers"]["b"] = "red"
        self.assertIn("b", order_sources(party, "red"))

    def test_plain_coring_still_keeps_the_original_home(self):
        party = self.game(imperial=False)
        self.core_twice(party, "red", "b")
        self.assertEqual(public_core_context(party)["completed"], {"red": ["b"]})
        self.assertEqual(revoked_homes(party), {})
        self.assertIn("b", build_homes(party, "blue"))

    def test_original_owner_can_core_its_home_back_and_the_taker_loses_it(self):
        party = self.game()
        self.core_twice(party, "red", "b")
        # Blue regains b with its own army standing in it during a movement phase.
        party.position_data["phase"] = {"year": 1903, "season": "Spring", "type": "Movement"}
        party.position_data["units"] = {"b": {"nation": "blue", "type": "Army"}, "far": {"nation": "red", "type": "Army"}}
        party.position_data["supply_centers"]["b"] = "blue"
        party.phase_meta = deepcopy(party.phase_meta)
        party.phase_meta.pop("actions", None)
        party.save(update_fields=["position_data", "phase_meta"])
        self.core_twice(party, "blue", "b")
        self.assertEqual(revoked_homes(party), {})
        self.assertNotIn("b", public_core_context(party)["completed"].get("red", []))
        self.assertNotIn("b", public_core_context(party)["completed"].get("blue", []))  # restored, not an extra right
        self.assertIn("b", build_homes(party, "blue"))
        self.assertNotIn("b", build_homes(party, "red"))


class RuleSetSettingsTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("ruleset-owner")
        self.player = get_user_model().objects.create_user("ruleset-player")
        self.source, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)

    def form(self, **changes):
        form = PartySettingsForm(settings_data(**changes), board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertTrue(form.is_valid(), form.errors)
        return form.cleaned_data["rules"]

    def test_imperial_choice_implies_coring_and_plain_checkbox_does_not(self):
        self.assertEqual(self.form(imperial_rules="on")["variants"], {"coring": True, "imperial": True})
        self.assertEqual(self.form(coring_enabled="on")["variants"], {"coring": True, "imperial": False})
        self.assertEqual(self.form()["variants"], {"coring": False, "imperial": False})
        rules = default_rules(self.setup.map_rules, self.setup.setup_data)
        rules["variants"] = {"coring": False, "imperial": True}
        with self.assertRaises(ValueError):
            validate_rules(rules, self.setup.map_rules, self.setup.setup_data)

    def test_rules_are_visible_before_joining_in_both_languages(self):
        party = open_registration(fixture_draft(self.owner, self.source, self.setup, imperial_rules="on", early_finish=True).pk, self.owner)
        self.assertEqual(party.rules["variants"], {"coring": True, "imperial": True})
        self.client.force_login(self.player)
        lobby = reverse("party_lobby", kwargs={"party_id": party.pk})
        for language, texts in (("nb", ["Regelsett", "Imperial Diplomacy", "tar over byggeretten", "Tidlig faseavslutning",
                                        "Du velger et ledig land når du melder deg på."]),
                                ("en-gb", ["Rule set", "Imperial Diplomacy", "takes over the build right", "Early phase end",
                                           "You choose a free country when you join."])):
            with self.subTest(language=language), translation.override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                page = self.client.get(lobby)
                self.assertEqual(page.status_code, 200)
                for text in texts:
                    self.assertContains(page, text)
                finder = self.client.get(reverse("party_find"))
                self.assertContains(finder, "Imperial Diplomacy")
                self.assertContains(finder, "data-party-rules-summary")
