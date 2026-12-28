#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Augment scanner SBOM with collection provenance; fail on high/critical vulnerabilities,
any secret, or any license that has not been reviewed (dependencies/license-review.json).

Usage: review-reports.py SBOM REPORT [EXTRA_PYTHON_LOCK...]. A variant image (AWX
Execution Environment) names the Python lock it installs on top of python.lock."""
from collections import Counter
import json
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from wolfi_sources import license_identifiers  # noqa: E402
if len(sys.argv) < 3:
    raise SystemExit(__doc__)
sbom_path, report_path, *extra_locks = map(Path, sys.argv[1:])
sbom = json.loads(sbom_path.read_text())
assert sbom["bomFormat"] == "CycloneDX"
lock = json.loads(Path("dependencies/collections.lock.json").read_text())
components = sbom.setdefault("components", [])
# Fail closed if the scanner missed the locked Python packages.
def normalized(name):
    return name.lower().replace("_", "-").replace(".", "-")

detected = {(normalized(c.get("name", "")), str(c.get("version", ""))) for c in components}
for lock_path in [Path("dependencies/python.lock"), *extra_locks]:
    for line in lock_path.read_text().splitlines():
        if line and not line.startswith("#"):
            name, version = line.split()[0].split("==")
            if (normalized(name), version) not in detected:
                raise SystemExit(f"SBOM is missing locked Python dependency: {name}=={version}")
# Same for the locked Wolfi packages that make up the root filesystem.
os_packages = {(c.get("name"), str(c.get("version", ""))) for c in components}
apk_locked = set()
for line in Path("dependencies/apk.lock").read_text().splitlines():
    if line and not line.startswith("#"):
        name, version = re.fullmatch(r"(.+)-([^-]+-r\d+)\.apk", line.split()[1]).groups()
        apk_locked.add((name, version))
        if (name, version) not in os_packages:
            raise SystemExit(f"SBOM is missing locked Wolfi package: {name}-{version}")
# Every locked Wolfi package needs pinned Corresponding Source (scripts/lock-apk.py).
source_lock = json.loads(Path("dependencies/apk-sources.lock.json").read_text())
if {(p, o["full_version"]) for o in source_lock["origins"] for p in o["packages"]} != apk_locked:
    raise SystemExit("apk-sources.lock.json does not describe exactly the packages of apk.lock")

for collection in lock["collections"]:
    name, version = collection["name"], collection["version"]
    ref = f"pkg:generic/ansible-collection/{name}@{version}"
    # Collections are not necessarily recognized by container scanners. Include explicit
    # source provenance without misrepresenting the source archive hash as an installed binary hash.
    if not any(c.get("purl") == ref for c in components):
        components.append({
            "type": "library", "name": name, "group": "ansible-collection",
            "version": version, "bom-ref": ref, "purl": ref,
            "externalReferences": [{"type": "vcs", "url": collection["repository"] + "/tree/" + collection["commit"]}],
            "properties": [
                {"name": "infra-toolchain:source-archive-sha256", "value": collection["sha256"]},
                {"name": "infra-toolchain:upstream-commit", "value": collection["commit"]},
                {"name": "infra-toolchain:license-notice", "value": ", ".join(collection["license_files"])}
            ],
        })
sbom_path.write_text(json.dumps(sbom, indent=2) + "\n")

report = json.loads(report_path.read_text())
if not isinstance(report.get("Results"), list) or not report["Results"]:
    raise SystemExit("Missing scanner results")
if (report.get("Metadata") or {}).get("OS", {}).get("Family") != "wolfi":
    raise SystemExit("Scanner did not identify the Wolfi operating system")
if not any(r.get("Type") == "python-pkg" for r in report["Results"]):
    raise SystemExit("Scanner did not identify installed Python packages")
blocked = []
for result in report["Results"]:
    for issue in result.get("Vulnerabilities") or []:
        if issue.get("Severity") in {"HIGH", "CRITICAL"}:
            blocked.append(f"{issue.get('VulnerabilityID')} {issue.get('PkgName')} {issue.get('InstalledVersion')} {issue.get('Severity')}")
    for issue in result.get("Secrets") or []:
        # Never print secret values.
        blocked.append(f"Secret finding: {issue.get('RuleID')} in {result.get('Target')}")
# Licenses: every identifier the scanner reports (any severity, UNKNOWN included) and every
# license the Wolfi metadata declares must have been reviewed. Trivy's severity is a policy
# hint, not the review: the review records the category and obligations of each license.
review = json.loads(Path("dependencies/license-review.json").read_text())
reviewed = review["licenses"]
if not any(r.get("Class") in {"license", "license-file"} for r in report["Results"]):
    blocked.append("Scanner did not report licenses")
categories = Counter()
unreviewed = set()
for result in report["Results"]:
    for finding in result.get("Licenses") or []:
        where = finding.get("PkgName") or finding.get("FilePath") or result.get("Target")
        identifiers = license_identifiers(finding.get("Name", ""))
        if not identifiers:
            unreviewed.add(f"empty license name ({where})")
        for identifier in identifiers:
            if identifier in reviewed:
                categories[reviewed[identifier]["category"]] += 1
            else:
                unreviewed.add(f"{identifier} ({where}, scanner severity {finding.get('Severity')})")
for origin in source_lock["origins"]:
    for identifier in license_identifiers(origin.get("license") or ""):
        if identifier not in reviewed:
            unreviewed.add(f"{identifier} (Wolfi metadata of {origin['origin']})")
blocked += [f"Unreviewed license: {item}" for item in sorted(unreviewed)]
if blocked:
    print("\n".join(blocked))
    raise SystemExit(f"Release blocked by {len(blocked)} vulnerability, secret or license findings")
print("License review PASS: " + ", ".join(f"{k} {v}" for k, v in sorted(categories.items())))
print("Image scanner gate PASS; collection advisories still require manual review")
