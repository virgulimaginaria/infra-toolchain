# SPDX-License-Identifier: Apache-2.0
"""Hermetic tests for the SBOM and vulnerability/secret/license release gate."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/review-reports.py"


class ReportGateTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.sbom = Path(self.temp.name) / "sbom.json"
        self.report = Path(self.temp.name) / "report.json"
        self.components = []
        for line in (ROOT / "dependencies/python.lock").read_text().splitlines():
            if line and not line.startswith("#"):
                name, version = line.split()[0].split("==")
                self.components.append({"name": name, "version": version})
        for line in (ROOT / "dependencies/apk.lock").read_text().splitlines():
            if line and not line.startswith("#"):
                name, version = re.fullmatch(r"(.+)-([^-]+-r\d+)\.apk", line.split()[1]).groups()
                self.components.append({"name": name, "version": version})

    # As Trivy reports them, UNKNOWN severities included (shape of artifacts/image-security.json).
    licenses = [
        {"Severity": "HIGH", "Category": "restricted", "PkgName": "bash", "Name": "GPL-3.0-or-later"},
        {"Severity": "UNKNOWN", "Category": "unknown", "PkgName": "libgcc",
         "Name": "GPL-3.0-or-later WITH GCC-exception-3.1"},
        {"Severity": "UNKNOWN", "Category": "unknown", "PkgName": "libbz2-1", "Name": "bzip-2-1.0.6"},
        {"Severity": "LOW", "Category": "notice", "PkgName": "packaging", "Name": "Apache-2.0 OR BSD-2-Clause"},
    ]

    def run_gate(self, findings=None, *, components=None, results=None, os_family="wolfi", licenses=None):
        self.sbom.write_text(json.dumps({
            "bomFormat": "CycloneDX",
            "components": self.components if components is None else components,
        }))
        self.report.write_text(json.dumps({
            "Metadata": {"OS": {"Family": os_family}},
            "Results": results if results is not None else [
                {"Type": "python-pkg", **(findings or {})},
                {"Class": "license", "Target": "OS Packages", "Licenses": licenses or self.licenses},
            ],
        }))
        return subprocess.run([sys.executable, SCRIPT, self.sbom, self.report],
                              cwd=ROOT, capture_output=True, text=True)

    def test_pass_and_collection_inventory(self):
        result = self.run_gate({"Vulnerabilities": [{"Severity": "MEDIUM"}]})
        self.assertEqual(result.returncode, 0, result.stderr)
        components = json.loads(self.sbom.read_text())["components"]
        self.assertEqual({c["name"] for c in components if c.get("group") == "ansible-collection"},
                         {"community.general", "ansible.posix", "community.library_inventory_filtering_v1"})

    def test_high_and_critical_block(self):
        for severity in ("HIGH", "CRITICAL"):
            with self.subTest(severity=severity):
                result = self.run_gate({"Vulnerabilities": [{"Severity": severity}]})
                self.assertNotEqual(result.returncode, 0)

    def test_secret_blocks_without_echoing_match(self):
        result = self.run_gate({"Secrets": [{"RuleID": "fixture", "Match": "synthetic-secret"}]})
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("synthetic-secret", result.stdout + result.stderr)

    def test_missing_python_sbom_component_blocks(self):
        self.assertNotEqual(self.run_gate(components=[]).returncode, 0)

    def test_missing_wolfi_sbom_component_blocks(self):
        components = [c for c in self.components if c["name"] != "openssh-client"]
        self.assertEqual(len(components), len(self.components) - 1)
        result = self.run_gate(components=components)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("openssh-client", result.stdout + result.stderr)

    def test_undetected_operating_system_blocks(self):
        for family in ("debian", None):
            with self.subTest(family=family):
                self.assertNotEqual(self.run_gate(os_family=family).returncode, 0)

    def test_reviewed_licenses_pass_with_categories(self):
        result = self.run_gate()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("License review PASS", result.stdout)
        self.assertIn("strong-copyleft", result.stdout)

    def test_unreviewed_license_blocks_whatever_its_severity(self):
        for severity in ("UNKNOWN", "LOW", "HIGH"):
            with self.subTest(severity=severity):
                result = self.run_gate(licenses=[
                    {"Severity": severity, "PkgName": "fixture", "Name": "MIT AND LicenseRef-not-reviewed"}])
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("LicenseRef-not-reviewed", result.stdout)

    def test_empty_license_name_blocks(self):
        result = self.run_gate(licenses=[{"Severity": "UNKNOWN", "PkgName": "fixture", "Name": ""}])
        self.assertNotEqual(result.returncode, 0)

    def test_missing_license_results_block(self):
        result = self.run_gate(results=[{"Type": "python-pkg"}])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("did not report licenses", result.stdout)

    def test_missing_scanner_results_block(self):
        self.assertNotEqual(self.run_gate(results=[]).returncode, 0)
        self.assertNotEqual(self.run_gate(results=[{"Type": "debian"}]).returncode, 0)


if __name__ == "__main__":
    unittest.main()
