#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Resolve dependencies/apk.world against the Wolfi index and rewrite dependencies/apk.lock
and dependencies/apk-sources.lock.json.

Maintainer step for a reviewed lock refresh; it needs network access, Git and PyYAML
(the locked PyYAML release). It never runs during acquisition, installation or
qualification, which consume only the locks. At installation apk verifies the signed
Wolfi index against the pinned key in dependencies/wolfi-signing.rsa.pub and each locked
package against that index.

--sources-only keeps apk.lock as it is and pins only the source provenance of the
locked packages (their public wolfi-dev/os recipes and the upstream sources these pin).
--keep-locked keeps every package already in apk.lock at its locked version and digest
and resolves only packages that are new (an addition to apk.world); the source lock keeps
its pinned recipe commit when that commit still matches every package.
"""
import argparse
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wolfi_sources  # noqa: E402

REPOSITORY = "https://packages.wolfi.dev/os/x86_64"
RECIPES = "https://github.com/wolfi-dev/os"
ROOT = Path(__file__).resolve().parents[1]
WORLD = ROOT / "dependencies/apk.world"
LOCK = ROOT / "dependencies/apk.lock"
SOURCE_LOCK = ROOT / "dependencies/apk-sources.lock.json"
DEPENDENCY = re.compile(r"^([^<>=~]+)(?:(=)(.+))?$")


def fetch(url):
    with urllib.request.urlopen(url, timeout=180) as response:
        return response.read()


def version_key(version):
    return [(0, int(t)) if t.isdigit() else (1, t) for t in re.findall(r"\d+|[a-z]+", version)]


def index_records(data):
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        text = tar.extractfile("APKINDEX").read().decode("utf-8")
    for block in text.split("\n\n"):
        record = {}
        for line in block.splitlines():
            if len(line) > 2 and line[1] == ":":
                record.setdefault(line[0], line[2:])
        if "P" in record:
            yield record


def parse_index(data):
    latest = {}
    for record in index_records(data):
        key = (int(record.get("t", "0")), version_key(record["V"]))
        current = latest.get(record["P"])
        if current is None or key > current[0]:
            latest[record["P"]] = (key, record)
    return {name: record for name, (_, record) in latest.items()}


def locked_packages():
    for line in LOCK.read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            yield re.fullmatch(r"(.+)-([^-]+-r\d+)\.apk", line.split()[1]).groups()


# Byte-exact checkouts and archives on any host (a Windows core.autocrlf would rewrite
# line endings and change every recorded digest).
GIT_BYTES = ("-c", "core.autocrlf=false", "-c", "core.eol=lf")


def git(*args, cwd=None):
    return subprocess.run(["git", *GIT_BYTES, *args], cwd=cwd, check=True, capture_output=True,
                          text=True).stdout.strip()


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def recipe_checkout(checkout, origins, commit=None):
    """Sparse, blobless checkout of the recipes of the given origins at a commit (default main)."""
    git("init", "--quiet", str(checkout))
    git("sparse-checkout", "set", "--no-cone", "/LICENSE",
        *[p for o in origins for p in (f"/{o}.yaml", f"/{o}/")], cwd=checkout)
    git("fetch", "--quiet", "--depth", "1", "--filter=blob:none", RECIPES, commit or "refs/heads/main", cwd=checkout)
    git("checkout", "--quiet", "FETCH_HEAD", cwd=checkout)
    return git("rev-parse", "HEAD", cwd=checkout)


def lock_sources(index, prefer_commit=None):
    """Pin the public recipe and upstream sources of every locked package.

    prefer_commit: a recipe commit to keep when it matches every locked package
    (otherwise the current main is used)."""
    try:
        import yaml
    except ImportError:
        raise SystemExit("PyYAML is required to read the Wolfi recipes (pip install PyYAML==6.0.5)")
    records = {(r["P"], r["V"]): r for r in index_records(index)}
    origins = {}
    for name, version in locked_packages():
        record = records.get((name, version))
        if record is None:
            raise SystemExit(f"{name}-{version} is no longer in the Wolfi index; refresh apk.lock")
        entry = origins.setdefault(record["o"], {
            "origin": record["o"], "full_version": version, "build_commit": record.get("c"),
            "license": record.get("L"), "packages": []})
        if entry["full_version"] != version:
            raise SystemExit(f"Origin {record['o']} is locked at two versions")
        entry["packages"].append(name)
    def pin(checkout):
        for origin, entry in sorted(origins.items()):
            recipe_path = checkout / f"{origin}.yaml"
            if not recipe_path.is_file():
                raise ValueError(f"No public recipe for {origin} in {RECIPES}")
            recipe = yaml.safe_load(recipe_path.read_text(encoding="utf-8"))
            entry["sources"] = wolfi_sources.resolve_sources(
                recipe, origin, entry["full_version"], entry["packages"])
            files = [recipe_path] + sorted(p for p in (checkout / origin).rglob("*") if p.is_file())
            entry["recipe"] = [{"path": p.relative_to(checkout).as_posix(), "sha256": sha256(p)} for p in files]
            entry["packages"].sort()

    with tempfile.TemporaryDirectory() as temp:
        error = None
        for attempt, candidate in enumerate([prefer_commit, None] if prefer_commit else [None]):
            # A partial, sparse checkout: only the recipes of the locked origins.
            checkout = Path(temp) / f"os{attempt}"
            commit = recipe_checkout(checkout, origins, candidate)
            try:
                pin(checkout)
                break
            except ValueError as failure:
                error = failure
                print(f"Recipes at {commit} do not match the lock ({failure}); trying main", file=sys.stderr)
        else:
            raise SystemExit(str(error))
        lock = {
            "_comment": "Generated by scripts/lock-apk.py; reviewed like any other lock. "
                        "Corresponding Source of the locked Wolfi packages.",
            "recipes": {"repository": RECIPES, "commit": commit,
                        "license": {"path": "LICENSE", "sha256": sha256(checkout / "LICENSE")}},
            "origins": [origins[o] for o in sorted(origins)],
        }
    SOURCE_LOCK.write_text(json.dumps(lock, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(f"Pinned sources of {len(origins)} origins at {RECIPES}@{commit}", file=sys.stderr)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--sources-only", action="store_true",
                        help="keep apk.lock and pin only the source provenance")
    parser.add_argument("--keep-locked", action="store_true",
                        help="keep locked packages at their locked versions; resolve only new ones")
    args = parser.parse_args()
    index = fetch(REPOSITORY + "/APKINDEX.tar.gz")
    previous = json.loads(SOURCE_LOCK.read_text(encoding="utf-8"))["recipes"]["commit"] \
        if SOURCE_LOCK.is_file() else None
    if args.sources_only:
        lock_sources(index, previous)
        return
    packages = parse_index(index)
    kept = {}
    if args.keep_locked:
        records = {(r["P"], r["V"]): r for r in index_records(index)}
        digests = {line.split()[1]: line.split()[0] for line in LOCK.read_text(encoding="utf-8").splitlines()
                   if line and not line.startswith("#")}
        for name, version in locked_packages():
            if (name, version) not in records:
                raise SystemExit(f"{name}-{version} is no longer in the Wolfi index; a full refresh is needed")
            packages[name] = records[(name, version)]
            kept[f"{name}-{version}.apk"] = digests[f"{name}-{version}.apk"]
    providers = {}
    for name, record in packages.items():
        providers.setdefault(name, []).append((name, record["V"]))
        for token in record.get("p", "").split():
            provided, _, version = token.partition("=")
            providers.setdefault(provided, []).append((name, version or None))

    def choose(name, version, selected):
        candidates = [c for c in providers.get(name, []) if version is None or c[1] == version]
        if not candidates:
            raise SystemExit(f"Unresolvable dependency: {name}{'=' + version if version else ''}")
        chosen = [c for c in candidates if c[0] in selected]
        if chosen:
            return chosen[0][0]
        # With --keep-locked a locked provider is preferred to any new one.
        chosen = [c for c in candidates if f"{c[0]}-{packages[c[0]]['V']}.apk" in kept]
        if chosen:
            return chosen[0][0]
        # Versioned providers first, then provider priority, provided version and build time.
        return max(candidates, key=lambda c: (
            c[1] is not None, int(packages[c[0]].get("k", "0")),
            version_key(c[1] or ""), int(packages[c[0]].get("t", "0"))))[0]

    world = [line.strip() for line in WORLD.read_text(encoding="utf-8").splitlines()
             if line.strip() and not line.startswith("#")]
    selected, queue = set(), list(world)
    while queue:
        match = DEPENDENCY.match(queue.pop(0))
        if not match:
            raise SystemExit("Unsupported dependency constraint")
        name = choose(match.group(1), match.group(3), selected)
        if name in selected:
            continue
        selected.add(name)
        for dependency in packages[name].get("D", "").split():
            if not dependency.startswith("!"):
                queue.append(dependency)

    for name in selected:
        for dependency in packages[name].get("D", "").split():
            if dependency.startswith("!") and dependency[1:] in selected:
                raise SystemExit(f"Conflict: {name} excludes {dependency[1:]}")
    seen = {}
    for name in sorted(selected):
        for token in packages[name].get("p", "").split():
            provided = token.partition("=")[0]
            if provided.startswith(("so:", "cmd:")) and provided in seen:
                raise SystemExit(f"Duplicate provider for {provided}: {seen[provided]}, {name}")
            seen[provided] = name

    lines = [
        "# Generated by scripts/lock-apk.py from dependencies/apk.world. Do not edit by hand.",
        f"# Source: {REPOSITORY}; Wolfi signatures are verified by apk at installation.",
        "# <sha256>  <package>-<version>.apk",
    ]
    if args.keep_locked and not set(kept) <= {f"{n}-{packages[n]['V']}.apk" for n in selected}:
        raise SystemExit("--keep-locked would drop a locked package; a full refresh is needed")
    for name in sorted(selected):
        filename = f"{name}-{packages[name]['V']}.apk"
        digest = kept.get(filename) or hashlib.sha256(fetch(f"{REPOSITORY}/{filename}")).hexdigest()
        lines.append(f"{digest}  {filename}")
        print(f"{name} {packages[name]['V']}{' (kept)' if filename in kept else ''}", file=sys.stderr)
    LOCK.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    lock_sources(index, previous if args.keep_locked else None)


if __name__ == "__main__":
    main()
