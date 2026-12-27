#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Augment scanner SBOM with collection provenance; fail on high/critical or any secrets."""
import json
from pathlib import Path
import re
import sys
sbom_path, report_path = map(Path, sys.argv[1:])
sbom = json.loads(sbom_path.read_text())
assert sbom["bomFormat"] == "CycloneDX"
lock = json.loads(Path("dependencies/collections.lock.json").read_text())
components = sbom.setdefault("components", [])
# Fail closed if the scanner missed the locked Python packages.
def normalized(name):
    return name.lower().replace("_", "-").replace(".", "-")

detected = {(normalized(c.get("name", "")), str(c.get("version", ""))) for c in components}
for line in Path("dependencies/python.lock").read_text().splitlines():
    if line and not line.startswith("#"):
        name, version = line.split()[0].split("==")
        if (normalized(name), version) not in detected:
            raise SystemExit(f"SBOM is missing locked Python dependency: {name}=={version}")
# Same for the locked Wolfi packages that make up the root filesystem.
os_packages = {(c.get("name"), str(c.get("version", ""))) for c in components}
for line in Path("dependencies/apk.lock").read_text().splitlines():
    if line and not line.startswith("#"):
        name, version = re.fullmatch(r"(.+)-([^-]+-r\d+)\.apk", line.split()[1]).groups()
        if (name, version) not in os_packages:
            raise SystemExit(f"SBOM is missing locked Wolfi package: {name}-{version}")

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
if blocked:
    print("\n".join(blocked))
    raise SystemExit(f"Release blocked by {len(blocked)} high/critical vulnerability or secret findings")
print("Image scanner gate PASS; manual review of licenses and collection advisories still required")
