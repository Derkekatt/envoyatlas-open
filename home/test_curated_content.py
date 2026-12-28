"""Curated transfer preserves authored data, excludes accounts and refuses loss."""
from copy import deepcopy
from io import BytesIO, StringIO
import json
from pathlib import Path
import tempfile
from unittest.mock import patch
import uuid
from zipfile import ZIP_DEFLATED, ZipFile

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage
from django.core.management import call_command, CommandError
from django.utils import translation

from .curated_content import ContentPackageError, SEED_ID, export_package, import_package
from .models import MapTemplate, MapVersion, PartyDraft, StartSetup
from .testing_helpers import NorwegianTestCase as TestCase


class CuratedContentTests(TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.storage = FileSystemStorage(location=self.folder.name)
        replace = patch.object(MapTemplate._meta.get_field("source_image"), "storage", self.storage)
        replace.start()
        self.addCleanup(replace.stop)
        users = get_user_model()
        self.owner = users.objects.create_user("old-owner", email="private-account@example.invalid", password="not-exported")
        self.recipient = users.objects.create_user("Owner", email="private-target@example.invalid", password="also-not-exported")
        mid = uuid.uuid4()
        self.board = MapTemplate.objects.create(id=mid, owner=self.owner, name="Europa (Norsk)", is_shared=True,
            map_data={"schema_version": 1, "id": str(mid), "version": 3,
                      "regions": [{"id": "stable-region", "name": "Sverige", "terrain": "coast", "supply_center": True}],
                      "connections": [], "manual_connection_overrides": [{"from": "stable-region", "action": "remove"}]},
            geometry_data={"type": "Topology", "arcs": [[[-1, 2], [3, 4]]],
                           "objects": {"regions": {"properties": {"sc_position": [2.1, 3.2], "coast_names": {"north": "Østersjøen"}}}}},
            editor_state={"step": 4, "import_accepted": True, "coast_preparation": "a" * 64,
                          "ui": {"private-panel-state": True}, "selected_region_id": "stable-region"})
        self.versions = []
        for version in (1, 2):
            data = deepcopy(self.board.map_data)
            data["version"] = version
            self.versions.append(MapVersion.objects.create(map_template=self.board, version=version, name=self.board.name,
                map_data=data, map_rules={"id": str(mid), "version": version, "connections": []},
                geometry_data=deepcopy(self.board.geometry_data), fingerprint=str(version) * 64, validation={"valid": True}))
        self.board.published_data = {"name": self.board.name, "map_data": self.versions[-1].map_data,
            "geometry_data": self.versions[-1].geometry_data, "completed": True, "published_at": "2026-10-21T10:41:07+00:00"}
        self.board.save()
        self.setup = StartSetup.objects.create(owner=self.owner, map_template=self.board, name="Europa (Norsk)",
            is_shared=True, revision=3, map_name=self.board.name, map_rules=deepcopy(self.versions[-1].map_rules),
            map_geometry={**deepcopy(self.board.geometry_data), "setup-specific-coasts": {"north": "n"}},
            setup_data={"nations": [{"id": "norden", "name": "Norden"}], "homes": {"stable-region": "norden"}, "units": []},
            published_data={"revision": 2, "setup_data": {"nations": [{"id": "norden", "name": "Norden"}], "homes": {}, "units": []}})

    def delete_selected(self):
        StartSetup.objects.filter(pk=self.setup.pk).delete()
        MapVersion.objects.filter(map_template=self.board).delete()
        MapTemplate.objects.filter(pk=self.board.pk).delete()

    def rewrite(self, raw, change, extras=None):
        with ZipFile(BytesIO(raw)) as archive:
            entries = {name: archive.read(name) for name in archive.namelist()}
        content = json.loads(entries["content.json"])
        change(content)
        entries["content.json"] = json.dumps(content).encode()
        entries.update(extras or {})
        output = BytesIO()
        with ZipFile(output, "w", ZIP_DEFLATED) as archive:
            for name, data in entries.items():
                archive.writestr(name, data)
        return output.getvalue()

    def test_round_trip_preserves_ids_versions_public_private_snapshots_and_owner_rebinding(self):
        expected_map = deepcopy((self.board.pk, self.board.map_data, self.board.geometry_data, self.board.published_data,
                                 self.board.created_at, self.board.updated_at))
        expected_setup = deepcopy((self.setup.pk, self.setup.map_rules, self.setup.map_geometry, self.setup.setup_data,
                                   self.setup.published_data, self.setup.revision, self.setup.created_at, self.setup.updated_at))
        expected_versions = list(MapVersion.objects.filter(map_template=self.board).values())
        raw = export_package(self.board.pk, self.setup.pk)
        self.delete_selected()
        before_users = list(get_user_model().objects.values())
        result = import_package(raw, owner=self.recipient)
        board = MapTemplate.objects.get(pk=result["map_id"])
        setup = StartSetup.objects.get(pk=result["setup_id"])
        self.assertEqual((board.pk, board.map_data, board.geometry_data, board.published_data, board.created_at, board.updated_at), expected_map)
        self.assertEqual((setup.pk, setup.map_rules, setup.map_geometry, setup.setup_data, setup.published_data,
                          setup.revision, setup.created_at, setup.updated_at), expected_setup)
        self.assertEqual(list(MapVersion.objects.filter(map_template=board).values()), expected_versions)
        self.assertEqual((board.owner_id, setup.owner_id), (self.recipient.pk, self.recipient.pk))
        self.assertTrue(board.is_shared and setup.is_shared)
        self.assertFalse(board.is_builtin or setup.is_builtin)
        self.assertEqual(board.editor_state, {"step": 4, "import_accepted": True, "coast_preparation": "a" * 64})
        self.assertEqual(list(get_user_model().objects.values()), before_users)

    def test_archive_contains_no_account_or_private_ui_fields_and_no_source_by_default(self):
        self.board.source_image.save("private-original.png", ContentFile(b"private-original"), save=True)
        with ZipFile(BytesIO(export_package(self.board.pk, self.setup.pk))) as archive:
            self.assertEqual(archive.namelist(), ["content.json"])
            data = archive.read("content.json").decode()
        for forbidden in ("old-owner", "private-account", "private-target", self.owner.password,
                          "password", "source_image", "private-original", "private-panel-state", "selected_region_id"):
            self.assertNotIn(forbidden, data)

    def test_source_asset_is_opt_in_hash_checked_and_saved_to_private_storage(self):
        original = b"not-an-inbound-public-upload: exact existing image bytes"
        self.board.source_image.save("original.png", ContentFile(original), save=True)
        raw = export_package(self.board.pk, self.setup.pk, include_source_images=True)
        self.delete_selected()
        result = import_package(raw, owner=self.recipient)
        restored = MapTemplate.objects.get(pk=result["map_id"])
        self.assertEqual(result["source_images"], 1)
        self.assertTrue(restored.source_image.name.startswith("map_sources/curated-"))
        with restored.source_image.open("rb") as stream:
            self.assertEqual(stream.read(), original)
        self.assertNotIn("source_image", restored.published_data)

    def test_hash_and_path_tampering_rejected_without_writes(self):
        self.board.source_image.save("original.png", ContentFile(b"image-bytes"), save=True)
        raw = export_package(self.board.pk, self.setup.pk, include_source_images=True)
        self.delete_selected()
        for change in (lambda data: data["map"]["source_asset"].update(sha256="0" * 64),
                       lambda data: data["map"]["source_asset"].update(member="../../outside.png")):
            with self.subTest(change=change), self.assertRaises(ContentPackageError):
                import_package(self.rewrite(raw, change), owner=self.recipient)
            self.assertFalse(MapTemplate.objects.filter(pk=self.board.pk).exists())

    def test_no_overwrites_on_any_identity_collision_and_seed_is_not_removed(self):
        raw = export_package(self.board.pk, self.setup.pk)
        seed = MapTemplate.objects.get(pk=SEED_ID)
        with self.assertRaises(ContentPackageError):
            import_package(raw, owner=self.recipient, replace_seed=True)
        self.assertTrue(MapTemplate.objects.filter(pk=seed.pk).exists())
        self.board.refresh_from_db()
        self.assertEqual(self.board.owner_id, self.owner.pk)
        # A collision with an unrelated existing version must also reject before
        # a new map is inserted or the seed is touched.
        def change_ids(data):
            new_id = str(uuid.uuid4())
            data["map"]["id"] = new_id
            data["map"]["map_data"]["id"] = new_id
            data["setup"].update(id=str(uuid.uuid4()), map_template_id=new_id)
            data["setup"]["map_rules"]["id"] = new_id
            for version in data["versions"]:
                version["map_data"]["id"] = new_id
                version["map_rules"]["id"] = new_id
        changed = self.rewrite(raw, change_ids)
        with self.assertRaises(ContentPackageError):
            import_package(changed, owner=self.recipient)

    def test_replace_seed_requires_explicit_flag_unchanged_content_and_no_references(self):
        raw = export_package(self.board.pk, self.setup.pk)
        self.delete_selected()
        seed = MapTemplate.objects.get(pk=SEED_ID)
        seed.name = "User-edited seed"
        seed.save()
        with self.assertRaises(ContentPackageError):
            import_package(raw, owner=self.recipient, replace_seed=True)
        self.assertFalse(MapTemplate.objects.filter(pk=self.board.pk).exists())
        seed.name = "Testkart: Øyriket"
        seed.save()
        draft = PartyDraft.objects.create(owner=self.recipient, map_template=seed)
        with self.assertRaises(ContentPackageError):
            import_package(raw, owner=self.recipient, replace_seed=True)
        draft.delete()
        result = import_package(raw, owner=self.recipient)
        self.assertFalse(result["seed_removed"])
        self.assertTrue(MapTemplate.objects.filter(pk=SEED_ID).exists())
        StartSetup.objects.filter(pk=result["setup_id"]).delete()
        MapVersion.objects.filter(map_template_id=result["map_id"]).delete()
        MapTemplate.objects.filter(pk=result["map_id"]).delete()
        result = import_package(raw, owner=self.recipient, replace_seed=True)
        self.assertTrue(result["seed_removed"])
        self.assertFalse(MapTemplate.objects.filter(pk=SEED_ID).exists())

    def test_seed_deletion_and_new_file_roll_back_on_later_failure(self):
        self.board.source_image.save("original.png", ContentFile(b"image-bytes"), save=True)
        raw = export_package(self.board.pk, self.setup.pk, include_source_images=True)
        self.delete_selected()
        files_before = sorted(path.relative_to(self.folder.name) for path in Path(self.folder.name).rglob("*") if path.is_file())
        with patch.object(StartSetup.objects, "create", side_effect=RuntimeError("fixture-insert-failed")):
            with self.assertRaises(RuntimeError):
                import_package(raw, owner=self.recipient, replace_seed=True)
        self.assertTrue(MapTemplate.objects.filter(pk=SEED_ID).exists())
        self.assertFalse(MapTemplate.objects.filter(pk=self.board.pk).exists())
        self.assertFalse(MapVersion.objects.filter(pk__in=[version.pk for version in self.versions]).exists())
        self.assertEqual(sorted(path.relative_to(self.folder.name) for path in Path(self.folder.name).rglob("*") if path.is_file()), files_before)

    def test_rejects_missing_wrong_owner_wrong_setup_and_extra_private_fields(self):
        with self.assertRaises(ContentPackageError):
            export_package("invalid-uuid", self.setup.pk)
        other_map = MapTemplate.objects.create(owner=self.owner, name="Other", map_data={})
        with self.assertRaises(ContentPackageError):
            export_package(other_map.pk, self.setup.pk)
        raw = export_package(self.board.pk, self.setup.pk)
        self.delete_selected()
        for change in (lambda data: data["map"].update(owner_id=self.owner.pk),
                       lambda data: data["setup"].update(password_hash="never-import-auth"),
                       lambda data: data["setup"].update(map_template_id=str(uuid.uuid4()))):
            with self.subTest(change=change), self.assertRaises(ContentPackageError):
                import_package(self.rewrite(raw, change), owner=self.recipient)
        self.recipient.is_active = False
        self.recipient.save()
        with self.assertRaises(ContentPackageError):
            import_package(raw, owner=self.recipient)

    def test_commands_do_not_overwrite_package_or_create_accounts(self):
        output = Path(self.folder.name) / "selected.zip"
        call_command("export_curated_content", map_id=str(self.board.pk), setup_id=str(self.setup.pk), output=output, stdout=StringIO())
        before = output.read_bytes()
        with self.assertRaises(CommandError):
            call_command("export_curated_content", map_id=str(self.board.pk), setup_id=str(self.setup.pk), output=output, stdout=StringIO())
        self.assertEqual(output.read_bytes(), before)
        self.delete_selected()
        with self.assertRaises(CommandError):
            call_command("import_curated_content", str(output), owner="missing-account", stdout=StringIO())
        result = StringIO()
        call_command("import_curated_content", str(output), owner="Owner", stdout=result)
        self.assertIn("ett kart, 2 ferdige kartversjoner og ett startoppsett. Eier: Owner", result.getvalue())
        self.assertEqual(get_user_model().objects.count(), 2)
        self.assertTrue(MapTemplate.objects.filter(pk=SEED_ID).exists())

    def test_error_and_command_messages_follow_both_languages(self):
        for language, expected in (("nb", "Velg et eksisterende kart"), ("en-gb", "Choose an existing map")):
            with self.subTest(language=language), translation.override(language):
                with self.assertRaisesMessage(ContentPackageError, expected):
                    export_package(uuid.uuid4(), uuid.uuid4())
