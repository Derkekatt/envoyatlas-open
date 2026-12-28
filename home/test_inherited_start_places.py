"""Party settings inherit fixed starting provinces from their chosen setup."""
from copy import deepcopy
from types import SimpleNamespace

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianSimpleTestCase as SimpleTestCase
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse

from . import test_parties as fixtures
from .models import StartSetup
from .party_rules import (default_rules, deterministic_units, inherited_start_configuration,
                          party_rules, validate_rules, validate_start_selection)


class InheritedStartPlacesTests(SimpleTestCase):
    def setUp(self):
        self.board = {"regions": [
            {"id": "a", "name": "A", "terrain": "land", "supply_center": True},
            {"id": "b", "name": "B", "terrain": "coast", "supply_center": True,
             "coasts": ["north", "south"]},
            {"id": "c", "name": "C", "terrain": "land", "supply_center": True},
            {"id": "d", "name": "D", "terrain": "land", "supply_center": False},
            {"id": "sea", "name": "Havet", "terrain": "sea", "supply_center": False},
        ]}
        self.setup = {"schema_version": 1,
                      "nations": [{"id": "nation-uuid-1", "name": "Norge", "color": "#cc0000"},
                                  {"id": "nation-uuid-2", "name": "Sverige", "color": "#0000cc"}],
                      "territories": {"a": "nation-uuid-1", "b": "nation-uuid-1", "c": "nation-uuid-2"},
                      "homes": {"a": "nation-uuid-1", "b": "nation-uuid-1", "c": "nation-uuid-2"},
                      "supply_centers": {"a": "nation-uuid-1", "b": "nation-uuid-1", "c": "nation-uuid-2"},
                      "units": []}

    def player_rules(self):
        rules = default_rules(self.board, self.setup)
        rules["start_units"]["mode"] = "players"
        return rules

    def test_empty_unit_setup_uses_owned_home_centers_without_changing_source(self):
        before = deepcopy(self.setup)
        actual = inherited_start_configuration(self.board, self.setup)
        self.assertEqual(actual["nation-uuid-1"], {"count": 2, "allowed": ["a", "b"]})
        self.assertEqual(actual["nation-uuid-2"], {"count": 1, "allowed": ["c"]})
        self.assertEqual(self.setup, before)

    def test_center_owned_by_another_country_is_not_silently_reassigned(self):
        self.setup["supply_centers"]["b"] = "nation-uuid-2"
        before = deepcopy(self.setup)
        actual = validate_rules(self.player_rules(), self.board, self.setup)
        self.assertEqual(actual["start_units"]["nations"]["nation-uuid-1"],
                         {"count": 1, "allowed": ["a"]})
        self.assertEqual(actual["start_units"]["nations"]["nation-uuid-2"],
                         {"count": 1, "allowed": ["c"]})
        self.assertEqual(self.setup, before)

    def test_explicit_unit_places_win_over_extra_home_centers_and_strip_named_coast(self):
        self.setup["units"] = [{"nation": "nation-uuid-1", "region": "b/south", "type": "Fleet"},
                               {"nation": "nation-uuid-2", "region": "d", "type": "Army"}]
        before = deepcopy(self.setup)
        actual = validate_rules(self.player_rules(), self.board, self.setup)
        self.assertEqual(actual["start_units"]["nations"]["nation-uuid-1"],
                         {"count": 1, "allowed": ["b"]})
        self.assertEqual(actual["start_units"]["nations"]["nation-uuid-2"],
                         {"count": 1, "allowed": ["d"]})
        self.assertEqual(self.setup, before)

    def test_stale_party_overrides_cannot_add_places_or_trigger_the_reported_count_error(self):
        before = deepcopy(self.setup)
        rules = self.player_rules()
        rules["start_units"]["nations"]["nation-uuid-1"] = {"count": 999, "allowed": ["c", "d", "sea"]}
        rules["start_units"]["nations"]["unknown-nation"] = {"count": 3, "allowed": []}
        actual = validate_rules(rules, self.board, self.setup)
        self.assertEqual(actual["start_units"]["nations"], inherited_start_configuration(self.board, self.setup))
        self.assertEqual(actual["start_units"]["nations"]["nation-uuid-1"],
                         {"count": 2, "allowed": ["a", "b"]})
        self.assertEqual(self.setup, before)

    def test_missing_inherited_places_names_the_country_and_the_setup_fix(self):
        self.setup["supply_centers"]["a"] = "nation-uuid-2"
        self.setup["supply_centers"]["b"] = "nation-uuid-2"
        with self.assertRaises(ValueError) as caught:
            validate_rules(self.player_rules(), self.board, self.setup)
        self.assertIn("Norge mangler startsteder i startoppsettet", str(caught.exception))
        self.assertNotIn("nation-uuid-1", str(caught.exception))

    def test_excess_preplaced_units_need_a_real_setup_fix_not_new_party_places(self):
        self.setup["units"] = [{"nation": "nation-uuid-2", "region": "c", "type": "Army"},
                               {"nation": "nation-uuid-2", "region": "d", "type": "Army"}]
        with self.assertRaisesMessage(ValueError, "Sverige har 2 startenheter i startoppsettet, men bare 1 eide SC"):
            validate_rules(self.player_rules(), self.board, self.setup)

    def test_sea_start_fleet_stays_usable_in_setup_mode_with_specific_players_mode_error(self):
        self.setup["units"] = [{"nation": "nation-uuid-1", "region": "sea", "type": "Fleet"}]
        before = deepcopy(self.setup)
        validate_rules(default_rules(self.board, self.setup), self.board, self.setup)
        with self.assertRaisesMessage(ValueError, "Norge: startoppsettet"):
            validate_rules(self.player_rules(), self.board, self.setup)
        self.assertEqual(self.setup, before)

    def test_conflicting_start_province_names_the_country(self):
        self.setup["units"] = [{"nation": "nation-uuid-1", "region": "a", "type": "Army"},
                               {"nation": "nation-uuid-2", "region": "a", "type": "Army"}]
        with self.assertRaisesMessage(ValueError, "Sverige: en startregion brukes også av et annet land"):
            validate_rules(self.player_rules(), self.board, self.setup)

    def test_running_party_keeps_frozen_places_after_source_units_are_cleared(self):
        rules = self.player_rules()
        rules["start_units"]["nations"]["nation-uuid-1"] = {"count": 1, "allowed": ["d"]}
        rules["timers"] = {"movement": 60, "retreat": 120, "build": 180}
        party = SimpleNamespace(map_snapshot=self.board, setup_snapshot=self.setup,
                                rules=rules, victory_sc=3, status="running")
        self.assertEqual(party_rules(party)["start_units"]["nations"]["nation-uuid-1"],
                         {"count": 1, "allowed": ["d"]})
        self.assertEqual(party_rules(party)["timers"], rules["timers"])
        self.assertEqual(deterministic_units(party, "nation-uuid-1"),
                         [{"nation": "nation-uuid-1", "region": "d", "type": "Army"}])
        self.assertEqual(validate_start_selection(party, "nation-uuid-1", [{"region": "d", "type": "Army"}]),
                         [{"nation": "nation-uuid-1", "region": "d", "type": "Army"}])
        with self.assertRaisesMessage(ValueError, "tillatte startsteder"):
            validate_start_selection(party, "nation-uuid-1", [{"region": "a", "type": "Army"}])


class LobbyStartPreselectionTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("preselect-organizer")
        self.alice = get_user_model().objects.create_user("preselect-alice")
        self.bob = get_user_model().objects.create_user("preselect-bob")
        self.source, self.setup = fixtures.fixture_setup(self.owner, region_count=4, nation_count=2)
        self.setup.map_rules["regions"][1]["terrain"] = "coast"
        self.setup.setup_data["units"] = []
        for field in ("homes", "supply_centers", "territories"):
            self.setup.setup_data[field] = {"r0": "country0", "r1": "country0", "r2": "country1"}
        self.setup.save()
        self.selection = [{"region": "r0", "type": "Army"}, {"region": "r1", "type": "Fleet"}]

    def party(self, **changes):
        from .party_service import open_registration
        return open_registration(fixtures.fixture_draft(self.owner, self.source, self.setup,
                                                       start_units_mode="players", **changes).pk, self.owner)

    def test_chosen_country_can_save_from_waiting_lobby_and_engine_preserves_choices(self):
        from .party_service import join_party, start_party, submit_start_units
        from .party_rules import resolve_start_units
        party = self.party()
        source_before, setup_before = deepcopy(self.source.map_data), deepcopy(self.setup.setup_data)
        join_party(party.pk, self.alice, nation="country0")
        join_party(party.pk, self.bob, nation="country1")
        submit_start_units(party.pk, self.alice, "country0", self.selection)
        party.refresh_from_db()
        self.assertEqual(party.status, "waiting")
        self.assertEqual(party.start_selections["country0"][1],
                         {"region": "r1", "type": "Fleet", "nation": "country0"})
        self.client.force_login(self.alice)
        lobby_url = reverse("party_lobby", kwargs={"party_id": party.pk})
        page = self.client.get(lobby_url)
        self.assertFalse(page.context["can_choose_start_units"])
        self.assertTrue(page.context["start_units_saved"])
        self.assertTrue(page.context["start_units_preselection"])
        self.assertContains(page, 'id="party-start-selection-saved"')
        self.assertNotContains(page, 'name="start_unit_r0"')
        page = self.client.get(lobby_url + "?info=1&edit_start=1")
        self.assertTrue(page.context["can_choose_start_units"])
        self.assertContains(page, 'value="Fleet:r1" selected')
        self.assertContains(page, 'name="start_unit_r0"')
        self.assertNotContains(page, 'name="start_unit_r2"')
        response = self.client.post(reverse("party_start_units", kwargs={"party_id": party.pk}),
                                    {"start_unit_r0": "Army:r0", "start_unit_r1": "Fleet:r1"})
        self.assertEqual(response.status_code, 302)
        party = start_party(party.pk, self.owner)
        self.assertEqual(party.position_data["phase"]["type"], "StartUnits")
        self.assertEqual(party.start_selections["country0"][1]["type"], "Fleet")
        resolve_start_units(party)
        party.refresh_from_db()
        self.assertEqual(party.position_data["phase"]["type"], "Movement")
        self.assertEqual(party.position_data["units"]["r1"], {"nation": "country0", "type": "Fleet"})
        self.source.refresh_from_db(); self.setup.refresh_from_db()
        self.assertEqual(self.source.map_data, source_before)
        self.assertEqual(self.setup.setup_data, setup_before)

    def test_other_participants_and_organizer_cannot_submit_for_the_chosen_country(self):
        from .party_service import join_party, submit_start_units
        party = self.party()
        join_party(party.pk, self.alice, nation="country0")
        join_party(party.pk, self.bob, nation="country1")
        for user in (self.bob, self.owner):
            with self.assertRaises(PermissionError):
                submit_start_units(party.pk, user, "country0", self.selection)
        party.refresh_from_db()
        self.assertEqual(party.start_selections, {})

    def test_leaving_clears_old_choices_before_another_participant_claims_country(self):
        from .party_service import join_party, leave_party, submit_start_units
        party = self.party()
        join_party(party.pk, self.alice, nation="country0")
        submit_start_units(party.pk, self.alice, "country0", self.selection)
        leave_party(party.pk, self.alice)
        join_party(party.pk, self.bob, nation="country0")
        party.refresh_from_db()
        self.assertNotIn("country0", party.start_selections)
        self.client.force_login(self.bob)
        page = self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}))
        self.assertTrue(page.context["can_choose_start_units"])
        self.assertTrue(all(not row["selected"] for row in page.context["start_unit_rows"]))

    def test_random_assignment_explains_that_country_selection_comes_after_start(self):
        from .party_service import join_party, submit_start_units
        party = self.party(assignment="random")
        join_party(party.pk, self.alice)
        with self.assertRaisesMessage(ValueError, "Landet tildeles tilfeldig ved start"):
            submit_start_units(party.pk, self.alice, None, [])
        self.client.force_login(self.alice)
        page = self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}))
        self.assertTrue(page.context["start_units_waiting_assignment"])
        self.assertFalse(page.context["can_choose_start_units"])
        self.assertEqual(page.context["start_unit_rows"], [])

    def test_adaptation_keeps_valid_preselections_and_blocks_incompatible_new_places(self):
        from .party_service import adapt_party, adaptation_details, join_party, submit_start_units
        party = self.party()
        join_party(party.pk, self.alice, nation="country0")
        submit_start_units(party.pk, self.alice, "country0", self.selection)
        party.refresh_from_db()
        candidate = StartSetup.objects.create(owner=self.owner, map_template=self.source, name="Nytt kompatibelt oppsett",
                                              map_name=self.setup.map_name, map_rules=deepcopy(self.setup.map_rules),
                                              map_geometry=deepcopy(self.setup.map_geometry), setup_data=deepcopy(self.setup.setup_data))
        candidate.setup_data["territories"]["r3"] = "country0"
        candidate.save()
        self.assertTrue(adaptation_details(party, candidate)["changed"])
        party = adapt_party(party.pk, self.owner, candidate.pk,
                            party_revision=party.admission_revision, setup_revision=candidate.revision)
        before = (deepcopy(party.setup_snapshot), deepcopy(party.rules), deepcopy(party.start_selections), party.admission_revision)
        candidate.setup_data["homes"].pop("r0")
        candidate.setup_data["homes"]["r3"] = "country0"
        candidate.setup_data["supply_centers"]["r3"] = "country0"
        candidate.revision += 1
        candidate.save()
        with self.assertRaisesMessage(ValueError, "Land 0 har lagrede startenheter som ikke passer"):
            adaptation_details(party, candidate)
        with self.assertRaisesMessage(ValueError, "Land 0 har lagrede startenheter som ikke passer"):
            adapt_party(party.pk, self.owner, candidate.pk,
                        party_revision=party.admission_revision, setup_revision=candidate.revision)
        party.refresh_from_db()
        self.assertEqual((party.setup_snapshot, party.rules, party.start_selections, party.admission_revision), before)

    def test_waiting_legacy_places_are_replaced_and_explicit_places_freeze_before_units_clear(self):
        from .party_service import join_party, start_party, submit_start_units
        self.setup.setup_data["units"] = [{"nation": "country0", "region": "r1", "type": "Fleet"},
                                           {"nation": "country1", "region": "r2", "type": "Army"}]
        self.setup.save()
        party = self.party()
        party.rules["start_units"]["nations"]["country0"] = {"count": 2, "allowed": ["r0", "r1"]}
        party.save()
        self.assertEqual(party_rules(party)["start_units"]["nations"]["country0"],
                         {"count": 1, "allowed": ["r1"]})
        join_party(party.pk, self.alice, nation="country0")
        join_party(party.pk, self.bob, nation="country1")
        with self.assertRaisesMessage(ValueError, "Velg nøyaktig 1 startenheter"):
            submit_start_units(party.pk, self.alice, "country0", self.selection)
        submit_start_units(party.pk, self.alice, "country0", [{"region": "r1", "type": "Fleet"}])
        party = start_party(party.pk, self.owner)
        self.assertEqual(party.setup_snapshot["units"], [])
        party.refresh_from_db()
        self.assertEqual(party.rules["start_units"]["nations"]["country0"],
                         {"count": 1, "allowed": ["r1"]})
        self.assertEqual(party_rules(party)["start_units"]["nations"]["country0"],
                         {"count": 1, "allowed": ["r1"]})

    def test_incompatible_legacy_preselection_blocks_start_before_entering_running_phase(self):
        from .party_service import join_party, start_party, submit_start_units
        party = self.party()
        join_party(party.pk, self.alice, nation="country0")
        join_party(party.pk, self.bob, nation="country1")
        party.refresh_from_db()
        party.rules["start_units"]["nations"]["country0"] = {"count": 1, "allowed": ["r3"]}
        party.start_selections = {"country0": [{"region": "r3", "type": "Army", "nation": "country0"}]}
        party.save()
        before = deepcopy(party.rules), deepcopy(party.start_selections), party.admission_revision
        with self.assertRaisesMessage(ValueError, "Land 0 har lagrede startenheter som ikke passer startoppsettet"):
            start_party(party.pk, self.owner)
        party.refresh_from_db()
        self.assertEqual(party.status, "waiting")
        self.assertEqual(party.position_data, {})
        self.assertIsNone(party.phase_deadline)
        self.assertEqual((party.rules, party.start_selections, party.admission_revision), before)
        submit_start_units(party.pk, self.alice, "country0", self.selection)
        self.assertEqual(start_party(party.pk, self.owner).status, "running")
