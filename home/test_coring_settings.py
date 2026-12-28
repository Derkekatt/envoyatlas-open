"""Optional coring is selected before play and never rewrites reusable data."""
from copy import deepcopy

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import reverse
from django.utils import translation

from .models import PartyDraft
from .party_forms import PartySettingsForm
from .party_rules import default_rules, party_rules, validate_rules
from .party_service import (open_registration, save_draft_settings, settings_initial,
                            update_settings)
from .test_parties import fixture_draft, fixture_setup, settings_data
from .testing_helpers import NorwegianTestCase


class CoringSettingsTests(NorwegianTestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("coring-settings-owner")
        self.source, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.client.force_login(self.owner)

    def party(self, enabled=False):
        draft = fixture_draft(self.owner, self.source, self.setup, coring_enabled=enabled)
        return open_registration(draft.pk, self.owner)

    def test_existing_and_new_games_default_off(self):
        self.assertEqual(default_rules(self.source.map_data, self.setup.setup_data)["variants"], {"coring": False})
        party = self.party()
        self.assertFalse(party.rules["variants"]["coring"])
        party.rules.pop("variants")
        party.save(update_fields=["rules"])
        party.refresh_from_db()
        self.assertFalse(party_rules(party)["variants"]["coring"])
        self.assertFalse(settings_initial(party)["coring_enabled"])
        self.assertNotIn("variants", party.rules)

    def test_variant_rule_requires_real_boolean(self):
        for value in ("true", "false", 0, 1, None, [], {}):
            rules = default_rules(self.source.map_data, self.setup.setup_data)
            rules["variants"]["coring"] = value
            with self.subTest(value=value), self.assertRaises(ValueError):
                validate_rules(rules, self.source.map_data, self.setup.setup_data)
        for value in (False, True):
            rules = default_rules(self.source.map_data, self.setup.setup_data)
            rules["variants"]["coring"] = value
            self.assertIs(validate_rules(rules, self.source.map_data, self.setup.setup_data)["variants"]["coring"], value)

    def test_checkbox_saved_with_or_without_board_and_unchecked_is_false(self):
        draft = PartyDraft.objects.create(owner=self.owner, map_template=self.source, setup=self.setup)
        for with_board in (False, True):
            for enabled in (True, False):
                payload = settings_data(**({"coring_enabled": "on"} if enabled else {}))
                kwargs = {"board": self.source.map_data, "setup": self.setup.setup_data} if with_board else {}
                form = PartySettingsForm(payload, **kwargs)
                self.assertTrue(form.is_valid(), form.errors)
                save_draft_settings(draft, form.cleaned_data)
                draft.save()
                draft.refresh_from_db()
                self.assertIs(settings_initial(draft)["coring_enabled"], enabled)
                if with_board:
                    self.assertIs(draft.settings_data["rules"]["variants"]["coring"], enabled)

    def test_back_save_reload_review_then_open_retains_coring_and_user_content(self):
        frozen = deepcopy((self.source.map_data, self.source.geometry_data, self.setup.setup_data))
        draft = fixture_draft(self.owner, self.source, self.setup)
        url = reverse("party_wizard", kwargs={"draft_id": draft.pk})
        # Incomplete drafts still retain the checkbox when going back.
        response = self.client.post(url, {"step": 3, "action": "previous", "name": "", "coring_enabled": "on"})
        self.assertEqual(response.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.step, 2)
        self.assertTrue(draft.settings_data["coring_enabled"])
        response = self.client.get(url + "?step=3")
        self.assertTrue(response.context["form"]["coring_enabled"].value())
        payload = settings_data(coring_enabled="on", name="My OWN name")
        response = self.client.post(url, {**payload, "step": 3, "action": "next"})
        self.assertEqual(response.status_code, 302)
        response = self.client.get(url)
        self.assertTrue(response.context["summary"]["coring_enabled"])
        self.assertContains(response, "My OWN name")
        party = open_registration(draft.pk, self.owner)
        party.refresh_from_db()
        self.assertTrue(party.rules["variants"]["coring"])
        self.assertTrue(settings_initial(party)["coring_enabled"])
        self.source.refresh_from_db()
        self.setup.refresh_from_db()
        self.assertEqual(frozen, (self.source.map_data, self.source.geometry_data, self.setup.setup_data))

    def test_lobby_and_review_describe_same_rule_in_both_languages(self):
        draft = fixture_draft(self.owner, self.source, self.setup, coring_enabled=True)
        review = reverse("party_wizard", kwargs={"draft_id": draft.pk})
        party = self.party(True)
        lobby = reverse("party_lobby", kwargs={"party_id": party.pk})
        for language, label in (("nb", "Et land kan gjøre et eid senter til ekstra byggesenter med coring i to bevegelsesfaser på rad."),
                                ("en-gb", "A country can turn a centre it owns into an extra build centre by coring it in two movement phases in a row.")):
            with self.subTest(language=language), translation.override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                for url in (review, lobby):
                    self.assertContains(self.client.get(url), label)

    def test_only_owner_can_change_variant_and_only_before_start(self):
        party = self.party(True)
        outsider = get_user_model().objects.create_user("coring-settings-outsider")
        with self.assertRaises(PermissionError):
            update_settings(party.pk, outsider, settings_data())
        updated, errors = update_settings(party.pk, self.owner, settings_data())
        self.assertIsNone(errors)
        self.assertFalse(updated.rules["variants"]["coring"])
        updated.status = "running"
        updated.save(update_fields=["status"])
        with self.assertRaises(ValueError):
            update_settings(party.pk, self.owner, settings_data(coring_enabled="on"))
        updated.refresh_from_db()
        self.assertFalse(updated.rules["variants"]["coring"])

    def test_test_copy_keeps_variant_but_restart_clears_progress(self):
        from .test_game_service import clone_test_game, reset_test_game
        source_party = self.party(True)
        frozen = deepcopy((source_party.rules, source_party.map_snapshot, source_party.setup_rules))
        self.owner.is_staff = True
        self.owner.save(update_fields=["is_staff"])
        copied = clone_test_game(self.owner, source_party)
        self.assertTrue(copied.rules["variants"]["coring"])
        copied.phase_meta = {"coring": {"completed": {"country0": ["r2"]}, "progress": {}}}
        copied.save(update_fields=["phase_meta"])
        reset_test_game(copied.pk, self.owner, confirmed=True)
        copied.refresh_from_db()
        self.assertEqual(copied.phase_meta, {})
        self.assertTrue(copied.rules["variants"]["coring"])
        source_party.refresh_from_db()
        self.assertEqual(frozen, (source_party.rules, source_party.map_snapshot, source_party.setup_rules))
