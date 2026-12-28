"""Shared discovery in creation flows, with explicit private snapshot selection."""
from copy import deepcopy

from django.contrib.auth import get_user_model
from .testing_helpers import NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone

from .catalog import published_setup
from .map_completion import complete_map
from .models import MapTemplate, PartyDraft, StartSetup
from .social_models import Profile
from .test_parties import fixture_draft, fixture_setup


class CatalogPickerTests(TestCase):
    def setUp(self):
        users = get_user_model()
        self.owner = users.objects.create_user("picker-owner")
        self.creator = users.objects.create_user("picker-publisher", email="private-publisher@example.invalid")
        Profile.objects.create(user=self.creator, display_name="Offentlig kartskaper")
        self.source, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.source.name = "Mitt grunnkart"
        self.source.save(update_fields=["name"])
        self.shared_map, self.shared_setup = fixture_setup(self.creator, region_count=6, nation_count=3)
        self.shared_map.name = "Privat kildekart"
        self.shared_map.save(update_fields=["name"])
        self.shared_setup.name = "Delt startoppsett"
        self.shared_setup.is_shared = True
        self.shared_setup.published_data = published_setup(self.shared_setup)
        self.shared_setup.published_data["published_at"] = timezone.now().isoformat()
        self.shared_setup.save(update_fields=["name", "is_shared", "published_data"])
        self.client.force_login(self.owner)

    def draft(self):
        draft = fixture_draft(self.owner, self.source, self.setup, name="Bevar partinavnet", description="Bevar frister og regler")
        draft.step = 2
        draft.save(update_fields=["step"])
        return draft, reverse("party_wizard", kwargs={"draft_id": draft.pk})

    def test_shared_search_appears_in_map_and_setup_pickers_without_creating_content(self):
        draft, url = self.draft()
        before = (MapTemplate.objects.count(), StartSetup.objects.count())
        for path, choice in ((reverse("setup_create"), "choose_map"), (url + "?step=1", "choose_setup")):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "Offisielle")
            self.assertContains(response, "Mine")
            self.assertContains(response, "Publiserte")
            self.assertContains(response, 'name="q"')
            self.assertNotContains(response, 'name="creator"')
            self.assertContains(response, 'name="sort"')
            self.assertContains(response, f'name="{choice}"')
            if choice == "choose_setup":
                self.assertNotContains(response, 'type="radio"')
            else:
                self.assertContains(response, 'type="radio"')
            self.assertNotContains(response, "private-publisher@example.invalid")
        self.assertEqual((MapTemplate.objects.count(), StartSetup.objects.count()), before)

    def test_setup_creation_select_is_not_create_and_name_survives_search_and_reload(self):
        url = reverse("setup_create")
        before = StartSetup.objects.count()
        response = self.client.post(url, {"choose_map": str(self.source.pk), "name": "Mitt halvferdige navn"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="Mitt halvferdige navn"')
        self.assertEqual(response.context["selected_map"], str(self.source.pk))
        self.assertEqual(StartSetup.objects.count(), before)
        response = self.client.get(url, {"q": "ingen match", "sort": "name"})
        self.assertContains(response, 'value="Mitt halvferdige navn"')
        self.assertContains(response, "Mitt grunnkart")  # Kept outside filtered cards.
        self.assertEqual(response.context["catalog_total"], 0)
        self.assertEqual(StartSetup.objects.count(), before)
        response = self.client.get(url)
        self.assertEqual(response.context["selected_map"], str(self.source.pk))

    def test_create_selector_uses_only_chosen_approved_version_and_preserves_legacy_post(self):
        board, _, _, _ = complete_map(self.source.pk, self.source.map_data["version"])
        approved = board.approved_versions.first()
        response = self.client.post(reverse("setup_create"), {"choose_map": str(board.pk), "name": "Valgt versjon"})
        self.assertEqual(response.context["selected_version"], str(approved.version))
        self.assertContains(response, 'name="map_version"')
        response = self.client.post(reverse("setup_create"), {
            "map_id": f"{board.pk}:{approved.version}", "name": "Fra ferdig kart", "action": "create",
        })
        self.assertEqual(response.status_code, 302)
        created = StartSetup.objects.get(name="Fra ferdig kart")
        self.assertEqual(created.map_rules, approved.map_rules)

    def test_get_filters_do_not_replace_draft_selection_or_settings_or_copy_published_setup(self):
        draft, url = self.draft()
        frozen = deepcopy((draft.map_template_id, draft.setup_id, draft.settings_data, draft.password_hash))
        before = (MapTemplate.objects.count(), StartSetup.objects.count())
        response = self.client.get(url, {"q": "Delt", "players": 3, "sort": "name"})
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Delt startoppsett")
        self.assertContains(response, "Offentlig kartskaper")
        self.assertContains(response, "oppsettrevisjon")
        self.assertNotContains(response, "private-publisher@example.invalid")
        draft.refresh_from_db()
        self.assertEqual((draft.map_template_id, draft.setup_id, draft.settings_data, draft.password_hash), frozen)
        self.assertEqual((MapTemplate.objects.count(), StartSetup.objects.count()), before)

    def test_selecting_published_setup_uses_its_frozen_publication_and_keeps_other_draft_work(self):
        draft, url = self.draft()
        frozen_source = deepcopy((self.shared_setup.published_data, self.shared_map.map_data))
        settings = deepcopy(draft.settings_data)
        # A newer private edit must not leak into the public choice or copy.
        self.shared_setup.setup_data["nations"][0]["name"] = "Privat senere endring"
        self.shared_setup.save(update_fields=["setup_data"])
        response = self.client.post(url, {"step": 2, "choose_setup": str(self.shared_setup.pk)})
        self.assertRedirects(response, url)
        draft.refresh_from_db()
        # The publication is used directly; nothing is copied to the user.
        from .catalog import published_setup_view
        self.assertEqual(draft.setup_id, self.shared_setup.pk)
        self.assertEqual(draft.map_template_id, self.shared_map.pk)
        self.assertEqual(StartSetup.objects.filter(owner=self.owner).exclude(pk=self.setup.pk).count(), 0)
        selected = published_setup_view(self.owner, draft.setup)
        self.assertEqual(selected.setup_data, frozen_source[0]["setup_data"])
        self.assertEqual(selected.map_geometry, frozen_source[0]["map_geometry"])
        self.assertNotContains(self.client.get(url, {"step": 3}), "Privat senere endring")
        self.assertEqual(draft.settings_data, settings)
        self.assertEqual(draft.step, 3)
        self.shared_setup.refresh_from_db()
        self.shared_map.refresh_from_db()
        self.assertEqual((self.shared_setup.published_data, self.shared_map.map_data), frozen_source)
        settings_page = self.client.get(url)
        self.assertContains(settings_page, "Partiinnstillinger")
        self.assertContains(self.client.get(url, {"step": 2}), "oppsettrevisjon 1")

    def test_own_setup_on_another_map_can_be_selected_without_copying(self):
        draft, url = self.draft()
        other_map, other_setup = fixture_setup(self.owner, region_count=5, nation_count=2)
        before = StartSetup.objects.count()
        original_settings = deepcopy(draft.settings_data)
        response = self.client.post(url, {"step": 2, "choose_setup": str(other_setup.pk)}, follow=True)
        self.assertContains(response, "Kartvalget er oppdatert")
        draft.refresh_from_db()
        self.assertEqual(draft.setup_id, other_setup.pk)
        self.assertEqual(draft.map_template_id, other_map.pk)
        self.assertEqual(draft.step, 3)
        self.assertEqual(draft.settings_data, original_settings)
        self.assertEqual(StartSetup.objects.count(), before)

    def test_explicit_map_change_warns_and_clears_only_the_incompatible_setup(self):
        draft, url = self.draft()
        other_map, _ = fixture_setup(self.owner, region_count=5, nation_count=2)
        original_settings = deepcopy(draft.settings_data)
        response = self.client.post(url, {"step": 1, "choose_map": str(other_map.pk)}, follow=True)
        self.assertContains(response, "Tidligere startoppsett er fjernet")
        draft.refresh_from_db()
        self.assertIsNone(draft.setup_id)
        self.assertEqual(draft.map_template_id, other_map.pk)
        self.assertEqual(draft.settings_data, original_settings)

    def test_private_or_unpublished_setup_cannot_be_selected_by_forged_post(self):
        draft, url = self.draft()
        self.shared_setup.is_shared = False
        self.shared_setup.save(update_fields=["is_shared"])
        before = StartSetup.objects.count()
        response = self.client.post(url, {"step": 2, "choose_setup": str(self.shared_setup.pk)})
        self.assertEqual(response.status_code, 400)
        draft.refresh_from_db()
        self.assertEqual(draft.setup_id, self.setup.pk)
        self.assertEqual(StartSetup.objects.count(), before)

    def test_reselecting_same_map_keeps_setup_and_official_setup_is_used_without_copy(self):
        draft, url = self.draft()
        self.client.post(url, {"step": 1, "choose_map": str(self.source.pk)})
        draft.refresh_from_db()
        self.assertEqual(draft.setup_id, self.setup.pk)
        self.setup.is_builtin = True
        self.setup.save(update_fields=["is_builtin"])
        response = self.client.post(url, {"step": 2, "choose_setup": str(self.setup.pk)})
        self.assertEqual(response.status_code, 302)
        draft.refresh_from_db()
        # Official setups are used through their publication, never copied.
        before = StartSetup.objects.count()
        self.assertEqual(draft.setup_id, self.setup.pk)
        self.assertTrue(draft.setup.is_builtin)
        self.assertEqual(StartSetup.objects.count(), before)

    def test_setup_picker_session_state_does_not_cross_another_party_return_link(self):
        url = reverse("setup_create")
        draft, return_url = self.draft()
        self.client.post(url, {"choose_map": str(self.source.pk), "name": "Bare første flyt", "next": return_url})
        other = PartyDraft.objects.create(owner=self.owner)
        response = self.client.get(url, {"next": reverse("party_wizard", kwargs={"draft_id": other.pk})})
        self.assertEqual(response.context["form_name"], "")
        self.assertEqual(response.context["selected_map"], "")
