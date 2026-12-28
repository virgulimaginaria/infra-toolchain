#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Verify, inside the image, that every installed Wolfi package has its license notices.

The installed package set (apk database: name, version, origin and Wolfi build commit)
must equal the packages described in NOTICES.json, so the notices and the Corresponding
Source describe exactly the packages distributed in the image. Every origin must have at least one notice file, and every notice file
must be present with its recorded SHA-256. Usage: check-notices.py [root]
"""
import hashlib
import json
from pathlib import Path
import sys

root = Path(sys.argv[1] if len(sys.argv) > 1 else "/")
share = root / "usr/share/infra-toolchain"
notices = share / "notices"
data = json.loads((notices / "NOTICES.json").read_text(encoding="utf-8"))

database = next((root / p for p in ("usr/lib/apk/db/installed", "lib/apk/db/installed")
                 if (root / p).is_file()), None)
if database is None:
    raise SystemExit("No apk database in the image")
installed = set()
for block in database.read_text(encoding="utf-8").split("\n\n"):
    fields = dict((line[0], line[2:]) for line in block.splitlines() if len(line) > 2 and line[1] == ":")
    if "P" in fields:
        installed.add((fields["P"], fields["V"], fields.get("o"), fields.get("c")))

described = {(p, o["full_version"], o["origin"], o["build_commit"])
             for o in data["origins"] for p in o["packages"]}
if installed != described:
    raise SystemExit(f"Installed packages differ from NOTICES.json: {sorted(installed ^ described)}")
for origin in data["origins"]:
    if not origin["notices"]:
        raise SystemExit(f"No notices for {origin['origin']}")
    for entry in origin["notices"]:
        path = notices / entry["path"]
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != entry["sha256"]:
            raise SystemExit(f"Missing or altered notice: {entry['path']}")
for required in (notices / "wolfi-dev-os.LICENSE", notices / "THIRD-PARTY-NOTICES.md",
                 share / "LICENSE", share / "LICENSING.md"):
    if not required.is_file():
        raise SystemExit(f"Missing {required.relative_to(root)}")
print(f"PASS Notices for {len(installed)} Wolfi packages ({len(data['origins'])} origins)")
