"""Party settings, 16 December 2026: chat choice («press»), start ways as
check boxes, «overgivelse» on by default, lists with explanations,
«Kopier innstillinger» and filters on the party list."""
import uuid
from datetime import timedelta

from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import override

from . import chat_service
from .chat_service import ChatError
from .models import Party
from .party_forms import PartySettingsForm
from .party_rules import default_rules, party_rules, start_triggers
from .party_service import (join_party, open_registration, settings_initial, start_party, tick_auto_starts,
                            update_settings)
from .party_settings_text import settings_text
from .test_parties import fixture_draft, fixture_setup, settings_data
from .testing_helpers import NorwegianTestCase as TestCase


class PartySettingsBase(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("settings-owner", password="testpassword")
        cls.alice = users.create_user("settings-alice", password="testpassword")
        cls.bob = users.create_user("settings-bob", password="testpassword")
        cls.board, cls.setup = fixture_setup(cls.owner, region_count=4, nation_count=3)

    def party(self, **changes):
        return open_registration(fixture_draft(self.owner, self.board, self.setup, **changes).pk, self.owner)

    def fill(self, party, users=None):
        for index, user in enumerate(users or (self.owner, self.alice, self.bob)):
            join_party(party.pk, user, nation=f"country{index}")
        party.refresh_from_db()
        return party


class SurrenderDefaultTests(PartySettingsBase):
    def test_new_parties_end_by_surrender_by_default(self):
        self.assertTrue(default_rules(self.setup.map_rules, self.setup.setup_data)["victory"]["surrender"])
        form = PartySettingsForm(board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertIs(form.fields["victory_surrender"].initial, True)
        party = self.party()
        self.assertTrue(party.rules["victory"]["surrender"])
        self.assertTrue(party_rules(party)["victory"]["surrender"])

    def test_the_wizard_shows_the_box_ticked(self):
        self.client.force_login(self.owner)
        draft = fixture_draft(self.owner, self.board, self.setup)
        draft.settings_data = {}
        draft.step = 3
        draft.save()
        page = self.client.get(reverse("party_wizard", args=[draft.pk]) + "?step=3").content.decode()
        self.assertRegex(page, r'<input type="checkbox" name="victory_surrender"[^>]*checked')

    def test_older_parties_keep_their_own_choice(self):
        party = self.party()
        party.rules = {**party.rules, "victory": {**party.rules["victory"], "surrender": False}}
        party.save(update_fields=["rules"])
        self.assertFalse(party_rules(party)["victory"]["surrender"])
        # A party from before the rule choices had no rules at all.
        Party.objects.filter(pk=party.pk).update(rules={})
        party.refresh_from_db()
        self.assertFalse(party_rules(party)["victory"]["surrender"])

    def test_unticking_is_kept(self):
        party = self.party(rules_version="1", victory_sc_enabled="on", victory_sc_target=2)
        self.assertFalse(party.rules["victory"]["surrender"])


class StartWayTests(PartySettingsBase):
    def test_no_start_way_is_refused(self):
        form = PartySettingsForm(settings_data(start_triggers_shown="1"), board=self.setup.map_rules, setup=self.setup.setup_data)
        self.assertFalse(form.is_valid())
        self.assertIn("start_triggers", form.errors)

    def test_any_combination_is_stored(self):
        cases = {("manual",): ("manual", True), ("full",): ("full", False), ("at",): ("at", False),
                 ("full", "at"): ("full+at", False), ("manual", "full", "at"): ("full+at", True), ("manual", "at"): ("at", True)}
        for chosen, (column, organizer) in cases.items():
            with self.subTest(chosen=chosen):
                party = self.party(start_triggers=list(chosen), start_triggers_shown="1")
                self.assertEqual(party.start_mode, column)
                self.assertEqual(party.rules["start"], {"organizer": organizer})
                self.assertEqual(start_triggers(party), set(chosen))
                self.assertEqual(settings_initial(party)["start_triggers"], [way for way in ("manual", "full", "at") if way in chosen])

    def test_older_callers_still_send_one_choice(self):
        # The Discord bot, older drafts and older pages send «start_mode»;
        # the organiser could then always start by hand as well.
        for mode, expected in (("manual", {"manual"}), ("full", {"manual", "full"}), ("at", {"manual", "at"})):
            with self.subTest(mode=mode):
                party = self.party(start_mode=mode)
                self.assertEqual(start_triggers(party), expected)
        legacy = self.party(start_mode="at")
        Party.objects.filter(pk=legacy.pk).update(rules={})
        legacy.refresh_from_db()
        self.assertEqual(start_triggers(legacy), {"manual", "at"})

    def test_organiser_cannot_start_by_hand_unless_chosen(self):
        party = self.fill(self.party(start_triggers=["at"], start_triggers_shown="1"))
        with self.assertRaisesMessage(ValueError, "bare starter automatisk"):
            start_party(party.pk, self.owner)
        self.client.force_login(self.owner)
        page = self.client.get(reverse("party_lobby", args=[party.pk])).content.decode()
        self.assertIn("bare starter automatisk", page)
        self.assertNotIn('id="party-start-form"', page)
        allowed = self.fill(self.party(start_triggers=["manual", "at"], start_triggers_shown="1"),
                            users=[self.alice, self.bob, self.owner])
        start_party(allowed.pk, self.owner)
        allowed.refresh_from_db()
        self.assertEqual(allowed.status, "running")

    def test_full_and_deadline_start_at_whichever_comes_first(self):
        now = timezone.now()
        both = self.fill(self.party(start_triggers=["full", "at"], start_triggers_shown="1"))
        only_deadline = self.fill(self.party(start_triggers=["at"], start_triggers_shown="1"),
                                  users=[self.alice, self.bob, self.owner])
        self.assertEqual(tick_auto_starts(now=now), {"started": 1, "errors": []})
        both.refresh_from_db(), only_deadline.refresh_from_db()
        self.assertEqual((both.status, only_deadline.status), ("running", "waiting"))
        later = only_deadline.registration_deadline + timedelta(minutes=1)
        self.assertEqual(tick_auto_starts(now=later), {"started": 1, "errors": []})
        only_deadline.refresh_from_db()
        self.assertEqual(only_deadline.status, "running")

    def test_full_and_deadline_with_neutral_countries_waits_for_the_deadline(self):
        party = self.party(start_triggers=["full", "at"], start_triggers_shown="1", minimum_players=2,
                           unfilled_action="neutralize", confirm_neutralize="on")
        self.fill(party, users=[self.owner, self.alice])
        self.assertEqual(tick_auto_starts(now=timezone.now())["started"], 0)
        party.refresh_from_db()
        self.assertEqual(tick_auto_starts(now=party.registration_deadline + timedelta(minutes=1))["started"], 1)
        party.refresh_from_db()
        self.assertEqual(party.status, "running")
        self.assertEqual(len(party.setup_snapshot["nations"]), 2)

    def test_joining_after_the_deadline_only_when_the_deadline_starts_it(self):
        open_late = self.party(start_triggers=["manual", "at"], start_triggers_shown="1")
        closed = self.party(start_triggers=["manual", "full"], start_triggers_shown="1")
        Party.objects.filter(pk__in=[open_late.pk, closed.pk]).update(registration_deadline=timezone.now() - timedelta(minutes=5))
        join_party(open_late.pk, self.alice, nation="country1")
        with self.assertRaisesMessage(ValueError, "Påmeldingsfristen er utløpt"):
            join_party(closed.pk, self.alice, nation="country1")

    def test_settings_page_uses_check_boxes_and_keeps_the_choice(self):
        party = self.party(start_triggers=["full"], start_triggers_shown="1")
        data = {**settings_initial(party), "start_triggers": ["manual", "full"], "start_triggers_shown": "1",
                "registration_deadline": (timezone.localtime() + timedelta(days=3)).strftime("%Y-%m-%dT%H:%M")}
        data = {key: value for key, value in data.items() if value is not None and value is not False}
        saved, form = update_settings(party.pk, self.owner, data)
        self.assertIsNone(form, form and form.errors)
        self.assertEqual(start_triggers(saved), {"manual", "full"})
        self.client.force_login(self.owner)
        page = self.client.get(reverse("party_lobby", args=[party.pk])).content.decode()
        self.assertRegex(page, r'<input type="checkbox" name="start_triggers" value="full"[^>]*checked')
        self.assertIn('name="start_triggers_shown"', page)


class PressTests(PartySettingsBase):
    def chat_party(self, press):
        return self.fill(self.party(chat_press=press))

    def common(self, party, user):
        return next(row["id"] for row in chat_service.overview(party.pk, user)["conversations"] if row["kind"] == "common")

    def send(self, party, user, conversation):
        return chat_service.act(party.pk, user, {"action": "send", "conversation_id": conversation,
                                                 "text": "Hei", "client_id": str(uuid.uuid4())})

    def alias(self, party, user):
        return "p%s" % party.participants.get(user=user).pk

    def test_choice_is_stored_and_shown(self):
        for press in ("full", "private", "public", "none"):
            with self.subTest(press=press):
                party = self.party(chat_press=press)
                self.assertEqual(party.rules["chat"]["press"], press)
                self.assertEqual(settings_initial(party)["chat_press"], press)
        self.assertEqual(party_rules(self.party())["chat"]["press"], "full")

    def test_full_press_allows_everything(self):
        party = self.chat_party("full")
        self.send(party, self.owner, self.common(party, self.owner))
        private = chat_service.act(party.pk, self.owner, {"action": "create", "user_ids": [self.alias(party, self.alice)]})
        self.send(party, self.owner, private["conversation_id"])
        chat_service.act(party.pk, self.owner, {"action": "create", "user_ids": [self.alias(party, self.alice), self.alias(party, self.bob)]})

    def test_public_press_only_the_shared_chat(self):
        party = self.chat_party("public")
        self.send(party, self.owner, self.common(party, self.owner))
        with self.assertRaises(ChatError) as refused:
            chat_service.act(party.pk, self.owner, {"action": "create", "user_ids": [self.alias(party, self.alice)]})
        self.assertEqual(refused.exception.status, 403)
        overview = chat_service.overview(party.pk, self.owner)
        self.assertEqual((overview["party"]["press"], overview["party"]["can_private"], overview["party"]["can_group"]), ("public", False, False))

    def test_private_press_only_one_to_one(self):
        party = self.chat_party("private")
        with self.assertRaisesMessage(ChatError, "private press"):
            self.send(party, self.owner, self.common(party, self.owner))
        private = chat_service.act(party.pk, self.owner, {"action": "create", "user_ids": [self.alias(party, self.alice)]})
        self.send(party, self.alice, private["conversation_id"])
        with self.assertRaisesMessage(ChatError, "ikke grupper"):
            chat_service.act(party.pk, self.owner, {"action": "create", "user_ids": [self.alias(party, self.alice), self.alias(party, self.bob)]})
        rows = {row["kind"]: row for row in chat_service.overview(party.pk, self.owner)["conversations"]}
        self.assertFalse(rows["common"]["writable"])
        self.assertTrue(rows["private"]["writable"])
        self.assertIn("private press", rows["common"]["closed_reason"])

    def test_a_group_made_before_a_change_is_closed_for_writing(self):
        party = self.chat_party("full")
        group = chat_service.act(party.pk, self.owner, {"action": "create", "user_ids": [self.alias(party, self.alice), self.alias(party, self.bob)]})
        Party.objects.filter(pk=party.pk).update(rules={**party.rules, "chat": {**party.rules["chat"], "press": "private"}})
        with self.assertRaisesMessage(ChatError, "ikke grupper"):
            self.send(party, self.alice, group["conversation_id"])
        with self.assertRaisesMessage(ChatError, "ikke grupper"):
            chat_service.act(party.pk, self.owner, {"action": "add", "conversation_id": group["conversation_id"], "user_ids": [self.alias(party, self.bob)]})

    def test_gunboat_has_no_messages_but_notices_still_arrive(self):
        party = self.chat_party("none")
        with self.assertRaisesMessage(ChatError, "gunboat"):
            self.send(party, self.owner, self.common(party, self.owner))
        with self.assertRaisesMessage(ChatError, "gunboat"):
            chat_service.act(party.pk, self.owner, {"action": "create", "user_ids": [self.alias(party, self.alice)]})
        from .chat_models import ChatConversation
        chat_service._system(ChatConversation.objects.get(party=party, kind="common"), "Melding fra spillet", now=timezone.now())
        messages = chat_service.messages(party.pk, self.common(party, self.alice), self.alice)["messages"]
        self.assertEqual([row["kind"] for row in messages], ["system"])
        # Anonymous chat means nothing without chat.
        self.assertFalse(self.party(chat_press="none", anonymous_chat="on").rules["chat"]["anonymous"])

    def test_rules_and_chat_show_the_choice(self):
        party = self.chat_party("private")
        self.client.force_login(self.alice)
        page = self.client.get(reverse("party_lobby", args=[party.pk])).content.decode()
        self.assertIn('data-chat-press="private"', page)
        self.assertIn("Private press", page)
        self.assertIn('id="party-chat-press"', page)


class SettingsPageTests(PartySettingsBase):
    def test_lists_with_explanations(self):
        self.client.force_login(self.owner)
        draft = fixture_draft(self.owner, self.board, self.setup)
        draft.step = 3
        draft.save()
        page = self.client.get(reverse("party_wizard", args=[draft.pk]) + "?step=3").content.decode()
        for name, value in (("chat_press", "private"), ("build_rule", "imperial"), ("fog_mode", "units")):
            self.assertRegex(page, rf'<input type="radio" name="{name}" value="{value}"')
        self.assertIn("Dette er den klassiske måten å spille Diplomacy på.", page)
        self.assertIn('data-field="chat_press"', page)
        self.assertIn('data-party-rule-group="chat"', page)
        # Chat is a basic choice now, before the advanced settings.
        self.assertLess(page.index('data-party-rule-group="chat"'), page.index("data-party-advanced"))
        with override("en-gb"):
            english = self.client.get(reverse("party_wizard", args=[draft.pk]) + "?step=3", HTTP_ACCEPT_LANGUAGE="en-gb")
        self.assertEqual(english.status_code, 200)


class SettingsTextTests(PartySettingsBase):
    def test_short_list_with_the_main_settings(self):
        party = self.party(chat_press="public", start_triggers=["manual", "full"], start_triggers_shown="1",
                           build_rule="coring", fog_mode="units", game_master="on")
        text = settings_text(party)
        lines = text.splitlines()
        self.assertEqual(lines[0], "«Skolepartiet» på EnvoyAtlas")
        for expected in ("Chat: Public press · med navn", "Byggeregler: Vanlig Diplomacy med coring",
                         "Tåke i krigen: Bare rundt enhetene dine", "Start: Når arrangøren starter det / automatisk når alle land har en spiller",
                         "Adgang: åpent · du velger land", "Har spilleder", "3 av 3 plasser ledige"):
            self.assertIn(expected, lines)
        self.assertTrue(lines[-1].endswith(reverse("party_lobby", args=[party.pk])))
        self.assertIn("Seier: ", text)
        with override("en-gb"):
            english = settings_text(party)
        self.assertIn("Chat: Public press · with names", english)
        self.assertIn("“Skolepartiet” on EnvoyAtlas", english)

    def test_no_names_or_password_in_the_text(self):
        party = self.party(access="password", party_password="hemmelig-passord")
        for index, user in enumerate((self.owner, self.alice, self.bob)):
            join_party(party.pk, user, nation=f"country{index}", password="hemmelig-passord")
        party.refresh_from_db()
        text = settings_text(party)
        self.assertNotIn("hemmelig-passord", text)
        for user in (self.owner, self.alice, self.bob):
            self.assertNotIn(user.username, text)
        self.assertIn("passordbeskyttet", text)
        # Before the password, the admission page hides even the map's name.
        locked = self.party(access="password", party_password="hemmelig-passord", name="Låst")
        self.client.force_login(get_user_model().objects.create_user("settings-outsider"))
        page = self.client.get(reverse("party_lobby", args=[locked.pk])).content.decode()
        self.assertIn("data-copy-settings", page)
        self.assertIn("Spillbare land: 3", page)
        self.assertNotIn(locked.map_name, page)

    def test_copy_button_in_lobby_and_admission(self):
        party = self.party()
        self.client.force_login(self.alice)
        page = self.client.get(reverse("party_lobby", args=[party.pk])).content.decode()
        self.assertIn("data-copy-settings", page)
        self.assertIn("Kopier innstillinger", page)
        self.assertIn("party-copy-settings.js", page)
        self.assertIn("«Skolepartiet» på EnvoyAtlas", page)


class CatalogFilterTests(PartySettingsBase):
    def names(self, query):
        self.client.force_login(self.alice)
        response = self.client.get(reverse("party_find") + "?" + query + "&page_published=1")
        self.assertEqual(response.status_code, 200)
        return {party.name for party in response.context["parties"]}

    def test_filters_on_settings(self):
        self.party(name="Vanlig")
        self.party(name="Offentlig", chat_press="public", fog_mode="territory", build_rule="imperial")
        self.party(name="Gunboat", chat_press="none", start_triggers=["full"], start_triggers_shown="1", game_master="on")
        self.party(name="Bygg", build_rule="anywhere", start_triggers=["manual", "at"], start_triggers_shown="1")
        older = self.party(name="Eldre")
        Party.objects.filter(pk=older.pk).update(rules={})
        cases = {"chat=full": {"Vanlig", "Bygg", "Eldre"}, "chat=public": {"Offentlig"}, "chat=none": {"Gunboat"},
                 "build=standard": {"Vanlig", "Gunboat", "Eldre"}, "build=imperial": {"Offentlig"}, "build=anywhere": {"Bygg"},
                 "fog=off": {"Vanlig", "Gunboat", "Bygg", "Eldre"}, "fog=territory": {"Offentlig"},
                 "start=manual": {"Vanlig", "Offentlig", "Bygg", "Eldre"}, "start=full": {"Gunboat"}, "start=at": {"Bygg"},
                 "gm=yes": {"Gunboat"}, "gm=no": {"Vanlig", "Offentlig", "Bygg", "Eldre"},
                 "chat=full&build=anywhere": {"Bygg"}, "chat=unknown": {"Vanlig", "Offentlig", "Gunboat", "Bygg", "Eldre"}}
        for query, expected in cases.items():
            with self.subTest(query=query):
                self.assertEqual(self.names(query), expected)

    def test_sort_by_time_per_phase_and_cards_show_chat(self):
        self.party(name="Treg", movement_duration=3, movement_unit="days")
        self.party(name="Rask", movement_duration=30, movement_unit="minutes")
        self.party(name="Middels", movement_duration=5, movement_unit="hours", chat_press="private")
        self.client.force_login(self.alice)
        for sort, expected in (("phase_asc", ["Rask", "Middels", "Treg"]), ("phase_desc", ["Treg", "Middels", "Rask"])):
            with self.subTest(sort=sort):
                response = self.client.get(reverse("party_find") + f"?sort={sort}&category=published&page_published=1")
                self.assertEqual([party.name for party in response.context["parties"]], expected)
        page = self.client.get(reverse("party_find") + "?chat=private").content.decode()
        self.assertIn("Chat: Private press", page)
        self.assertIn('data-setting-filter="chat"', page)
        self.assertIn("Chat: Private press", "".join(tag["label"] + ": " + tag["value"] for tag in
                                                     self.client.get(reverse("party_find") + "?chat=private").context["catalog_active_filters"]))
