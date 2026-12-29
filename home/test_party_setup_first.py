"""Each new game chooses a setup, which already owns its map."""
from copy import deepcopy
import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.urls import resolve, reverse
from django.utils import timezone, translation

from .catalog import published_setup
from .models import MapTemplate, Party, PartyDraft, StartSetup
from .test_parties import fixture_draft, fixture_setup
from .testing_helpers import NorwegianTestCase


class SetupFirstPartyWizardTests(NorwegianTestCase):
    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_user("setup-first-owner")
        self.publisher = users.objects.create_user("setup-first-publisher")
        self.board, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.board.name = "Mitt eget grunnkart"
        self.board.save(update_fields=["name"])
        self.setup.name = "Mitt startoppsett"
        self.setup.save(update_fields=["name"])
        self.client.force_login(self.owner)

    def url(self, draft):
        return reverse("party_wizard", kwargs={"draft_id": draft.pk})

    def create_empty(self):
        return self.opened(self.client.get(reverse("party_new")))

    def opened(self, response):
        """The draft a redirect leads to. Two drafts can be made in the same clock tick."""
        self.assertEqual(response.status_code, 302)
        draft = PartyDraft.objects.get(pk=resolve(response.url).kwargs["draft_id"])
        self.assertEqual(response.url, self.url(draft))
        return draft

    def assert_three_steps(self, response, current):
        body = response.content.decode()
        steps = re.search(r'<ol class="party-wizard-steps"[^>]*>(.*?)</ol>', body, re.S)
        self.assertIsNotNone(steps)
        items = re.findall(r'<li\b([^>]*)>(.*?)</li>', steps.group(1), re.S)
        self.assertEqual(len(items), 3)
        for number, (attributes, content) in enumerate(items, 1):
            self.assertRegex(content, rf'<span>\s*{number}\s*</span>')
            self.assertEqual('aria-current="step"' in attributes, number == current)

    def test_new_creation_starts_with_setup_choices_without_map_or_party(self):
        before = (MapTemplate.objects.count(), StartSetup.objects.count(), Party.objects.count())
        draft = self.create_empty()
        self.assertEqual(draft.step, 2)
        self.assertIsNone(draft.map_template_id)
        self.assertIsNone(draft.setup_id)
        response = self.client.get(self.url(draft))
        self.assertEqual(response.context["step"], 2)
        self.assertContains(response, 'name="choose_setup"')
        self.assertNotContains(response, 'type="radio"')
        self.assertTrue(response.context["catalog_select_and_continue"])
        self.assertContains(response, "Mitt startoppsett")
        self.assertNotContains(response, 'name="choose_map"')
        self.assertNotContains(response, 'name="action" value="previous"')
        self.assertTrue(response.context["setup_create_url"].startswith(reverse("setup_create") + "?"))
        self.assertContains(response, "Lag startoppsett")
        self.assertEqual(self.client.get(response.context["setup_create_url"]).status_code, 200)
        self.assert_three_steps(response, 1)
        self.assertEqual((MapTemplate.objects.count(), StartSetup.objects.count(), Party.objects.count()), before)

    def test_selection_advances_to_settings_and_returned_search_keeps_setup_and_its_map(self):
        draft = self.create_empty()
        url = self.url(draft)
        response = self.client.post(url, {"step": 2, "choose_setup": str(self.setup.pk)})
        self.assertRedirects(response, url)
        draft.refresh_from_db()
        self.assertEqual((draft.setup_id, draft.map_template_id, draft.step), (self.setup.pk, self.board.pk, 3))
        settings_page = self.client.get(url)
        self.assertContains(settings_page, "Partiinnstillinger")
        self.assert_three_steps(settings_page, 2)
        response = self.client.get(url, {"step": 2, "q": "finnes-ikke", "sort": "name", "page_mine": 999})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Mitt startoppsett")
        self.assertContains(response, f'name="setup" value="{self.setup.pk}"')
        draft.refresh_from_db()
        self.assertEqual((draft.setup_id, draft.map_template_id), (self.setup.pk, self.board.pk))
        self.assertEqual(draft.step, 2)
        response = self.client.post(url, {"step": 2, "setup": str(self.setup.pk), "action": "next"})
        self.assertRedirects(response, url)
        draft.refresh_from_db()
        self.assertEqual(draft.step, 3)
        self.assert_three_steps(self.client.get(url), 2)

    def test_old_step_one_draft_and_old_get_link_skip_map_without_losing_work(self):
        draft = fixture_draft(self.owner, self.board, self.setup, access="password", party_password="saved-secret")
        draft.step = 1
        draft.save(update_fields=["step"])
        frozen = deepcopy((draft.map_template_id, draft.setup_id, draft.settings_data, draft.password_hash))
        response = self.client.get(self.url(draft), {"step": 1})
        self.assertEqual(response.status_code, 200)
        draft.refresh_from_db()
        self.assertEqual(draft.step, 2)
        self.assertEqual((draft.map_template_id, draft.setup_id, draft.settings_data, draft.password_hash), frozen)
        self.assertNotContains(response, 'name="choose_map"')
        self.assert_three_steps(response, 1)

    def test_existing_settings_and_review_steps_are_not_renumbered_in_storage(self):
        draft = fixture_draft(self.owner, self.board, self.setup, name="Behold oppsett og innstillinger")
        frozen = deepcopy((draft.map_template_id, draft.setup_id, draft.settings_data, draft.password_hash))
        for internal, visible in ((3, 2), (4, 3)):
            with self.subTest(internal=internal):
                response = self.client.get(self.url(draft), {"step": internal})
                self.assertEqual(response.status_code, 200)
                self.assertEqual(response.context["step"], internal)
                self.assert_three_steps(response, visible)
                draft.refresh_from_db()
                self.assertEqual((draft.map_template_id, draft.setup_id, draft.settings_data, draft.password_hash), frozen)

    def test_saved_draft_menu_uses_three_visible_steps_without_rewriting_storage(self):
        drafts = [PartyDraft.objects.create(owner=self.owner, step=step, settings_data={"name": f"Utkast {step}"})
                  for step in (1, 2, 3, 4)]
        response = self.client.get(reverse("party_menu"))
        body = response.content.decode()
        for draft, visible in zip(drafts, (1, 1, 2, 3)):
            with self.subTest(internal=draft.step):
                row = re.search(r'<li>\s*<a href="' + re.escape(self.url(draft)) + r'"[^>]*>.*?</li>', body, re.S)
                self.assertIsNotNone(row)
                self.assertRegex(row.group(), rf'steg\s+{visible}\s+av\s+3')
                draft.refresh_from_db()
                self.assertEqual(draft.step, int(draft.settings_data["name"].split()[-1]))

    def test_starting_from_existing_setup_still_opens_settings_directly(self):
        draft = self.opened(self.client.post(reverse("setup_party", kwargs={"setup_id": self.setup.pk})))
        self.assertEqual((draft.setup_id, draft.map_template_id, draft.step), (self.setup.pk, self.board.pk, 3))
        self.assert_three_steps(self.client.get(self.url(draft)), 2)

    def test_new_game_never_reuses_saved_settings_password_or_opened_marker(self):
        previous = fixture_draft(self.owner, self.board, self.setup,
            name="Bare dette partiet", access="password", party_password="private-game-password", coring_enabled=True)
        previous.settings_data["_opened_party_id"] = "previous-game-marker"
        previous.save(update_fields=["settings_data"])
        frozen = deepcopy((previous.settings_data, previous.password_hash, self.setup.setup_data,
                           self.setup.map_rules, self.setup.map_geometry))

        fresh = self.create_empty()
        self.assertEqual(fresh.settings_data, {})
        self.assertEqual(fresh.password_hash, "")
        self.assertIsNone(fresh.setup_id)
        response = self.client.post(self.url(fresh), {"step": 2, "choose_setup": str(self.setup.pk)})
        self.assertEqual(response.status_code, 302)
        fresh.refresh_from_db()
        self.assertEqual(fresh.setup_id, self.setup.pk)
        self.assertEqual(fresh.settings_data, {})
        self.assertEqual(fresh.password_hash, "")

        direct = self.opened(self.client.post(reverse("setup_party", args=[self.setup.pk])))
        self.assertNotEqual(direct.pk, fresh.pk)
        self.assertEqual((direct.setup_id, direct.step), (self.setup.pk, 3))
        self.assertEqual(direct.settings_data, {})
        self.assertEqual(direct.password_hash, "")
        previous.refresh_from_db()
        self.setup.refresh_from_db()
        self.assertEqual((previous.settings_data, previous.password_hash, self.setup.setup_data,
                          self.setup.map_rules, self.setup.map_geometry), frozen)

    def test_creation_menu_only_lists_owned_unfinished_work_not_opened_games(self):
        unfinished = fixture_draft(self.owner, self.board, self.setup, name="Fortsett mitt utkast")
        opened = fixture_draft(self.owner, self.board, self.setup, name="Ferdig opprettet parti")
        opened.settings_data["_opened_party_id"] = "opened-game-marker"
        opened.save(update_fields=["settings_data"])
        private = PartyDraft.objects.create(owner=self.publisher, settings_data={"name": "Andres private utkast"})
        response = self.client.get(reverse("party_menu"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([draft.pk for draft in response.context["drafts"]], [unfinished.pk])
        self.assertContains(response, self.url(unfinished))
        self.assertNotContains(response, self.url(opened))
        self.assertNotContains(response, self.url(private))
        self.assertNotContains(response, "Ferdig opprettet parti")
        self.assertNotContains(response, "Andres private utkast")

    def test_legacy_examples_link_uses_the_starting_setup_catalogue(self):
        self.assertRedirects(self.client.get(reverse("party_examples")),
                             reverse("setup_list") + "#catalog-official")

    def test_previous_cannot_reopen_removed_map_step(self):
        draft = fixture_draft(self.owner, self.board, self.setup)
        url = self.url(draft)
        for payload in ({"step": 2, "action": "previous", "setup": str(self.setup.pk)},
                        {"step": 2, "action": "previous", "setup": ""}):
            response = self.client.post(url, payload)
            self.assertEqual(response.status_code, 302)
            draft.refresh_from_db()
            self.assertEqual(draft.step, 2)
            self.assertEqual((draft.setup_id, draft.map_template_id), (self.setup.pk, self.board.pk))
        response = self.client.post(url, {"step": 3, "action": "previous", "name": "", "description": "Delvis lagret"})
        self.assertEqual(response.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.step, 2)
        self.assertEqual(draft.settings_data["description"], "Delvis lagret")

    def test_other_setup_changes_map_automatically_but_keeps_settings_password_and_sources(self):
        other_map, other_setup = fixture_setup(self.owner, region_count=5, nation_count=2)
        draft = fixture_draft(self.owner, self.board, self.setup, access="password", party_password="saved-secret", coring_enabled=True)
        frozen = deepcopy((draft.settings_data, draft.password_hash, self.setup.map_rules, self.setup.setup_data,
                           other_setup.map_rules, other_setup.setup_data, self.board.map_data, other_map.map_data))
        response = self.client.post(self.url(draft), {"step": 2, "choose_setup": str(other_setup.pk)})
        self.assertEqual(response.status_code, 302)
        draft.refresh_from_db()
        self.setup.refresh_from_db()
        other_setup.refresh_from_db()
        self.board.refresh_from_db()
        other_map.refresh_from_db()
        self.assertEqual((draft.setup_id, draft.map_template_id, draft.step), (other_setup.pk, other_map.pk, 3))
        self.assertEqual((draft.settings_data, draft.password_hash, self.setup.map_rules, self.setup.setup_data,
                          other_setup.map_rules, other_setup.setup_data, self.board.map_data, other_map.map_data), frozen)

    def test_published_setup_uses_published_snapshot_even_when_source_map_is_private(self):
        source, shared = fixture_setup(self.publisher, region_count=5, nation_count=2)
        shared.is_shared = True
        shared.published_data = published_setup(shared)
        shared.published_data["published_at"] = timezone.now().isoformat()
        frozen = deepcopy(shared.published_data)
        shared.setup_data["nations"][0]["name"] = "Ikke publisert endring"
        shared.save(update_fields=["is_shared", "published_data", "setup_data"])
        source.map_data["regions"][0]["name"] = "Privat kartendring"
        source.save(update_fields=["map_data"])
        draft = self.create_empty()
        response = self.client.post(self.url(draft), {"step": 2, "choose_setup": str(shared.pk)})
        self.assertEqual(response.status_code, 302)
        draft.refresh_from_db()
        # Used directly, without copying setup or map into the user's lists.
        self.assertEqual(draft.setup_id, shared.pk)
        self.assertEqual(draft.map_template_id, source.pk)
        self.assertFalse(StartSetup.objects.filter(owner=self.owner).exclude(pk=self.setup.pk).exists())
        from .catalog import published_setup_view
        view = published_setup_view(self.owner, draft.setup)
        self.assertEqual(view.setup_data, frozen["setup_data"])
        self.assertEqual(view.map_geometry, frozen["map_geometry"])
        self.assertEqual(view.map_rules["regions"], frozen["map_rules"]["regions"])
        page = self.client.get(self.url(draft))
        self.assertNotContains(page, "Ikke publisert endring")
        self.assertNotContains(page, "Privat kartendring")
        shared.refresh_from_db()
        self.assertEqual(shared.published_data, frozen)

    def test_builtin_setup_is_used_directly_without_changing_original(self):
        self.setup.is_builtin = True
        self.setup.save(update_fields=["is_builtin"])
        frozen = deepcopy((self.setup.setup_data, self.setup.map_rules, self.setup.map_geometry))
        draft = self.create_empty()
        response = self.client.post(self.url(draft), {"step": 2, "choose_setup": str(self.setup.pk)})
        self.assertEqual(response.status_code, 302)
        draft.refresh_from_db()
        self.assertEqual(draft.setup_id, self.setup.pk)
        self.assertEqual(StartSetup.objects.filter(owner=self.owner).count(), 1)
        self.setup.refresh_from_db()
        self.assertEqual((self.setup.setup_data, self.setup.map_rules, self.setup.map_geometry), frozen)

    def test_private_or_archived_setup_cannot_be_selected(self):
        _, other = fixture_setup(self.publisher, region_count=4, nation_count=2)
        draft = fixture_draft(self.owner, self.board, self.setup)
        frozen = deepcopy((draft.setup_id, draft.map_template_id, draft.settings_data, draft.step))
        for archived in (False, True):
            if archived:
                other.owner = self.owner
                other.archived_at = timezone.now()
                other.save(update_fields=["owner", "archived_at"])
            with self.subTest(archived=archived):
                response = self.client.post(self.url(draft), {"step": 2, "choose_setup": str(other.pk)})
                self.assertEqual(response.status_code, 400)
                draft.refresh_from_db()
                self.assertEqual((draft.setup_id, draft.map_template_id, draft.settings_data, draft.step), frozen)

    def test_new_game_button_and_intro_use_selected_language(self):
        for language, label, intro in (
                ("nb", "Opprett parti", "Velg et startoppsett. Kartet og landfordelingen følger med."),
                ("en-gb", "Create game", "Choose a starting setup. Its map and allocation of territories are included.")):
            with self.subTest(language=language), translation.override(language):
                self.client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
                response = self.client.get(reverse("party_menu"))
                self.assertContains(response, label)
                self.assertNotContains(response, "Opprett partimal")
                self.assertNotContains(response, "Create game template")
                self.assertNotContains(response, "Opprett parti fra kartvalg")
                draft = self.create_empty()
                response = self.client.get(self.url(draft))
                self.assertContains(response, intro)
                self.assert_three_steps(response, 1)

    def test_only_owner_can_open_draft_or_choose_its_setup(self):
        draft = self.create_empty()
        self.client.force_login(self.publisher)
        self.assertEqual(self.client.get(self.url(draft)).status_code, 404)
        self.assertEqual(self.client.post(self.url(draft), {"step": 2, "choose_setup": str(self.setup.pk)}).status_code, 404)
        draft.refresh_from_db()
        self.assertIsNone(draft.setup_id)

