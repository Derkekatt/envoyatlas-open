"""Durable ordinary-player admission, discovery and direct game entry."""
from copy import deepcopy
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone

from .gameplay import phase_key, readiness, set_ready
from .models import Party, PartyParticipant
from .party_service import (join_party, open_registration, start_party,
                            start_selection_status, submit_start_units)
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianClient, NorwegianTestCase


class DurablePartyFlowTests(NorwegianTestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.password = "Ordinary-test-login-61111"
        cls.owner = users.create_user("flow-owner", password=cls.password)
        cls.player = users.create_user("flow-player", password=cls.password)
        cls.outsider = users.create_user("flow-outsider", password=cls.password)
        cls.board, cls.setup = fixture_setup(cls.owner, region_count=4, nation_count=2)

    def party(self, **changes):
        return open_registration(fixture_draft(self.owner, self.board, self.setup, **changes).pk, self.owner)

    @staticmethod
    def units(nation, region):
        return [{"nation": nation, "region": region, "type": "Army"}]

    def joined(self, *, players=True):
        party = self.party(start_units_mode="players" if players else "setup")
        join_party(party.pk, self.owner, nation="country0")
        join_party(party.pk, self.player, nation="country1")
        return party

    def test_mine_has_created_and_joined_games_of_every_status_and_never_unrelated(self):
        owned = [self.party(name="Owned " + status) for status in ("waiting", "running", "finished", "cancelled")]
        for game, status in zip(owned, ("waiting", "running", "finished", "cancelled")):
            Party.objects.filter(pk=game.pk).update(status=status)
        other = self.party(name="Private joined", access="password", party_password="private-fixture")
        Party.objects.filter(pk=other.pk).update(owner=self.outsider)
        join_party(other.pk, self.owner, nation="country0", password="private-fixture")
        unrelated = self.party(name="Unrelated public")
        Party.objects.filter(pk=unrelated.pk).update(owner=self.outsider)
        self.client.force_login(self.owner)
        page = self.client.get(reverse("party_mine"))
        self.assertEqual(page.status_code, 200)
        self.assertTrue(page.context["own_only"])
        self.assertEqual(page.context["catalog_total"], 5)
        self.assertEqual({row.pk for row in page.context["parties"]}, {item.pk for item in [*owned, other]})
        self.assertNotContains(page, unrelated.name)
        filtered = self.client.get(reverse("party_mine"), {"status": "finished"})
        self.assertEqual(filtered.context["catalog_total"], 1)
        self.assertEqual(filtered.context["parties"][0].name, "Owned finished")
        self.assertEqual(self.client.get(reverse("party_mine"), {"category": "published"}).context["catalog_total"], 5)

    def test_mine_is_paginated_and_creator_menu_still_resumes_drafts(self):
        for number in range(15):
            self.party(name=f"Mine game {number:02}")
        self.client.force_login(self.owner)
        page = self.client.get(reverse("party_mine"))
        section = page.context["catalog_sections"][0]
        self.assertEqual(section["count"], 15)
        self.assertEqual(len(section["items"]), 12)
        self.assertTrue(section["next_url"])
        self.assertEqual(len(self.client.get(section["next_url"]).context["parties"]), 3)
        self.assertTemplateUsed(self.client.get(reverse("party_menu")), "home/party_creation.html")

    def test_password_party_is_visible_to_members_but_not_unrelated_players(self):
        game = self.party(access="password", party_password="private-fixture")
        join_party(game.pk, self.player, nation="country1", password="private-fixture")
        self.client.force_login(self.player)
        self.assertContains(self.client.get(reverse("party_mine")), game.name)
        self.client.force_login(self.outsider)
        self.assertNotContains(self.client.get(reverse("party_find")), game.name)
        self.assertNotContains(self.client.get(reverse("party_mine")), game.name)

    def test_filter_tags_translate_fixed_values_and_keep_query_values_technical(self):
        from django.test import Client
        game = self.party()
        client = Client(HTTP_ACCEPT_LANGUAGE="en-GB")
        client.force_login(self.owner)
        response = client.get(reverse("party_mine"), {"status": "waiting", "spectators": "no"})
        self.assertEqual(response.context["catalog_total"], 1)
        self.assertEqual(response.context["catalog_status"], "waiting")
        self.assertEqual(response.context["catalog_spectators"], "no")
        values = {str(row["value"]) for row in response.context["catalog_active_filters"]}
        self.assertNotIn("waiting", values)
        self.assertNotIn("no", values)
        self.assertNotIn("Venter på spillere", values)
        self.assertNotIn("Ingen offentlig tilskuertilgang", values)

    def test_active_member_enters_play_and_explicit_info_remains_available(self):
        game = start_party(self.joined(players=False).pk, self.owner)
        self.client.force_login(self.player)
        entry = reverse("party_lobby", args=[game.pk])
        self.assertRedirects(self.client.get(entry), reverse("party_play", args=[game.pk]), fetch_redirect_response=False)
        self.assertEqual(self.client.get(entry + "?info=1").status_code, 200)
        self.assertEqual(self.client.get(reverse("party_play", args=[game.pk])).status_code, 200)
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(entry).status_code, 403)
        self.assertEqual(self.client.get(reverse("party_play", args=[game.pk])).status_code, 403)

    def test_owner_without_player_seat_stays_on_information_page(self):
        game = self.party()
        join_party(game.pk, self.player, nation="country0")
        join_party(game.pk, self.outsider, nation="country1")
        start_party(game.pk, self.owner)
        self.client.force_login(self.owner)
        page = self.client.get(reverse("party_lobby", args=[game.pk]))
        self.assertEqual(page.status_code, 200)
        self.assertIsNone(page.context["participant"])
        self.assertFalse(page.context["can_choose_start_units"])

    def test_waiting_player_is_sent_to_remaining_setup_instead_of_empty_play_screen(self):
        game = self.joined()
        self.client.force_login(self.player)
        self.assertRedirects(self.client.get(reverse("party_play", args=[game.pk])),
                             reverse("party_lobby", args=[game.pk]), fetch_redirect_response=False)

    def test_confirmed_start_choices_remain_saved_and_only_explicit_edit_reopens_form(self):
        game = self.joined()
        units = self.units("country0", "r0")
        submit_start_units(game.pk, self.owner, "country0", units)
        self.client.force_login(self.owner)
        entry = reverse("party_lobby", args=[game.pk])
        for _ in range(2):
            page = self.client.get(entry)
            self.assertTrue(page.context["start_units_saved"])
            self.assertFalse(page.context["can_choose_start_units"])
            self.assertEqual(page.context["start_unit_saved_count"], 1)
        page = self.client.get(entry + "?info=1&edit_start=1")
        self.assertTrue(page.context["can_choose_start_units"])
        self.assertEqual(page.context["start_unit_rows"][0]["selected"], "Army:r0")
        game = start_party(game.pk, self.owner)
        self.assertEqual(game.position_data["phase"]["type"], "StartUnits")
        page = self.client.get(entry + "?info=1")
        self.assertTrue(page.context["start_units_saved"])
        self.assertFalse(page.context["can_choose_start_units"])
        game.refresh_from_db()
        self.assertEqual(game.start_selections["country0"], units)

    def test_all_preconfirmed_choices_are_used_without_another_start_selection_phase(self):
        game = self.joined()
        first, second = self.units("country0", "r0"), self.units("country1", "r1")
        submit_start_units(game.pk, self.owner, "country0", first)
        submit_start_units(game.pk, self.player, "country1", second)
        game = start_party(game.pk, self.owner)
        self.assertEqual(game.position_data["phase"]["type"], "Movement")
        self.assertEqual(game.setup_snapshot["units"], [*first, *second])
        self.assertEqual(game.position_data["units"]["r0"], {"nation": "country0", "type": "Army"})
        self.assertEqual(game.position_data["units"]["r1"], {"nation": "country1", "type": "Army"})
        self.assertEqual(game.start_selections, {"country0": first, "country1": second})
        self.assertEqual(game.movement_count, 0)

    def test_unchanged_start_submission_does_not_cancel_readiness(self):
        game = start_party(self.joined().pk, self.owner)
        units = self.units("country0", "r0")
        submit_start_units(game.pk, self.owner, "country0", units)
        set_ready(game.pk, self.owner, "country0", phase_key(game))
        submit_start_units(game.pk, self.owner, "country0", units)
        game.refresh_from_db()
        self.assertIn("country0", readiness(game)["ready_nations"])

    def test_repeated_join_post_reuses_existing_country_and_never_requests_password_again(self):
        game = self.party(access="password", party_password="private-fixture", start_units_mode="players")
        member = join_party(game.pk, self.player, nation="country1", password="private-fixture")
        selected = self.units("country1", "r1")
        submit_start_units(game.pk, self.player, "country1", selected)
        self.client.force_login(self.player)
        response = self.client.post(reverse("party_join", args=[game.pk]), {"nation": "country0"})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(join_party(game.pk, self.player, nation="country0").pk, member.pk)
        self.assertEqual(PartyParticipant.objects.filter(party=game, user=self.player).count(), 1)
        member.refresh_from_db(); game.refresh_from_db()
        self.assertEqual(member.nation, "country1")
        self.assertEqual(game.start_selections["country1"], selected)

    def test_real_password_login_logout_and_reentry_keep_country_and_start_placement(self):
        game = self.joined()
        units = self.units("country1", "r1")
        submit_start_units(game.pk, self.player, "country1", units)
        client = NorwegianClient()
        self.assertTrue(client.login(username=self.player.username, password=self.password))
        entry = reverse("party_lobby", args=[game.pk])
        self.assertTrue(client.get(entry).context["start_units_saved"])
        client.post(reverse("logout"))
        self.assertEqual(client.get(entry).status_code, 302)
        self.assertTrue(client.login(username=self.player.username, password=self.password))
        self.assertTrue(client.get(entry).context["start_units_saved"])
        game.refresh_from_db()
        self.assertEqual(game.participants.get(user=self.player).nation, "country1")
        self.assertEqual(game.start_selections["country1"], units)

    def test_invalid_saved_choice_is_explained_without_silent_replacement(self):
        game = self.joined()
        broken = self.units("country0", "r3")
        game.start_selections = {"country0": broken}
        game.save(update_fields=["start_selections"])
        state = start_selection_status(game, "country0")
        self.assertFalse(state["saved"])
        self.assertIn("passer ikke", state["problem"])
        game.refresh_from_db()
        self.assertEqual(game.start_selections["country0"], broken)

    def test_simple_order_view_is_explicit_and_stays_selected_after_post(self):
        game = start_party(self.joined(players=False).pk, self.owner)
        self.client.force_login(self.player)
        entry = reverse("party_play", args=[game.pk])
        self.assertFalse(self.client.get(entry).context["simple_play_view"])
        self.assertTrue(self.client.get(entry + "?view=orders").context["simple_play_view"])
        result = self.client.post(entry + "?view=orders", {"kind": "hold", "from": "r1", "phase_key": phase_key(game)})
        self.assertRedirects(result, entry + "?view=orders", fetch_redirect_response=False)

