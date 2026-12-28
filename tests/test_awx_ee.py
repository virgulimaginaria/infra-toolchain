# SPDX-License-Identifier: Apache-2.0
"""Hermetic tests of the AWX Execution Environment variant definition: locks, notices,
the Dockerfile targets (the CI image stays the default) and the release gate."""
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
DEPS = ROOT / "dependencies"
LOCK_LINE = re.compile(r"([A-Za-z0-9._-]+)==([A-Za-z0-9.+!-]+) --hash=sha256:[0-9a-f]{64}")


def lock_entries(path):
    entries = {}
    for line in path.read_text().splitlines():
        if line and not line.startswith("#"):
            match = LOCK_LINE.fullmatch(line)
            assert match, f"malformed lock line in {path.name}: {line}"
            entries[match.group(1).lower().replace("_", "-")] = match.group(2)
    return entries


def stages(dockerfile):
    """[(name or None, [lines])] in file order."""
    result = []
    for line in dockerfile.splitlines():
        match = re.match(r"FROM\s+(\S+)(?:\s+AS\s+(\S+))?\s*$", line)
        if match:
            result.append((match.group(2), []))
        elif result:
            result[-1][1].append(line)
    return result


class AwxEeLockTests(unittest.TestCase):
    def test_delta_lock_only_adds_packages(self):
        base = lock_entries(DEPS / "python.lock")
        delta = lock_entries(DEPS / "awx-ee/python.lock")
        self.assertIn("ansible-runner", delta)
        self.assertFalse(set(base) & set(delta), "the variant must not re-pin a CI package")

    def test_notices_cover_locked_packages_from_pinned_sdists(self):
        delta = lock_entries(DEPS / "awx-ee/python.lock")
        notices = json.loads((DEPS / "awx-ee/python-notices.json").read_text())["packages"]
        self.assertTrue(notices)
        for item in notices:
            self.assertEqual(delta.get(item["name"].lower()), item["version"], item["name"])
            self.assertRegex(item["sha256"], r"^[0-9a-f]{64}$")
            self.assertTrue(item["url"].startswith("https://files.pythonhosted.org/"))
            self.assertTrue(item["url"].endswith("/" + item["sdist"]))
            self.assertTrue(item["review"] and item["license"])
            for member in item["files"]:
                self.assertTrue(member.startswith(f"{item['name']}-{item['version']}/"), member)
                self.assertNotIn("..", member.split("/"))
            reviewed = json.loads((DEPS / "license-review.json").read_text())["licenses"]
            self.assertIn(item["license"], reviewed)

    def test_acquisition_covers_every_installed_lock(self):
        prepare = (ROOT / "scripts/prepare-dependencies.sh").read_text()
        dockerfile = (ROOT / "Dockerfile").read_text()
        for extra in re.findall(r"--extra-lock (\S+)", dockerfile):
            self.assertIn(f"-r dependencies/{extra}", prepare)
        self.assertIn("dependencies/awx-ee/python-notices.json", prepare)


class DockerfileTargetTests(unittest.TestCase):
    def setUp(self):
        self.dockerfile = (ROOT / "Dockerfile").read_text()
        self.stages = stages(self.dockerfile)

    def test_ci_image_remains_the_default_target(self):
        name, body = self.stages[-1]
        self.assertIsNone(name, "the last stage (default build target) must be the CI image")
        text = "\n".join(body)
        self.assertIn('CMD ["ansible", "--version"]', text)
        self.assertIn("COPY --from=builder /opt/toolchain /opt/toolchain", text)
        self.assertNotIn("awx", text.lower())
        self.assertNotIn("USER", text)

    def test_ci_builder_installs_only_the_ci_locks(self):
        builder = "\n".join(dict((n, b) for n, b in self.stages if n)["builder"])
        self.assertNotIn("--extra-lock", builder)
        self.assertNotIn("python-notices", builder)

    def test_awx_ee_stage(self):
        named = dict((n, "\n".join(b)) for n, b in self.stages if n)
        awx = named["awx-ee"]
        self.assertIn("--extra-lock awx-ee/python.lock", named["builder-awx-ee"])
        self.assertIn("COPY --from=builder-awx-ee /opt/toolchain /opt/toolchain", awx)
        self.assertIn('HOME="/runner"', awx)
        self.assertIn("runner:x:1000:0:", awx)
        self.assertRegex(awx, r"(?m)^USER 1000$")
        self.assertIn("WORKDIR /runner", awx)
        for test_file in re.findall(r"tests/(\S+?)(?:\s|\\|$)", awx):
            if test_file.endswith((".sh", ".py", ".yml")):
                self.assertTrue((ROOT / "tests" / test_file).is_file(), test_file)

    def test_every_run_is_offline(self):
        for line in self.dockerfile.splitlines():
            if line.startswith("RUN "):
                self.assertTrue(line.startswith("RUN --network=none "), line)


class AwxEeReportGateTests(unittest.TestCase):
    """review-reports.py with the variant's extra lock: its packages must be in the SBOM."""

    def run_gate(self, components, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            sbom, report = Path(tmp) / "sbom.json", Path(tmp) / "report.json"
            sbom.write_text(json.dumps({"bomFormat": "CycloneDX", "components": components}))
            report.write_text(json.dumps({
                "Metadata": {"OS": {"Family": "wolfi"}},
                "Results": [{"Type": "python-pkg"},
                            {"Class": "license", "Target": "OS Packages",
                             "Licenses": [{"PkgName": "bash", "Name": "GPL-3.0-or-later"}]}],
            }))
            return subprocess.run([sys.executable, ROOT / "scripts/review-reports.py", sbom, report, *extra],
                                  cwd=ROOT, capture_output=True, text=True)

    def components(self, *locks):
        result = []
        for lock in locks:
            for name, version in lock_entries(lock).items():
                result.append({"name": name, "version": version})
        for line in (DEPS / "apk.lock").read_text().splitlines():
            if line and not line.startswith("#"):
                name, version = re.fullmatch(r"(.+)-([^-]+-r\d+)\.apk", line.split()[1]).groups()
                result.append({"name": name, "version": version})
        return result

    def test_extra_lock_packages_required_in_sbom(self):
        extra = DEPS / "awx-ee/python.lock"
        missing = self.run_gate(self.components(DEPS / "python.lock"), extra)
        self.assertNotEqual(missing.returncode, 0)
        self.assertIn("SBOM is missing locked Python dependency: ansible-runner", missing.stdout + missing.stderr)
        complete = self.run_gate(self.components(DEPS / "python.lock", extra), extra)
        self.assertEqual(complete.returncode, 0, complete.stdout + complete.stderr)

    def test_without_extra_lock_the_ci_gate_is_unchanged(self):
        result = self.run_gate(self.components(DEPS / "python.lock"))
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
