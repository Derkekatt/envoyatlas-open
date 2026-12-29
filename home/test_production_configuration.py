"""Production configuration is checked without connecting to any database."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.db import OperationalError, transaction
from django.db.utils import ConnectionHandler
from django.test import SimpleTestCase

from config.database_settings import build_database_settings


class DatabaseConfigurationTests(SimpleTestCase):
    postgres = {
        "DJANGO_PGHOST": "postgres.example.invalid",
        "DJANGO_PGDATABASE": "isolated_fixture",
        "DJANGO_PGUSER": "fixture_user",
        "DJANGO_PGPASSWORD": "configuration-fixture-not-a-real-password",
    }

    def test_local_default_preserves_existing_sqlite_path(self):
        base_dir = Path(__file__).resolve().parent.parent
        values = build_database_settings({}, base_dir, debug=True)["default"]
        self.assertEqual(values, {"ENGINE": "django.db.backends.sqlite3", "NAME": base_dir / "db.sqlite3",
                                  "OPTIONS": {"timeout": 20, "transaction_mode": "IMMEDIATE"}})

    def test_local_saves_at_the_same_time_are_neither_refused_nor_lost(self):
        # The map program on the PC answers several requests at once. Each save
        # reads the map first and writes it afterwards, like the map editor does.
        with tempfile.TemporaryDirectory() as folder:
            settings = build_database_settings({"DJANGO_SQLITE_PATH": str(Path(folder) / "maps.sqlite3")}, folder, debug=True)
            handler = ConnectionHandler({"default": {}, "pc": settings["default"]})
            refused = []

            def save():
                try:
                    for _ in range(10):
                        with transaction.atomic(using="pc"), handler["pc"].cursor() as cursor:
                            cursor.execute("SELECT saves FROM board")
                            saves = cursor.fetchone()[0]
                            time.sleep(.002)
                            cursor.execute("UPDATE board SET saves = %s", [saves + 1])
                except OperationalError as error:
                    refused.append(str(error))
                finally:
                    handler["pc"].close()

            with patch("django.db.transaction.connections", handler):
                with handler["pc"].cursor() as cursor:
                    cursor.execute("CREATE TABLE board (saves integer)")
                    cursor.execute("INSERT INTO board VALUES (0)")
                threads = [threading.Thread(target=save) for _ in range(3)]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                with handler["pc"].cursor() as cursor:
                    cursor.execute("SELECT saves FROM board")
                    saves = cursor.fetchone()[0]
            handler["pc"].close()
        self.assertEqual((refused, saves), ([], 30))

    def test_public_default_is_postgresql_with_verified_tls(self):
        values = build_database_settings(self.postgres, ".", debug=False)["default"]
        self.assertEqual(values["ENGINE"], "django.db.backends.postgresql")
        self.assertEqual(values["HOST"], self.postgres["DJANGO_PGHOST"])
        self.assertEqual(values["PASSWORD"], self.postgres["DJANGO_PGPASSWORD"])
        self.assertEqual(values["PORT"], 5432)
        self.assertEqual(values["CONN_MAX_AGE"], 60)
        self.assertTrue(values["CONN_HEALTH_CHECKS"])
        self.assertEqual(values["OPTIONS"], {"sslmode": "verify-full", "connect_timeout": 5})

    def test_postgresql_can_also_be_selected_for_local_development(self):
        values = build_database_settings({**self.postgres, "DJANGO_DATABASE_ENGINE": "postgresql",
            "DJANGO_PGSSLMODE": "disable", "DJANGO_DB_CONN_MAX_AGE": "0"}, ".", debug=True)["default"]
        self.assertEqual(values["OPTIONS"]["sslmode"], "disable")
        self.assertEqual(values["CONN_MAX_AGE"], 0)

    def test_public_configuration_never_falls_back_to_sqlite(self):
        with self.assertRaisesMessage(ImproperlyConfigured, "PostgreSQL"):
            build_database_settings({"DJANGO_DATABASE_ENGINE": "sqlite"}, ".", debug=False)
        for name in self.postgres:
            with self.subTest(missing=name):
                values = {key: value for key, value in self.postgres.items() if key != name}
                with self.assertRaises(ImproperlyConfigured) as raised:
                    build_database_settings(values, ".", debug=False)
                self.assertIn(name, str(raised.exception))
                self.assertNotIn(self.postgres["DJANGO_PGPASSWORD"], str(raised.exception))

    def test_invalid_options_do_not_echo_values_or_passwords(self):
        bad_values = ({"DJANGO_DATABASE_ENGINE": self.postgres["DJANGO_PGPASSWORD"]},
            {"DJANGO_PGPORT": self.postgres["DJANGO_PGPASSWORD"]},
            {"DJANGO_PGPORT": "0"}, {"DJANGO_PGPORT": "65536"},
            {"DJANGO_DB_CONN_MAX_AGE": "-1"}, {"DJANGO_DB_CONN_MAX_AGE": "3601"},
            {"DJANGO_PGSSLMODE": self.postgres["DJANGO_PGPASSWORD"]})
        for invalid in bad_values:
            with self.subTest(option=next(iter(invalid))):
                with self.assertRaises(ImproperlyConfigured) as raised:
                    build_database_settings({**self.postgres, **invalid}, ".", debug=False)
                self.assertNotIn(self.postgres["DJANGO_PGPASSWORD"], str(raised.exception))

    def test_public_database_requires_encryption_and_can_use_provider_ca(self):
        for mode in ("disable", "allow", "prefer"):
            with self.subTest(mode=mode), self.assertRaises(ImproperlyConfigured):
                build_database_settings({**self.postgres, "DJANGO_PGSSLMODE": mode}, ".", debug=False)
        for mode in ("require", "verify-ca", "verify-full"):
            with self.subTest(mode=mode):
                options = build_database_settings({**self.postgres, "DJANGO_PGSSLMODE": mode,
                    "DJANGO_PGSSLROOTCERT": "provider-ca.pem"}, ".", debug=False)["default"]["OPTIONS"]
                self.assertEqual(options["sslmode"], mode)
                self.assertEqual(options["sslrootcert"], "provider-ca.pem")


class ProductionStorageConfigurationTests(SimpleTestCase):
    def settings_process(self, **overrides):
        env = {key: value for key, value in os.environ.items() if not key.startswith("DJANGO_")}
        env.update(DatabaseConfigurationTests.postgres)
        env.update(DJANGO_DEBUG="0", DJANGO_SECRET_KEY="isolated-settings-fixture-only-" * 3,
                   DJANGO_EMAIL_HOST_PASSWORD="", PYTHONUTF8="1")
        env.update(overrides)
        code = (
            "import json,sys,types; "
            "sys.modules['config.local_email_settings']=types.ModuleType('config.local_email_settings'); "
            "import config.settings as s; "
            "print(json.dumps({'static':str(s.STATIC_ROOT),'media':str(s.MEDIA_ROOT),"
            "'base':str(s.BASE_DIR),'database':s.DATABASES['default']['ENGINE']}))"
        )
        return subprocess.run([sys.executable, "-c", code], env=env,
            cwd=Path(__file__).resolve().parent.parent, encoding="utf-8", capture_output=True, timeout=20)

    def test_blank_paths_keep_existing_defaults(self):
        result = self.settings_process(DJANGO_STATIC_ROOT="", DJANGO_MEDIA_ROOT="")
        self.assertEqual(result.returncode, 0, result.stderr)
        values = json.loads(result.stdout)
        self.assertEqual(Path(values["static"]), Path(values["base"]) / "staticfiles")
        self.assertEqual(Path(values["media"]), Path(values["base"]) / "media")

    def test_environment_can_select_separate_absolute_storage_paths(self):
        base = Path(__file__).resolve().parent.parent / "isolated-storage-fixture"
        result = self.settings_process(DJANGO_STATIC_ROOT=str(base / "static"), DJANGO_MEDIA_ROOT=str(base / "media"))
        self.assertEqual(result.returncode, 0, result.stderr)
        values = json.loads(result.stdout)
        self.assertEqual(Path(values["static"]), base / "static")
        self.assertEqual(Path(values["media"]), base / "media")
        self.assertEqual(values["database"], "django.db.backends.postgresql")

    def test_public_storage_rejects_relative_or_shared_roots(self):
        shared = str(Path(__file__).resolve().parent.parent / "isolated-storage-fixture")
        for invalid in ({"DJANGO_STATIC_ROOT": "relative-static"}, {"DJANGO_MEDIA_ROOT": "relative-media"},
                        {"DJANGO_STATIC_ROOT": shared, "DJANGO_MEDIA_ROOT": shared}):
            with self.subTest(invalid=invalid):
                result = self.settings_process(**invalid)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("ImproperlyConfigured", result.stderr)
                self.assertNotIn(DatabaseConfigurationTests.postgres["DJANGO_PGPASSWORD"], result.stderr)
