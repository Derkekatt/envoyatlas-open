"""Ordinary and anonymous users discover only content their role permits."""
import re
import uuid
from urllib.parse import parse_qs, urlsplit

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import override_settings
from .testing_helpers import NorwegianClient as Client, NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone

from .models import MapTemplate, Party, PartyDraft, PartyParticipant, StartSetup
from .party_service import open_registration
from .social_models import Profile
from .test_parties import fixture_draft, fixture_setup


class DiscoveryAccessTests(TestCase):
    password = "Ordinary-discovery-passphrase!384"

    def setUp(self):
        self.owner = get_user_model().objects.create_user("secret-creator", password=self.password)
        self.guest = get_user_model().objects.create_user("discovery-player", password=self.password)
        Profile.objects.create(user=self.owner, display_name="Public Maker")
        self.board, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.party = open_registration(fixture_draft(self.owner, self.board, self.setup).pk, self.owner)

    def watch(self):
        self.party.public_spectators = True
        self.party.save(update_fields=["public_spectators"])

    @override_settings(DEBUG=True)
    def test_even_loopback_cannot_edit_or_create_without_login(self):
        legacy = MapTemplate.objects.create(name="Private ownerless legacy")
        before = MapTemplate.objects.count()
        self.assertEqual(self.client.get(reverse("workshop")).status_code, 302)
        for name in ("map_editor", "wizard_save", "map_connections", "godip_export", "geometry_preview", "image_import_preview", "map_validation", "map_complete"):
            response = self.client.post(reverse(name, kwargs={"map_id": legacy.id}), REMOTE_ADDR="127.0.0.1")
            self.assertEqual(response.status_code, 302, name)
            self.assertTrue(response.url.startswith(reverse("login")), name)
        self.client.post(reverse("map_create"), {"name": "Must not exist"})
        self.assertEqual(MapTemplate.objects.count(), before)
        response = self.client.get(reverse("workshop"))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(reverse("login")))
        self.assertNotIn(legacy.name.encode(), response.content)

    def test_every_create_copy_edit_and_join_endpoint_requires_login(self):
        routes = [("setup_create", {}), ("setup_editor", {"setup_id": self.setup.pk}),
                  ("setup_copy", {"setup_id": self.setup.pk}), ("setup_save", {"setup_id": self.setup.pk}),
                  ("party_create", {}), ("party_join", {"party_id": self.party.pk}),
                  ("map_copy", {"map_id": self.board.pk})]
        before = (MapTemplate.objects.count(), StartSetup.objects.count(), PartyDraft.objects.count(), PartyParticipant.objects.count())
        for name, arguments in routes:
            response = self.client.post(reverse(name, kwargs=arguments))
            self.assertEqual(response.status_code, 302, name)
            self.assertTrue(response.url.startswith(reverse("login")), name)
        self.assertEqual(before, (MapTemplate.objects.count(), StartSetup.objects.count(), PartyDraft.objects.count(), PartyParticipant.objects.count()))

    def test_login_returns_to_join_form_but_never_joins_automatically(self):
        url = reverse("party_lobby", kwargs={"party_id": self.party.pk})
        response = self.client.post(reverse("party_join", kwargs={"party_id": self.party.pk}), {"nation": "country0"})
        self.assertEqual(parse_qs(urlsplit(response.url).query)["next"], [url])
        response = self.client.post(reverse("login"), {"username": self.guest.username, "password": self.password, "next": url})
        self.assertRedirects(response, url)
        self.assertFalse(self.party.participants.exists())
        self.client.post(reverse("party_join", kwargs={"party_id": self.party.pk}), {"nation": "country0"})
        self.assertEqual(list(self.party.participants.values_list("user_id", flat=True)), [self.guest.pk])

    def test_map_creation_redirect_after_login_shows_form_without_creating(self):
        response = self.client.post(reverse("map_create"), {"name": "Lost anonymous POST"})
        destination = parse_qs(urlsplit(response.url).query)["next"][0]
        self.client.post(reverse("login"), {"username": self.guest.username, "password": self.password, "next": destination})
        self.assertRedirects(self.client.get(destination), reverse("workshop"))
        self.assertFalse(MapTemplate.objects.filter(name="Lost anonymous POST").exists())

    def test_expired_mutation_returns_to_a_get_page_instead_of_replaying_post(self):
        routes = [("wizard_save", {"map_id": self.board.pk}, "map_editor", {"map_id": self.board.pk}),
                  ("catalog_reaction", {"kind": "map", "target_id": self.board.pk}, "catalog_detail", {"kind": "map", "target_id": self.board.pk}),
                  ("setup_copy", {"setup_id": self.setup.pk}, "catalog_detail", {"kind": "setup", "target_id": self.setup.pk})]
        for route, arguments, target, target_arguments in routes:
            response = self.client.post(reverse(route, kwargs=arguments))
            self.assertEqual(parse_qs(urlsplit(response.url).query)["next"], [reverse(target, kwargs=target_arguments)])

    @override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
    def test_verification_keeps_original_safe_destination_without_performing_it(self):
        target = reverse("setup_create")
        before = StartSetup.objects.count()
        self.client.post(reverse("register"), {"username": "verified-discovery", "email": "new@example.invalid",
            "password1": self.password, "password2": self.password, "accept_terms": "on", "next": target})
        link = re.search(r"https?://[^\s]+/confirm/[^\s]+/", mail.outbox[-1].body).group(0)
        self.assertRedirects(self.client.post(urlsplit(link).path), target, fetch_redirect_response=False)
        self.assertEqual(StartSetup.objects.count(), before)

    def test_spectator_navigation_preserves_authenticated_session_on_list_and_detail(self):
        self.watch()
        self.client.force_login(self.guest)
        session = self.client.session.session_key
        for url in (reverse("spectator_list"), reverse("spectator_detail", kwargs={"party_id": self.party.pk})):
            page = self.client.get(url)
            self.assertContains(page, "Konto: discovery-player")
            self.assertContains(page, reverse("party_mine"))
            self.assertContains(page, reverse("workshop"))
            self.assertNotContains(page, '>Logg inn</a>')
            self.assertEqual(self.client.session.session_key, session)
            self.assertEqual(int(self.client.session["_auth_user_id"]), self.guest.pk)

    def test_anonymous_spectator_has_explicit_login_and_no_create_or_join_forms(self):
        self.watch()
        page = self.client.get(reverse("spectator_list"))
        self.assertContains(page, "Logg inn for å finne og bli med")
        self.assertNotContains(page, 'action="' + reverse("party_join", kwargs={"party_id": self.party.pk}) + '"')
        self.assertNotContains(page, self.owner.email if self.owner.email else "Never-public-email@example.invalid")
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_official_flags_are_admin_only_and_do_not_grant_private_game_access(self):
        Party.objects.filter(pk=self.party.pk).update(is_official=True, access="password")
        self.assertNotContains(self.client.get(reverse("spectator_list")), self.party.name)
        self.client.force_login(self.guest)
        page = self.client.get(reverse("party_find"))
        self.assertNotContains(page, self.party.name)
        self.assertEqual(self.client.get(reverse("admin:home_party_change", args=[self.party.pk])).status_code, 302)
        self.assertFalse(self.board.is_builtin or self.setup.is_builtin)

    def test_hidden_organizer_is_neither_rendered_nor_searchable(self):
        self.watch()
        self.party.rules["privacy"] = {"hide_identities": True}
        self.party.save(update_fields=["rules"])
        self.client.force_login(self.guest)
        for route in ("spectator_list", "party_find"):
            page = self.client.get(reverse(route))
            self.assertContains(page, "Skjult arrangør")
            self.assertNotContains(page, self.owner.username)
            self.assertNotContains(page, "Public Maker")
            for identity in ("secret-creator", "Public Maker"):
                page = self.client.get(reverse(route), {"creator": identity})
                self.assertNotContains(page, self.party.name)

    def test_combined_party_filters_use_all_participants_and_real_timers(self):
        PartyParticipant.objects.create(party=self.party, user=self.guest, nation="country0")
        PartyParticipant.objects.create(party=self.party, user=self.owner, nation="country1")
        self.party.rules["timers"]["movement"] = 300
        self.party.save(update_fields=["rules"])
        self.client.force_login(self.guest)
        query = {"q": "Skole", "creator": "Public Maker", "min_participants": "2", "max_minutes": "5", "status": "waiting", "sort": "participants"}
        page = self.client.get(reverse("party_find"), query)
        self.assertEqual(page.context["catalog_total"], 1)
        mine = next(section for section in page.context["catalog_sections"] if section["key"] == "mine")
        self.assertEqual(mine["items"][0].filled_count, 2)
        self.assertEqual(mine["items"][0].catalog_owner, "Public Maker")
        self.assertEqual(mine["items"][0].catalog_duration, 5)
        self.assertEqual(self.client.get(reverse("party_find"), {**query, "free": "yes"}).context["catalog_total"], 0)
        self.assertEqual(self.client.get(reverse("party_find"), {**query, "max_minutes": "4"}).context["catalog_total"], 0)

    def test_party_pages_are_bounded_and_keep_filters(self):
        self.watch()
        for index in range(17):
            source = Party.objects.get(pk=self.party.pk)
            source.pk = uuid.uuid4()
            source.name = f"Browse game {index:02}"
            source.save(force_insert=True)
        page = self.client.get(reverse("spectator_list"), {"q": "Browse", "sort": "name"})
        section = next(section for section in page.context["catalog_sections"] if section["key"] == "published")
        self.assertEqual(section["count"], 17)
        self.assertEqual(len(section["items"]), 6)
        self.assertIn("q=Browse", section["more_url"])
        page = self.client.get(section["more_url"])
        section = next(section for section in page.context["catalog_sections"] if section["key"] == "published")
        self.assertEqual(len(section["items"]), 12)
        page = self.client.get(section["next_url"])
        section = next(section for section in page.context["catalog_sections"] if section["key"] == "published")
        self.assertEqual(len(section["items"]), 5)
