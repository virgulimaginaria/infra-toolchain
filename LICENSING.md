# Licensing and redistribution

This document records how infra-toolchain meets the license obligations of the
software it redistributes in its OCI image, and the procedure that keeps it so.
It is an engineering review, not legal advice.

## Own code

The scripts, tests, workflow and documentation of this repository are
Apache-2.0 (`LICENSE`, `SPDX-License-Identifier` headers). They are independent
works: no third-party code is copied into them, and the smoke playbook uses
Ansible as a tool. The image is an aggregate of independent works; each
component keeps its own license, and the aggregate does not change those
licenses or this project's.

## What the image redistributes

| Component | Where its license and notices are | How its source is provided |
| --- | --- | --- |
| Wolfi packages (`dependencies/apk.lock`): glibc, bash, busybox, Git, OpenSSH, CPython and their libraries | `/usr/share/infra-toolchain/notices/` (`THIRD-PARTY-NOTICES.md`, one directory per origin) | Corresponding Source image |
| Python packages (`dependencies/python.lock`) | each `*.dist-info` directory under `/opt/toolchain/lib/python3.13/site-packages` | the wheels in the Corresponding Source image; pure-Python packages (ansible-core) are their own source in the image |
| AWX Execution Environment only: Python packages added by `dependencies/awx-ee/python.lock` (ansible-runner Apache-2.0, pexpect and ptyprocess ISC, python-daemon Apache-2.0 with GPL-3.0-or-later packaging files, lockfile MIT) | each `*.dist-info` directory; for lockfile, whose wheel has no license file, `/usr/share/infra-toolchain/python-notices/lockfile-0.12.2/LICENSE` from the pinned sdist of the same release (`dependencies/awx-ee/python-notices.json`) | the wheels, and that sdist, in the same Corresponding Source image |
| Ansible collections (`dependencies/collections.lock.json`) | the license files listed in the lock, inside each collection | installed as source; the pinned source archives are in the Corresponding Source image |

Wolfi packages ship no license files at all, and Wolfi publishes no source
packages. Both are supplied by this project, as described below.

## Review of the scanner findings

Trivy reports every license it identifies in the image (`--scanners license
--license-full`). The 2026-12-27 qualification run (revision 05fe884) reported
286 findings: 193 classified HIGH "restricted" (GPL and LGPL), 2 MEDIUM
"reciprocal" (MPL-2.0), 77 LOW "notice" or "unencumbered" and 14 UNKNOWN.
Trivy's severity is a policy hint; the review is in
`dependencies/license-review.json`, which records the category and the
obligations of every identifier.

The 14 UNKNOWN findings are licenses Trivy does not classify. All were reviewed:

| Identifier | Packages | Review |
| --- | --- | --- |
| `GPL-3.0-or-later WITH GCC-exception-3.1` | libgcc, libstdc++ | GPL with the GCC Runtime Library Exception: programs using the runtime keep their license; the libraries themselves are redistributed with license text and source |
| `PSF-2.0` | python-3.13, python-3.13-base | PSF License Agreement: permissive, retain the notice |
| `OLDAP-2.8` | libldap-2.7, lmdb | OpenLDAP Public License: BSD-style, retain the notice |
| `bzip-2-1.0.6` | libbz2-1 | bzip2 license (Trivy's spelling of `bzip2-1.0.6`): BSD-style, retain the notice |
| `LicenseRef-scancode-ietf` | PQC-RFC-10024 | IETF RFC text: unmodified redistribution allowed with its notice |
| `NIST-PD` | PQC-MLDSA, PQC-MLKEM, PQC-SLHDSA | NIST standard documents: public domain |
| `blessing` | sqlite-libs | SQLite blessing: public domain |
| `CC-PDDC` | libuuid | public domain dedication |
| `libselinux-1.0` | libselinux | public domain dedication by its authors |

The 164 loose-file `GPL-3.0` findings are GPL headers inside the Ansible
collections, which declare GPL-3.0-or-later. `BSD-4-Clause-UC` (libuuid) has an
advertising clause; this project does not advertise features of that software.

Once the image ships the license notices, the full-license scan also reads those
files. The 2026-12-28 run (revision 672a944) reported 11 such findings under
identifiers not yet reviewed, each the license text of an origin already
reviewed above: `GPL-2.0` (the busybox GPL version 2 text; busybox is
GPL-2.0-only), `OpenLDAP` (lmdb, openldap; reviewed as `OLDAP-2.8`), `bzip2`
(reviewed as `bzip2-1.0.6`), `Zlib` and `cURL` (permissive with notice),
`BSD-2-Clause-NetBSD` and `Rijndael-3.0` (sections of the OpenSSH LICENCE; the
rijndael code is public domain), and `BeOpen`, `CNRI-Python-GPL-Compatible`
and `BSD-0-Clause` (the Python license history and the zero-clause license of
its documentation examples). They are recorded in `license-review.json`.

## Obligations and how they are met

**License texts and copyright notices** (all licenses, GPL-2.0 §1, GPL-3.0 §4–5,
LGPL, MPL-2.0 §3.2, the BSD/MIT/ISC family). For every Wolfi origin,
`scripts/prepare-sources.py` extracts the license and notice files (`COPYING*`,
`LICENSE*`, `NOTICE*`, `COPYRIGHT*`, `AUTHORS*`, `LICENSES/`) from its pinned
upstream source. Projects that keep their notices only in file headers have
reviewed locations in `notice_overrides` (`dependencies/license-review.json`).
An origin without notices fails acquisition. Inside the image,
`tests/check-notices.py` verifies that every installed package has its notices
with the recorded SHA-256. Python packages and collections already carry theirs,
and the smoke test checks them. A locked wheel that ships no license file (only
lockfile, in the AWX Execution Environment) gets the license file of the sdist
of the same release, pinned by SHA-256 in `dependencies/awx-ee/python-notices.json`.
That is a reviewed entry like a `notice_overrides` location, and
`tests/awx-ee-smoke.sh` checks it.

**Corresponding Source** (GPL-2.0 §3, GPL-3.0 §6, LGPL-2.1 §4/§6, LGPL-3.0 §4,
MPL-2.0 §3.2). Each release publishes, in the same registry as the image, the
OCI image `ghcr.io/virgulimaginaria/infra-toolchain:<version>-source`. It is
pushed first, so the binary image is never available without it. Offering the
source from the same place as the binary is how GPL-2.0 §3 and GPL-3.0 §6(d)
allow source to be distributed with network distribution, and it needs no
written offer. Under `/source/` it contains:

- `wolfi-recipes/`: the public Wolfi build recipes (melange YAML, patches and
  every file beside them) at the pinned wolfi-dev/os commit;
- `sources/<origin>/`: the upstream source each recipe builds from, as a
  tarball of the pinned Git commit (with the submodules the recipe checks out
  and the commits it cherry-picks, as patches) or the pinned release archive;
- `python/` and `collections/`: the locked wheels and collection source
  archives;
- this project's own source at the released revision;
- `SOURCES.json` (SHA-256 of every file), `NOTICES.json` and
  `THIRD-PARTY-NOTICES.md`.

Keep the source image for as long as its binary image is offered (release tags
are never deleted or overwritten). Retain both for at least three years after
the last distribution of a version.

**LGPL relinking** (LGPL-2.1 §6, LGPL-3.0 §4). The LGPL libraries (glibc,
libxcrypt, libidn2, libunistring, keyutils, libcom_err, libsepol) are shared
libraries, dynamically linked, and can be replaced in a derived image.

**GPL-3.0 Installation Information** (§6). It applies only to User Products
(consumer devices), which an OCI image for CI use is not.

## Source provenance and its limits

Wolfi records the commit of its build (`c:` in the index), but those commits are
not in the public wolfi-dev/os repository. `scripts/lock-apk.py` therefore pins,
for each locked origin, the public recipe whose version and epoch equal the
locked package (`dependencies/apk-sources.lock.json`). It fails if no such
recipe exists. The recipe pins its upstream sources by commit or digest, so the
source is fully determined. This project does not rebuild Wolfi packages, so
byte-for-byte correspondence with Wolfi's binaries is not independently
verified. That residual risk is accepted and recorded here.

## Procedure

1. **Lock refresh** (maintainer, network, Git and PyYAML):
   `python3 scripts/lock-apk.py` rewrites `apk.lock` and
   `apk-sources.lock.json`. `--sources-only` re-pins only the source provenance
   of the current `apk.lock`. Review both diffs like any other lock change.
2. **Qualification** (`scripts/qualify-image.sh`). It acquires the
   dependencies, then the Corresponding Source and notices
   (`scripts/prepare-sources.py`, which fails on any digest, commit or file-set
   mismatch and on any origin without notices). When an upstream host refuses
   the build host, `MIRRORS` in that script lists reviewed alternative
   locations of the same repository; the pinned commit is still verified, so a
   mirror changes only where the source is fetched from. It first reads the
   published source cache of the current lock, if there is one (see "Source
   cache"). It then builds the image, runs
   the smoke tests and `tests/check-notices.py`, builds the source image, scans,
   and runs `scripts/review-reports.py`. That gate blocks on any license
   identifier (from Trivy at any severity, or from the Wolfi metadata) that
   `dependencies/license-review.json` does not list. The qualification
   artifacts include `SOURCES.json`, `THIRD-PARTY-NOTICES.md` and the source
   image ID.
3. **A new license or a project without notice files**: read the license,
   record its category and obligations in `license-review.json` (or the
   reviewed notice location in `notice_overrides`) in a reviewed change. Never
   add an identifier only to make the gate pass.
4. **Release**: the publish job pushes `<version>-source` and then `<version>`,
   both from the qualified archives, never overwriting a tag, and attests both
   digests.

## Source cache

Acquiring the Corresponding Source contacts about eight upstream hosts, and a
single unavailable host stops a qualification. The source cache keeps the
verified artifacts of one source lock in GHCR, next to the released images, so
that qualification depends on upstream hosts only when the lock changes.

- **Content**: one Git bundle per pinned commit (sources, cherry-picks and
  submodules) with the shallow boundary it was made with, the pinned URL
  files, the recipe files and `MANIFEST.json` (cache key and SHA-256 of every
  file).
- **No trust needed**: `scripts/prepare-sources.py --cache` verifies every
  artifact exactly as when it comes from upstream: bundle objects are hashed on
  import and the pinned commit must be present; URL files and recipes must match
  their pinned digests. Anything the cache lacks comes from upstream.
  Provenance stays in the lock (official repository, commit, recipe).
- **Identity**: the image `ghcr.io/virgulimaginaria/infra-toolchain-sources`,
  tag `lock-<key>`, where the key is the SHA-256 of the canonical JSON of
  `apk-sources.lock.json` (`scripts/source-cache.sh key`). A cache is never
  overwritten: a tag that exists is left as it is.
- **Complete only**: `scripts/source-cache.sh build` (`prepare-sources.py
  --write-cache`) acquires everything, then repeats the acquisition offline
  from the new cache alone and requires identical `SOURCES.json` and
  `NOTICES.json`. Only then does the cache directory appear, ready to publish.
- **Access**: qualification reads the cache anonymously, with an empty Docker
  configuration, and has no package write permission. A cache that is not
  available (exit 3) means acquisition from upstream; a damaged one fails the
  qualification.

**Maintenance** (after a lock change on `main`): run the workflow *Refresh the
source cache* (`.github/workflows/source-cache.yml`). It runs only from `main`,
after approval in the `source-cache` environment, with `contents: read` and
`packages: write` in that job only. It skips an existing cache, starts from
the newest earlier cache to save downloads, publishes and confirms anonymous
read.

**First population, or a lock not yet on `main`** (operator, on a Linux or
WSL host with Git, Python 3.11+ and Docker, from a checkout of the commit to
qualify):

1. `scripts/source-cache.sh build .cache/source-cache` (about an hour; may be
   repeated until every upstream host has answered).
2. `scripts/source-cache.sh image .cache/source-cache`
3. `docker login ghcr.io` with a token that can write packages, then
   `scripts/source-cache.sh push` and `docker logout ghcr.io`.
4. Once, in the package settings of `infra-toolchain-sources`: visibility
   *Public*, and *Manage Actions access*: `infra-toolchain` with *Write*, so the
   maintenance workflow can publish later caches.
5. `scripts/source-cache.sh pull /tmp/source-cache-check` confirms anonymous
   read.

Once, in the repository settings: create the `source-cache` environment with
required reviewers and deployments limited to `main`.

## For consumers

Redistributing this image (for example in a derived image) also redistributes
the components above. Pass on the reference to the matching
`<version>-source` image, or provide the source yourself, and keep
`/usr/share/infra-toolchain/notices/` and the other license files in place.
