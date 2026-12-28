"""Starting setups in map packages, 15 December 2026.

A map package now carries the starting setups that the person who downloads
it made for the map (``setups.json``, package version 2). On upload they are
checked against the map as it was approved there and saved for the uploader.
A package without setups stays version 1.
"""
from io import StringIO
import io
import json
import tempfile
from pathlib import Path
from zipfile import ZipFile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.urls import reverse
from django.utils import timezone

from .map_package import MapPackageError, build_package, create_map, create_setups, read_package
from .map_snapshots import snapshot_map
from .models import MapTemplate, StartSetup
from .setup_service import validate_setup
from .test_map_package_20261209 import europe, manifest_of, repack
from .testing_helpers import NorwegianClient, NorwegianTestCase, VerifiedAdminClient


def two_nations(board):
    """A ready setup: two nations, each with one home centre and an army there."""
    snapshot = snapshot_map(board)
    centres = [region["id"] for region in snapshot["map_rules"]["regions"]
               if region.get("supply_center") and region.get("terrain") in ("land", "coast")][:2]
    data = {"schema_version": 1, "nations": [{"id": "north", "name": "Nordland", "color": "#2f4b8c"},
                                             {"id": "south", "name": "Sørland", "color": "#c8423a"}],
            "territories": {}, "supply_centers": {}, "homes": {}, "units": []}
    for nation, region in zip(("north", "south"), centres):
        for field in ("territories", "supply_centers", "homes"):
            data[field][region] = nation
        data["units"].append({"region": region, "nation": nation, "type": "Army"})
    return validate_setup(data, snapshot["map_rules"], require_ready=True), snapshot


def add_setup(board, owner, name, **extra):
    data, snapshot = two_nations(board)
    return StartSetup.objects.create(owner=owner, map_template=board, name=name, description=f"Om {name}",
                                     setup_data=data, **snapshot, **extra)


class SetupPackageTests(NorwegianTestCase):
    password = "Independent-and-long-test-password!874"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("mapmaker", password=cls.password)
        cls.other = users.create_user("someone-else", password=cls.password)
        cls.admin = users.create_superuser("site-admin", password=cls.password)

    def test_the_owners_setups_travel_with_the_map(self):
        source = europe(self.owner, approve=True)
        mine = add_setup(source, self.owner, "Mitt oppsett")
        add_setup(source, self.owner, "Arkivert", archived_at=timezone.now())
        add_setup(source, self.other, "Noen andres")
        package = build_package(source, setups_of=self.owner)
        self.assertEqual(manifest_of(package)["version"], 2)
        read = read_package(package)
        self.assertEqual([item["name"] for item in read["setups"]], ["Mitt oppsett"])
        board, approved = create_map(self.admin, read)
        created, skipped = create_setups(self.admin, board, read)
        self.assertTrue(approved)
        self.assertEqual(skipped, [])
        self.assertEqual(len(created), 1)
        setup = created[0]
        self.assertEqual((setup.owner, setup.map_template, setup.name, setup.description),
                         (self.admin, board, "Mitt oppsett", "Om Mitt oppsett"))
        self.assertEqual(setup.setup_data, mine.setup_data)
        self.assertEqual(setup.map_rules, board.approved_versions.first().map_rules)
        self.assertFalse(setup.is_shared or setup.is_builtin)
        # The source is untouched.
        self.assertEqual(StartSetup.objects.filter(map_template=source).count(), 3)

    def test_without_setups_the_package_stays_version_one(self):
        source = europe(self.owner, approve=True)
        add_setup(source, self.other, "Noen andres")
        for package in (build_package(source), build_package(source, setups_of=self.owner)):
            self.assertEqual(manifest_of(package)["version"], 1)
            self.assertNotIn("setups.json", ZipFile(io.BytesIO(package)).namelist())
            self.assertEqual(read_package(package)["setups"], [])

    def test_a_draft_map_gets_no_setups(self):
        source = europe(self.owner, approve=True)
        add_setup(source, self.owner, "Mitt oppsett")
        package = build_package(source, setups_of=self.owner)
        manifest = manifest_of(package)
        manifest["approved"] = False
        read = read_package(repack(package, manifest=manifest))
        board, approved = create_map(self.admin, read)
        self.assertFalse(approved)
        self.assertEqual(create_setups(self.admin, board, read), ([], ["Mitt oppsett"]))
        self.assertFalse(StartSetup.objects.filter(map_template=board).exists())

    def test_a_setup_that_does_not_fit_the_map_is_left_out(self):
        source = europe(self.owner, approve=True)
        add_setup(source, self.owner, "Passer")
        broken = add_setup(source, self.owner, "Passer ikke")
        broken.setup_data["territories"]["no-such-region"] = "north"
        broken.save()
        read = read_package(build_package(source, setups_of=self.owner))
        board, _ = create_map(self.admin, read)
        created, skipped = create_setups(self.admin, board, read)
        self.assertEqual(([setup.name for setup in created], skipped), (["Passer"], ["Passer ikke"]))

    def test_setups_in_the_wrong_shape_are_refused(self):
        source = europe(self.owner, approve=True)
        add_setup(source, self.owner, "Mitt oppsett")
        package = build_package(source, setups_of=self.owner)
        plain = build_package(source)

        def with_setups(content, base=package):
            manifest = manifest_of(base)
            manifest["version"] = 2
            manifest["files"]["setups.json"] = __import__("hashlib").sha256(content).hexdigest()
            return repack(base, change={"setups.json": content}, manifest=manifest)

        for content in (b"[]", b"{}", b"not json", json.dumps([{"name": "", "setup_data": {}}]).encode(),
                        json.dumps([{"name": "x" * 101, "setup_data": {}}]).encode(),
                        json.dumps([{"name": "Uten data"}]).encode(),
                        json.dumps([{"name": "n", "setup_data": {}}] * 51).encode()):
            with self.subTest(content=content[:30]), self.assertRaises(MapPackageError):
                read_package(with_setups(content))
        # Version 1 with setups, and version 2 without, are both wrong.
        manifest = manifest_of(package)
        manifest["version"] = 1
        with self.assertRaises(MapPackageError):
            read_package(repack(package, manifest=manifest))
        manifest = manifest_of(plain)
        manifest["version"] = 2
        with self.assertRaises(MapPackageError):
            read_package(repack(plain, manifest=manifest))


class SetupPackageViewTests(NorwegianTestCase):
    password = "Independent-and-long-test-password!874"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("mapmaker", password=cls.password)
        cls.other = users.create_user("someone-else", password=cls.password)
        cls.admin = users.create_superuser("site-admin", password=cls.password)
        from .account_models import AccountSecurity
        for user in (cls.owner, cls.other):
            AccountSecurity.objects.create(user=user, email_verified_at=timezone.now())

    def test_the_download_carries_only_the_downloaders_setups(self):
        board = europe(self.owner, approve=True)
        add_setup(board, self.owner, "Mitt oppsett")
        add_setup(board, self.other, "Noen andres")
        client = NorwegianClient()
        client.force_login(self.owner)
        page = client.get(reverse("map_editor", args=[board.pk])).content.decode()
        self.assertIn('title="Kartet, med startoppsettene du har laget for det">Last ned kartpakke<', page)
        response = client.get(reverse("map_package_export", args=[board.pk]))
        self.assertEqual([item["name"] for item in read_package(response.content)["setups"]], ["Mitt oppsett"])

    def upload(self, package, language="nb"):
        client = VerifiedAdminClient()
        client.force_login(self.admin)
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = language
        return client.post(reverse("map_package_import"), {"package": SimpleUploadedFile("kart.zip", package)},
                           follow=True, HTTP_ACCEPT_LANGUAGE=language)

    def test_an_administrator_uploads_a_map_with_its_setups(self):
        source = europe(self.owner, approve=True)
        add_setup(source, self.owner, "Første")
        add_setup(source, self.owner, "Andre")
        broken = add_setup(source, self.owner, "Ødelagt")
        broken.setup_data["homes"]["no-such-region"] = "north"
        broken.save()
        page = self.upload(build_package(source, setups_of=self.owner)).content.decode()
        board = MapTemplate.objects.get(owner=self.admin)
        self.assertEqual(sorted(StartSetup.objects.filter(owner=self.admin, map_template=board).values_list("name", flat=True)),
                         ["Andre", "Første"])
        self.assertIn("2 startoppsett fulgte med kartet. Du finner dem under Startoppsett.", page)
        self.assertIn("Disse startoppsettene i pakken passet ikke til kartet slik det ble godkjent her, og ble ikke lagt til: Ødelagt.", page)
        self.assertIn("og startoppsettene i pakken følger med.", self.client_page())

    def client_page(self):
        client = VerifiedAdminClient()
        client.force_login(self.admin)
        return client.get(reverse("workshop")).content.decode()

    def test_the_texts_in_english(self):
        source = europe(self.owner, approve=True)
        add_setup(source, self.owner, "Første")
        broken = add_setup(source, self.owner, "Ødelagt")
        broken.setup_data["homes"]["no-such-region"] = "north"
        broken.save()
        page = self.upload(build_package(source, setups_of=self.owner), "en-gb").content.decode()
        self.assertIn("1 starting setup came with the map. You will find it under Starting setups.", page)
        self.assertIn("These starting setups in the package did not fit the map as it was approved here and were not added: Ødelagt.", page)
        client = VerifiedAdminClient()
        client.force_login(self.admin)
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        workshop = client.get(reverse("workshop"), HTTP_ACCEPT_LANGUAGE="en-gb").content.decode()
        self.assertIn("and the starting setups in the package come with it.", workshop)
        editor = client.get(reverse("map_editor", args=[MapTemplate.objects.get(owner=self.admin).pk]),
                            HTTP_ACCEPT_LANGUAGE="en-gb").content.decode()
        self.assertIn('title="The map, with the starting setups you have made for it">Download map package<', editor)


class SetupMapToolsTests(NorwegianTestCase):
    def test_export_and_import_carry_the_setups(self):
        owner = get_user_model().objects.create_user("mapmaker")
        get_user_model().objects.create_superuser("site-admin")
        board = europe(owner, name="Europa", approve=True)
        add_setup(board, owner, "Mitt oppsett")
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "europa.envoyatlas-map.zip"
            output = StringIO()
            call_command("map_tools", "export", "Europa", str(target), stdout=output)
            self.assertEqual(json.loads(output.getvalue())["setups"], 1)
            output = StringIO()
            call_command("map_tools", "import", str(target), "--owner", "site-admin", stdout=output)
        result = json.loads(output.getvalue())
        self.assertTrue(result["approved"])
        self.assertEqual([item["name"] for item in result["setups"]], ["Mitt oppsett"])
        self.assertEqual(result["setups_skipped"], [])
        setup = StartSetup.objects.get(pk=result["setups"][0]["id"])
        self.assertEqual((setup.owner.username, str(setup.map_template_id)), ("site-admin", result["imported"]["id"]))
