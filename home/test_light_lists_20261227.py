"""Lists of setups and games never fetch the maps themselves (27 December 2026).

Four visitors who opened the practice page at the same time stopped the site
for three minutes: every visit fetched all the official maps whole. These tests
look at what the pages really ask the database for.
"""
import re
from copy import deepcopy
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext, override_settings
from django.urls import reverse

from .catalog import available_setups, setup_choices
from .catalog_models import CatalogPreview
from .models import Party, PartyDraft
from .test_discord_20261208 import GUILD, SETTINGS, person, signed
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianTestCase as TestCase

SETUP_MAPS = {"home_startsetup.map_rules", "home_startsetup.map_geometry", "home_startsetup.published_data", "home_startsetup.setup_data"}
SOURCE_MAPS = {"home_maptemplate.map_data", "home_maptemplate.geometry_data", "home_maptemplate.published_data", "home_maptemplate.editor_state"}
GAME_MAPS = {"home_party.geometry_snapshot"}


def fetched(queries):
    """Columns that are really returned; a column inside a function follows a parenthesis."""
    return {f"{table}.{column}" for query in queries
            for table, column in re.findall(r'(?:SELECT |DISTINCT |, )"(\w+)"\."(\w+)"(?=, | FROM )', query["sql"].replace(", ", ", , "))}


class ThreeOfficialSetups(TestCase):
    def setUp(self):
        users = get_user_model()
        self.maker = users.objects.create_user("maker", password="testpassword")
        self.reader = users.objects.create_user("reader", password="testpassword")
        self.setups = []
        for number in range(3):
            source, setup = fixture_setup(self.maker, region_count=6, nation_count=2 + number)
            setup.is_shared = setup.is_builtin = True
            setup.published_data = {"name": f"Offisielt {number}", "description": "Om kartet", "map_name": setup.map_name, "map_rules": setup.map_rules,
                                    "map_geometry": setup.map_geometry, "setup_data": setup.setup_data, "revision": 1,
                                    "published_at": "2026-12-27T12:00:00+00:00"}
            setup.save()
            self.setups.append(setup)


class LightListTests(ThreeOfficialSetups):
    def asks_for(self, path, *, user=None):
        client = self.client_class()
        if user:
            client.force_login(user)
        self.assertEqual(client.get(path).status_code, 200)  # The first visit may make a preview.
        with CaptureQueriesContext(connection) as queries:
            response = client.get(path)
        self.assertEqual(response.status_code, 200, path)
        return fetched(queries.captured_queries), response

    def test_the_helper_sees_a_fetched_map(self):
        with CaptureQueriesContext(connection) as queries:
            list(type(self.setups[0]).objects.select_related("map_template"))
        self.assertLessEqual(SETUP_MAPS | SOURCE_MAPS, fetched(queries.captured_queries))

    def test_pages_with_lists_of_setups_fetch_no_maps(self):
        chosen = f"{reverse('practice_home')}?setup={self.setups[1].pk}"
        detail = reverse("catalog_detail", kwargs={"kind": "setup", "target_id": self.setups[1].pk})
        for path, users in ((reverse("practice_home"), (None, self.reader, self.maker)), (chosen, (None, self.reader)),
                            (reverse("setup_list"), (self.reader, self.maker)), (detail, (self.reader, self.maker))):
            for user in users:
                with self.subTest(path=path, user=str(user)):
                    self.assertFalse(self.asks_for(path, user=user)[0] & (SETUP_MAPS | SOURCE_MAPS))

    def test_the_new_game_page_fetches_no_maps_before_one_is_chosen(self):
        draft = PartyDraft.objects.create(owner=self.reader, step=2)
        self.client.force_login(self.reader)
        page = reverse("party_wizard", args=[draft.pk])
        self.client.get(page)
        with CaptureQueriesContext(connection) as queries:
            self.assertContains(self.client.get(page), "Offisielt 1")
        # The draft's own (empty) choice is one joined row; nothing else may fetch maps.
        self.assertFalse(fetched(row for row in queries.captured_queries if "home_partydraft" not in row["sql"]) & (SETUP_MAPS | SOURCE_MAPS))
        with CaptureQueriesContext(connection) as queries:
            self.client.post(page, {"step": 2, "action": "next", "setup": str(self.setups[2].pk)})
        self.assertFalse(fetched(row for row in queries.captured_queries if "home_partydraft" not in row["sql"]) & SOURCE_MAPS)
        draft.refresh_from_db()
        self.assertEqual((draft.setup_id, draft.map_template_id, draft.step), (self.setups[2].pk, self.setups[2].map_template_id, 3))

    def test_the_list_of_games_reads_a_drawn_map_once(self):
        from . import party_catalog
        source, setup = fixture_setup(self.maker, nation_count=2)
        from .party_service import open_registration
        party = open_registration(fixture_draft(self.maker, source, setup).pk, self.maker)
        party_catalog._PARTY_BASES.clear()
        found, response = self.asks_for(reverse("party_find"), user=self.reader)
        self.assertContains(response, party.name)
        self.assertIn(str(party.pk), party_catalog._PARTY_BASES)
        self.assertFalse(found & GAME_MAPS)
        self.assertContains(response, "<path")

    def test_the_catalogue_and_the_practice_page_share_one_preview(self):
        self.client.force_login(self.reader)
        self.client.get(reverse("setup_list"))
        stamps = dict(CatalogPreview.objects.filter(kind="setup", scope="public").values_list("target_id", "stamp"))
        self.assertEqual(set(stamps), {setup.pk for setup in self.setups})
        with patch("home.catalog._compute_card", side_effect=AssertionError("made again")):
            for setup in self.setups:
                self.assertContains(self.client.get(reverse("practice_home"), {"setup": str(setup.pk)}), "<svg")
        self.assertEqual(dict(CatalogPreview.objects.filter(kind="setup", scope="public").values_list("target_id", "stamp")), stamps)

    def test_newer_private_edits_stay_private(self):
        setup = self.setups[0]
        setup.is_builtin = False
        setup.name = "Hemmelig arbeidsnavn"
        setup.setup_data = deepcopy(setup.setup_data)
        setup.setup_data["nations"][0]["name"] = "Hemmelig land"
        setup.save()
        self.client.force_login(self.reader)
        page = self.client.get(reverse("practice_home"), {"setup": str(setup.pk)})
        self.assertContains(page, "Offisielt 0")
        self.assertContains(page, "Land 0")
        self.assertNotContains(page, "Hemmelig")
        self.client.force_login(self.maker)
        own = self.client.get(reverse("practice_home"), {"setup": str(setup.pk)})
        self.assertContains(own, "Hemmelig arbeidsnavn")
        self.assertContains(own, "Hemmelig land")

    def test_a_practice_game_still_gets_the_whole_published_map(self):
        self.client.force_login(self.reader)
        self.client.post(reverse("practice_home"), {"setup": str(self.setups[2].pk), "nation": "country1", "level": "easy"})
        party = Party.objects.get()
        self.assertEqual(party.geometry_snapshot, self.setups[2].published_data["map_geometry"])
        self.assertEqual(len(party.setup_snapshot["nations"]), 4)
        self.assertEqual(party.setup_name, "Offisielt 2")

    def test_the_rows_leave_the_maps_in_the_database(self):
        row = setup_choices(self.reader).first()
        self.assertLessEqual({"map_rules", "map_geometry", "published_data", "setup_data"}, row.get_deferred_fields())
        for item in (row, available_setups(self.reader).first()):
            self.assertLessEqual({"map_data", "geometry_data", "published_data", "editor_state"}, item.map_template.get_deferred_fields())


@override_settings(**SETTINGS)
class DiscordSetupListTests(ThreeOfficialSetups):
    """Discord asks for the list again for every letter that is typed."""

    def typed(self, text, discord_id="31"):
        return {"type": 4, "token": "t", "guild_id": GUILD, "channel_id": "901", "locale": "no",
                "member": {"user": person(discord_id), "permissions": "0"},
                "data": {"name": "diplomacy", "options": [{"type": 1, "name": "new", "options": [
                    {"name": "setup", "value": text, "focused": True}]}]}}

    def test_names_and_countries_without_the_maps(self):
        with CaptureQueriesContext(connection) as queries:
            choices = signed(self.client, self.typed("")).json()["data"]["choices"]
        self.assertEqual(choices, [{"name": f"Offisielt {number} ({2 + number} land)", "value": str(setup.pk)} for number, setup in enumerate(self.setups)])
        self.assertFalse(fetched(queries.captured_queries) & (SETUP_MAPS | SOURCE_MAPS))
        found = signed(self.client, self.typed("sielt 1")).json()["data"]["choices"]
        self.assertEqual([row["value"] for row in found], [str(self.setups[1].pk)])
