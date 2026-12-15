"""Check the enterprise patch ledger against the working tree."""

import re
import unittest
from pathlib import Path


ENTERPRISE = Path(__file__).resolve().parents[1] / "swarm" / "enterprise"


class EnterprisePatchLedgerTest(unittest.TestCase):
    def test_each_patch_has_exactly_one_row(self):
        ledger = (ENTERPRISE / "PATCHES.md").read_text(encoding="utf-8")
        rows = re.findall(r"^\|\s*`([^`\n]+)`\s*\|", ledger, re.MULTILINE)
        patches = []
        for path in ENTERPRISE.rglob("*.patch"):
            if path.is_file():
                patches.append(path.relative_to(ENTERPRISE).as_posix())
        self.assertCountEqual(rows, patches)

    def test_manager_proxy_is_documented(self):
        template = "patches/manager-web/authz-admin.nginx.conf.template"
        self.assertTrue((ENTERPRISE / template).is_file())
        self.assertIn(template, (ENTERPRISE / "PATCHES.md").read_text(encoding="utf-8"))
