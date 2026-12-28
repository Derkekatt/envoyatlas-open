"""The map workshop on the PC and map packages, 9 December 2026.

- A map package carries a map between installations: «Last ned kartpakke» in
  the editor, «Last opp kartpakke» in the workshop (administrators on the
  site; always on the PC). Reading a package trusts nothing, and an approved
  map is approved again with the site's own checks.
- The PC mode: its own SQLite file, loopback only, one local user logged in
  automatically, no e-mail.
- ``map_tools``: list, show, export and import maps from the command line.
"""
from io import BytesIO, StringIO
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ImproperlyConfigured
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.test import override_settings
from django.urls import reverse

from config.database_settings import build_database_settings
from . import map_package
from .map_completion import complete_map, completion_state
from .map_package import MapPackageError, build_package, create_map, read_package
from .models import MapTemplate
from .testing_helpers import NorwegianClient, NorwegianTestCase, VerifiedAdminClient, classic_board

ROOT = Path(settings.BASE_DIR)
EUROPE = classic_board("workshop_map.json")
DESKTOP_MIDDLEWARE = list(settings.MIDDLEWARE)
DESKTOP_MIDDLEWARE.insert(DESKTOP_MIDDLEWARE.index("django.contrib.auth.middleware.AuthenticationMiddleware") + 1,
                          "home.desktop_mode.DesktopWorkshopMiddleware")


def europe(owner, name="Europa", *, approve=False):
    board = MapTemplate.objects.create(owner=owner, name=name, map_data=json.loads(json.dumps(EUROPE["map_data"])),
                                       geometry_data=EUROPE["geometry_data"], editor_state=dict(EUROPE["editor_state"]))
    if approve:
        complete_map(board.pk, board.map_data.get("version", 1))
        board.refresh_from_db()
    return board


def png(width=40, height=30):
    from PIL import Image
    buffer = BytesIO()
    Image.new("RGB", (width, height), (200, 220, 240)).save(buffer, "PNG")
    return buffer.getvalue()


def repack(data, *, change=None, extra=None, manifest=None, drop=()):
    """A copy of a package with chosen parts changed (for the refusal tests)."""
    source = ZipFile(io.BytesIO(data))
    members = {name: source.read(name) for name in source.namelist() if name not in drop}
    if change:
        members.update(change)
    if extra:
        members.update(extra)
    if manifest is not None:
        members["manifest.json"] = json.dumps(manifest).encode()
    buffer = io.BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED) as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


def manifest_of(data):
    return json.loads(ZipFile(io.BytesIO(data)).read("manifest.json"))


class PackageTests(NorwegianTestCase):
    password = "Independent-and-long-test-password!874"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("mapmaker", password=cls.password)
        cls.admin = users.create_superuser("site-admin", password=cls.password)

    def test_an_approved_map_arrives_approved_and_identical(self):
        source = europe(self.owner, approve=True)
        board, approved = create_map(self.admin, read_package(build_package(source)))
        self.assertTrue(approved)
        self.assertNotEqual(board.pk, source.pk)
        self.assertEqual(board.owner, self.admin)
        self.assertEqual(board.map_data["id"], str(board.pk))
        self.assertTrue(completion_state(board)["current"])
        self.assertEqual(board.geometry_data, source.geometry_data)
        strip = lambda data: [{key: value for key, value in region.items()} for region in data["regions"]]  # noqa: E731
        self.assertEqual(strip(board.map_data), strip(source.map_data))
        self.assertEqual(board.approved_versions.first().map_rules["provinces"] if "provinces" in board.approved_versions.first().map_rules else None,
                         source.approved_versions.first().map_rules.get("provinces"))

    def test_a_draft_stays_a_draft_and_local_links_are_dropped(self):
        source = europe(self.owner)
        source.editor_state["party_draft"] = "00000000-0000-0000-0000-000000000000"
        source.save()
        package = build_package(source)
        self.assertFalse(manifest_of(package)["approved"])
        board, approved = create_map(self.owner, read_package(package))
        self.assertFalse(approved)
        self.assertNotIn("party_draft", board.editor_state)
        self.assertEqual(board.editor_state["step"], EUROPE["editor_state"]["step"])

    def test_the_helper_image_travels_with_the_map(self):
        source = europe(self.owner)
        from django.core.files.base import ContentFile
        source.source_image.save("helper.png", ContentFile(png()), save=True)
        package = build_package(source)
        self.assertIn("source-image.png", ZipFile(io.BytesIO(package)).namelist())
        board, _ = create_map(self.owner, read_package(package))
        with board.source_image.open("rb") as handle:
            self.assertEqual(handle.read(), png())
        self.assertTrue(board.source_image.name.startswith("map_sources/"))

    def test_packages_that_are_not_right_are_refused(self):
        good = build_package(europe(self.owner))
        manifest = manifest_of(good)
        body = json.loads(ZipFile(io.BytesIO(good)).read("map.json"))
        too_many = dict(body, map_data=dict(body["map_data"], regions=[{"id": f"r{i}", "name": "x"} for i in range(3001)]))
        twice = dict(body, map_data=dict(body["map_data"], regions=body["map_data"]["regions"][:1] * 2))

        def with_body(value):
            content = json.dumps(value).encode()
            return repack(good, change={"map.json": content}, manifest=dict(manifest, files=dict(manifest["files"], **{"map.json": map_package._digest(content)})))
        cases = {
            "not a zip": b"plain text",
            "a member too many": repack(good, extra={"notes.txt": b"x"}),
            "a path out of the folder": repack(good, extra={"../evil.json": b"x"}),
            "no map": repack(good, drop=("map.json",)),
            "another format": repack(good, manifest=dict(manifest, format="something-else")),
            "a newer version": repack(good, manifest=dict(manifest, version=2)),
            "a changed map": repack(good, change={"map.json": b'{"map_data": {}}'}),
            "an empty name": repack(good, manifest=dict(manifest, name=" ")),
            "regions that are not a list": with_body(dict(body, map_data={"regions": "x"})),
            "too many regions": with_body(too_many),
            "the same region twice": with_body(twice),
            "a JPEG called PNG": repack(good, extra={"source-image.png": b"\xff\xd8\xff\xe0"},
                                        manifest=dict(manifest, files=dict(manifest["files"], **{"source-image.png": map_package._digest(b"\xff\xd8\xff\xe0")}))),
        }
        for label, data in cases.items():
            with self.subTest(label), self.assertRaises(MapPackageError):
                read_package(data)

    def test_a_too_large_part_is_refused_before_reading_it(self):
        with patch.object(map_package, "MAX_MAP_JSON_BYTES", 1000), self.assertRaisesMessage(MapPackageError, "for stor"):
            read_package(build_package(europe(self.owner)))

    def test_a_map_the_editor_cannot_open_is_not_saved(self):
        package = read_package(build_package(europe(self.owner)))
        package["geometry_data"] = {"type": "Topology", "objects": "broken", "arcs": 7}
        count = MapTemplate.objects.count()
        with self.assertRaisesMessage(MapPackageError, "Ingenting er lagret"):
            create_map(self.owner, package)
        self.assertEqual(MapTemplate.objects.count(), count)


class PackagePageTests(NorwegianTestCase):
    password = "Independent-and-long-test-password!874"

    @classmethod
    def setUpTestData(cls):
        users = get_user_model().objects
        cls.owner = users.create_user("mapmaker", password=cls.password)
        cls.other = users.create_user("someone-else", password=cls.password)
        cls.admin = users.create_superuser("site-admin", password=cls.password)
        from django.utils import timezone
        from .account_models import AccountSecurity
        for user in (cls.owner, cls.other):
            AccountSecurity.objects.create(user=user, email_verified_at=timezone.now())

    def test_the_owner_downloads_a_package_from_the_editor(self):
        board = europe(self.owner, name="Europa på norsk", approve=True)
        client = NorwegianClient()
        client.force_login(self.owner)
        page = client.get(reverse("map_editor", args=[board.pk])).content.decode()
        self.assertIn(f'href="{reverse("map_package_export", args=[board.pk])}" download data-map-package-export', page)
        self.assertIn(">Last ned kartpakke<", page)
        response = client.get(reverse("map_package_export", args=[board.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertIn('filename="europa-pa-norsk.envoyatlas-map.zip"', response["Content-Disposition"])
        self.assertTrue(read_package(response.content)["approved"])

    def test_others_cannot_download_someone_elses_map(self):
        board = europe(self.owner)
        client = NorwegianClient()
        client.force_login(self.other)
        self.assertEqual(client.get(reverse("map_package_export", args=[board.pk])).status_code, 403)

    def test_only_administrators_upload_packages_on_the_site(self):
        package = build_package(europe(self.owner, approve=True))
        client = NorwegianClient()
        client.force_login(self.owner)
        self.assertNotIn("map-package-upload", client.get(reverse("workshop")).content.decode())
        response = client.post(reverse("map_package_import"), {"package": SimpleUploadedFile("kart.zip", package)})
        self.assertEqual(response.status_code, 403)
        self.assertIn("Foreløpig kan bare administratorer laste opp kartpakker.", response.content.decode())
        self.assertEqual(MapTemplate.objects.filter(owner=self.owner).count(), 1)

    def test_an_administrator_uploads_a_package_and_gets_an_approved_map(self):
        package = build_package(europe(self.owner, name="Europa", approve=True))
        client = VerifiedAdminClient()
        client.force_login(self.admin)
        self.assertIn("map-package-upload", client.get(reverse("workshop")).content.decode())
        response = client.post(reverse("map_package_import"), {"package": SimpleUploadedFile("kart.zip", package)}, follow=True)
        board = MapTemplate.objects.get(owner=self.admin)
        self.assertRedirects(response, reverse("map_editor", args=[board.pk]))
        self.assertIn("Kartet «Europa» er lastet opp og godkjent.", response.content.decode())
        self.assertTrue(completion_state(board)["current"])

    def test_a_bad_package_gives_a_message_and_saves_nothing(self):
        client = VerifiedAdminClient()
        client.force_login(self.admin)
        response = client.post(reverse("map_package_import"), {"package": SimpleUploadedFile("kart.zip", b"nonsense")}, follow=True)
        self.assertIn("Filen er ikke en kartpakke fra EnvoyAtlas.", response.content.decode())
        self.assertFalse(MapTemplate.objects.filter(owner=self.admin).exists())

    def test_the_package_texts_in_english(self):
        board = europe(self.owner)
        client = NorwegianClient()
        client.force_login(self.owner)
        client.cookies[settings.LANGUAGE_COOKIE_NAME] = "en-gb"
        page = client.get(reverse("map_editor", args=[board.pk]), HTTP_ACCEPT_LANGUAGE="en-gb").content.decode()
        self.assertIn(">Download map package<", page)


@override_settings(DESKTOP_WORKSHOP=True, DESKTOP_WORKSHOP_USER="kartverksted", MIDDLEWARE=DESKTOP_MIDDLEWARE)
class DesktopModeTests(NorwegianTestCase):
    def test_the_pc_opens_straight_into_the_workshop(self):
        response = NorwegianClient().get(reverse("workshop"))
        self.assertEqual(response.status_code, 200)
        page = response.content.decode()
        self.assertIn("Dette er kartverkstedet på PC-en.", page)
        self.assertIn("map-package-upload", page)
        self.assertIn('class="beta-badge desktop-badge"', page)
        user = get_user_model().objects.get(username="kartverksted")
        self.assertFalse(user.has_usable_password() or user.is_staff or user.is_superuser)

    def test_nobody_else_is_logged_in(self):
        response = NorwegianClient().get(reverse("workshop"), REMOTE_ADDR="203.0.113.7")
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("login"), response["Location"])

    def test_the_pc_user_uploads_packages(self):
        owner = get_user_model().objects.create_user("elsewhere")
        package = build_package(europe(owner, name="Fra nettsiden", approve=True))
        response = NorwegianClient().post(reverse("map_package_import"), {"package": SimpleUploadedFile("kart.zip", package)})
        board = MapTemplate.objects.get(name="Fra nettsiden", owner__username="kartverksted")
        self.assertRedirects(response, reverse("map_editor", args=[board.pk]), fetch_redirect_response=False)


class DesktopSettingsTests(NorwegianTestCase):
    def test_the_database_file_can_be_chosen_but_only_as_a_full_path(self):
        where = str(Path(settings.BASE_DIR).anchor) + "kart\\kartverksted.sqlite3" if os.name == "nt" else "/tmp/kartverksted.sqlite3"
        self.assertEqual(str(build_database_settings({"DJANGO_SQLITE_PATH": where}, ROOT, debug=True)["default"]["NAME"]), where)
        with self.assertRaises(ImproperlyConfigured):
            build_database_settings({"DJANGO_SQLITE_PATH": "relative.sqlite3"}, ROOT, debug=True)
        self.assertEqual(build_database_settings({}, ROOT, debug=True)["default"]["NAME"], ROOT / "db.sqlite3")

    def settings_with(self, **values):
        environment = {key: value for key, value in os.environ.items() if not key.startswith("DJANGO_")}
        environment.update({"DJANGO_SECRET_KEY": "x" * 60, "DJANGO_DESKTOP_WORKSHOP": "1", **values})
        return subprocess.run([sys.executable, "-c", "import config.settings as s; print('desktop' in ' '.join(s.MIDDLEWARE), s.EMAIL_BACKEND)"],
                              cwd=ROOT, env=environment, capture_output=True, text=True, timeout=120)

    def test_the_pc_mode_only_starts_on_this_pc(self):
        result = self.settings_with(DJANGO_DEBUG="1", DJANGO_ALLOWED_HOSTS="127.0.0.1,localhost",
                                    DJANGO_ACCOUNT_SITE_URL="http://127.0.0.1:8765")
        self.assertEqual(result.returncode, 0, result.stderr[-500:])
        self.assertEqual(result.stdout.split(), ["True", "django.core.mail.backends.dummy.EmailBackend"])
        refused = self.settings_with(DJANGO_DEBUG="1", DJANGO_ALLOWED_HOSTS="envoyatlas.site",
                                     DJANGO_ACCOUNT_SITE_URL="https://envoyatlas.site")
        self.assertNotEqual(refused.returncode, 0)
        self.assertIn("DJANGO_DESKTOP_WORKSHOP krever", refused.stderr)


class MapToolsTests(NorwegianTestCase):
    def test_list_show_export_and_import(self):
        owner = get_user_model().objects.create_user("mapmaker")
        board = europe(owner, name="Europa", approve=True)
        output = StringIO()
        call_command("map_tools", "list", stdout=output)
        listed = [json.loads(line) for line in output.getvalue().splitlines()]
        self.assertIn({"id": str(board.pk), "name": "Europa", "regions": 90, "supply_centres": 38}.items() <= listed[0].items(), [True])
        output = StringIO()
        call_command("map_tools", "show", "Europa", stdout=output)
        shown = json.loads(output.getvalue())
        self.assertEqual(len(shown["regions_list"]), 90)
        self.assertIn({"name", "terrain", "supply_center", "kind", "id"}, [set(shown["regions_list"][0])])
        import tempfile
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "europa.envoyatlas-map.zip"
            call_command("map_tools", "export", str(board.pk), str(target), stdout=StringIO())
            output = StringIO()
            call_command("map_tools", "import", str(target), "--owner", "mapmaker", stdout=output)
        self.assertTrue(json.loads(output.getvalue())["approved"])
        self.assertEqual(MapTemplate.objects.filter(owner=owner, name="Europa").count(), 2)
