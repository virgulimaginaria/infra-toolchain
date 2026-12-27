#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
locks="$(cd "$here/../dependencies" && pwd)"
: "${ANSIBLE_COLLECTIONS_PATH:?Set the path to the locked collections}"
export ANSIBLE_COLLECTIONS_SCAN_SYS_PATH=false
export PYTHONDONTWRITEBYTECODE=1
scratch="$(mktemp -d)"
trap 'rm -rf "$scratch"' EXIT
export HOME="$scratch"
export ANSIBLE_CONFIG="$scratch/ansible.cfg"
printf '[defaults]\nretry_files_enabled = False\n' > "$ANSIBLE_CONFIG"
command -v bash >/dev/null
# Execute, not only locate, the system tools: every shared library must resolve.
git --version
# OpenSSH resolves the current UID in /etc/passwd before any option, -V included;
# an arbitrary UID without an entry can only locate the client.
if id -un >/dev/null 2>&1; then ssh -V; else command -v ssh >/dev/null; fi
python - "$locks" <<'PY'
import os, json, hashlib, pathlib, importlib.metadata as md, sys
assert sys.version_info[:2] == (3, 13)
locks = pathlib.Path(sys.argv[1])
for line in (locks / "python.lock").read_text().splitlines():
    if not line or line.startswith("#"):
        continue
    name, version = line.split()[0].split("==")
    dist = md.distribution(name)
    assert dist.version == version, (name, dist.version, version)
    assert any(("license" in p.name.lower() or "copying" in p.name.lower())
               and dist.locate_file(p).is_file() for p in (dist.files or [])), name
    print(f"PASS Python {name}=={version}, license present")
root = pathlib.Path(os.environ["ANSIBLE_COLLECTIONS_PATH"]) / "ansible_collections"
expected = set()
for item in json.loads((locks / "collections.lock.json").read_text())["collections"]:
    namespace, name = item["name"].split(".")
    folder = root / namespace / name
    expected.add(folder)
    manifest = json.loads((folder / "MANIFEST.json").read_text())
    info = manifest["collection_info"]
    assert info["version"] == item["version"]
    assert info["dependencies"] == item["collection_dependencies"]
    assert (info.get("license") or []) == item["license_ids"]
    assert (info.get("license_file") or None) == item["license_file"]
    assert item["license_files"]
    if info.get("license_file"):
        assert info["license_file"] in item["license_files"]
    assert all((folder / p).is_file() for p in item["license_files"])
    file_manifest = manifest["file_manifest_file"]
    files = folder / file_manifest["name"]
    assert hashlib.sha256(files.read_bytes()).hexdigest() == file_manifest["chksum_sha256"]
    for entry in json.loads(files.read_text())["files"]:
        if entry["ftype"] == "file":
            assert hashlib.sha256((folder / entry["name"]).read_bytes()).hexdigest() == entry["chksum_sha256"], entry["name"]
    print(f"PASS Collection {item['name']}=={item['version']}, license and file checksums")
assert {p.parent for p in root.glob("*/*/MANIFEST.json")} == expected
PY
python - <<'PY'
# Equivalent of `pip check` without shipping pip: every installed requirement is met.
import importlib.metadata as md
from packaging.requirements import Requirement
try:
    md.distribution("pip")
    raise SystemExit("pip must not be part of the runtime")
except md.PackageNotFoundError:
    pass
for dist in md.distributions():
    for text in dist.requires or []:
        req = Requirement(text)
        if req.marker and not req.marker.evaluate({"extra": ""}):
            continue
        installed = md.version(req.name)
        assert req.specifier.contains(installed, prereleases=True), (dist.metadata["Name"], text, installed)
print("PASS Python requirements satisfied, pip absent")
PY
ansible --version
ansible-doc -t module community.general.ini_file community.general.ufw ansible.posix.mount ansible.posix.sysctl >/dev/null
ansible-doc -t filter community.general.dict >/dev/null
ansible-doc -t callback ansible.posix.profile_tasks >/dev/null
printf '[synthetic]\nlocalhost ansible_connection=local\n' > "$scratch/inventory"
touch "$scratch/fstab"
ansible-playbook -i "$scratch/inventory" "$here/smoke.yml" --syntax-check
ansible-playbook -i "$scratch/inventory" "$here/smoke.yml" \
    -e "fixture=$scratch" -e "ansible_python_interpreter=$(command -v python)"
echo "SMOKE PASS"
