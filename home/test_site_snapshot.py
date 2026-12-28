"""Private, backend-neutral transfer retains IDs and refuses unsafe restores."""
from copy import deepcopy
from datetime import timedelta
from hashlib import sha256
from io import StringIO
import json
from pathlib import Path
import stat
import tempfile
from unittest.mock import patch
from zipfile import ZipFile, ZIP_DEFLATED

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.admin.models import LogEntry, CHANGE
from django.contrib.contenttypes.models import ContentType
from django.contrib.sessions.models import Session
from django.core.files.base import ContentFile
from django.core.management import call_command, CommandError
from django.test import override_settings
from django.utils import timezone, translation

from .account_models import AccountRateLimit, AccountSecurity
from .chat_models import ChatConversation, ChatMembership, ChatMessage, ChatSendQuota
from .email_factor_models import EmailSecondFactor, EmailSecondFactorChallenge, SecondFactorEmailChange
from .models import MapTemplate, MapVersion, Party, PartyParticipant, StartSetup
from .site_snapshot import EXCLUDED, SiteSnapshotError, export_snapshot, import_snapshot
from .social_models import Profile
from .support_models import SiteEmailConfiguration
from .test_parties import fixture_setup
from .testing_helpers import NorwegianTransactionTestCase as TransactionTestCase
from .two_factor import _cipher, _decrypt, _recovery_digest
from .two_factor_models import AdminSecondFactor


@override_settings(SECRET_KEY="isolated-snapshot-key-only-for-tests-1", SECRET_KEY_FALLBACKS=[])
class SiteSnapshotTests(TransactionTestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.folder = Path(self.temporary.name)
        self.source_media = self.folder / "source-media"
        self.target_media = self.folder / "target-media"
        self.enterContext(override_settings(MEDIA_ROOT=self.source_media))
        users = get_user_model()
        self.admin = users.objects.create_superuser(pk=47, username="snapshot-admin", email="admin@example.invalid", password="PrivateFixtureOnly!7182")
        self.player = users.objects.create_user(pk=91, username="snapshot-player", password="PlayerFixtureOnly!6271")
        self.permission = Permission.objects.get(codename="view_maptemplate")
        self.group = Group.objects.create(pk=56, name="Snapshot moderators")
        self.group.permissions.add(self.permission)
        self.player.groups.add(self.group)
        self.player.user_permissions.add(self.permission)
        self.board, self.setup = fixture_setup(self.admin, region_count=3, nation_count=2)
        self.board.editor_state = {"step": 4, "import_accepted": True}
        self.board.is_shared = self.board.is_builtin = True
        self.board.published_data = {"name": "Published version", "map_data": deepcopy(self.board.map_data)}
        self.board.source_image.save("original.png", ContentFile(b"isolated-original-image"))
        self.version = MapVersion.objects.create(map_template=self.board, version=1, name=self.board.name,
            map_data=self.board.map_data, geometry_data=self.board.geometry_data, map_rules=self.setup.map_rules,
            fingerprint="a" * 64, validation={"valid": True})
        LogEntry.objects.create(user=self.admin, content_type=ContentType.objects.get_for_model(MapTemplate),
            object_id=str(self.board.pk), object_repr=self.board.name, action_flag=CHANGE, change_message="Fixture audit")
        self.setup.is_shared = self.setup.is_builtin = True
        self.setup.published_data = {"revision": 1, "setup_data": deepcopy(self.setup.setup_data)}
        # Historical JSON assets are not necessarily the current FileField.
        legacy = self.source_media / "map_sources" / "old-snapshot.png"
        legacy.parent.mkdir(parents=True, exist_ok=True)
        legacy.write_bytes(b"legacy-original-image")
        self.setup.map_geometry["source_image_url"] = "/media/map_sources/old-snapshot.png"
        self.setup.map_geometry["description"] = "/media/map_sources/free-text-is-not-a-file.png"
        self.setup.save()
        profile = Profile.objects.create(user=self.player, display_name="Original player")
        profile.avatar.save("avatar.png", ContentFile(b"isolated-avatar"))
        now = timezone.now()
        AccountSecurity.objects.create(user=self.admin, email_verified_at=now, requires_email_verification=True,
            pending_email="unconfirmed@example.invalid", verification_nonce="pending-secret", verification_sent_at=now)
        EmailSecondFactor.objects.create(user=self.admin, enabled_at=now, last_sent_at=now)
        self.factor = AdminSecondFactor.objects.create(user=self.admin,
            secret_encrypted=_cipher(self.admin.pk).encrypt(b"ISOLATEDTOTPSECRET").decode(),
            pending_encrypted="discard-pending-secret", pending_nonce="discard-pending-nonce", pending_started_at=now,
            enabled_at=now, last_counter=123, recovery_hashes=[_recovery_digest(self.admin.pk, "fixture-recovery-code")])
        SiteEmailConfiguration.objects.create(updated_by=self.admin, public_support_email="support@envoyatlas.site",
            test_digest="discard-mail-proof", test_sent_at=now, test_recipient="recipient@example.invalid", outbound_verified_at=now)
        EmailSecondFactorChallenge.objects.create(user=self.admin, email=self.admin.email, purpose="login",
            session_digest="session-secret", code_digest="code-secret", password_digest="password-secret",
            factor_version=self.factor.version, sent_at=now, expires_at=now + timedelta(minutes=5))
        SecondFactorEmailChange.objects.create(user=self.admin, verification_nonce="pending-secret",
            password_digest="password-secret", factor_version=self.factor.version, method="initial", authorized_at=now)
        AccountRateLimit.objects.create(key="temporary-counter", reset_at=now, attempts=2)
        ChatSendQuota.objects.create(user=self.admin, count=2)
        Session.objects.create(session_key="discard-session", session_data="discard-session-data", expire_date=now)
        self.party = Party.objects.create(owner=self.admin, name="Private game", map_name=self.board.name,
            setup_name=self.setup.name, map_snapshot=self.board.map_data, geometry_snapshot=self.board.geometry_data,
            setup_rules=self.setup.setup_data, registration_deadline=now, victory_sc=2)
        participant = PartyParticipant.objects.create(party=self.party, user=self.player, nation="country0")
        conversation = ChatConversation.objects.create(party=self.party, kind="common", created_by=self.admin)
        ChatMembership.objects.create(conversation=conversation, user=self.player, participant_id=participant.pk, last_read_id=12)
        ChatMessage.objects.create(pk=120, conversation=conversation, sender=self.player, text="Private discussion")
        self.package = self.folder / "private-transfer.zip"

    def export(self):
        return export_snapshot(self.package, maintenance_confirmed=True)

    def empty_target(self):
        # Only the isolated Django test database is flushed, never real data.
        call_command("flush", interactive=False, verbosity=0)
        self.enterContext(override_settings(MEDIA_ROOT=self.target_media))

    def rewrite(self, change=None, extra=None):
        with ZipFile(self.package) as source:
            entries = {name: source.read(name) for name in source.namelist()}
        manifest, data = json.loads(entries["manifest.json"]), json.loads(entries["data.json"])
        if change:
            change(manifest, data)
        entries["data.json"] = json.dumps(data).encode()
        manifest["data_size"] = len(entries["data.json"])
        manifest["data_sha256"] = sha256(entries["data.json"]).hexdigest()
        entries["manifest.json"] = json.dumps(manifest).encode()
        entries.update(extra or {})
        with ZipFile(self.package, "w", ZIP_DEFLATED) as output:
            for name, raw in entries.items():
                output.writestr(name, raw)

    def test_round_trip_keeps_primary_keys_auth_factors_private_data_and_media(self):
        expected = deepcopy((self.board.map_data, self.board.geometry_data, self.board.published_data,
            self.setup.setup_data, self.setup.map_rules, self.setup.map_geometry, self.setup.published_data))
        old_password_hash, old_factor = self.admin.password, self.factor.secret_encrypted
        old_recovery, old_user_pk, old_group_pk = self.factor.recovery_hashes, self.admin.pk, self.group.pk
        self.export()
        self.empty_target()
        permission = Permission.objects.get(codename="view_maptemplate")
        Permission.objects.filter(pk=permission.pk).update(id=permission.pk + 10000)
        # Migrated content-type IDs need not agree across different databases.
        content_type = ContentType.objects.get_for_model(MapTemplate)
        content_type.model = "temporary_snapshot_remap"
        content_type.save()
        replacement = ContentType.objects.create(app_label="home", model="maptemplate")
        Permission.objects.filter(content_type=content_type).update(content_type=replacement)
        content_type.delete()
        ContentType.objects.clear_cache()
        result = import_snapshot(self.package, maintenance_confirmed=True)
        self.assertGreater(result["records"], 10)
        admin = get_user_model().objects.get(username="snapshot-admin")
        player = get_user_model().objects.get(username="snapshot-player")
        self.assertEqual(admin.pk, old_user_pk)
        self.assertEqual(admin.date_joined, self.admin.date_joined)
        self.assertEqual(admin.password, old_password_hash)
        self.assertTrue(admin.check_password("PrivateFixtureOnly!7182"))
        self.assertTrue(admin.is_superuser and admin.is_staff and admin.is_active)
        self.assertFalse(player.is_staff or player.is_superuser)
        self.assertEqual(player.groups.get().pk, old_group_pk)
        self.assertTrue(player.user_permissions.filter(codename="view_maptemplate").exists())
        self.assertTrue(player.groups.get().permissions.filter(codename="view_maptemplate").exists())
        factor = AdminSecondFactor.objects.get(user=admin)
        self.assertEqual((factor.secret_encrypted, factor.recovery_hashes), (old_factor, old_recovery))
        self.assertEqual(_decrypt(admin.pk, factor.secret_encrypted), "ISOLATEDTOTPSECRET")
        self.assertEqual(factor.last_counter, 123)
        self.assertIsNotNone(factor.enabled_at)
        self.assertIsNotNone(EmailSecondFactor.objects.get(user=admin).enabled_at)
        self.assertIsNone(EmailSecondFactor.objects.get(user=admin).last_sent_at)
        security = AccountSecurity.objects.get(user=admin)
        self.assertIsNotNone(security.email_verified_at)
        self.assertEqual((security.pending_email, security.verification_nonce), ("", ""))
        self.assertEqual((factor.pending_encrypted, factor.pending_nonce, factor.pending_started_at), ("", "", None))
        self.assertEqual(admin.email, "admin@example.invalid")
        self.assertFalse(EmailSecondFactorChallenge.objects.exists() or SecondFactorEmailChange.objects.exists())
        self.assertFalse(Session.objects.exists() or AccountRateLimit.objects.exists() or ChatSendQuota.objects.exists())
        configuration = SiteEmailConfiguration.objects.get()
        self.assertEqual((configuration.test_digest, configuration.test_recipient), ("", ""))
        self.assertIsNone(configuration.outbound_verified_at)
        board, setup = MapTemplate.objects.get(pk=self.board.pk), StartSetup.objects.get(pk=self.setup.pk)
        self.assertEqual((board.map_data, board.geometry_data, board.published_data, setup.setup_data,
            setup.map_rules, setup.map_geometry, setup.published_data), expected)
        self.assertTrue(board.is_builtin and setup.is_builtin)
        self.assertEqual(board.created_at, self.board.created_at)
        self.assertEqual(MapVersion.objects.get(pk=self.version.pk).map_template_id, board.pk)
        self.assertEqual(Party.objects.get(pk=self.party.pk).owner_id, old_user_pk)
        self.assertEqual(ChatMessage.objects.get(pk=120).text, "Private discussion")
        self.assertEqual(ChatMembership.objects.get().last_read_id, 12)
        self.assertEqual(LogEntry.objects.get().content_type.natural_key(), ("home", "maptemplate"))
        with board.source_image.open("rb") as source:
            self.assertEqual(source.read(), b"isolated-original-image")
        self.assertEqual((self.target_media / "map_sources" / "old-snapshot.png").read_bytes(), b"legacy-original-image")
        self.assertGreater(get_user_model().objects.create_user("next-player").pk, 91)

    def test_exclusions_and_private_output_never_contain_settings_or_pending_proofs(self):
        from .map_job_models import MapJob, MapJobQueue
        MapJobQueue.objects.create(pk=1)
        job = MapJob.objects.create(owner=self.admin, map_template=self.board, kind="import", status="running",
            expires_at=timezone.now() + timedelta(hours=1), base_fingerprint="a" * 64)
        job.input_image.save("unprocessed.png", ContentFile(b"unprocessed-job-input"))
        self.export()
        with ZipFile(self.package) as source:
            manifest = json.loads(source.read("manifest.json"))
            raw = source.read("data.json")
            labels = {row["model"] for row in json.loads(raw)}
            self.assertFalse(any(name.startswith("media/map_job_inputs/") for name in source.namelist()))
        self.assertTrue(labels.isdisjoint(EXCLUDED))
        for excluded in (b"pending-secret", b"discard-session", b"discard-mail-proof", b"code-secret", b"isolated-snapshot-key-only-for-tests-1"):
            self.assertNotIn(excluded, raw)
        self.assertEqual(len(manifest["secret_key_fingerprint"]), 64)
        if __import__("os").name != "nt":
            self.assertEqual(stat.S_IMODE(self.package.stat().st_mode), 0o600)

    @override_settings(MAP_JOBS_ENABLED=True)
    def test_approved_queued_import_and_historical_original_survive_without_job_rows(self):
        import cv2
        import numpy as np
        from django.test import RequestFactory
        from django.urls import reverse
        from .map_job_models import MapJob, MapJobQueue
        from .map_job_operations import execute_claimed_job
        from .map_jobs import claim_next_job, enqueue_job
        from .models import MapImportDraft

        board = MapTemplate.objects.create(owner=self.player, name="Queued original",
            map_data=deepcopy(self.board.map_data), geometry_data=deepcopy(self.board.geometry_data))
        image = np.full((40, 80), 255, np.uint8)
        cv2.rectangle(image, (0, 0), (79, 39), 0, 2)
        cv2.line(image, (40, 0), (40, 39), 0, 2)
        image_bytes = cv2.imencode(".png", image)[1].tobytes()
        request = RequestFactory().post("/")
        request.user = self.player
        job = enqueue_job(request, board, "import",
            {"threshold": 90, "minimum_area": 5, "detail_tolerance": 0, "border_limit": 32,
             "playable_boundary": None}, image_bytes=image_bytes, filename="original.png")
        input_name = job.input_image.name
        claimed = claim_next_job()
        self.assertEqual(claimed.pk, job.pk)
        execute_claimed_job(claimed.pk, claimed.claim_token)
        job.refresh_from_db()
        self.assertEqual(job.status, "succeeded", job.error_code)
        draft = MapImportDraft.objects.get(pk=job.result_id)
        self.assertEqual(draft.source_image.name, input_name)
        self.client.force_login(self.player)
        response = self.client.post(reverse("accept_image_import", args=[board.pk, draft.pk]),
            {"confirm_replace": "on"})
        self.assertEqual(response.status_code, 302)
        board.refresh_from_db()
        self.assertEqual(board.source_image.name, input_name)
        self.assertFalse(MapImportDraft.objects.filter(pk=draft.pk).exists())
        expected = deepcopy((board.map_data, board.geometry_data, board.editor_state))

        # Older locked snapshots may retain only a relative JSON reference,
        # after the original current FileField has changed to another image.
        historical_name = "map_job_inputs/historical-only.png"
        historical_path = self.source_media / historical_name
        historical_path.write_bytes(b"historical-queued-original")
        self.setup.map_geometry["source_image"] = historical_name
        self.setup.save(update_fields=["map_geometry"])
        self.export()
        with ZipFile(self.package) as source:
            self.assertEqual(source.read("media/" + input_name), image_bytes)
            self.assertEqual(source.read("media/" + historical_name), b"historical-queued-original")
        self.empty_target()
        import_snapshot(self.package, maintenance_confirmed=True)
        restored = MapTemplate.objects.get(pk=board.pk)
        self.assertEqual(restored.source_image.name, input_name)
        self.assertEqual((restored.map_data, restored.geometry_data, restored.editor_state), expected)
        with restored.source_image.open("rb") as original:
            self.assertEqual(original.read(), image_bytes)
        self.assertEqual((self.target_media / historical_name).read_bytes(), b"historical-queued-original")
        self.assertEqual(StartSetup.objects.get(pk=self.setup.pk).map_geometry["source_image"], historical_name)
        self.assertFalse(MapJob.objects.exists() or MapJobQueue.objects.exists())

    def test_dry_run_rolls_back_all_rows_and_creates_no_media(self):
        self.export(); self.empty_target()
        result = import_snapshot(self.package, maintenance_confirmed=True, dry_run=True)
        self.assertTrue(result["dry_run"])
        self.assertFalse(get_user_model().objects.exists() or MapTemplate.objects.exists())
        self.assertFalse(self.target_media.exists())
        self.assertGreater(import_snapshot(self.package, maintenance_confirmed=True)["records"], 0)

    def test_key_mismatch_and_corrupt_cipher_refuse_without_mutation(self):
        self.export(); self.empty_target()
        with override_settings(SECRET_KEY="different-isolated-key"):
            with self.assertRaisesMessage(SiteSnapshotError, "DJANGO_SECRET_KEY"):
                import_snapshot(self.package, maintenance_confirmed=True)
        self.assertFalse(get_user_model().objects.exists())
        with override_settings(SECRET_KEY_FALLBACKS=["different-isolated-fallback"]):
            with self.assertRaisesMessage(SiteSnapshotError, "DJANGO_SECRET_KEY"):
                import_snapshot(self.package, maintenance_confirmed=True)
        def corrupt(manifest, rows):
            next(row for row in rows if row["model"] == "home.adminsecondfactor")["fields"]["secret_encrypted"] = "bad-cipher"
        self.rewrite(corrupt)
        with self.assertRaisesMessage(SiteSnapshotError, "2FA-app"):
            import_snapshot(self.package, maintenance_confirmed=True)
        self.assertFalse(get_user_model().objects.exists())

    def test_existing_target_missing_asset_and_existing_file_are_never_overwritten(self):
        self.export()
        with self.assertRaises(SiteSnapshotError):
            import_snapshot(self.package, maintenance_confirmed=True)
        self.empty_target()
        self.target_media.mkdir()
        (self.target_media / "keep.txt").write_text("untouched")
        with self.assertRaisesMessage(SiteSnapshotError, "mediemappe"):
            import_snapshot(self.package, maintenance_confirmed=True)
        self.assertEqual((self.target_media / "keep.txt").read_text(), "untouched")
        self.assertFalse(get_user_model().objects.exists())

    def test_zip_traversal_and_fixture_injection_are_rejected(self):
        self.export(); self.empty_target()
        self.rewrite(extra={"media/../escape.txt": b"no"})
        with self.assertRaises(SiteSnapshotError):
            import_snapshot(self.package, maintenance_confirmed=True)
        self.assertFalse((self.folder / "escape.txt").exists())
        self.package.unlink()
        self.enterContext(override_settings(MEDIA_ROOT=self.source_media))
        # Build a fresh empty fixture for an excluded-model injection test.
        self.export()
        def inject(manifest, rows):
            rows.append({"model": "sessions.session", "pk": "forged-session", "fields": {}})
        self.rewrite(inject)
        self.enterContext(override_settings(MEDIA_ROOT=self.target_media))
        with self.assertRaises(SiteSnapshotError):
            import_snapshot(self.package, maintenance_confirmed=True)

    def test_bad_reference_rolls_back_and_output_is_exclusive(self):
        self.export()
        with self.assertRaises(SiteSnapshotError):
            self.export()
        self.empty_target()
        def orphan(manifest, rows):
            row = next(row for row in rows if row["model"] == "home.mapversion")
            row["fields"]["map_template"] = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
        self.rewrite(orphan)
        with self.assertRaises(SiteSnapshotError):
            import_snapshot(self.package, maintenance_confirmed=True)
        self.assertFalse(get_user_model().objects.exists() or MapVersion.objects.exists())
        self.assertFalse(self.target_media.exists())

    def test_commands_require_maintenance_and_translate_status_without_secret_output(self):
        for command, args in (("export_site_snapshot", []), ("import_site_snapshot", [str(self.package)])):
            with self.assertRaisesMessage(CommandError, "--maintenance-confirmed"):
                call_command(command, *args, **({"output": self.package} if not args else {}))
        self.export(); self.empty_target()
        for code, expected in (("nb", "uten varige endringer"), ("en-gb", "without permanent changes")):
            with translation.override(code):
                output = StringIO()
                call_command("import_site_snapshot", str(self.package), maintenance_confirmed=True, dry_run=True, stdout=output)
                self.assertIn(expected, output.getvalue())
                self.assertNotIn("snapshot-admin", output.getvalue())
                self.assertNotIn("PrivateFixtureOnly", output.getvalue())

    def test_media_write_failure_rolls_back_database_and_cleans_created_files(self):
        self.export(); self.empty_target()
        with patch("home.site_snapshot.os.open", side_effect=OSError("synthetic failure")):
            with self.assertRaises(SiteSnapshotError):
                import_snapshot(self.package, maintenance_confirmed=True)
        self.assertFalse(get_user_model().objects.exists() or MapTemplate.objects.exists())

    def test_missing_asset_and_public_export_locations_are_rejected(self):
        with self.assertRaisesMessage(SiteSnapshotError, "privat"):
            export_snapshot(self.source_media / "leaked.zip", maintenance_confirmed=True)
        public = self.folder / "public-static"
        public.mkdir()
        with override_settings(STATIC_ROOT=public):
            with self.assertRaisesMessage(SiteSnapshotError, "privat"):
                export_snapshot(public / "leaked.zip", maintenance_confirmed=True)
        (self.source_media / self.board.source_image.name).unlink()
        with self.assertRaises(SiteSnapshotError):
            self.export()
        self.assertFalse(self.package.exists())

    def test_seed_is_removed_only_when_explicit_and_unchanged(self):
        from django.apps import apps
        from importlib import import_module
        from .curated_content import SEED_ID
        MapTemplate.objects.filter(pk=SEED_ID).delete()
        self.export(); self.empty_target()
        import_module("home.migrations.0002_add_test_map").add_test_map(apps, None)
        seed_name = MapTemplate.objects.get(pk=SEED_ID).name
        with self.assertRaisesMessage(SiteSnapshotError, "brukerdata"):
            import_snapshot(self.package, maintenance_confirmed=True)
        result = import_snapshot(self.package, maintenance_confirmed=True, replace_seed=True, dry_run=True)
        self.assertTrue(result["dry_run"])
        self.assertTrue(MapTemplate.objects.filter(pk=SEED_ID).exists())
        MapTemplate.objects.filter(pk=SEED_ID).update(name="Changed seed")
        with self.assertRaisesMessage(SiteSnapshotError, "endret"):
            import_snapshot(self.package, maintenance_confirmed=True, replace_seed=True)
        MapTemplate.objects.filter(pk=SEED_ID).update(name=seed_name)
        import_snapshot(self.package, maintenance_confirmed=True, replace_seed=True)
        self.assertFalse(MapTemplate.objects.filter(pk=SEED_ID).exists())

    def test_schema_mismatch_and_duplicate_or_damaged_archive_refuse_atomically(self):
        self.export(); self.empty_target()
        self.rewrite(lambda manifest, rows: manifest.update(model_schema={}))
        with self.assertRaisesMessage(SiteSnapshotError, "migreringer"):
            import_snapshot(self.package, maintenance_confirmed=True)
        self.assertFalse(get_user_model().objects.exists())
        self.package.unlink()
        self.export()
        with self.assertWarns(UserWarning), ZipFile(self.package, "a") as archive:
            archive.writestr("data.json", b"[]")
        with self.assertRaises(SiteSnapshotError):
            import_snapshot(self.package, maintenance_confirmed=True)
        self.assertFalse(get_user_model().objects.exists())

    def test_archive_size_and_member_bounds_are_checked_before_import(self):
        self.export(); self.empty_target()
        for setting in ("MAX_ARCHIVE_BYTES", "MAX_DATA_BYTES", "MAX_MEMBERS"):
            with self.subTest(setting=setting), patch("home.site_snapshot." + setting, 1):
                with self.assertRaises(SiteSnapshotError):
                    import_snapshot(self.package, maintenance_confirmed=True)
            self.assertFalse(get_user_model().objects.exists())
            self.assertFalse(self.target_media.exists())

