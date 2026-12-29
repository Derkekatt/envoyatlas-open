"""Keep the deployed Django line above the upload-security fix and within LTS."""
from pathlib import Path
import re

from django.conf import settings
from django.test import SimpleTestCase


class DependencySecurityFloorTests(SimpleTestCase):
    def test_django_excludes_vulnerable_upload_parser_and_other_feature_lines(self):
        requirements = (Path(settings.BASE_DIR) / "requirements.txt").read_text(encoding="utf-8")
        django = next(line.strip() for line in requirements.splitlines() if line.startswith("Django"))
        match = re.fullmatch(r"Django>=(\d+)\.(\d+)\.(\d+),<(\d+)\.(\d+)", django)
        self.assertIsNotNone(match)
        major, minor, patch, next_major, next_minor = map(int, match.groups())
        self.assertEqual((major, minor), (5, 2))
        self.assertGreaterEqual((major, minor, patch), (5, 2, 19))
        self.assertEqual((next_major, next_minor), (5, 3))

    def test_indirect_certificate_bundle_stays_above_the_known_vulnerable_versions(self):
        # PYSEC-2026-4320, found by scripts/check_vulnerabilities.py on 16 November 2026.
        requirements = (Path(settings.BASE_DIR) / "requirements.txt").read_text(encoding="utf-8")
        floor = re.search(r"(?m)^certifi>=(\d+)\.(\d+)\.(\d+)$", requirements)
        self.assertIsNotNone(floor)
        self.assertGreaterEqual(tuple(map(int, floor.groups())), (2026, 10, 18))

    def test_indirect_sql_formatter_stays_above_the_known_vulnerable_versions(self):
        # CVE-2026-112307, found by scripts/check_vulnerabilities.py on 28 December 2026.
        requirements = (Path(settings.BASE_DIR) / "requirements.txt").read_text(encoding="utf-8")
        floor = re.search(r"(?m)^sqlparse>=(\d+)\.(\d+)\.(\d+)$", requirements)
        self.assertIsNotNone(floor)
        self.assertGreaterEqual(tuple(map(int, floor.groups())), (0, 6, 1))
