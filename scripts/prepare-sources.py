#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Acquire and verify the Corresponding Source of the image; extract license notices.

Acquisition step (network: GitHub and the upstream Git hosts and URLs pinned in
dependencies/apk-sources.lock.json). Run after scripts/prepare-dependencies.sh, whose
verified wheels and collection archives it reuses. Writes:

  .cache/corresponding-source/   recipes, upstream sources, cherry-picked commits,
                                 submodules, wheels and collection archives, with
                                 SOURCES.json (SHA-256 of every file)
  .cache/input/notices/          license and notice files of every locked Wolfi
                                 origin, NOTICES.json and THIRD-PARTY-NOTICES.md
                                 (copied into the image)

Every Git source is fetched by its pinned commit, so its content is authenticated by
the commit hash; URLs are verified against their pinned digests; recipe files against
their pinned SHA-256. Any mismatch, missing file or origin without notices fails.

Source cache (see LICENSING.md): --cache DIR reads verified artifacts from a source
cache before the network (Git bundles, verified by commit like any fetch; URL files and
recipes, verified by their pinned digests), so the cache needs no trust. --write-cache
DIR builds a complete cache for the current lock: it acquires everything, then repeats
the acquisition offline from the new cache and requires identical results.
"""
import argparse
import gzip
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parent))
import wolfi_sources  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
DEPENDENCIES = ROOT / "dependencies"
SUBMODULE_DEPTH = 3


# Byte-exact checkouts and archives on any host (a Windows core.autocrlf would rewrite
# line endings and change every recorded digest).
GIT_BYTES = ("-c", "core.autocrlf=false", "-c", "core.eol=lf")


def git(*args, cwd=None, binary=False):
    result = subprocess.run(["git", *GIT_BYTES, *args], cwd=cwd, check=True, capture_output=True)
    return result.stdout if binary else result.stdout.decode("utf-8").strip()


# Reviewed alternative locations of the same upstream repository. A source is pinned by
# its commit, so any location that serves that commit yields identical content (checked
# below); a mirror only changes where it is fetched from, never what is shipped.
MIRRORS = {
    # Served by the Alpine project from git.alpinelinux.org as well; the GitLab host has
    # refused hosted CI runners.
    "https://gitlab.alpinelinux.org/alpine/ca-certificates": ["https://git.alpinelinux.org/ca-certificates"],
}


def cache_key(lock):
    """Identity of a source cache: SHA-256 of the canonical JSON of the source lock
    (independent of formatting and line endings)."""
    canonical = json.dumps(lock, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class SourceCache:
    """Read side (`read`, optionally `offline`) and write side (`write`) of a source cache.

    Layout: git/<commit>.bundle with git/<commit>.shallow (the shallow boundary the
    bundle was made with), url/<algorithm>-<digest>, recipes/<path>, MANIFEST.json.
    """

    def __init__(self, read=None, write=None, offline=False):
        # `read`: one cache directory or several, searched in order.
        self.reads = [] if read is None else [Path(r) for r in (read if isinstance(read, (list, tuple)) else [read])]
        self.write, self.offline = write, offline

    def find(self, relative):
        return next((root / relative for root in self.reads if (root / relative).is_file()), None)

    def restore(self, repo, commit):
        bundle = self.find(f"git/{commit}.bundle")
        if not bundle or not (bundle.parent / f"{commit}.shallow").is_file():
            return False
        # unbundle indexes the pack (every object is hashed); the commit is verified by
        # fetch_commits like a fetched one. The shallow boundary makes the history, and
        # so format-patch, identical to a shallow fetch.
        git("bundle", "unbundle", str(bundle.resolve()), cwd=repo)
        boundary = (bundle.parent / f"{commit}.shallow").read_text(encoding="ascii").split()
        shallow = Path(repo) / git("rev-parse", "--git-path", "shallow", cwd=repo)
        known = shallow.read_text(encoding="ascii").split() if shallow.is_file() else []
        shallow.write_text("".join(f"{c}\n" for c in sorted(set(known) | set(boundary))), encoding="ascii")
        return True

    def store(self, repo, commit):
        if not self.write:
            return
        target = self.write / "git" / f"{commit}.bundle"
        if target.is_file():
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        git("update-ref", f"refs/pinned/{commit}", commit, cwd=repo)
        git("bundle", "create", "--quiet", str(target.resolve()), f"refs/pinned/{commit}", cwd=repo)
        shallow = Path(repo) / git("rev-parse", "--git-path", "shallow", cwd=repo)
        boundary = set(shallow.read_text(encoding="ascii").split()) if shallow.is_file() else set()
        reachable = set(git("rev-list", commit, cwd=repo).split())
        (self.write / "git" / f"{commit}.shallow").write_text(
            "".join(f"{c}\n" for c in sorted(boundary & reachable)), encoding="ascii")

    def file(self, relative):
        """A cached file, or None; offline, a missing file is an error."""
        path = self.find(relative)
        if path:
            return path
        if self.offline:
            raise SystemExit(f"Not in the source cache: {relative}")
        return None

    def keep(self, relative, source):
        if self.write:
            target = self.write / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)


def cache_files(root):
    return sorted(p.relative_to(root).as_posix() for p in root.rglob("*")
                  if p.is_file() and p.name != "MANIFEST.json")


def verify_cache(root, key=None):
    """The cache is intact (MANIFEST.json) and, given a key, made for that lock."""
    manifest = json.loads((root / "MANIFEST.json").read_text(encoding="utf-8"))
    if key is not None and manifest["cache_key"] != key:
        raise SystemExit(f"Source cache is for lock {manifest['cache_key']}, not {key}")
    listed = {f["path"]: f["sha256"] for f in manifest["files"]}
    if set(listed) != set(cache_files(root)):
        raise SystemExit("Source cache files differ from its MANIFEST.json")
    for path, sha in listed.items():
        if digest(root / path) != sha:
            raise SystemExit(f"Source cache file altered: {path}")
    return manifest


def fetch_commits(repo, repository, commits, depth=1, attempts=3, cache=None):
    """Shallow fetch of pinned commits; retried, as public Git hosts fail transiently."""
    pending = [c for c in commits if not (cache and cache.restore(repo, c))]
    if pending and cache and cache.offline:
        raise SystemExit(f"Not in the source cache: {', '.join(pending)} of {repository}")
    errors = []
    for location in (repository, *MIRRORS.get(repository, ())) if pending else ():
        for attempt in range(1, attempts + 1):
            try:
                git("fetch", "--quiet", "--depth", str(depth), location, *pending, cwd=repo)
                break
            except subprocess.CalledProcessError as error:
                if attempt == attempts:
                    detail = error.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
                    errors.append(f"{location}: {' | '.join(detail) or f'exit {error.returncode}'}")
                else:
                    time.sleep(10 * attempt)
        else:
            continue
        if location != repository:
            print(f"Fetched {repository} commits from the mirror {location}")
        break
    else:
        if pending:
            raise SystemExit(f"Could not fetch {', '.join(pending)} of {repository}:\n  " + "\n  ".join(errors))
    for commit in commits:
        if git("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}", cwd=repo) != commit:
            raise SystemExit(f"{repository} did not serve the pinned commit {commit}")
    for commit in commits:
        if cache:
            cache.store(repo, commit)


def fetch_commit(repo, repository, commit, depth=1, cache=None):
    fetch_commits(repo, repository, [commit], depth, cache=cache)


def digest(path, algorithm="sha256"):
    h = hashlib.new(algorithm)
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(url, path):
    subprocess.run(["curl", "--fail", "--silent", "--show-error", "--location",
                    "--proto", "=https", "--proto-redir", "=https",
                    "--retry", "3", "--max-time", "600", "--output", str(path), url], check=True)


def safe_name(text):
    return re.sub(r"[^A-Za-z0-9._+-]+", "_", text).strip("_") or "source"


def locked_origins(source_lock):
    """The source lock must describe exactly the packages of apk.lock."""
    locked = set()
    for line in (DEPENDENCIES / "apk.lock").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            locked.add(re.fullmatch(r"(.+)-([^-]+-r\d+)\.apk", line.split()[1]).groups())
    described = {(p, o["full_version"]) for o in source_lock["origins"] for p in o["packages"]}
    if described != locked:
        raise SystemExit("apk-sources.lock.json does not match apk.lock; run scripts/lock-apk.py --sources-only")
    return source_lock["origins"]


def gzip_file(source, target):
    """Deterministic gzip: no name, no timestamp."""
    with open(source, "rb") as raw, open(target, "wb") as out:
        with gzip.GzipFile(filename="", mode="wb", fileobj=out, mtime=0) as compressed:
            shutil.copyfileobj(raw, compressed, 1 << 20)


class Acquisition:
    def __init__(self, output, notices, work, cache=None):
        self.output, self.notices, self.work = output, notices, work
        self.cache = cache or SourceCache()
        self.files = []

    def record(self, path, **properties):
        relative = path.relative_to(self.output).as_posix()
        self.files.append({"path": relative, "sha256": digest(path), **properties})

    def recipes(self, lock, origins):
        recipes = lock["recipes"]
        checkout = self.work / "recipes"
        expected = [recipes["license"]] + [f for o in origins for f in o["recipe"]]
        cached = [self.cache.file(f"recipes/{f['path']}") for f in expected]
        if all(cached):
            # Verified below against the pinned digests, like a checkout.
            for entry, path in zip(expected, cached):
                (checkout / entry["path"]).parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(path, checkout / entry["path"])
        else:
            git("init", "--quiet", str(checkout))
            git("sparse-checkout", "set", "--no-cone", "/LICENSE",
                *[p for o in origins for p in (f"/{o['origin']}.yaml", f"/{o['origin']}/")], cwd=checkout)
            git("fetch", "--quiet", "--depth", "1", "--filter=blob:none",
                recipes["repository"], recipes["commit"], cwd=checkout)  # verified below
            git("checkout", "--quiet", "FETCH_HEAD", cwd=checkout)
            if git("rev-parse", "HEAD", cwd=checkout) != recipes["commit"]:
                raise SystemExit("Recipe checkout is not at the pinned commit")
        present = {p.relative_to(checkout).as_posix() for p in checkout.rglob("*")
                   if p.is_file() and ".git" not in p.relative_to(checkout).parts}
        if present != {f["path"] for f in expected}:
            raise SystemExit(f"Recipe files differ from the lock: {sorted(present ^ {f['path'] for f in expected})}")
        for entry in expected:
            source = checkout / entry["path"]
            if digest(source) != entry["sha256"]:
                raise SystemExit(f"Recipe digest mismatch: {entry['path']}")
            self.cache.keep(f"recipes/{entry['path']}", source)
            target = self.output / "wolfi-recipes" / entry["path"]
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
            self.record(target, kind="recipe", repository=recipes["repository"], commit=recipes["commit"])
        license_copy = self.notices / "wolfi-dev-os.LICENSE"
        shutil.copyfile(checkout / "LICENSE", license_copy)
        return checkout

    def git_source(self, origin, repository, commit, label, depth=0, submodules=False, overrides=()):
        """Archive one commit and return its notice files. Submodules, recursively, only
        when the recipe checks them out (recurse-submodules): then they are source too."""
        repo = self.work / "git" / safe_name(f"{origin}-{label}-{commit[:12]}")
        git("init", "--quiet", str(repo))
        fetch_commit(repo, repository, commit, cache=self.cache)
        name = safe_name(f"{label}-{commit[:12]}")
        tar_path = self.work / f"{name}.tar"
        git("-c", "core.autocrlf=false", "archive", "--format=tar", f"--prefix={name}/",
            "--output", str(tar_path), commit, cwd=repo)
        target = self.output / "sources" / origin / f"{name}.tar.gz"
        target.parent.mkdir(parents=True, exist_ok=True)
        gzip_file(tar_path, target)
        tar_path.unlink()
        self.record(target, kind="git", origin=origin, repository=repository, commit=commit)
        notices = []
        entries = [line.split("\t", 1) for line in git("ls-tree", commit, cwd=repo).splitlines()]
        top = [name for _, name in entries]
        directories = [name for meta, name in entries
                       if meta.split()[1] == "tree" and wolfi_sources.NOTICE_DIRECTORY.match(name)]
        names = top + (git("ls-tree", "-r", "--name-only", commit, "--", *directories, cwd=repo).splitlines()
                       if directories else [])
        for member in wolfi_sources.notice_members(names):
            kind = git("cat-file", "-t", f"{commit}:{member}", cwd=repo)
            if kind != "blob":
                continue
            notices.append((f"{label}/{member}", git("show", f"{commit}:{member}", cwd=repo, binary=True)))
        # Reviewed notice locations for projects that keep notices in file headers.
        for override in overrides:
            data = git("show", f"{commit}:{override['path']}", cwd=repo, binary=True)
            notices.append((f"{label}/{override['path']}", wolfi_sources.head(data, override.get("lines"))))
        for path, sub_commit, url in (self.submodules(repo, commit, repository) if submodules else []):
            if depth >= SUBMODULE_DEPTH:
                raise SystemExit(f"Submodules nested too deeply in {repository}")
            notices += self.git_source(origin, url, sub_commit, f"{label}/{path}", depth + 1, submodules=True)
        return notices

    @staticmethod
    def submodules(repo, commit, repository):
        tree = git("ls-tree", "-r", commit, cwd=repo).splitlines()
        links = {line.split("\t", 1)[1]: line.split()[2] for line in tree if line.startswith("160000 ")}
        if not links:
            return []
        config = git("config", "--blob", f"{commit}:.gitmodules", "--get-regexp",
                     r"^submodule\..*\.(path|url)$", cwd=repo).splitlines()
        paths, urls = {}, {}
        for line in config:
            key, value = line.split(" ", 1)
            name, field = key[len("submodule."):].rsplit(".", 1)
            (paths if field == "path" else urls)[name] = value
        result = []
        for name, path in sorted(paths.items()):
            if path not in links:
                continue
            url = urls[name]
            if url.startswith(("../", "./")):
                base = repository.rstrip("/")
                for part in url.split("/"):
                    base = base.rsplit("/", 1)[0] if part == ".." else base if part in (".", "") else f"{base}/{part}"
                url = base
            if not url.startswith("https://"):
                raise SystemExit(f"Submodule {path} of {repository} is not an HTTPS URL")
            result.append((path, links[path], url))
        if set(links) - {p for p, _, _ in result}:
            raise SystemExit(f"Submodules without configuration in {repository}")
        return result

    def cherry_picks(self, origin, repository, commits):
        """Each cherry-picked commit as a patch (git format-patch), fetched in batches."""
        repo = self.work / "git" / safe_name(f"{origin}-picks-{repository.rsplit('/', 1)[-1]}")
        git("init", "--quiet", str(repo))
        for start in range(0, len(commits), 100):
            fetch_commits(repo, repository, commits[start:start + 100], depth=2, cache=self.cache)
        for index, commit in enumerate(commits, 1):
            # Numbered in the recipe's order, the order in which they are applied.
            target = self.output / "sources" / origin / "cherry-picks" / f"{index:04d}-{commit}.patch"
            target.parent.mkdir(parents=True, exist_ok=True)
            # --full-index: abbreviated object names depend on the repository size.
            target.write_bytes(git("format-patch", "-1", "--stdout", "--no-signature", "--full-index",
                                   commit, cwd=repo, binary=True))
            self.record(target, kind="cherry-pick", origin=origin, repository=repository, commit=commit)

    def url_source(self, origin, source):
        name = safe_name(PurePosixPath(source["url"].split("?", 1)[0]).name)
        target = self.output / "sources" / origin / name
        target.parent.mkdir(parents=True, exist_ok=True)
        pinned = "sha256" if "sha256" in source else "sha512"
        cached = self.cache.file(f"url/{pinned}-{source[pinned]}")
        if cached:
            shutil.copyfile(cached, target)
        else:
            download(source["url"], target)
        for algorithm in ("sha256", "sha512"):
            if algorithm in source and digest(target, algorithm) != source[algorithm]:
                raise SystemExit(f"Digest mismatch: {source['url']}")
        self.cache.keep(f"url/{pinned}-{source[pinned]}", target)
        self.record(target, kind="url", origin=origin, url=source["url"])
        label = re.sub(r"(\.tar)?\.(gz|bz2|xz|zst|tgz|zip)$", "", name)
        return [(f"{label}/{member}", data) for member, data in archive_notices(target)]

    def write_notices(self, origin, files):
        written = []
        for relative, data in files:
            target = self.notices / origin / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            written.append({"path": target.relative_to(self.notices).as_posix(),
                            "sha256": hashlib.sha256(data).hexdigest()})
        return written


def archive_notices(path):
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            return [(m.split("/", 1)[-1], archive.read(m)) for m in wolfi_sources.notice_members(names)]
    with tarfile.open(path) as archive:
        members = {m.name: m for m in archive.getmembers() if m.isfile()}
        return [(m.split("/", 1)[-1] if "/" in m else m, archive.extractfile(members[m]).read())
                for m in wolfi_sources.notice_members(list(members))]


def python_inputs(acquisition, inputs):
    """The wheels, notice sdists and collection archives already verified by
    prepare-dependencies.sh. One source image serves the CI image and the AWX Execution
    Environment variant, which share the root filesystem: it carries the wheels of both."""
    lines = []
    for lock in (DEPENDENCIES / "python.lock", DEPENDENCIES / "awx-ee" / "python.lock"):
        lines += lock.read_text(encoding="utf-8").splitlines()
    for line in lines:
        if line and not line.startswith("#"):
            expected = line.split("--hash=sha256:", 1)[1].split()[0]
            matches = [p for p in (inputs / "wheels").glob("*.whl") if digest(p) == expected]
            if len(matches) != 1:
                raise SystemExit(f"Missing verified wheel for {line.split()[0]}")
            target = acquisition.output / "python" / matches[0].name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(matches[0], target)
            acquisition.record(target, kind="wheel")
    notices = json.loads((DEPENDENCIES / "awx-ee" / "python-notices.json").read_text(encoding="utf-8"))
    for item in notices["packages"]:
        source = inputs / "python-sdists" / item["sdist"]
        if not source.is_file() or digest(source) != item["sha256"]:
            raise SystemExit(f"Missing verified source distribution {item['sdist']}")
        target = acquisition.output / "python" / source.name
        shutil.copyfile(source, target)
        acquisition.record(target, kind="sdist", url=item["url"])
    for item in json.loads((DEPENDENCIES / "collections.lock.json").read_text())["collections"]:
        source = inputs / "sources" / f"{item['name']}.tar.gz"
        if digest(source) != item["sha256"]:
            raise SystemExit(f"Missing verified collection source for {item['name']}")
        target = acquisition.output / "collections" / source.name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)
        acquisition.record(target, kind="collection", repository=item["repository"], commit=item["commit"])


def third_party_markdown(lock, entries):
    lines = [
        "# Third-party notices",
        "",
        "This image is an aggregate of independent works. The infra-toolchain scripts and",
        "documentation are Apache-2.0. Every other component keeps its own license.",
        "",
        "- Python packages: license files in each `*.dist-info` directory under",
        "  `/opt/toolchain/lib/python3.13/site-packages`.",
        "- Ansible collections: license files listed in `dependencies/collections.lock.json`,",
        "  inside each collection under `/opt/ansible/collections`.",
        "- Wolfi packages: the notices below, extracted from the pinned upstream sources.",
        "",
        "Corresponding Source of every component is published with each release, next to",
        "the image, as the OCI image `<image>:<version>-source`. See LICENSING.md in",
        "https://github.com/virgulimaginaria/infra-toolchain.",
        "",
        f"Wolfi build recipes: {lock['recipes']['repository']} at commit `{lock['recipes']['commit']}`",
        "(Apache-2.0, `wolfi-dev-os.LICENSE`).",
        "",
        "| Origin | Version | Packages | License | Upstream source | Notices |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for entry in entries:
        sources = "<br>".join(
            f"{s['repository']}@{s['commit'][:12]}" if s["type"] == "git" else s["url"]
            for s in entry["sources"]) or "recipe only"
        lines.append(f"| {entry['origin']} | {entry['full_version']} | {', '.join(entry['packages'])} | "
                     f"{entry['license']} | {sources} | `{entry['origin']}/` ({len(entry['notices'])} files) |")
    return "\n".join(lines) + "\n"


def acquire(lock, origins, overrides, output, notices, cache, inputs=None):
    """Acquire and verify every source and notice; return the SOURCES.json document.
    `inputs`: the verified Python inputs to include (None: Wolfi sources only)."""
    missing = []
    for path in (output, notices):
        if path.exists():
            shutil.rmtree(path)
        path.mkdir(parents=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as temp:
        # Absolute: Git runs in other directories (Python < 3.12 returns a relative temp).
        acquisition = Acquisition(output, notices, Path(temp).resolve(), cache)
        checkout = acquisition.recipes(lock, origins)
        entries = []
        for origin in origins:
            name = origin["origin"]
            files = []
            for source in origin["sources"]:
                if source["type"] == "git":
                    label = safe_name(source["repository"].rstrip("/").rsplit("/", 1)[-1].removesuffix(".git"))
                    files += acquisition.git_source(name, source["repository"], source["commit"], label,
                                                    submodules=source["submodules"],
                                                    overrides=overrides.get(name, {}).get(source["repository"], []))
                    if source["cherry_picks"]:
                        acquisition.cherry_picks(name, source["repository"],
                                                 [p["commit"] for p in source["cherry_picks"]])
                else:
                    files += acquisition.url_source(name, source)
            if not origin["sources"]:
                # Packaged from the recipe alone: the recipe carries the content and its license.
                files.append((f"wolfi-recipe/{name}.yaml", (checkout / f"{name}.yaml").read_bytes()))
            if not files:
                missing.append(name)
                continue
            entries.append({**{k: origin[k] for k in ("origin", "full_version", "build_commit", "packages", "license",
                                                  "sources")},
                            "notices": acquisition.write_notices(name, files)})
            print(f"Verified sources and notices of {name} {origin['full_version']}")
        if missing:
            raise SystemExit("No license or notice file found for: " + ", ".join(missing)
                             + ". Review their sources and add notice_overrides to dependencies/license-review.json")
        if inputs is not None:
            python_inputs(acquisition, inputs)
    (notices / "NOTICES.json").write_text(json.dumps({
        "recipes": lock["recipes"], "origins": entries}, indent=2) + "\n", encoding="utf-8")
    (notices / "THIRD-PARTY-NOTICES.md").write_text(third_party_markdown(lock, entries), encoding="utf-8")
    sources = {"recipes": lock["recipes"], "files": sorted(acquisition.files, key=lambda f: f["path"])}
    (output / "SOURCES.json").write_text(json.dumps(sources, indent=2) + "\n", encoding="utf-8")
    for name in ("THIRD-PARTY-NOTICES.md", "NOTICES.json"):
        shutil.copyfile(notices / name, output / name)
    print(f"Corresponding Source: {len(acquisition.files)} files in {output}")
    return sources


def write_cache(lock, origins, overrides, target, previous=None):
    """Build a complete source cache in `target`: acquire (from `previous` and upstream),
    then acquire again offline from the new cache alone and require identical results.
    The cache appears at `target` only after that check."""
    if target.exists():
        raise SystemExit(f"{target} exists; a cache is never overwritten")
    partial = target.with_name(target.name + ".partial")
    resume = target.with_name(target.name + ".resume")
    if partial.exists():
        # Resume an interrupted or failed build: what it already acquired is read like
        # any cache (verified as it is used) and only the rest is fetched.
        if resume.exists():
            shutil.rmtree(resume)
        partial.rename(resume)
    partial.mkdir(parents=True)
    reads = [r for r in (resume if resume.exists() else None, previous) if r]
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        temp = Path(temp)
        first = acquire(lock, origins, overrides, temp / "online", temp / "online-notices",
                        SourceCache(read=reads, write=partial))
        second = acquire(lock, origins, overrides, temp / "offline", temp / "offline-notices",
                         SourceCache(read=partial, offline=True))
        online = {f["path"]: f for f in first["files"]}
        offline = {f["path"]: f for f in second["files"]}
        differing = sorted(p for p in online.keys() | offline.keys() if online.get(p) != offline.get(p))
        if differing or (temp / "online-notices/NOTICES.json").read_bytes() != \
                (temp / "offline-notices/NOTICES.json").read_bytes():
            raise SystemExit("Acquisition from the new cache differs from the upstream acquisition: "
                             + (", ".join(differing[:20]) or "NOTICES.json"))
    (partial / "MANIFEST.json").write_text(json.dumps({
        "cache_key": cache_key(lock), "recipes": lock["recipes"],
        "files": [{"path": p, "sha256": digest(partial / p)} for p in cache_files(partial)]},
        indent=2) + "\n", encoding="utf-8")
    verify_cache(partial, cache_key(lock))
    partial.rename(target)
    if resume.exists():
        shutil.rmtree(resume)
    print(f"Source cache {cache_key(lock)}: complete and verified offline in {target}")


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", default=".cache/input", type=Path)
    parser.add_argument("--output", default=".cache/corresponding-source", type=Path)
    parser.add_argument("--cache", type=Path, help="source cache to read before the network")
    parser.add_argument("--write-cache", type=Path, help="build a complete source cache here (only)")
    parser.add_argument("--print-cache-key", nargs="?", const=DEPENDENCIES / "apk-sources.lock.json",
                        type=Path, metavar="LOCK", help="print the cache key of a source lock (- for stdin)")
    args = parser.parse_args()
    if args.print_cache_key:
        text = sys.stdin.read() if str(args.print_cache_key) == "-" else args.print_cache_key.read_text(encoding="utf-8")
        print(cache_key(json.loads(text)))
        return
    lock = json.loads((DEPENDENCIES / "apk-sources.lock.json").read_text(encoding="utf-8"))
    overrides = {k: v for k, v in json.loads((DEPENDENCIES / "license-review.json").read_text(
        encoding="utf-8")).get("notice_overrides", {}).items() if not k.startswith("_")}
    origins = locked_origins(lock)
    unknown = set(overrides) - {o["origin"] for o in origins}
    if unknown:
        raise SystemExit(f"Notice overrides for origins that are not locked: {sorted(unknown)}")
    if args.write_cache:
        # An earlier cache (another lock) only saves downloads; it is verified, not trusted.
        if args.cache:
            verify_cache(args.cache)
        write_cache(lock, origins, overrides, args.write_cache, args.cache)
        return
    cache = None
    if args.cache:
        verify_cache(args.cache, cache_key(lock))
        cache = SourceCache(read=args.cache)
        print(f"Using source cache {cache_key(lock)}; upstream only for anything it lacks")
    acquire(lock, origins, overrides, args.output, args.input / "notices", cache, args.input)


if __name__ == "__main__":
    main()
