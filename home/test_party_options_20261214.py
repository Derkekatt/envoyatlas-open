"""Party options of 14 December 2026: build rules, anonymous chat, fog of war.

* One choice for the build rule: official homes, coring, Imperial Diplomacy
  or "build anywhere" (every owned supply centre is a build site).
* Anonymous chat shows the sender's country instead of the name.
* Fog of war in two variants hides what a country cannot see, on the server.
Building is exercised with the real GoDip judge in every rule.
"""
from copy import copy, deepcopy
from types import SimpleNamespace

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import translation
from shapely.geometry import box

from .coring import build_homes, engine_rights
from .fog import fog_position, order_visible, visible_regions
from .gameplay import order_sources, phase_key, process_phase, save_order
from .party_forms import PartySettingsForm
from .party_rules import default_rules, fog_info, ruleset_info, validate_rules
from .party_service import join_party, open_registration, settings_initial, start_party
from .play_screen import legal_options, screen_data
from .spectator_service import spectator_data
from .test_game_service import create_test_game, fill_test_seats
from .test_godip_export import topology_from_shapes
from .test_parties import fixture_draft, fixture_setup, settings_data
from .testing_helpers import NorwegianTestCase as TestCase


def small_board():
    """Red: army in b, owns a (home) and b. Blue: army in c (home), army in far.

    ``far`` borders only ``a``: red's own centre without a unit next to it.
    """
    terrains = {"a": "land", "b": "land", "c": "land", "d": "land", "e": "land", "far": "land"}
    connections = [{"from": source, "to": target, "modes": ["army"]}
                   for source, target in [("a", "b"), ("b", "c"), ("b", "d"), ("b", "e"), ("c", "d"), ("a", "far")]]
    regions = [{"id": key, "name": key.upper(), "terrain": value, "supply_center": key in {"a", "b", "c"}}
               for key, value in terrains.items()]
    board = {"schema_version": 1, "id": "options-editor", "version": 1, "regions": regions, "connections": connections}
    geometry = topology_from_shapes({key: box(index * 10, 0, index * 10 + 10, 10)
                                     for index, key in enumerate(terrains)}, len(terrains) * 10, 10)
    data = {"schema_version": 1, "nations": [{"id": "red", "name": "Rød", "color": "#cc1111"},
                                                 {"id": "blue", "name": "Blå", "color": "#1111cc"}],
            "territories": {"a": "red", "b": "red", "c": "blue"}, "homes": {"a": "red", "c": "blue"},
            "supply_centers": {"a": "red", "b": "red", "c": "blue"},
            "units": [{"region": "b", "nation": "red", "type": "Army"}, {"region": "c", "nation": "blue", "type": "Army"},
                      {"region": "far", "nation": "blue", "type": "Army"}]}
    return SimpleNamespace(id="options-setup", setup_data=data, map_rules=board, map_geometry=geometry,
                           map_name="Valgprøve", name="Låst valgoppsett")


class GameMixin:
    def setUp(self):
        self.admin = get_user_model().objects.create_user("options-admin", is_staff=True)

    def game(self, *, variants=None, fog=None):
        party = create_test_game(self.admin, small_board())
        party.rules["variants"] = variants or {"coring": False}
        party.rules["fog"] = {"mode": fog}
        party.rules["victory"] = {"sc": None, "territories": None, "full": False, "movement_limit": 100, "surrender": False}
        party.save(update_fields=["rules"])
        initial = party.test_initial_state
        initial.snapshot["rules"] = deepcopy(party.rules)
        initial.save(update_fields=["snapshot"])
        fill_test_seats(party.pk, self.admin)
        return start_party(party.pk, self.admin)

    def order(self, party, nation, kind, source, **fields):
        return save_order(party.pk, self.admin, nation, {"kind": kind, "from": source, **fields},
                          phase_key(party), test_admin=True)

    def advance(self, party):
        self.assertTrue(process_phase(party.pk, now=party.phase_deadline))
        party.refresh_from_db()

    def to_winter(self, party):
        """Red leaves b in spring; both stand still in autumn."""
        self.assertEqual(party.position_data["phase"]["type"], "Movement")
        self.order(party, "red", "move", "b", to="e")
        self.order(party, "blue", "hold", "far")
        self.advance(party)
        while party.position_data["phase"]["type"] != "Adjustment":
            self.advance(party)
        self.assertNotIn("b", party.position_data["units"])
        self.assertEqual(party.position_data["supply_centers"]["b"], "red")


class BuildRuleTests(GameMixin, TestCase):
    def test_official_rule_builds_only_in_the_free_home_centre(self):
        party = self.game()
        self.to_winter(party)
        sources = order_sources(party, "red")
        self.assertIn("a", sources)
        self.assertNotIn("b", sources)
        with self.assertRaises(PermissionError):
            self.order(party, "red", "build", "b", unit_type="Army")
        self.order(party, "red", "build", "a", unit_type="Army")
        self.advance(party)
        self.assertEqual(party.position_data["units"]["a"], {"nation": "red", "type": "Army"})

    def test_build_anywhere_builds_in_any_owned_free_centre_with_the_real_judge(self):
        party = self.game(variants={"coring": False, "imperial": False, "build_anywhere": True})
        self.assertEqual(build_homes(party, "red"), {"a", "b", "c"})
        self.assertEqual(engine_rights(party), {"cored_homes": {"red": ["a", "b", "c"], "blue": ["a", "b", "c"]}})
        self.to_winter(party)
        sources = order_sources(party, "red")
        self.assertIn("a", sources)
        self.assertIn("b", sources)
        # Blue owns c, which is occupied: no build site anywhere for blue.
        self.assertNotIn("c", sources)
        options = legal_options(party, "red", "b", "build", unit_type="Army")
        self.assertEqual(options["targets"], ["b"])
        self.order(party, "red", "build", "b", unit_type="Army")
        self.advance(party)
        self.assertEqual(party.position_data["units"]["b"], {"nation": "red", "type": "Army"})
        self.assertEqual(party.position_data["phase"]["type"], "Movement")

    def test_build_anywhere_never_builds_in_a_foreign_centre(self):
        party = self.game(variants={"coring": False, "imperial": False, "build_anywhere": True})
        self.to_winter(party)
        # c is blue's: red has no right there even with a free c.
        party.position_data["units"].pop("c")
        party.save(update_fields=["position_data"])
        self.assertNotIn("c", order_sources(party, "red"))
        with self.assertRaises(PermissionError):
            self.order(party, "red", "build", "c", unit_type="Army")

    def test_build_anywhere_and_coring_cannot_be_combined(self):
        setup = small_board()
        rules = default_rules(setup.map_rules, setup.setup_data)
        for variants in ({"coring": True, "build_anywhere": True}, {"coring": False, "build_anywhere": "yes"}):
            rules["variants"] = variants
            with self.assertRaises(ValueError):
                validate_rules(deepcopy(rules), setup.map_rules, setup.setup_data)
        rules["variants"] = {"coring": False, "build_anywhere": True}
        validate_rules(deepcopy(rules), setup.map_rules, setup.setup_data)
        self.assertEqual(ruleset_info(rules)["key"], "anywhere")


class FogTests(GameMixin, TestCase):
    def unit_places(self, data):
        return {row["location"] for row in data["units"]}

    def test_units_variant_shows_only_the_regions_around_own_units(self):
        party = self.game(fog="units")
        data = screen_data(party, "red", is_test=True)
        self.assertEqual(data["fog"]["mode"], "units")
        self.assertEqual(set(data["fog"]["visible"]), {"a", "b", "c", "d", "e"})
        self.assertEqual(self.unit_places(data), {"b", "c"})
        self.assertNotIn("far", str(data["units"]))
        # The compact state is filtered as well.
        compact = screen_data(party, "red", is_test=True, compact=True)
        self.assertEqual(self.unit_places(compact), {"b", "c"})
        self.assertNotIn("far", compact["regions"])

    def test_territory_variant_also_shows_what_borders_controlled_land(self):
        party = self.game(fog="territory")
        data = screen_data(party, "red", is_test=True)
        self.assertIn("far", data["fog"]["visible"])
        self.assertEqual(self.unit_places(data), {"b", "c", "far"})
        # Blue sees b around its army in c, but not red's home a.
        blue = screen_data(party, "blue", is_test=True)
        self.assertNotIn("e", blue["fog"]["visible"])
        self.assertIn("b", self.unit_places(blue))

    def test_hidden_owners_are_removed_but_own_centres_stay(self):
        party = self.game(fog="units")
        party.position_data["units"] = {"e": {"nation": "red", "type": "Army"}, "far": {"nation": "blue", "type": "Army"}}
        party.save(update_fields=["position_data"])
        visible = visible_regions(party.map_snapshot, party.position_data, party.territories, "blue", "units")
        self.assertEqual(visible, {"far", "a", "c"})
        fogged = fog_position(party.position_data, visible)
        self.assertEqual(fogged["supply_centers"], {"a": "red", "c": "blue"})
        self.assertNotIn("e", fogged["units"])

    def test_choices_never_reveal_a_hidden_unit(self):
        party = self.game(fog="units")
        options = legal_options(party, "red", "b", "support_move")
        self.assertNotIn("far", options["units"])
        party.rules["fog"] = {"mode": None}
        self.assertIn("far", legal_options(party, "red", "b", "support_move")["units"])

    def test_history_shows_only_orders_in_view(self):
        party = self.game(fog="units")
        self.order(party, "red", "hold", "b")
        self.order(party, "blue", "hold", "far")
        self.order(party, "blue", "hold", "c")
        self.advance(party)
        record = party.phase_history.filter(before__phase__type="Movement").get()
        data = screen_data(party, "red", is_test=True, record=record, stage="after")
        provinces = {row["province"] for row in data["orders"]}
        self.assertEqual(provinces, {"b", "c"})
        self.assertNotIn("far", {item["location"] for item in data["history_view"]["outcomes"]})
        self.assertNotIn("far", {row["location"] for row in data["history_view"]["before_units"]})
        self.assertTrue(order_visible({"kind": "move", "from": "x", "to": "b"}, set(), {"b"}))
        self.assertFalse(order_visible({"kind": "support_hold", "from": "x", "target": "b"}, set(), {"b"}))

    def test_game_master_and_finished_games_see_everything(self):
        party = self.game(fog="units")
        self.assertIn("far", self.unit_places(screen_data(party, None, is_test=True, full_view=True)))
        self.assertEqual(screen_data(party, None, is_test=True)["units"], [])
        finished = copy(party)
        finished.status = "finished"
        data = screen_data(finished, "red", is_test=True)
        self.assertIsNone(data["fog"])
        self.assertIn("far", self.unit_places(data))

    def test_spectators_see_no_position_while_the_game_runs(self):
        party = self.game(fog="territory")
        data = spectator_data(party)
        self.assertTrue(data["fog"])
        self.assertEqual(data["units"], [])
        self.assertTrue(all(not region.get("fill_nation") and not region.get("sc_nation") for region in data["map"]["regions"]))
        party.rules["fog"] = {"mode": None}
        self.assertFalse(spectator_data(party)["fog"])
        self.assertTrue(spectator_data(party)["units"])

    def test_building_still_works_under_fog(self):
        party = self.game(variants={"coring": False, "imperial": False, "build_anywhere": True}, fog="units")
        self.to_winter(party)
        data = screen_data(party, "red", is_test=True)
        builds = {row["id"] for row in data["sources"] if row["unit_type"] == "build"}
        self.assertEqual(builds, {"a", "b"})
        self.assertEqual(data["adjustment"]["allowed_builds"], 1)
        self.assertEqual(legal_options(party, "red", "b", "build", unit_type="Army")["targets"], ["b"])
        self.order(party, "red", "build", "b", unit_type="Army")
        self.advance(party)
        self.assertEqual(party.position_data["units"]["b"], {"nation": "red", "type": "Army"})


class PartyOptionFormTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("options-owner")
        self.player = get_user_model().objects.create_user("options-player")
        self.other = get_user_model().objects.create_user("options-other")
        self.source, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)

    def form(self, **changes):
        form = PartySettingsForm(settings_data(**changes), board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertTrue(form.is_valid(), form.errors)
        return form.cleaned_data["rules"]

    def test_one_build_rule_choice_and_the_older_checkboxes(self):
        self.assertEqual(self.form(build_rule="standard")["variants"], {"coring": False, "imperial": False})
        self.assertEqual(self.form(build_rule="coring")["variants"], {"coring": True, "imperial": False})
        self.assertEqual(self.form(build_rule="imperial")["variants"], {"coring": True, "imperial": True})
        self.assertEqual(self.form(build_rule="anywhere")["variants"], {"coring": False, "imperial": False, "build_anywhere": True})
        # The list wins over hidden values from an older page.
        self.assertEqual(self.form(build_rule="standard", imperial_rules="on")["variants"], {"coring": False, "imperial": False})
        self.assertEqual(self.form(imperial_rules="on")["variants"], {"coring": True, "imperial": True})
        form = PartySettingsForm(settings_data(build_rule="everywhere"), board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertFalse(form.is_valid())

    def test_fog_and_chat_choices_are_saved_and_shown_again(self):
        rules = self.form(fog_mode="territory", anonymous_chat="on")
        self.assertEqual(rules["fog"], {"mode": "territory"})
        # The chat choice («press») is stored beside it from 16 December 2026.
        self.assertEqual(rules["chat"], {"anonymous": True, "press": "full"})
        self.assertEqual(self.form()["fog"], {"mode": None})
        self.assertEqual(self.form()["chat"], {"anonymous": False, "press": "full"})
        form = PartySettingsForm(settings_data(fog_mode="sometimes"), board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertFalse(form.is_valid())
        party = open_registration(fixture_draft(self.owner, self.source, self.setup, build_rule="anywhere",
                                                fog_mode="units", anonymous_chat="on").pk, self.owner)
        self.assertEqual(party.rules["fog"], {"mode": "units"})
        initial = settings_initial(party)
        self.assertEqual((initial["build_rule"], initial["fog_mode"], initial["anonymous_chat"]), ("anywhere", "units", True))
        self.assertEqual(fog_info(party.rules)["key"], "units")

    def test_rules_are_explained_before_joining_in_both_languages(self):
        party = open_registration(fixture_draft(self.owner, self.source, self.setup, build_rule="anywhere",
                                                fog_mode="territory", anonymous_chat="on").pk, self.owner)
        self.client.force_login(self.player)
        lobby = reverse("party_lobby", kwargs={"party_id": party.pk})
        for language, texts in (("nb", ["Bygg hvor som helst", "Tåke i krigen", "Egne områder og naboene deres", "Anonym"]),
                                ("en-gb", ["Build anywhere", "Fog of war", "Own regions and their neighbours", "Anonymous"])):
            with self.subTest(language=language), translation.override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                page = self.client.get(lobby)
                for text in texts:
                    self.assertContains(page, text)

    def test_lobby_and_previews_keep_the_position_hidden_while_running(self):
        from .models import Party
        from .party_results import game_map_data
        party = open_registration(fixture_draft(self.owner, self.source, self.setup, fog_mode="units").pk, self.owner)
        join_party(party.pk, self.player, nation="country0")
        secret = {"phase": {"year": 1901, "season": "Spring", "type": "Movement"},
                  "units": {"secret-place": {"nation": "country1", "type": "Army"}}, "supply_centers": {}}
        Party.objects.filter(pk=party.pk).update(status="running", position_data=secret)
        party.refresh_from_db()
        self.assertNotIn("secret-place", str(game_map_data(party)))
        self.client.force_login(self.player)
        page = self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}) + "?info=1")
        self.assertContains(page, "data-lobby-fog")
        self.assertNotContains(page, "secret-place")
        Party.objects.filter(pk=party.pk).update(status="finished")
        party.refresh_from_db()
        self.assertIn("secret-place", str(game_map_data(party)))

    def test_settings_page_offers_the_new_choices(self):
        draft = fixture_draft(self.owner, self.source, self.setup)
        self.client.force_login(self.owner)
        page = self.client.get(reverse("party_wizard", kwargs={"draft_id": draft.pk}) + "?step=3")
        for name in ("build_rule", "fog_mode", "anonymous_chat"):
            self.assertContains(page, f'name="{name}"')
        self.assertNotContains(page, 'type="checkbox" name="imperial_rules"')


class AnonymousChatTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("chat-owner", first_name="Ola")
        self.player = get_user_model().objects.create_user("chat-player", first_name="Kari")
        self.source, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)

    def party(self, **changes):
        party = open_registration(fixture_draft(self.owner, self.source, self.setup, **changes).pk, self.owner)
        join_party(party.pk, self.owner, nation="country0")
        join_party(party.pk, self.player, nation="country1")
        party.refresh_from_db()
        return party

    def test_anonymous_chat_shows_the_country_and_never_the_account(self):
        from .chat_service import _profile
        party = self.party(anonymous_chat="on")
        names = {row["id"]: row["name"] for row in party.setup_snapshot["nations"]}
        profile = _profile(party, self.player)
        self.assertEqual(profile["display_name"], names["country1"])
        self.assertEqual(profile["nation_name"], names["country1"])
        self.assertTrue(profile["anonymous"])
        self.assertNotIn("profile_url", profile)
        self.assertNotIn("chat-player", str(profile))
        self.assertFalse(profile.get("frame"))

    def test_ordinary_chat_keeps_names(self):
        from .chat_service import _profile
        party = self.party()
        profile = _profile(party, self.player)
        self.assertFalse(profile["anonymous"])
        self.assertIn("profile_url", profile)
        self.assertNotEqual(profile["display_name"], profile["nation_name"])
