"""Key-rotation parsing uses synthetic keys and never opens private config."""
import json
import os
from pathlib import Path
import subprocess
import sys
import traceback

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from config.secret_key_settings import build_secret_key_fallbacks


class SecretKeyConfigurationTests(SimpleTestCase):
    def test_default_is_empty_and_json_preserves_exact_key_order(self):
        self.assertEqual(build_secret_key_fallbacks({}), [])
        keys = ["legacy-fixture-key", "django-insecure-previous-fixture", " exact fixture key "]
        self.assertEqual(build_secret_key_fallbacks({"DJANGO_SECRET_KEY_FALLBACKS": json.dumps(keys)}), keys)
        self.assertEqual(build_secret_key_fallbacks({"DJANGO_SECRET_KEY_FALLBACKS": "[]"}), [])

    def test_invalid_types_counts_duplicates_and_blank_keys_fail_without_echo(self):
        marker = "private-fixture-value-must-not-appear-in-errors"
        invalid = [marker, "", json.dumps(marker), "null", "true", "{}", json.dumps([marker, None]),
            json.dumps([marker, 1]), json.dumps([marker, ["nested"]]), json.dumps([marker, ""]),
            json.dumps([marker, "   "]), json.dumps([marker, marker]),
            json.dumps([marker, "second", "third", "fourth"]), json.dumps([marker + "x" * 4096]),
            marker * 400, None, [marker]]
        for value in invalid:
            with self.subTest(case=invalid.index(value)):
                with self.assertRaises(ImproperlyConfigured) as raised:
                    build_secret_key_fallbacks({"DJANGO_SECRET_KEY_FALLBACKS": value})
                self.assertIn("DJANGO_SECRET_KEY_FALLBACKS", str(raised.exception))
                self.assertNotIn(marker, "".join(traceback.format_exception(raised.exception)))

    def test_settings_module_reads_fallbacks_from_environment_without_connections(self):
        environment = {key: value for key, value in os.environ.items() if not key.startswith("DJANGO_")}
        environment.update(DJANGO_SECRET_KEY="synthetic-primary-key-" * 4, DJANGO_DEBUG="1",
            DJANGO_SECRET_KEY_FALLBACKS=json.dumps(["synthetic-old-key-one", "synthetic-old-key-two"]),
            PYTHONUTF8="1")
        code = (
            "import sys,types; "
            "sys.modules['config.local_email_settings']=types.ModuleType('config.local_email_settings'); "
            "import config.settings as s; "
            "assert s.SECRET_KEY_FALLBACKS == ['synthetic-old-key-one','synthetic-old-key-two']; "
            "print('Explicit fallback configuration loaded')"
        )
        result = subprocess.run([sys.executable, "-c", code], env=environment,
            cwd=Path(__file__).resolve().parent.parent, capture_output=True, encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "Explicit fallback configuration loaded")
