# SPDX-License-Identifier: Apache-2.0
"""Hermetic tests for source provenance, the license review and the in-image notice check."""
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import wolfi_sources  # noqa: E402

COMMIT = "a" * 40


def recipe(**extra):
    base = {"package": {"name": "demo", "version": "1.2.3", "epoch": 4},
            "pipeline": [{"uses": "git-checkout", "with": {
                "repository": "https://example.invalid/demo.git", "tag": "v${{package.version}}",
                "expected-commit": COMMIT}}]}
    base.update(extra)
    return base


class SourceResolutionTests(unittest.TestCase):
    def test_git_checkout_is_pinned_by_commit(self):
        sources = wolfi_sources.resolve_sources(recipe(), "demo", "1.2.3-r4", ["demo"])
        self.assertEqual(sources, [{"type": "git", "repository": "https://example.invalid/demo.git",
                                    "commit": COMMIT, "ref": "v1.2.3", "submodules": False,
                                    "cherry_picks": []}])

    def test_fetch_expands_vars_and_transforms(self):
        sources = wolfi_sources.resolve_sources(recipe(
            vars={"base": "https://example.invalid"},
            **{"var-transforms": [{"from": "${{package.version}}", "match": r"^(\d+)\.(\d+)\.(\d+)$",
                                   "replace": "${1}${2}0${3}00", "to": "download"}]},
            pipeline=[{"uses": "fetch", "with": {"uri": "${{vars.base}}/demo-${{vars.download}}.zip",
                                                 "expected-sha256": "b" * 64}}]),
            "demo", "1.2.3-r4", ["demo"])
        self.assertEqual(sources, [{"type": "url", "url": "https://example.invalid/demo-120300.zip",
                                    "sha256": "b" * 64}])

    def test_cherry_picks_and_submodules_are_recorded(self):
        steps = [{"uses": "git-checkout", "with": {
            "repository": "https://example.invalid/demo.git", "expected-commit": COMMIT,
            "recurse-submodules": True,
            "cherry-picks": f"main/{'c' * 40}: a fix\n# a comment\n"}}]
        source = wolfi_sources.resolve_sources(recipe(pipeline=steps), "demo", "1.2.3-r4", ["demo"])[0]
        self.assertTrue(source["submodules"])
        self.assertEqual(source["cherry_picks"], [{"branch": "main", "commit": "c" * 40}])

    def test_ranged_and_unlocked_subpackages(self):
        sub_step = [{"uses": "git-checkout", "with": {"repository": "https://example.invalid/sub.git",
                                                      "expected-commit": "d" * 40}}]
        unpinned = [{"uses": "git-checkout", "with": {"repository": "https://example.invalid/x.git"}}]
        r = recipe(data=[{"name": "libs", "items": {"one": "1"}}],
                   subpackages=[{"name": "demo-${{range.key}}", "range": "libs", "pipeline": sub_step},
                                {"name": "demo-unlocked", "pipeline": unpinned}])
        sources = wolfi_sources.resolve_sources(r, "demo", "1.2.3-r4", ["demo-one"])
        self.assertEqual([s["repository"] for s in sources],
                         ["https://example.invalid/demo.git", "https://example.invalid/sub.git"])
        with self.assertRaises(ValueError):
            wolfi_sources.resolve_sources(r, "demo", "1.2.3-r4", ["demo-unlocked"])

    def test_unpinned_or_mismatched_recipes_fail(self):
        cases = [
            (recipe(pipeline=[{"uses": "git-checkout", "with": {"repository": "https://example.invalid/r"}}]),
             "1.2.3-r4", ["demo"]),
            (recipe(pipeline=[{"uses": "fetch", "with": {"uri": "https://example.invalid/r.tgz"}}]),
             "1.2.3-r4", ["demo"]),
            (recipe(), "1.2.3-r5", ["demo"]),
            (recipe(), "1.2.3-r4", ["not-built-here"]),
            (recipe(pipeline=[{"uses": "fetch", "with": {"uri": "${{vars.missing}}", "expected-sha256": "b"}}]),
             "1.2.3-r4", ["demo"]),
        ]
        for r, version, packages in cases:
            with self.subTest(version=version, packages=packages):
                with self.assertRaises(ValueError):
                    wolfi_sources.resolve_sources(r, "demo", version, packages)

    def test_notice_members(self):
        names = ["COPYING", "COPYING", "COPYING.LIB", "LICENSES/MIT.txt", "LICENSES/sub/deep.txt", "README",
                 "src/COPYING", "LICENSE-APACHE", "Makefile", "docs/"]
        self.assertEqual(wolfi_sources.notice_members(names),
                         ["COPYING", "COPYING.LIB", "LICENSE-APACHE", "LICENSES/MIT.txt"])
        tarball = ["demo-1.0/COPYING", "demo-1.0/src/a.c", "demo-1.0/LICENSE"]
        self.assertEqual(wolfi_sources.notice_members(tarball), ["demo-1.0/COPYING", "demo-1.0/LICENSE"])

    def test_license_identifiers(self):
        self.assertEqual(wolfi_sources.license_identifiers(
            "GPL-2.0-or-later AND ( Artistic-1.0-Perl OR GPL-1.0-or-later )"),
            ["Artistic-1.0-Perl", "GPL-1.0-or-later", "GPL-2.0-or-later"])
        self.assertEqual(wolfi_sources.license_identifiers("GPL-3.0-or-later WITH GCC-exception-3.1"),
                         ["GCC-exception-3.1", "GPL-3.0-or-later"])


class LockTests(unittest.TestCase):
    """The committed locks are consistent and every declared license has been reviewed."""

    def test_source_lock_describes_apk_lock(self):
        locked = set()
        for line in (ROOT / "dependencies/apk.lock").read_text().splitlines():
            if line and not line.startswith("#"):
                locked.add(re.fullmatch(r"(.+)-([^-]+-r\d+)\.apk", line.split()[1]).groups())
        lock = json.loads((ROOT / "dependencies/apk-sources.lock.json").read_text())
        self.assertEqual({(p, o["full_version"]) for o in lock["origins"] for p in o["packages"]}, locked)
        self.assertRegex(lock["recipes"]["commit"], r"^[0-9a-f]{40}$")
        for origin in lock["origins"]:
            self.assertTrue(origin["recipe"][0]["path"].endswith(f"{origin['origin']}.yaml"))
            for source in origin["sources"]:
                if source["type"] == "git":
                    self.assertRegex(source["commit"], r"^[0-9a-f]{40}$")
                    self.assertTrue(source["repository"].startswith("https://"))
                else:
                    self.assertTrue({"sha256", "sha512"} & set(source))

    def test_declared_licenses_are_reviewed(self):
        review = json.loads((ROOT / "dependencies/license-review.json").read_text())
        lock = json.loads((ROOT / "dependencies/apk-sources.lock.json").read_text())
        for origin in lock["origins"]:
            for identifier in wolfi_sources.license_identifiers(origin["license"]):
                self.assertIn(identifier, review["licenses"], origin["origin"])
        for item in json.loads((ROOT / "dependencies/collections.lock.json").read_text())["collections"]:
            for identifier in item["license_ids"]:
                self.assertIn(identifier, review["licenses"])
        for identifier, entry in review["licenses"].items():
            self.assertIn(entry["category"], review["categories"], identifier)
        for origin, repositories in review.get("notice_overrides", {}).items():
            if origin.startswith("_"):
                continue
            sources = {s.get("repository") for o in lock["origins"] if o["origin"] == origin for s in o["sources"]}
            self.assertTrue(set(repositories) <= sources, origin)


def load_prepare_sources():
    import importlib.util
    spec = importlib.util.spec_from_file_location("prepare_sources", ROOT / "scripts/prepare-sources.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FetchTests(unittest.TestCase):
    """Pinned commits are fetched from the recorded repository or a reviewed mirror."""

    def setUp(self):
        self.prepare = load_prepare_sources()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name)
        self.upstream = base / "upstream"
        self.prepare.git("init", "--quiet", str(self.upstream))
        (self.upstream / "COPYING").write_text("license\n")
        self.prepare.git("add", "COPYING", cwd=self.upstream)
        self.prepare.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit",
                         "--quiet", "-m", "c", cwd=self.upstream)
        self.commit = self.prepare.git("rev-parse", "HEAD", cwd=self.upstream)
        self.repo = base / "work"
        self.prepare.git("init", "--quiet", str(self.repo))
        self.missing = (base / "missing").as_uri()

    def test_mirror_serves_the_pinned_commit(self):
        self.prepare.MIRRORS = {self.missing: [self.upstream.as_uri()]}
        self.prepare.fetch_commits(self.repo, self.missing, [self.commit], attempts=1)
        self.assertEqual(self.prepare.git("cat-file", "-t", self.commit, cwd=self.repo), "commit")

    def test_failure_reports_every_location(self):
        self.prepare.MIRRORS = {self.missing: [self.missing + "-mirror"]}
        with self.assertRaises(SystemExit) as raised:
            self.prepare.fetch_commits(self.repo, self.missing, [self.commit], attempts=1)
        self.assertIn(self.missing + ":", str(raised.exception))
        self.assertIn(self.missing + "-mirror:", str(raised.exception))


class SourceCacheTests(unittest.TestCase):
    """A source cache serves the same verified commits and files as upstream, offline."""

    def setUp(self):
        self.prepare = load_prepare_sources()
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        git = self.prepare.git
        self.upstream = self.base / "upstream"
        git("init", "--quiet", str(self.upstream))
        git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=self.upstream)
        self.commits = []
        for number in range(3):
            (self.upstream / "file.txt").write_text(f"version {number}\n")
            git("add", "file.txt", cwd=self.upstream)
            git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "--quiet",
                "-m", f"change {number}", cwd=self.upstream)
            self.commits.append(git("rev-parse", "HEAD", cwd=self.upstream))
        self.url = self.upstream.as_uri()

    def repo(self, name):
        path = self.base / name
        self.prepare.git("init", "--quiet", str(path))
        return path

    def outputs(self, repo, commit):
        git = self.prepare.git
        return (git("archive", "--format=tar", commit, cwd=repo, binary=True),
                git("format-patch", "-1", "--stdout", "--no-signature", "--full-index", commit, cwd=repo,
                    binary=True))

    def test_bundles_reproduce_a_shallow_fetch_offline(self):
        cache_dir = self.base / "cache"
        online = self.repo("online")
        self.prepare.fetch_commits(online, self.url, self.commits[1:], depth=2,
                                   cache=self.prepare.SourceCache(write=cache_dir))
        offline = self.repo("offline")
        self.prepare.fetch_commits(offline, "https://unreachable.invalid/repo", self.commits[1:], depth=2,
                                   cache=self.prepare.SourceCache(read=cache_dir, offline=True))
        for commit in self.commits[1:]:
            self.assertEqual(self.outputs(online, commit), self.outputs(offline, commit))

    def test_offline_cache_miss_fails(self):
        with self.assertRaises(SystemExit):
            self.prepare.fetch_commits(self.repo("r"), self.url, [self.commits[0]],
                                       cache=self.prepare.SourceCache(read=self.base / "empty", offline=True))

    def test_several_caches_are_searched_in_order(self):
        first, second = self.base / "resume", self.base / "previous"
        for root, data in ((first, b"resumed"), (second, b"previous")):
            (root / "url").mkdir(parents=True)
            (root / "url/sha256-a").write_bytes(data)
        (second / "url/sha256-b").write_bytes(b"only previous")
        cache = self.prepare.SourceCache(read=[first, second], offline=True)
        self.assertEqual(cache.file("url/sha256-a").read_bytes(), b"resumed")
        self.assertEqual(cache.file("url/sha256-b").read_bytes(), b"only previous")

    def test_cached_file_missing_offline_fails(self):
        cache = self.prepare.SourceCache(read=self.base / "empty", offline=True)
        with self.assertRaises(SystemExit):
            cache.file("url/sha256-" + "0" * 64)

    def manifest(self, root, key):
        files = [{"path": p, "sha256": self.prepare.digest(root / p)} for p in self.prepare.cache_files(root)]
        (root / "MANIFEST.json").write_text(json.dumps({"cache_key": key, "files": files}))

    def test_manifest_detects_alteration_extra_files_and_other_locks(self):
        root = self.base / "verified"
        (root / "url").mkdir(parents=True)
        (root / "url/sha256-x").write_bytes(b"data")
        self.manifest(root, "k1")
        self.prepare.verify_cache(root, "k1")
        with self.assertRaises(SystemExit):
            self.prepare.verify_cache(root, "k2")
        (root / "url/extra").write_bytes(b"x")
        with self.assertRaises(SystemExit):
            self.prepare.verify_cache(root, "k1")
        (root / "url/extra").unlink()
        (root / "url/sha256-x").write_bytes(b"changed")
        with self.assertRaises(SystemExit):
            self.prepare.verify_cache(root, "k1")

    def test_cache_key_ignores_formatting_only(self):
        lock = {"recipes": {"commit": "a"}, "origins": [{"origin": "x"}]}
        same = json.loads(json.dumps(lock, indent=4).replace("\n", "\r\n"))
        self.assertEqual(self.prepare.cache_key(lock), self.prepare.cache_key(same))
        lock["origins"][0]["origin"] = "y"
        self.assertNotEqual(self.prepare.cache_key(lock), self.prepare.cache_key(same))

    def test_an_existing_cache_is_never_overwritten(self):
        target = self.base / "existing"
        target.mkdir()
        with self.assertRaises(SystemExit):
            self.prepare.write_cache({}, [], {}, target)


BUILD = "a" * 40


class NoticeCheckTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        share = self.root / "usr/share/infra-toolchain"
        notices = share / "notices"
        (notices / "demo/demo").mkdir(parents=True)
        (self.root / "usr/lib/apk/db").mkdir(parents=True)
        (self.root / "usr/lib/apk/db/installed").write_text("P:demo\nV:1.0-r0\nL:MIT\no:demo\nc:" + BUILD + "\n\n"
            "P:demo-libs\nV:1.0-r0\no:demo\nc:" + BUILD + "\n\n")
        (notices / "demo/demo/COPYING").write_bytes(b"MIT License\n")
        for name in ("wolfi-dev-os.LICENSE", "THIRD-PARTY-NOTICES.md"):
            (notices / name).write_text("notice\n")
        for name in ("LICENSE", "LICENSING.md"):
            (share / name).write_text("text\n")
        self.notices = notices
        self.write_index(["demo", "demo-libs"])

    def write_index(self, packages, sha=None, build=None):
        (self.notices / "NOTICES.json").write_text(json.dumps({"origins": [{
            "origin": "demo", "full_version": "1.0-r0", "build_commit": build or BUILD, "packages": packages,
            "notices": [{"path": "demo/demo/COPYING",
                         "sha256": sha or hashlib.sha256(b"MIT License\n").hexdigest()}]}]}))

    def check(self):
        return subprocess.run([sys.executable, ROOT / "tests/check-notices.py", self.root],
                              capture_output=True, text=True)

    def test_pass(self):
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("PASS Notices for 2 Wolfi packages", result.stdout)

    def test_package_without_notices_fails(self):
        self.write_index(["demo"])
        self.assertNotEqual(self.check().returncode, 0)

    def test_other_build_of_the_same_version_fails(self):
        self.write_index(["demo", "demo-libs"], build="b" * 40)
        self.assertNotEqual(self.check().returncode, 0)

    def test_altered_notice_fails(self):
        self.write_index(["demo", "demo-libs"], sha="0" * 64)
        self.assertNotEqual(self.check().returncode, 0)

    def test_missing_licensing_document_fails(self):
        (self.root / "usr/share/infra-toolchain/LICENSING.md").unlink()
        self.assertNotEqual(self.check().returncode, 0)


if __name__ == "__main__":
    unittest.main()
