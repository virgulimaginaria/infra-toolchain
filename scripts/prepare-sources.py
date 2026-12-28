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


def fetch_commits(repo, repository, commits, depth=1, attempts=3):
    """Shallow fetch of pinned commits; retried, as public Git hosts fail transiently."""
    errors = []
    for location in (repository, *MIRRORS.get(repository, ())):
        for attempt in range(1, attempts + 1):
            try:
                git("fetch", "--quiet", "--depth", str(depth), location, *commits, cwd=repo)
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
        raise SystemExit(f"Could not fetch {', '.join(commits)} of {repository}:\n  " + "\n  ".join(errors))
    for commit in commits:
        if git("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}", cwd=repo) != commit:
            raise SystemExit(f"{repository} did not serve the pinned commit {commit}")


def fetch_commit(repo, repository, commit, depth=1):
    fetch_commits(repo, repository, [commit], depth)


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
    def __init__(self, output, notices, work):
        self.output, self.notices, self.work = output, notices, work
        self.files = []

    def record(self, path, **properties):
        relative = path.relative_to(self.output).as_posix()
        self.files.append({"path": relative, "sha256": digest(path), **properties})

    def recipes(self, lock, origins):
        recipes = lock["recipes"]
        checkout = self.work / "recipes"
        git("init", "--quiet", str(checkout))
        git("sparse-checkout", "set", "--no-cone", "/LICENSE",
            *[p for o in origins for p in (f"/{o['origin']}.yaml", f"/{o['origin']}/")], cwd=checkout)
        git("fetch", "--quiet", "--depth", "1", "--filter=blob:none",
            recipes["repository"], recipes["commit"], cwd=checkout)  # verified below
        git("checkout", "--quiet", "FETCH_HEAD", cwd=checkout)
        if git("rev-parse", "HEAD", cwd=checkout) != recipes["commit"]:
            raise SystemExit("Recipe checkout is not at the pinned commit")
        expected = [recipes["license"]] + [f for o in origins for f in o["recipe"]]
        present = {p.relative_to(checkout).as_posix() for p in checkout.rglob("*")
                   if p.is_file() and ".git" not in p.relative_to(checkout).parts}
        if present != {f["path"] for f in expected}:
            raise SystemExit(f"Recipe files differ from the lock: {sorted(present ^ {f['path'] for f in expected})}")
        for entry in expected:
            source = checkout / entry["path"]
            if digest(source) != entry["sha256"]:
                raise SystemExit(f"Recipe digest mismatch: {entry['path']}")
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
        fetch_commit(repo, repository, commit)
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
            fetch_commits(repo, repository, commits[start:start + 100], depth=2)
        for index, commit in enumerate(commits, 1):
            # Numbered in the recipe's order, the order in which they are applied.
            target = self.output / "sources" / origin / "cherry-picks" / f"{index:04d}-{commit}.patch"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(git("format-patch", "-1", "--stdout", "--no-signature", commit,
                                   cwd=repo, binary=True))
            self.record(target, kind="cherry-pick", origin=origin, repository=repository, commit=commit)

    def url_source(self, origin, source):
        name = safe_name(PurePosixPath(source["url"].split("?", 1)[0]).name)
        target = self.output / "sources" / origin / name
        target.parent.mkdir(parents=True, exist_ok=True)
        download(source["url"], target)
        for algorithm in ("sha256", "sha512"):
            if algorithm in source and digest(target, algorithm) != source[algorithm]:
                raise SystemExit(f"Digest mismatch: {source['url']}")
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
    """The wheels and collection archives already verified by prepare-dependencies.sh."""
    for line in (DEPENDENCIES / "python.lock").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            expected = line.split("--hash=sha256:", 1)[1].split()[0]
            matches = [p for p in (inputs / "wheels").glob("*.whl") if digest(p) == expected]
            if len(matches) != 1:
                raise SystemExit(f"Missing verified wheel for {line.split()[0]}")
            target = acquisition.output / "python" / matches[0].name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(matches[0], target)
            acquisition.record(target, kind="wheel")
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


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--input", default=".cache/input", type=Path)
    parser.add_argument("--output", default=".cache/corresponding-source", type=Path)
    args = parser.parse_args()
    lock = json.loads((DEPENDENCIES / "apk-sources.lock.json").read_text(encoding="utf-8"))
    overrides = {k: v for k, v in json.loads((DEPENDENCIES / "license-review.json").read_text(
        encoding="utf-8")).get("notice_overrides", {}).items() if not k.startswith("_")}
    origins = locked_origins(lock)
    unknown = set(overrides) - {o["origin"] for o in origins}
    if unknown:
        raise SystemExit(f"Notice overrides for origins that are not locked: {sorted(unknown)}")
    missing = []
    notices = args.input / "notices"
    for path in (args.output, notices):
        if path.exists():
            shutil.rmtree(path)
        path.mkdir(parents=True)
    with tempfile.TemporaryDirectory(dir=args.output.parent) as temp:
        acquisition = Acquisition(args.output, notices, Path(temp))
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
        python_inputs(acquisition, args.input)
    (notices / "NOTICES.json").write_text(json.dumps({
        "recipes": lock["recipes"], "origins": entries}, indent=2) + "\n", encoding="utf-8")
    (notices / "THIRD-PARTY-NOTICES.md").write_text(third_party_markdown(lock, entries), encoding="utf-8")
    (args.output / "SOURCES.json").write_text(json.dumps({
        "recipes": lock["recipes"], "files": sorted(acquisition.files, key=lambda f: f["path"])},
        indent=2) + "\n", encoding="utf-8")
    for name in ("THIRD-PARTY-NOTICES.md", "NOTICES.json"):
        shutil.copyfile(notices / name, args.output / name)
    print(f"Corresponding Source: {len(acquisition.files)} files in {args.output}")


if __name__ == "__main__":
    main()
