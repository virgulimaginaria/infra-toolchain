#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Install and verify exclusively from the prepared input directory."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--locks", type=Path, required=True)
parser.add_argument("--input", type=Path, required=True)
parser.add_argument("--venv", type=Path, required=True)
parser.add_argument("--collections", type=Path, required=True)
args = parser.parse_args()
args.venv = args.venv.resolve()
args.collections = args.collections.resolve()
args.input = args.input.resolve()
args.locks = args.locks.resolve()
assert sys.version_info[:2] == (3, 13), "Python 3.13 required"

def run(*cmd, **kwargs):
    subprocess.run([str(x) for x in cmd], check=True, **kwargs)

run(sys.executable, "-m", "venv", args.venv)
python = args.venv / "bin/python"
galaxy = args.venv / "bin/ansible-galaxy"
env = dict(os.environ, PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1",
           ANSIBLE_COLLECTIONS_PATH=str(args.collections),
           ANSIBLE_COLLECTIONS_SCAN_SYS_PATH="false")
run(python, "-m", "pip", "--isolated", "install", "--no-index",
    "--only-binary=:all:", "--require-hashes", "--find-links", args.input / "wheels",
    "-r", args.locks / "python.lock", env=env)
run(python, "-m", "pip", "check", env=env)
# pip is an installation tool, not part of the runtime contract: it is removed at the end.

lock = json.loads((args.locks / "collections.lock.json").read_text())
declared = {item["name"]: item["version"] for item in lock["collections"]}
args.collections.mkdir(parents=True, exist_ok=True)
with tempfile.TemporaryDirectory() as tmp:
    work = Path(tmp)
    built = work / "built"
    built.mkdir()
    for item in lock["collections"]:
        archive = args.input / "sources" / (item["name"] + ".tar.gz")
        if hashlib.sha256(archive.read_bytes()).hexdigest() != item["sha256"]:
            raise SystemExit(f"Source digest mismatch: {item['name']}")
        source = work / item["name"]
        source.mkdir()
        with tarfile.open(archive, "r:gz") as tar:
            # Explicit safe extraction for the pinned Python release.
            tar.extractall(source, filter="data")
        roots = list(source.iterdir())
        if len(roots) != 1 or not roots[0].is_dir():
            raise SystemExit(f"Unexpected source archive root: {item['name']}")
        root = roots[0]
        # Verify upstream namespace, version, dependency closure and license before build.
        run(python, "-c", """
import json, pathlib, sys, yaml
root, item = pathlib.Path(sys.argv[1]), json.loads(sys.argv[2])
meta = yaml.safe_load((root / 'galaxy.yml').read_text())
assert meta['namespace'] + '.' + meta['name'] == item['name']
assert str(meta['version']) == item['version']
assert (meta.get('dependencies') or {}) == item['collection_dependencies']
assert (meta.get('license') or []) == item['license_ids']
assert (meta.get('license_file') or None) == item['license_file']
assert item['license_files']
if meta.get('license_file'):
    assert meta['license_file'] in item['license_files']
assert all((root / p).is_file() for p in item['license_files'])
from packaging.specifiers import SpecifierSet
from importlib.metadata import version
req = yaml.safe_load((root / 'meta/runtime.yml').read_text())['requires_ansible']
assert version('ansible-core') in SpecifierSet(req), req
""", root, json.dumps(item), env=env)
        for dependency, constraint in item["collection_dependencies"].items():
            if dependency not in declared:
                raise SystemExit(f"Undeclared collection dependency: {dependency}")
            run(python, "-c", "from packaging.specifiers import SpecifierSet; import sys; assert sys.argv[1] in SpecifierSet(sys.argv[2])", declared[dependency], constraint, env=env)
        run(galaxy, "collection", "build", "--output-path", built, cwd=root, env=env)
    # --offline prevents Galaxy metadata queries; --no-deps is safe because the
    # locked collection manifests above establish the entire dependency closure.
    for item in lock["collections"]:
        name = item["name"].replace(".", "-")
        artifact = built / f"{name}-{item['version']}.tar.gz"
        run(galaxy, "collection", "install", "--offline", "--no-deps",
            "--collections-path", args.collections, artifact, env=env)
        namespace, name = item["name"].split(".")
        installed = args.collections / "ansible_collections" / namespace / name
        manifest = json.loads((installed / "MANIFEST.json").read_text())["collection_info"]
        if manifest["version"] != item["version"] or manifest["dependencies"] != item["collection_dependencies"]:
            raise SystemExit(f"Installed collection manifest mismatch: {item['name']}")
        license_file = manifest.get("license_file")
        if ((manifest.get("license") or []) != item["license_ids"]
                or not item["license_files"]
                or (license_file or None) != item["license_file"]
                or (license_file and license_file not in item["license_files"])
                or not all((installed / p).is_file() for p in item["license_files"])):
            raise SystemExit(f"Missing or mismatched collection license: {item['name']}")

run(python, "-m", "pip", "uninstall", "--yes", "--no-input", "pip", env=env)
