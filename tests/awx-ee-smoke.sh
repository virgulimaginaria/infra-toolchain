#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Hermetic acceptance of the AWX Execution Environment variant: run as the image user,
# with networking disabled. No AWX, no target hosts.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
locks="$(cd "$here/../dependencies" && pwd)"

# The CI image contract holds unchanged in the variant (python.lock, collections,
# pip absent, every installed requirement satisfied, local modules and idempotence).
bash "$here/smoke-test.sh"

# AWX starts `ansible-runner worker --private-data-dir=/runner` as the image user.
test "$(id -u):$(id -g)" = "1000:0" || { echo "FAIL expected to run as 1000:0, got $(id -u):$(id -g)"; exit 1; }
test "$(id -un)" = runner
test "$(awk -F: '$3 == 1000' /etc/passwd | wc -l)" -eq 1
test "$HOME" = /runner && test -d /runner && test -w /runner
echo "PASS identity runner (1000:0), HOME=/runner writable"

python - "$locks" <<'PY'
import importlib.metadata as md, json, pathlib, sys
locks = pathlib.Path(sys.argv[1])
notices = {(i["name"].lower(), i["version"]): i for i in
           json.loads((locks / "awx-ee/python-notices.json").read_text())["packages"]}
share = pathlib.Path("/usr/share/infra-toolchain/python-notices")
for line in (locks / "awx-ee/python.lock").read_text().splitlines():
    if not line or line.startswith("#"):
        continue
    name, version = line.split()[0].split("==")
    dist = md.distribution(name)
    assert dist.version == version, (name, dist.version, version)
    shipped = any(("license" in p.name.lower() or "copying" in p.name.lower())
                  and dist.locate_file(p).is_file() for p in (dist.files or []))
    if not shipped:
        # Reviewed notice from the pinned sdist of the same release.
        item = notices[(name.lower(), version)]
        for member in item["files"]:
            path = share / f"{item['name']}-{item['version']}" / member.rsplit("/", 1)[1]
            assert path.is_file() and path.stat().st_size > 0, path
    print(f"PASS Python {name}=={version}, license {'present' if shipped else 'from reviewed notice'}")
PY

expected="$(sed -nE 's/^ansible-runner==([^ ]+) .*/\1/p' "$locks/awx-ee/python.lock")"
test "$(ansible-runner --version)" = "$expected"
echo "PASS ansible-runner $expected"

# Machine credentials with an SSH key: ansible-runner wraps the job in ssh-agent/ssh-add.
ssh -V
ssh-agent sh -c 'ssh-add -l > /dev/null 2>&1; test "$?" -eq 1'
echo "PASS ssh-agent and ssh-add (agent reachable, no identities)"

env -u ANSIBLE_STDOUT_CALLBACK python "$here/awx_ee_events.py"
echo "AWX EE SMOKE PASS"
