#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
set -euo pipefail
cd "$(dirname "$0")/.."
PYTHON="${PYTHON:-python3}"
"$PYTHON" -c 'import sys, platform; assert sys.version_info[:2] == (3, 13) and platform.system() == "Linux" and platform.machine() == "x86_64", "Linux amd64 CPython 3.13 required"'
mkdir -p .cache
stage="$(mktemp -d .cache/prepare.XXXXXXXX)"
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/wheels" "$stage/sources"
# This is the only dependency acquisition step; it needs PyPI and GitHub, not Galaxy.
"$PYTHON" -m pip --isolated download --index-url https://pypi.org/simple \
  --disable-pip-version-check --no-input --only-binary=:all: --require-hashes \
  --dest "$stage/wheels" -r dependencies/python.lock
"$PYTHON" - "$stage/sources" <<'PY'
import hashlib, json, pathlib, subprocess, sys
dest = pathlib.Path(sys.argv[1])
lock = json.loads(pathlib.Path("dependencies/collections.lock.json").read_text())
for item in lock["collections"]:
    path = dest / (item["name"] + ".tar.gz")
    subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location",
                    "--proto", "=https", "--proto-redir", "=https",
                    "--retry", "3", "--max-time", "180", "--output", str(path),
                    item["source_url"]], check=True)
    if hashlib.sha256(path.read_bytes()).hexdigest() != item["sha256"]:
        raise SystemExit(f"Source digest mismatch: {item['name']}")
    print(f"Verified {item['name']} {item['version']} ({item['commit']})")
PY
rm -rf .cache/input
mv "$stage" .cache/input
