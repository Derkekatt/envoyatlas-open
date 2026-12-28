"""The second round of 18 November 2026.

- Group chats without invitations (the invitation box covered "Send"), the
  conversion of invitations that were still waiting, and notifications.
- Surrender never holds the others back.
- The optional rule: surrender automatically after N movement rounds without
  orders.
- The administrator's forced surrender.

Real GoDip phases on small temporary boards; ordinary test databases only.
"""
from copy import deepcopy
from datetime import timedelta
from importlib import import_module
from pathlib import Path
import uuid

from django.apps import apps as django_apps
from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override
from shapely.geometry import box

from . import chat_service as chat
from .chat_models import ChatConversation, ChatInvitation, ChatMembership, ChatMessage
from .connections import recompute_connections
from .gameplay import phase_key, process_due_parties, process_phase, readiness, save_order, set_ready
from .inactivity import missed_rounds
from .models import MapTemplate, Party, PartyEvent
from .moderation_models import ModerationAction
from .party_forms import PartySettingsForm
from .party_rules import default_rules, validate_rules
from .party_service import join_party, open_registration, start_party, surrender_causes, surrender_party
from .social_models import UserBlock
from .system_messages import render_system_message
from .test_godip_export import topology_from_shapes
from .test_parties import fixture_draft, fixture_setup, settings_data
from .testing_helpers import NorwegianTestCase as TestCase, VerifiedAdminClient

ROOT = Path(__file__).resolve().parents[1]


def grid_setup(owner, layout, *, size=3):
    """A size x size grid of land regions (a region touches up to four others)."""
    map_id = uuid.uuid4()
    shapes = {f"r{i}": box((i % size) * 40, (i // size) * 40, (i % size) * 40 + 40, (i // size) * 40 + 40)
              for i in range(size * size)}
    geometry = topology_from_shapes(shapes, size * 40, size * 40)
    board_data = recompute_connections({"schema_version": 1, "id": str(map_id), "version": 1,
        "regions": [{"id": key, "name": key.upper(), "terrain": "land", "region_kind": "land",
                     "supply_center": True, "coast_override": "inland"} for key in shapes],
        "connections": []}, geometry)
    board = MapTemplate.objects.create(id=map_id, owner=owner, name="Rutenett", map_data=board_data, geometry_data=geometry)
    _, setup = fixture_setup(owner, source=board, region_count=size * size, nation_count=len(layout))
    data = deepcopy(setup.setup_data)
    data["territories"] = {region: nation for nation, region in layout.items()}
    data["supply_centers"] = dict(data["territories"])
    data["homes"] = dict(data["territories"])
    data["units"] = [{"region": region, "nation": nation, "type": "Army"} for nation, region in layout.items()]
    setup.setup_data = data
    setup.save(update_fields=["setup_data"])
    return board, setup


class GameMixin:
    def users(self, *names):
        model = get_user_model()
        return [model.objects.create_user(f"r18-{name}") for name in names]

    def game(self, board, setup, players, **settings_changes):
        draft = fixture_draft(self.owner, board, setup, **settings_changes)
        party = open_registration(draft.pk, self.owner)
        for user, nation in players:
            join_party(party.pk, user, nation=nation)
        # Free seats become neutral, as the organiser confirms in the lobby.
        return start_party(party.pk, self.owner, neutralize_unfilled=True,
                           expected_revision=Party.objects.get(pk=party.pk).admission_revision)

    def order(self, party, user, nation, order):
        party.refresh_from_db()
        return save_order(party.pk, user, nation, order, phase_key(party), now=party.phase_deadline - timedelta(seconds=5))

    def process(self, party):
        party.refresh_from_db()
        self.assertTrue(process_phase(party.pk, now=party.phase_deadline))
        party.refresh_from_db()
        return party


class GroupChatTests(TestCase):
    def setUp(self):
        model = get_user_model()
        self.owner = model.objects.create_user("r18-chat-owner")
        self.a, self.b, self.c = (model.objects.create_user(f"r18-chat-{name}") for name in "abc")
        self.party = Party.objects.create(owner=self.owner, name="Chat", victory_sc=3,
            registration_deadline=timezone.now() + timedelta(days=2),
            setup_snapshot={"nations": [{"id": "red", "name": "Rød"}, {"id": "blue", "name": "Blå"}, {"id": "green", "name": "Grønn"}]})
        from .models import PartyParticipant
        self.admissions = {user: PartyParticipant.objects.create(party=self.party, user=user, nation=nation)
                           for user, nation in ((self.a, "red"), (self.b, "blue"), (self.c, "green"))}
        self.now = timezone.now() + timedelta(seconds=1)

    def act(self, user, **payload):
        self.now += timedelta(seconds=1)
        return chat.act(self.party.pk, user, payload, now=self.now)

    def alias(self, user):
        return f"p{self.admissions[user].pk}"

    def test_added_member_can_write_at_once_and_leave(self):
        group = self.act(self.a, action="create", name="Allianse", user_ids=[self.alias(self.b), self.alias(self.c)])["conversation_id"]
        sent = self.act(self.b, action="send", conversation_id=group, text="Takk!", client_id=str(uuid.uuid4()))
        self.assertEqual(sent["message"]["text"], "Takk!")
        self.act(self.c, action="leave", conversation_id=group)
        self.assertNotIn(group, [row["id"] for row in chat.overview(self.party.pk, self.c)["conversations"]])
        self.assertEqual(ChatInvitation.objects.get(conversation_id=group, user=self.c, status="left").inviter, None)

    def test_group_notices_are_shown_in_british_english(self):
        group = self.act(self.a, action="create", name="Allianse", user_ids=[self.alias(self.b), self.alias(self.c)])["conversation_id"]
        texts = list(ChatMessage.objects.filter(conversation_id=group).values_list("text", flat=True))
        self.assertEqual(texts, ["Opprettet gruppen med Blå, Grønn."])
        with override("en-gb"):
            self.assertEqual(render_system_message(texts[0]), "Created the group with Blå, Grønn.")
            self.assertEqual(render_system_message("La til Grønn i gruppen."), "Added Grønn to the group.")

    def test_pending_invitations_from_before_the_update_become_memberships(self):
        """Migration 0024: the same rules as the old "accept"."""
        group = ChatConversation.objects.create(party=self.party, kind="group", name="Gammel", created_by=self.a)
        ChatMembership.objects.create(conversation=group, user=self.a, participant_id=self.admissions[self.a].pk, role="admin")
        old = ChatMessage.objects.create(conversation=group, sender=self.a, text="Før oppdateringen", sent_at=self.now)
        valid = ChatInvitation.objects.create(conversation=group, user=self.b, participant_id=self.admissions[self.b].pk, inviter=self.a)
        blocked = ChatInvitation.objects.create(conversation=group, user=self.c, participant_id=self.admissions[self.c].pk, inviter=self.a)
        UserBlock.objects.create(user=self.c, blocked=self.a)
        migration = import_module("home.migrations.0024_direct_group_members_party_surrender")
        migration.add_pending_members(django_apps, None)
        valid.refresh_from_db()
        blocked.refresh_from_db()
        self.assertEqual((valid.status, blocked.status), ("accepted", "revoked"))
        self.assertTrue(ChatMembership.objects.filter(conversation=group, user=self.b, left_at__isnull=True).exists())
        self.assertFalse(ChatMembership.objects.filter(conversation=group, user=self.c).exists())
        visible = [row["text"] for row in chat.messages(self.party.pk, str(group.pk), self.b)["messages"]]
        self.assertNotIn(old.text, visible)
        self.assertEqual(visible, ["Ble med i gruppen."])
        migration.add_pending_members(django_apps, None)  # running it again changes nothing
        self.assertEqual(ChatMessage.objects.filter(conversation=group).count(), 2)

    def test_chat_panel_has_no_invitation_box_and_has_notifications(self):
        template = (ROOT / "home/templates/home/party_chat.html").read_text(encoding="utf-8")
        script = (ROOT / "home/static/home/party-chat.js").read_text(encoding="utf-8")
        style = (ROOT / "home/static/home/party-chat.css").read_text(encoding="utf-8")
        self.assertNotIn("party-chat-invitations", template)
        self.assertIn('id="party-chat-toasts"', template)
        self.assertIn('id="party-chat-announce"', template)
        self.assertIn('class="chat-about"', template)
        for removed in ('action: "accept"', 'action: "decline"', '$("invitations")'):
            self.assertNotIn(removed, script)
        self.assertIn('action: "add"', script)
        self.assertIn("function showToast", script)
        # The thread keeps room for writing; the panel scrolls instead of
        # letting notes cover the Send button.
        self.assertIn(".chat-thread { display: flex; flex: 1 0 auto; flex-direction: column; min-height: 19rem; }", style)
        self.assertIn("overflow-y: auto; overscroll-behavior: contain;", style.split(".party-chat-panel {", 1)[1].split("}", 1)[0])


class SurrenderNeverHoldsUpTests(GameMixin, TestCase):
    """A surrendered country is never waited for."""

    def setUp(self):
        self.owner, self.attacker, self.victim, self.helper = self.users("owner", "attacker", "victim", "helper")
        # r3 attacks r4 with support from r1: the army in the centre (r4) is
        # dislodged and can retreat to r5 or r7.
        self.board, self.setup = grid_setup(self.owner, {"country0": "r3", "country1": "r4", "country2": "r1"})

    def start(self, **changes):
        return self.game(self.board, self.setup, [(self.attacker, "country0"), (self.victim, "country1"), (self.helper, "country2")], **changes)

    def attack(self, party):
        self.order(party, self.attacker, "country0", {"kind": "move", "from": "r3", "to": "r4"})
        self.order(party, self.helper, "country2", {"kind": "support_move", "from": "r1", "supported_from": "r3", "to": "r4"})

    def test_retreat_is_handed_to_the_worker_when_the_only_country_to_act_surrenders(self):
        party = self.start()
        self.attack(party)
        party = self.process(party)
        self.assertEqual(party.position_data["phase"]["type"], "Retreat")
        self.assertEqual(readiness(party)["required_nations"], ["country1"])
        deadline = party.phase_deadline
        self.assertGreater(deadline, timezone.now() + timedelta(hours=1))
        surrender_party(party.pk, self.victim)
        party.refresh_from_db()
        self.assertLessEqual(party.phase_deadline, timezone.now())
        self.assertEqual(process_due_parties()["processed"], 1)
        party.refresh_from_db()
        self.assertEqual(party.position_data["phase"]["type"], "Movement")
        self.assertEqual(party.position_data["phase"]["season"], "Fall")
        self.assertEqual(surrender_causes(party), {"country1": "player"})

    def test_a_retreat_only_for_a_surrendered_country_is_not_waited_for(self):
        party = self.start()
        surrender_party(party.pk, self.victim)
        party.refresh_from_db()
        # Others still have units to order: the movement deadline stays.
        self.assertGreater(party.phase_deadline, timezone.now() + timedelta(hours=1))
        self.attack(party)
        party = self.process(party)
        self.assertEqual(party.position_data["phase"]["type"], "Movement")
        self.assertEqual(party.position_data["phase"]["season"], "Fall")
        skipped = party.phase_history.order_by("id").last()
        self.assertEqual(skipped.before["phase"]["type"], "Retreat")
        self.assertTrue(skipped.after["processing"]["skipped"])
        self.assertIn("overgitt", skipped.after["processing"]["reason"])

    def test_early_finish_does_not_wait_for_a_player_who_surrenders(self):
        party = self.start(early_finish=True)
        key = phase_key(party)
        set_ready(party.pk, self.attacker, "country0", key, now=party.phase_deadline - timedelta(hours=1))
        set_ready(party.pk, self.helper, "country2", key, now=party.phase_deadline - timedelta(hours=1))
        party.refresh_from_db()
        self.assertFalse(readiness(party)["all_ready"])
        surrender_party(party.pk, self.victim)
        party.refresh_from_db()
        self.assertTrue(readiness(party)["all_ready"])
        self.assertEqual(process_due_parties()["processed"], 1)
        party.refresh_from_db()
        self.assertEqual(party.movement_count, 1)


class InactivityRuleTests(GameMixin, TestCase):
    def setUp(self):
        self.owner, self.alice, self.bob, self.carol = self.users("owner", "alice", "bob", "carol")
        self.board, self.setup = fixture_setup(self.owner, region_count=6, nation_count=3)

    def start(self, rounds=2, **changes):
        changes.setdefault("inactivity_enabled", rounds is not None)
        changes.setdefault("inactivity_rounds", rounds or 3)
        return self.game(self.board, self.setup, [(self.alice, "country0"), (self.bob, "country1"), (self.carol, "country2")], **changes)

    def hold(self, party, *players):
        for user, nation, region in players:
            self.order(party, user, nation, {"kind": "hold", "from": region})

    def test_the_form_saves_validates_and_shows_the_rule(self):
        board, setup = self.setup.map_rules, self.setup.setup_data
        form = PartySettingsForm(settings_data(inactivity_enabled=True, inactivity_rounds=3), board=board, setup=setup)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["rules"]["inactivity"], {"surrender_after": 3})
        form = PartySettingsForm(settings_data(), board=board, setup=setup)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["rules"]["inactivity"], {"surrender_after": None})
        for rounds in (0, 21):
            form = PartySettingsForm(settings_data(inactivity_enabled=True, inactivity_rounds=rounds), board=board, setup=setup)
            self.assertFalse(form.is_valid())
            self.assertIn("inactivity_rounds", form.errors)
        form = PartySettingsForm(settings_data(inactivity_enabled=True, inactivity_rounds=""), board=board, setup=setup)
        self.assertFalse(form.is_valid())
        rules = default_rules(board, setup)
        for value in (0, 21, True, "3"):
            rules["inactivity"] = {"surrender_after": value}
            with self.assertRaises(ValueError):
                validate_rules(deepcopy(rules), board, setup)

    def test_rule_is_shown_before_joining_in_both_languages(self):
        party = open_registration(fixture_draft(self.owner, self.board, self.setup, inactivity_enabled=True, inactivity_rounds=3).pk, self.owner)
        self.client.force_login(self.carol)
        lobby = reverse("party_lobby", kwargs={"party_id": party.pk})
        response = self.client.get(lobby)
        self.assertContains(response, "Overgir seg automatisk etter 3 bevegelsesrunder på rad uten ordre")
        self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        response = self.client.get(lobby)
        self.assertContains(response, "Surrenders automatically after 3 movement rounds in a row without orders")
        self.assertContains(response, "Inactive players")
        off = open_registration(fixture_draft(self.owner, self.board, self.setup).pk, self.owner)
        self.assertContains(self.client.get(reverse("party_lobby", kwargs={"party_id": off.pk})), "Inactive players")

    def test_missed_rounds_count_and_reset(self):
        party = self.start(rounds=3)
        # Spring: Bob and Carol do nothing; Alice orders.
        self.hold(party, (self.alice, "country0", "r0"))
        party = self.process(party)
        self.assertEqual((missed_rounds(party, "country0"), missed_rounds(party, "country1"), missed_rounds(party, "country2")), (0, 1, 1))
        # Autumn: Bob only presses "ready" (all units hold): that counts.
        set_ready(party.pk, self.bob, "country1", phase_key(party), now=party.phase_deadline - timedelta(seconds=5))
        party = self.process(party)
        self.assertEqual((missed_rounds(party, "country1"), missed_rounds(party, "country2")), (0, 2))
        self.assertIsNone(party.participants.get(user=self.carol).surrendered_at)

    def test_player_surrenders_automatically_after_the_limit(self):
        party = self.start(rounds=2)
        for _ in range(2):
            self.hold(party, (self.alice, "country0", "r0"), (self.bob, "country1", "r1"))
            party = self.process(party)
        carol = party.participants.get(user=self.carol)
        self.assertIsNotNone(carol.surrendered_at)
        self.assertEqual(surrender_causes(party), {"country2": "inactivity"})
        self.assertEqual(missed_rounds(party, "country2"), 0)
        self.assertEqual(party.status, "running")
        event = PartyEvent.objects.get(party=party, kind="auto_surrender")
        self.assertEqual(event.message, "Land 2 overga seg automatisk etter 2 bevegelsesrunder på rad uten ordre.")
        common = ChatConversation.objects.get(party=party, kind="common")
        self.assertTrue(common.messages.filter(kind="system", text=event.message).exists())
        with override("en-gb"):
            self.assertEqual(event.localized_message, "Land 2 surrendered automatically after 2 movement rounds in a row without orders.")
        # The country is no longer asked for orders or readiness.
        self.assertNotIn("country2", readiness(party)["required_nations"])

    def test_auto_surrender_can_end_the_game_by_the_surrender_rule(self):
        party = self.start(rounds=1, victory_surrender=True, rules_version="1", victory_sc_enabled=True, victory_sc_target=4)
        self.hold(party, (self.alice, "country0", "r0"))
        party = self.process(party)
        self.assertEqual(party.status, "finished")
        self.assertEqual(party.result["winners"], ["country0"])
        self.assertEqual(set(surrender_causes(party)), {"country1", "country2"})
        self.assertTrue(PartyEvent.objects.filter(party=party, kind="auto_surrender",
            message="Land 1 overga seg automatisk etter én bevegelsesrunde uten ordre.").exists())

    def test_rule_off_means_nobody_is_counted_or_surrendered(self):
        party = self.start(rounds=None)
        for _ in range(3):
            party = self.process(party)
        self.assertFalse(party.participants.filter(surrendered_at__isnull=False).exists())
        self.assertNotIn("inactivity", party.phase_meta)

    def test_players_see_only_their_own_warning(self):
        party = self.start(rounds=3)
        self.hold(party, (self.alice, "country0", "r0"))
        party = self.process(party)
        self.client.force_login(self.bob)
        data = self.client.get(reverse("play_data", kwargs={"party_id": party.pk})).json()
        self.assertEqual(data["inactivity"], {"limit": 3, "missed": 1})
        response = self.client.get(reverse("party_lobby", kwargs={"party_id": party.pk}) + "?info=1")
        self.assertContains(response, "Du har ikke gitt ordre i 1 bevegelsesrunde. Etter 3 runder på rad uten ordre overgir du deg automatisk.")
        self.client.force_login(self.alice)
        self.assertEqual(self.client.get(reverse("play_data", kwargs={"party_id": party.pk})).json()["inactivity"], {"limit": 3, "missed": 0})
        script = (ROOT / "home/static/home/play-screen.js").read_text(encoding="utf-8")
        self.assertIn("function renderInactivity", script)


class AdministratorSurrenderTests(GameMixin, TestCase):
    client_class = VerifiedAdminClient

    def setUp(self):
        self.owner, self.alice, self.bob, self.carol = self.users("owner", "alice", "bob", "carol")
        self.admin = get_user_model().objects.create_superuser("r18-admin", "", "unrelated-long-password")
        board, setup = fixture_setup(self.owner, region_count=6, nation_count=3)
        self.party = self.game(board, setup, [(self.alice, "country0"), (self.bob, "country1"), (self.carol, "country2")])
        self.url = reverse("moderation_party", kwargs={"party_id": self.party.pk, "action": "surrender"})

    def post(self, **changes):
        self.party.refresh_from_db()
        data = {"participant": str(self.party.participants.get(user=self.carol).pk), "reason": "Har ikke spilt på to uker.",
                "confirm": "on", "expected_phase": phase_key(self.party), "expected_status": self.party.status}
        data.update(changes)
        return self.client.post(self.url, data)

    def test_administrator_takes_a_player_out_of_the_game(self):
        self.order(self.party, self.carol, "country2", {"kind": "hold", "from": "r2"})
        self.client.force_login(self.admin)
        page = self.client.get(self.url)
        self.assertContains(page, "Tving en spiller til å overgi seg")
        self.assertContains(page, "Land 2 – r18-carol")
        response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Inngrepet er utført")
        self.party.refresh_from_db()
        self.assertIsNotNone(self.party.participants.get(user=self.carol).surrendered_at)
        self.assertFalse(self.party.phase_orders.filter(nation="country2").exists())
        self.assertEqual(surrender_causes(self.party), {"country2": "administrator"})
        action = ModerationAction.objects.get(kind="party_surrender")
        self.assertEqual((action.user, action.party_id, action.actor), (self.carol, self.party.pk, self.admin))
        notice = "Administrator tvang Land 2 til å overgi seg. Begrunnelse: Har ikke spilt på to uker."
        self.assertTrue(PartyEvent.objects.filter(party=self.party, message=notice).exists())
        with override("en-gb"):
            self.assertEqual(render_system_message(notice), "An administrator made Land 2 surrender. Reason: Har ikke spilt på to uker.")
        # The player sees why in their own notices.
        self.client.force_login(self.carol)
        self.assertContains(self.client.get(reverse("moderation_notices")), "Har ikke spilt på to uker.")

    def test_choice_is_required_and_only_active_players_are_offered(self):
        self.client.force_login(self.admin)
        self.assertContains(self.post(participant=""), "Velg en spiller", status_code=200)
        self.assertIsNone(self.party.participants.get(user=self.carol).surrendered_at)
        surrender_party(self.party.pk, self.bob)
        page = self.client.get(self.url)
        self.assertNotContains(page, "r18-bob")
        bob = self.party.participants.get(user=self.bob)
        self.post(participant=str(bob.pk))
        self.assertEqual(ModerationAction.objects.filter(kind="party_surrender").count(), 0)

    def test_only_superusers_and_only_ordinary_running_games(self):
        self.client.force_login(self.owner)
        self.assertEqual(self.post().status_code, 403)
        self.assertIsNone(self.party.participants.get(user=self.carol).surrendered_at)
        self.client.force_login(self.admin)
        stale = self.post(expected_phase="0" * 64)
        self.assertContains(stale, "Partiet eller fasen er endret")
        self.assertIsNone(self.party.participants.get(user=self.carol).surrendered_at)

    def test_lobby_shows_the_tool_only_to_an_administrator(self):
        from .models import PartyParticipant
        PartyParticipant.objects.filter(party=self.party, user=self.alice).delete()
        PartyParticipant.objects.create(party=self.party, user=self.admin, nation="country0")
        self.client.force_login(self.admin)
        lobby = reverse("party_lobby", kwargs={"party_id": self.party.pk}) + "?info=1"
        self.assertContains(self.client.get(lobby), "data-admin-party-tools")
        self.client.force_login(self.bob)
        self.assertNotContains(self.client.get(lobby), "data-admin-party-tools")
