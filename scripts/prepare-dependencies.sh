#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-python3}"
"$PYTHON" -c 'import sys, platform; assert sys.version_info[:2] == (3, 13) and platform.system() == "Linux" and platform.machine() == "x86_64", "Linux amd64 CPython 3.13 required"'
mkdir -p .cache
stage="$(mktemp -d .cache/prepare.XXXXXXXX)"
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/wheels" "$stage/sources" "$stage/apk/x86_64" "$stage/python-sdists"
# This is the only dependency acquisition step; it needs PyPI, GitHub and the
# Wolfi package repository, not Galaxy. The AWX EE variant adds its own wheels
# (dependencies/awx-ee/python.lock); the CI image installs only python.lock.
"$PYTHON" -m pip --isolated download --index-url https://pypi.org/simple \
  --disable-pip-version-check --no-input --only-binary=:all: --require-hashes \
  --dest "$stage/wheels" -r dependencies/python.lock -r dependencies/awx-ee/python.lock
"$PYTHON" - "$stage/sources" "$stage/apk/x86_64" "$stage/python-sdists" <<'PY'
import hashlib, json, pathlib, re, subprocess, sys
dest, apk_dest, sdist_dest = map(pathlib.Path, sys.argv[1:4])
def download(url, path):
    subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location",
                    "--proto", "=https", "--proto-redir", "=https",
                    "--retry", "3", "--max-time", "180", "--output", str(path),
                    url], check=True)
lock = json.loads(pathlib.Path("dependencies/collections.lock.json").read_text())
for item in lock["collections"]:
    path = dest / (item["name"] + ".tar.gz")
    download(item["source_url"], path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
        raise SystemExit(f"Source digest mismatch: {item['name']}")
    print(f"Verified {item['name']} {item['version']} ({item['commit']})")
# Reviewed license notices of wheels that ship none (dependencies/awx-ee/python-notices.json).
notices = json.loads(pathlib.Path("dependencies/awx-ee/python-notices.json").read_text())
for item in notices["packages"]:
    if not re.fullmatch(r"[A-Za-z0-9._-]+\.tar\.gz", item["sdist"]) or not item["url"].startswith(
            "https://files.pythonhosted.org/") or not item["url"].endswith("/" + item["sdist"]):
        raise SystemExit(f"Malformed python-notices entry: {item['name']}")
    path = sdist_dest / item["sdist"]
    download(item["url"], path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
        raise SystemExit(f"Source distribution digest mismatch: {item['sdist']}")
    print(f"Verified {item['sdist']} (license notice source)")
# Keep in sync with scripts/lock-apk.py. The current signed index is not hash-pinned (it
# changes continuously); apk verifies it against the pinned Wolfi key at installation and
# each locked package against it, in addition to the SHA-256 digests below.
download("https://packages.wolfi.dev/os/x86_64/APKINDEX.tar.gz", apk_dest / "APKINDEX.tar.gz")
for line in pathlib.Path("dependencies/apk.lock").read_text().splitlines():
    if not line or line.startswith("#"):
        continue
    digest, filename = line.split()
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or not re.fullmatch(r"[A-Za-z0-9._+-]+\.apk", filename):
        raise SystemExit(f"Malformed apk.lock entry: {line}")
    path = apk_dest / filename
    download("https://packages.wolfi.dev/os/x86_64/" + filename, path)
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        raise SystemExit(f"Package digest mismatch: {filename}")
print("Verified Wolfi packages from dependencies/apk.lock")
PY
rm -rf .cache/input
mv "$stage" .cache/input
