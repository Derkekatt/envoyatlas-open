"""Leak prevention and upload validation against actual anonymous endpoints."""
from copy import deepcopy
from datetime import timedelta
from pathlib import Path
import struct
import tempfile
from unittest.mock import patch

import cv2
import numpy as np
from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.test import override_settings
from .testing_helpers import NorwegianClient as Client, NorwegianTestCase as TestCase
from django.urls import reverse
from django.utils import timezone

from .image_import import ImageImportError, analyze_image
from .models import ChatConversation, ChatMessage, MapImportDraft, MapTemplate, Party, PartyOrder, PartyParticipant, PhaseRecord
from .social_models import Profile
from .party_service import open_registration
from .test_parties import fixture_draft
from .test_parties import fixture_setup


class SpectatorSecurityTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("secret-organizer", email="hidden@example.invalid")
        self.other = get_user_model().objects.create_user("secret-player", email="other@example.invalid")
        self.board, self.setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.party = Party.objects.create(owner=self.owner, name="Synlig tilskuerkamp", map_name=self.board.name,
            setup_name=self.setup.name, map_snapshot=self.setup.map_rules, geometry_snapshot=self.setup.map_geometry,
            setup_snapshot=self.setup.setup_data, setup_rules={}, registration_deadline=timezone.now() + timedelta(days=1),
            victory_sc=3, status="running", public_spectators=True, start_year=2026,
            rules={"privacy": {"anonymous": True}}, territories=self.setup.setup_data["territories"],
            position_data={"phase": {"year": 1901, "season": "Spring", "type": "Movement"},
                "units": {u["region"]: {"nation": u["nation"], "type": u["type"]} for u in self.setup.setup_data["units"]},
                "supply_centers": self.setup.setup_data["supply_centers"],
                "private_marker": "CURRENT_PRIVATE_MARKER"},
            start_selections={"country0": [{"private": "START_CHOICE_SECRET"}]},
            phase_meta={"ready": ["country0"], "private": "READY_SECRET"})
        PartyParticipant.objects.create(party=self.party, user=self.other, nation="country0")
        PartyOrder.objects.create(party=self.party, submitted_by=self.other, phase_key="CURRENT_SECRET_PHASE_KEY",
            province="r0", nation="country0", order={"kind": "move", "from": "r0", "to": "r1", "secret": "ORDER_SECRET"})
        conversation = ChatConversation.objects.create(party=self.party, kind="common", name="Common secret", created_by=self.owner)
        ChatMessage.objects.create(conversation=conversation, sender=self.owner, text="COMMON_CHAT_SECRET")
        self.url = reverse("spectator_data", kwargs={"party_id": self.party.pk})

    def test_anonymous_payload_is_explicit_readonly_allowlist(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        data, raw = response.json(), response.content.decode()
        self.assertEqual(set(data), {"party", "phase", "nations", "map", "units", "leaderboard", "history", "history_view", "outcomes", "result",
                                     "skins", "unit_skins", "sc_skins", "fog"})
        # Country patterns, troop art and supply centre markers (cosmetics) could hint at who plays: none in an anonymous party.
        for kind in ("skins", "unit_skins", "sc_skins"):
            self.assertEqual(data[kind], {})
        self.assertEqual(data["phase"]["year"], 2026)
        self.assertEqual(data["outcomes"], [])
        self.assertEqual(len(data["units"]), 2)
        for token in ("ORDER_SECRET", "START_CHOICE_SECRET", "READY_SECRET", "CURRENT_PRIVATE_MARKER", "secret-player", "secret-organizer", "@example", "COMMON_CHAT_SECRET", "CURRENT_SECRET_PHASE_KEY"):
            self.assertNotIn(token, raw)
        for field in ("readiness", "start_selections", "participants", "submitted_by", "email", "active", "orders", "can_edit", "action_url"):
            self.assertNotIn(field, data)
        self.assertEqual(self.client.post(self.url, {}).status_code, 405)
        self.assertEqual(self.client.get(self.url, {"nation": "country0", "options": 1, "phase_key": "CURRENT_SECRET_PHASE_KEY"}).json(), data)
        html = self.client.get(reverse("spectator_detail", kwargs={"party_id": self.party.pk}))
        self.assertContains(html, "Opprett konto")
        for token in ("ORDER_SECRET", "COMMON_CHAT_SECRET", "secret-player", "hidden@example.invalid"):
            self.assertNotContains(html, token)

    def test_public_flag_is_optin_password_test_private_cancelled_not_listed_or_retrievable(self):
        for changes in ({"public_spectators": False}, {"access": "password"}, {"access": "private"}, {"is_test": True}, {"status": "cancelled"}):
            baseline = {key: getattr(self.party, key) for key in changes}
            Party.objects.filter(pk=self.party.pk).update(**changes)
            with self.subTest(changes=changes):
                self.assertEqual(self.client.get(self.url).status_code, 404)
                self.assertNotContains(self.client.get(reverse("spectator_list")), self.party.name)
            Party.objects.filter(pk=self.party.pk).update(**baseline)
        self.assertContains(self.client.get(reverse("spectator_list")), self.party.name)
        self.assertNotContains(self.client.get(reverse("spectator_list")), self.owner.username)

    def test_only_completed_history_scoped_to_party_public_results_and_sc_ownership(self):
        before = deepcopy(self.party.position_data)
        after = deepcopy(before)
        after["phase"] = {"year": 1901, "season": "Spring", "type": "Retreat"}
        after["supply_centers"] = {"r0": "country1", "r1": "country1"}
        after["resolutions"] = {"r0": "OK"}
        record = PhaseRecord.objects.create(party=self.party, phase_key="completed-record", before=before, after=after,
            orders=[{"kind": "move", "from": "r0", "to": "r1", "secret": "ARBITRARY_METADATA_SECRET"}])
        data = self.client.get(self.url, {"record": record.pk, "stage": "after"}).json()
        self.assertTrue(data["history_view"])
        self.assertEqual(data["outcomes"][0]["order"], {"kind": "move", "from": "r0", "to": "r1"})
        self.assertEqual(data["leaderboard"]["rows"][0]["sc"], 2)
        self.assertNotIn("ARBITRARY_METADATA_SECRET", str(data))
        before_data = self.client.get(self.url, {"record": record.pk, "stage": "before"}).json()
        self.assertEqual(before_data["leaderboard"]["rows"][0]["sc"], 1)
        other_party = deepcopy(self.party)
        other_party.pk = None
        other_party.save()
        foreign = PhaseRecord.objects.create(party=other_party, phase_key="other", before=before, after=after)
        self.assertEqual(self.client.get(self.url, {"record": foreign.pk}).status_code, 404)
        self.assertEqual(self.client.get(self.url, {"record": "CURRENT_SECRET_PHASE_KEY"}).status_code, 404)
        self.assertEqual(self.client.get(self.url, {"record": record.pk, "stage": "orders"}).status_code, 404)

    def test_spectator_access_does_not_grant_chat_order_or_admin_access(self):
        self.assertEqual(self.client.get(reverse("party_chat_data", kwargs={"party_id": self.party.pk})).status_code, 403)
        self.assertIn(self.client.get(reverse("play_data", kwargs={"party_id": self.party.pk})).status_code, (302, 403))
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(reverse("party_chat_data", kwargs={"party_id": self.party.pk})).status_code, 403)
        self.assertEqual(self.client.get(reverse("test_games")).status_code, 403)

    def test_user_content_stays_escaped_in_public_html_and_json_script(self):
        self.party.name = "<img src=x onerror=alert(1)>"
        self.party.description = "<script>alert(1)</script>"
        self.party.save()
        listing = self.client.get(reverse("spectator_list"))
        self.assertContains(listing, "&lt;img")
        self.assertNotContains(listing, "<script>alert(1)</script>")
        page = self.client.get(reverse("spectator_detail", kwargs={"party_id": self.party.pk}))
        self.assertNotContains(page, "<img src=x onerror=alert(1)>")


class ProtectedMediaTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("media-owner")
        self.outside = get_user_model().objects.create_user("media-outsider")
        self.media = tempfile.TemporaryDirectory(prefix="diplomacy-protected-media-")
        self.addCleanup(self.media.cleanup)
        self.override = override_settings(MEDIA_ROOT=self.media.name)
        self.override.enable()
        self.addCleanup(self.override.disable)
        self.raw = cv2.imencode(".png", np.full((30, 40), 200, np.uint8))[1].tobytes()
        self.board = MapTemplate.objects.create(owner=self.owner, name="Privat bilde")
        self.board.source_image.save("private.png", ContentFile(self.raw))
        self.url = "/media/" + self.board.source_image.name

    def test_private_original_and_draft_denied_even_if_map_is_published(self):
        self.board.is_shared = True
        self.board.save()
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.client.force_login(self.outside)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        draft = MapImportDraft.objects.create(map_template=self.board)
        draft.source_image.save("draft.png", ContentFile(self.raw))
        self.assertEqual(self.client.get("/media/" + draft.source_image.name).status_code, 404)
        self.client.force_login(self.owner)
        for url in (self.url, "/media/" + draft.source_image.name):
            response = self.client.get(url)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "image/png")
            self.assertEqual(response["X-Content-Type-Options"], "nosniff")
            self.assertIn("sandbox", response["Content-Security-Policy"])
            # Consume the test client's iterator, which closes the response
            # without closing TestCase's real PostgreSQL transaction.
            self.assertEqual(b"".join(response.streaming_content), self.raw)

    def test_owned_copy_can_read_shared_file_but_unreferenced_and_active_files_rejected(self):
        MapTemplate.objects.create(owner=self.outside, name="Kopi", source_image=self.board.source_image.name)
        self.client.force_login(self.outside)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), self.raw)
        Path(self.media.name, "orphan.png").write_bytes(self.raw)
        self.assertEqual(self.client.get("/media/orphan.png").status_code, 404)
        self.board.source_image.save("active.svg", ContentFile(b"<svg onload='alert(1)'/>"))
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get("/media/" + self.board.source_image.name).status_code, 404)
        self.assertEqual(self.client.get("/media/map_sources/../private.png").status_code, 404)

    def test_public_normalized_avatar_is_raster_only(self):
        profile = Profile.objects.create(user=self.owner, display_name="Image")
        profile.avatar.save("safe.png", ContentFile(self.raw))
        response = self.client.get("/media/" + profile.avatar.name)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(b"".join(response.streaming_content), self.raw)
        profile.avatar.save("bad.svg", ContentFile(b"<svg><script/></svg>"))
        self.assertEqual(self.client.get("/media/" + profile.avatar.name).status_code, 404)


class ImportContentSecurityTests(TestCase):
    def test_non_png_jpg_disguised_extension_rejected_before_decoder(self):
        raw = cv2.imencode(".bmp", np.full((30, 40), 255, np.uint8))[1].tobytes()
        for content in (raw, b"<svg onload='attack()'/>ng", b"<html>image</html>", b"not-image"):
            with self.subTest(content=content[:12]), patch("home.image_import.cv2.imdecode") as decoder:
                with self.assertRaises(ImageImportError):
                    analyze_image(content, "fake.png", 90, 10)
                decoder.assert_not_called()

    def test_zero_and_oversized_dimensions_and_mismatch_extension_before_decode(self):
        raws = [b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", *size) for size in ((0, 30), (9000, 10), (5000, 5000))]
        for raw in raws:
            with self.subTest(raw=raw), patch("home.image_import.cv2.imdecode") as decoder:
                with self.assertRaises(ImageImportError):
                    analyze_image(raw, "bad.png", 90, 1)
                decoder.assert_not_called()
        png = cv2.imencode(".png", np.full((30, 40), 255, np.uint8))[1].tobytes()
        with patch("home.image_import.cv2.imdecode") as decoder:
            with self.assertRaises(ImageImportError):
                analyze_image(png, "mismatch.jpg", 90, 1)
            decoder.assert_not_called()

    def test_malformed_png_is_user_error_and_valid_upload_still_imports(self):
        bad = b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\x0dIHDR" + struct.pack(">II", 40, 30)
        with self.assertRaises(ImageImportError):
            analyze_image(bad, "broken.png", 90, 1)
        png = cv2.imencode(".png", np.full((30, 40), 255, np.uint8))[1].tobytes()
        self.assertEqual(analyze_image(png, "valid.png", 90, 1)["width"], 40)


class PrivateLobbySecurityTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("hidden-lobby-owner")
        self.player = get_user_model().objects.create_user("hidden-lobby-player")
        self.outside = get_user_model().objects.create_user("lobby-outsider")
        board, setup = fixture_setup(self.owner, region_count=4, nation_count=2)
        self.party = open_registration(fixture_draft(self.owner, board, setup, access="password", party_password="secret-lobby-pass").pk, self.owner)
        PartyParticipant.objects.create(party=self.party, user=self.player, nation="country0")
        self.client.force_login(self.outside)
        self.url = reverse("party_lobby", kwargs={"party_id": self.party.pk})

    def assert_minimal(self, response):
        self.assertIn(response.status_code, (200, 400))
        self.assertContains(response, self.party.name, status_code=response.status_code)
        for token in (self.owner.username, self.player.username, "party-map-preview", self.party.map_name,
                      "play-bootstrap", "chat-bootstrap", "Låst kart og startposisjoner", "secret-lobby-pass"):
            self.assertNotContains(response, token, status_code=response.status_code)
        self.assertIsNone(response.context.get("preview"))
        self.assertFalse(response.context.get("participants"))

    def test_unjoined_user_gets_only_admission_prompt_including_invalid_post(self):
        self.assert_minimal(self.client.get(self.url))
        join = reverse("party_join", kwargs={"party_id": self.party.pk})
        self.assert_minimal(self.client.post(join, {}))
        response = self.client.post(join, {"nation": "country1", "party_password": "wrong"}, follow=True)
        self.assert_minimal(response)
        self.assertFalse(self.party.participants.filter(user=self.outside).exists())

    def test_running_private_party_rejects_outsider_but_owner_and_member_keep_access(self):
        self.party.status = "running"
        self.party.save()
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.get(self.url + "?info=1").status_code, 403)
        self.assertEqual(self.client.get(reverse("party_play", args=[self.party.pk])).status_code, 403)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.client.force_login(self.player)
        play_url = reverse("party_play", args=[self.party.pk])
        self.assertRedirects(self.client.get(self.url), play_url, fetch_redirect_response=False)
        self.assertEqual(self.client.get(play_url).status_code, 200)
        self.assertEqual(self.client.get(self.url + "?info=1").status_code, 200)

    def test_join_without_csrf_rejected(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.outside)
        self.assertEqual(client.post(reverse("party_join", kwargs={"party_id": self.party.pk}),
            {"nation": "country1", "party_password": "secret-lobby-pass"}).status_code, 403)
