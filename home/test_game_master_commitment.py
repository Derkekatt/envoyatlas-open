"""The game master role and the commitment score (requested 19 November 2026).

Real GoDip phases on a small temporary board; ordinary test databases only.
"""
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from .chat_models import ChatConversation
from .commitment import MAXIMUM, admission_problem, commitment_score, record_round
from .commitment_models import CommitmentRecord
from .game_master import end_phase_now, extend_deadline, is_game_master, remove_player
from .gameplay import phase_key, process_phase, set_ready
from .inactivity import phase_activity
from .models import Party, PartyEvent, PartyParticipant
from .party_forms import PartySettingsForm
from .party_service import join_party, open_registration, surrender_causes, update_settings
from .system_messages import render_system_message
from .test_parties import fixture_draft, fixture_setup, settings_data
from .test_round_20261118_chat_inactive import GameMixin
from .testing_helpers import NorwegianTestCase as TestCase


class GameMasterTests(GameMixin, TestCase):
    def setUp(self):
        self.owner, self.alice, self.bob, self.carol = self.users("gm", "alice", "bob", "carol")
        self.board, self.setup = fixture_setup(self.owner, region_count=6, nation_count=3)

    def start(self, **changes):
        changes.setdefault("game_master", True)
        return self.game(self.board, self.setup, [(self.alice, "country0"), (self.bob, "country1"), (self.carol, "country2")], **changes)

    def tools(self, party, action, **data):
        party.refresh_from_db()
        data.setdefault("phase_key", phase_key(party))
        return self.client.post(reverse("party_game_master", kwargs={"party_id": party.pk, "action": action}), data)

    def common_texts(self, party):
        common = ChatConversation.objects.filter(party=party, kind="common").first()
        return list(common.messages.filter(kind="system").values_list("text", flat=True)) if common else []

    def test_the_setting_is_saved_and_shown_to_players(self):
        form = PartySettingsForm(settings_data(game_master=True), board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["rules"]["game_master"], {"enabled": True})
        party = open_registration(fixture_draft(self.owner, self.board, self.setup, game_master=True).pk, self.owner)
        self.client.force_login(self.carol)
        lobby = reverse("party_lobby", kwargs={"party_id": party.pk})
        self.assertContains(self.client.get(lobby), "Ja – arrangøren spiller ikke")
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        self.assertContains(self.client.get(lobby), "Yes – the organiser does not play")

    def test_the_game_master_never_takes_a_seat(self):
        party = open_registration(fixture_draft(self.owner, self.board, self.setup, game_master=True).pk, self.owner)
        with self.assertRaisesMessage(ValueError, "spilleder"):
            join_party(party.pk, self.owner, nation="country0")
        self.client.force_login(self.owner)
        response = self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}))
        self.assertContains(response, "Du er spilleder")
        self.assertNotContains(response, 'action="%s"' % reverse("party_join", kwargs={"party_id": party.pk}))
        # An organiser who already plays cannot switch to game master.
        other = open_registration(fixture_draft(self.owner, self.board, self.setup).pk, self.owner)
        join_party(other.pk, self.owner, nation="country0")
        data = settings_data(game_master=True, rules_version="1", victory_sc_enabled=True, victory_sc_target=4)
        _, form = update_settings(other.pk, self.owner, data)
        self.assertIn("game_master", form.errors)
        self.assertFalse(Party.objects.get(pk=other.pk).rules.get("game_master", {}).get("enabled"))

    def test_extend_the_deadline(self):
        party = self.start()
        before = party.phase_deadline
        self.client.force_login(self.owner)
        lobby = self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}))
        self.assertContains(lobby, "data-game-master-tools")
        response = self.tools(party, "extend", amount="2", unit="days")
        self.assertEqual(response.status_code, 302)
        party.refresh_from_db()
        self.assertEqual(party.phase_deadline, before + timedelta(days=2))
        notice = self.common_texts(party)[-1]
        self.assertTrue(notice.startswith("Spillederen forlenget fristen. Ny frist: "))
        self.assertTrue(PartyEvent.objects.filter(party=party, kind="game_master", message=notice).exists())
        with override("en-gb"):
            self.assertTrue(render_system_message(notice).startswith("The game master extended the deadline. New deadline: "))
        for bad in ({"amount": "8", "unit": "days"}, {"amount": "0", "unit": "hours"}, {"amount": "x", "unit": "hours"}, {"amount": "1", "unit": "weeks"}):
            self.tools(party, "extend", **bad)
            party.refresh_from_db()
            self.assertEqual(party.phase_deadline, before + timedelta(days=2))
        self.tools(party, "extend", amount="1", unit="hours", phase_key="0" * 64)
        party.refresh_from_db()
        self.assertEqual(party.phase_deadline, before + timedelta(days=2))

    def test_process_the_phase_now(self):
        party = self.start()
        self.order(party, self.alice, "country0", {"kind": "hold", "from": "r0"})
        self.client.force_login(self.owner)
        self.tools(party, "advance")  # without the confirmation: nothing happens
        party.refresh_from_db()
        self.assertEqual(party.movement_count, 0)
        self.tools(party, "advance", confirm="yes")
        party.refresh_from_db()
        self.assertEqual(party.movement_count, 1)
        self.assertEqual(party.position_data["phase"]["season"], "Fall")
        self.assertIn("Spillederen behandlet fasen før fristen.", self.common_texts(party))

    def test_take_a_player_out(self):
        party = self.start()
        self.client.force_login(self.owner)
        carol = party.participants.get(user=self.carol)
        self.tools(party, "remove", participant=str(carol.pk), reason="", confirm="yes")
        self.assertIsNone(PartyParticipant.objects.get(pk=carol.pk).surrendered_at)
        self.tools(party, "remove", participant=str(carol.pk), reason="Har sluttet å svare.", confirm="yes")
        party.refresh_from_db()
        self.assertIsNotNone(PartyParticipant.objects.get(pk=carol.pk).surrendered_at)
        self.assertEqual(surrender_causes(party), {"country2": "game_master"})
        self.assertIn("Spillederen tok Land 2 ut av partiet. Begrunnelse: Har sluttet å svare.", self.common_texts(party))
        self.client.force_login(self.alice)
        self.assertContains(self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}) + "?info=1"), "Tatt ut av spillederen")

    def test_only_the_game_master_has_the_tools(self):
        party = self.start()
        for user in (self.alice, self.carol):
            self.client.force_login(user)
            self.assertEqual(self.tools(party, "advance", confirm="yes").status_code, 403)
            self.assertNotContains(self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}) + "?info=1"), "data-game-master-tools")
        with self.assertRaises(PermissionError):
            process_phase(party.pk, force=True, game_master=self.alice)
        party.refresh_from_db()
        self.assertEqual(party.movement_count, 0)
        # An ordinary organiser without the role has no tools either.
        ordinary = self.game(self.board, self.setup, [(self.alice, "country0"), (self.bob, "country1")], game_master=False)
        self.assertFalse(is_game_master(ordinary, self.owner))
        self.client.force_login(self.owner)
        self.assertEqual(self.tools(ordinary, "extend", amount="1", unit="hours").status_code, 403)

    def test_the_game_master_watches_the_game_screen(self):
        party = self.start()
        self.client.force_login(self.owner)
        response = self.client.get(reverse("party_play", kwargs={"party_id": party.pk}))
        self.assertContains(response, "data-game-master-banner")
        self.client.force_login(self.alice)
        self.assertNotContains(self.client.get(reverse("party_play", kwargs={"party_id": party.pk})), "data-game-master-banner")

    def test_service_functions_refuse_others(self):
        party = self.start()
        key = phase_key(party)
        with self.assertRaises(PermissionError):
            extend_deadline(party.pk, self.alice, amount=1, unit="hours", expected_phase=key)
        with self.assertRaises(PermissionError):
            end_phase_now(party.pk, self.bob, expected_phase=key)
        with self.assertRaises(PermissionError):
            remove_player(party.pk, self.carol, participant_id=party.participants.get(user=self.alice).pk, reason="x", expected_phase=key)


class CommitmentTests(GameMixin, TestCase):
    def setUp(self):
        self.owner, self.alice, self.bob, self.carol = self.users("owner", "alice", "bob", "carol")
        self.board, self.setup = fixture_setup(self.owner, region_count=6, nation_count=3)

    def start(self, **changes):
        return self.game(self.board, self.setup, [(self.alice, "country0"), (self.bob, "country1"), (self.carol, "country2")], **changes)

    def test_everyone_starts_at_100_and_missed_rounds_cost_10(self):
        self.assertEqual(commitment_score(self.alice), 100)
        party = self.start()
        self.order(party, self.alice, "country0", {"kind": "hold", "from": "r0"})
        set_ready(party.pk, self.bob, "country1", phase_key(party), now=party.phase_deadline - timedelta(seconds=5))
        party = self.process(party)
        self.assertEqual((commitment_score(self.alice), commitment_score(self.bob), commitment_score(self.carol)), (100, 100, 90))
        record = CommitmentRecord.objects.get(user=self.carol)
        self.assertEqual((record.reason, record.change, record.score, record.party_name), ("missed", -10, 90, party.name))
        # Active rounds bring it back, 2 at a time, never above 100.
        for expected in (92, 94):
            self.order(party, self.carol, "country2", {"kind": "hold", "from": "r2"})
            party = self.process(party)
            self.assertEqual(commitment_score(self.carol), expected)
        # Alice and Bob did nothing in the last two rounds: 100 - 10 - 10.
        self.assertEqual((commitment_score(self.alice), commitment_score(self.bob)), (80, 80))
        self.assertLessEqual(max(CommitmentRecord.objects.values_list("score", flat=True)), MAXIMUM)

    def test_never_below_zero_and_one_change_per_round(self):
        party = self.start()
        CommitmentRecord.objects.create(user=self.carol, party=None, phase_key="older", reason="missed", change=-10, score=4)
        party.refresh_from_db()
        activity = phase_activity(party, phase_key(party))
        record_round(party, phase_key(party), activity, now=timezone.now())
        record_round(party, phase_key(party), activity, now=timezone.now())
        self.assertEqual(commitment_score(self.carol), 0)
        self.assertEqual(CommitmentRecord.objects.filter(user=self.carol, party=party).count(), 1)

    def test_surrendered_players_and_test_games_are_not_counted(self):
        party = self.start()
        PartyParticipant.objects.filter(party=party, user=self.carol).update(surrendered_at=timezone.now())
        self.process(party)
        self.assertFalse(CommitmentRecord.objects.filter(user=self.carol).exists())
        Party.objects.filter(pk=party.pk).update(is_test=True)
        party.refresh_from_db()
        self.assertEqual(record_round(party, phase_key(party), phase_activity(party, phase_key(party)), now=timezone.now()), [])

    def test_administrators_are_left_out(self):
        admin = get_user_model().objects.create_superuser("commitment-admin", "", "unrelated-long-password")
        party = self.game(self.board, self.setup, [(admin, "country0"), (self.bob, "country1")])
        self.process(party)
        self.assertFalse(CommitmentRecord.objects.filter(user=admin).exists())
        self.assertEqual(commitment_score(admin), 100)
        CommitmentRecord.objects.create(user=admin, party=None, phase_key="old", reason="missed", change=-10, score=10)
        self.assertEqual(commitment_score(admin), 100)
        strict = open_registration(fixture_draft(self.owner, self.board, self.setup, commitment_minimum_enabled=True, commitment_minimum=100).pk, self.owner)
        self.assertEqual(admission_problem(strict, admin), "")
        join_party(strict.pk, admin, nation="country0")

    def test_a_game_can_require_a_minimum(self):
        CommitmentRecord.objects.create(user=self.carol, party=None, phase_key="old", reason="missed", change=-10, score=60)
        party = open_registration(fixture_draft(self.owner, self.board, self.setup, commitment_minimum_enabled=True, commitment_minimum=70).pk, self.owner)
        self.assertEqual(party.rules["commitment"], {"minimum": 70})
        with self.assertRaisesMessage(ValueError, "Partiet krever minst 70 i engasjement. Du har 60."):
            join_party(party.pk, self.carol, nation="country2")
        self.client.force_login(self.carol)
        lobby = reverse("party_lobby", kwargs={"party_id": party.pk})
        response = self.client.get(lobby)
        self.assertContains(response, "data-commitment-problem")
        self.assertNotContains(response, 'name="nation"')
        self.client.force_login(self.alice)
        response = self.client.get(lobby)
        self.assertContains(response, "Partiet krever minst 70 i engasjement. Ditt engasjement er 100.")
        self.assertNotContains(response, "data-commitment-problem")
        join_party(party.pk, self.alice, nation="country0")
        self.client.force_login(self.carol)
        catalog = self.client.get(reverse("party_find"))
        self.assertContains(catalog, "Krever minst 70 i engasjement")

    def test_account_page_shows_the_score_and_history(self):
        party = self.start()
        party = self.process(party)
        self.client.force_login(self.carol)
        response = self.client.get(reverse("account"))
        self.assertContains(response, "<strong>90</strong> av 100", html=False)
        self.assertContains(response, "-10 (ingen ordre)")
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        response = self.client.get(reverse("account"))
        self.assertContains(response, "Commitment")
        self.assertContains(response, "-10 (no orders)")
        admin = get_user_model().objects.create_superuser("commitment-viewer", "", "unrelated-long-password")
        from .testing_helpers import VerifiedAdminClient
        client = VerifiedAdminClient()
        client.force_login(admin)
        self.assertContains(client.get(reverse("account")), "Administratorer er ikke med i engasjementsordningen")

    def test_deleting_an_account_removes_its_history(self):
        from .account_deletion import delete_account
        CommitmentRecord.objects.create(user=self.carol, party=None, phase_key="old", reason="missed", change=-10, score=90)
        delete_account(self.carol)
        self.assertFalse(CommitmentRecord.objects.filter(user=self.carol).exists())
