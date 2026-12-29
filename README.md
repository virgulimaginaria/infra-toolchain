# Infra Toolchain

A versioned, reproducible Linux automation toolchain for CI and local use.
Acquire dependencies once, install them offline, and distribute the resulting
OCI image through GitHub Container Registry (GHCR). No servers or permanent
workloads are required.

**Status:** 1.1.0 released (CI image and AWX Execution Environment variant).
Operational AWX acceptance is separate from release qualification; see [SECURITY.md](SECURITY.md).

## Contract

- Linux amd64 (glibc), CPython 3.13.18, Git, OpenSSH client, Bash, GNU tar
  (`tar`, as `ansible.builtin.unarchive` requires) and BusyBox shell tools, all
  from [Wolfi](https://github.com/wolfi-dev) packages. The root
  filesystem contains exactly the packages locked in `dependencies/apk.lock`
  (requested in `dependencies/apk.world`); there is no package manager and no
  pip in the runtime image. Git is present so a job checkout can retain
  repository history.
- Ansible Core 2.22.1, PyYAML 6.0.5, community.general 14.1.0 and
  ansible.posix 2.2.2. The required community.library_inventory_filtering_v1
  1.1.5 collection and all Python transitive dependencies are locked.
- No Helm, Kubernetes CLI, Docker daemon, AWS SDK, optional module-specific SDKs
  or additional collections are promised. Ansible collections contain modules
  that may require external executables or Python libraries on their targets;
  installing collections does not imply support for every module/backend.
- The entrypoint is not overridden. Python and Ansible commands are on PATH.
  Collections are at /opt/ansible/collections. A job can set its own inventory
  and configuration; the image contains no environment-specific configuration.
- Runtime dependencies require no installation or access to PyPI or Galaxy.
  Consumers retain their own playbooks, test suites, policies and credentials.
- Immutable consumption uses the published manifest digest, not a mutable tag.
  Version tags are never intentionally overwritten.

## AWX Execution Environment variant

From 1.1.0 the same build also produces
`ghcr.io/virgulimaginaria/infra-toolchain-awx-ee` (Dockerfile target `awx-ee`), an
execution environment for AWX job templates. It changes nothing in the CI image or
its contract above, and CI consumers need not move to 1.1.0.

- Everything in the contract above, from the same root filesystem
  (`dependencies/apk.lock`), `python.lock` and collections, with the same
  acquisition, hashes, scans, SBOM, provenance attestation and Corresponding
  Source image (`infra-toolchain:<version>-source`, shared by both images).
- Plus `ansible-runner` and its closure, locked in
  `dependencies/awx-ee/python.lock`. That file only adds packages: it never re-pins
  one of `python.lock`.
- AWX starts `ansible-runner worker --private-data-dir=/runner` in the job pod. The
  image user is `runner` (UID 1000, primary group 0, home and working directory
  `/runner`), with a passwd entry, because OpenSSH and `ssh-agent` refuse a UID
  without one. SSH-key machine credentials work through `ssh-agent`/`ssh-add`.
  `sshpass` (password SSH credentials) is not included. The command defaults to
  `ansible-runner --version`; there is no init process, since AWX starts a new pod
  for each job.
- Ansible Core is 2.22.1, not the 2.15 of the AWX 24 default execution environment.
  The Ansible 2.19+ templating changes apply, so a playbook moving to this image
  must be qualified on it first. The event callback is ansible-runner's own: a
  project `ansible.cfg` with another `stdout_callback` does not replace it.
- Not covered: the AWX control plane execution environment (project updates), and
  Galaxy content that project updates install at run time. Consumers decide how
  their project updates obtain content.

Its hermetic acceptance (`tests/awx-ee-smoke.sh`, run by qualification as the image
user and without network) repeats the CI smoke test. It then checks the identity,
the added packages and their licenses, `ssh-agent`, and the event stream as AWX
consumes it. That last check uses `tests/awx_ee_events.py`, which runs
`ansible-runner transmit | worker | process`. It checks the event types, counters,
host summaries, status and rc, the failure path, and that no `no_log` value leaves
the worker. It does not replace acceptance in AWX itself, whose controller side
runs its own ansible-runner.

## Build and qualify

Requirements: a disposable Linux amd64 host, Python 3.13, pip, curl, Git and
Docker with BuildKit. Internet access to PyPI, GitHub, the Wolfi package
repository, the base registry and scanner database is needed during
**acquisition and qualification**, not for installation or the hermetic smoke
tests. Ansible Galaxy is not contacted.

```sh
# Run from a committed revision.
scripts/qualify-image.sh
```

The script verifies wheel SHA-256 hashes against the lock, downloads source
archives pinned to upstream commits and Wolfi packages pinned by version, and
validates their SHA-256 hashes. The pinned Wolfi base image is used only as an
installer: apk assembles a new root filesystem from the locked packages alone,
offline, at their exact locked versions. It verifies the signed Wolfi index
against the key pinned in `dependencies/wolfi-signing.rsa.pub` and each package
against the index checksums; the installed set must equal the lock. The collections
are built from local sources and installed from local artifacts.
BuildKit disables networking for the dependency installation. Both root and
non-root smoke-test containers execute with networking disabled. The image
is scanned for vulnerabilities, secrets and licenses, and a CycloneDX SBOM
is written to artifacts/sbom.json, including explicit collection provenance.
Every reported license must be reviewed in `dependencies/license-review.json`.
The script also acquires the Corresponding Source pinned in
`dependencies/apk-sources.lock.json`, puts the Wolfi license notices into the
image and builds the `<version>-source` image released next to it (see
[LICENSING.md](LICENSING.md)). It reads the published source cache of the lock
anonymously when it exists, so qualification does not depend on every upstream
host; the cache is maintained by the manual *Refresh the source cache* workflow
(LICENSING.md, "Source cache").

To test the offline installer directly without Docker:

```sh
scripts/prepare-dependencies.sh
python3 scripts/install-offline.py --locks dependencies --input .cache/input \
  --venv .cache/runtime --collections .cache/collections
PATH="$PWD/.cache/runtime/bin:$PATH" \
  ANSIBLE_COLLECTIONS_PATH="$PWD/.cache/collections" bash tests/smoke-test.sh
```

This checks installed versions, wheel licenses, installed collection file
hashes and licenses, plugin discovery, actual local modules, filters and
idempotence. It is not a substitute for OCI qualification.

## Consume a released image

After release, substitute the actual digest from the workflow summary:

```sh
docker pull ghcr.io/virgulimaginaria/infra-toolchain@sha256:<published-digest>
docker run --rm --network none \
  ghcr.io/virgulimaginaria/infra-toolchain@sha256:<published-digest> \
  bash /usr/share/infra-toolchain/tests/smoke-test.sh
```

For AWX, register the AWX Execution Environment image by digest
(`ghcr.io/virgulimaginaria/infra-toolchain-awx-ee@sha256:<published-digest>`, pull
policy "missing": a digest never changes) and select it per job template. The
control plane execution environment stays the AWX default.

In GitHub Actions use the same digest as the job container image (Linux hosted
runner), preserving the existing checkout and the complete consumer test
suite. The image includes Git so checkout can retain commit history; GitHub
JavaScript actions require glibc, which the Wolfi runtime provides.
For local runs mount only the required workspace and use an appropriate
UID/GID where practical; never mount the Docker socket or mount credentials
unnecessarily. The image defines only the root account: OpenSSH refuses to run for a UID
without a passwd entry, so SSH connections from a non-root container need one
(for example a mounted passwd file) or run as root. Network-enabled operational use is a separate choice.

## Release process

1. Review the locks, upstream licenses, advisories and qualification reports.
   The high/critical vulnerability, secret and license-review checks must pass. Scanner advisory
   coverage for Ansible collections is incomplete; review upstream advisories
   independently. Resolve outstanding release-blocking findings before authorization.
2. Run qualification locally when possible, and use the read-only qualification
   workflow on the proposed change. Merge only through the repository's normal
   review and required checks.
3. Configure the GitHub environment named **release** with required reviewers
   and a main-only deployment branch rule; confirm package publishing
   permissions. Use a GitHub-hosted runner, never a private operational runner.
4. An authorized operator manually triggers the workflow on main with publish
   enabled. It qualifies the images, transfers the exact Docker archives, and
   waits for required reviewer approval in the **release** environment before
   the publishing job receives write permissions. The job checks image IDs and
   revision, publishes the Corresponding Source tag `<version>-source` before
   the new CI and AWX EE version tags, and attaches provenance and SBOM
   attestations to the applicable digests. Never publish without the environment
   protection configured in step 3.
5. On first publication GHCR may create the package as private. The owner
   must explicitly set the package visibility to public and confirm an
   anonymous pull by digest (the workflow attempts this and fails if not
   public). If only the anonymous check failed after a successful push, do not
   republish or overwrite the tag; fix visibility and repeat the pull.
   If a tag-absence check cannot distinguish missing package from unavailable
   credentials, stop and resolve registry configuration rather than overriding it.
6. Consumers pin the digest; rollback means reverting to the previous digest,
   not rebuilding or retagging. Retain the package versions and SBOM evidence.

## Maintenance

Keep each change consolidated with its qualification evidence. Review upstream
security advisories continuously and review the locks and base image at least
monthly. Wolfi is a rolling distribution: refresh the system packages with
`python3 scripts/lock-apk.py` (network required), which resolves
`dependencies/apk.world` against the current Wolfi index and rewrites
`dependencies/apk.lock` and the source provenance in
`dependencies/apk-sources.lock.json` (PyYAML and Git required); review the
resulting diffs like any other lock change. Refresh versions only after checking consumer compatibility, dependency
closure, upstream provenance, licenses and hashes, then rerun the same tests.
Use an incremented semantic version for each new released image. No image
rebuilds are required merely to run tests or when Galaxy is unavailable.

Source archives are used because the specific upstream releases did not expose
collection tarball assets. A future upgrade may prefer original verified
artifacts. A commit pin plus SHA-256 protects against changed bytes but is
not an upstream signature. Wolfi packages are hash-pinned and authenticated through the signed Wolfi
index (individual Wolfi packages carry no signature of their own; the index
used for that check is the current one, so a locked version must still be
listed by Wolfi).
The source tarballs, wheels, Wolfi packages and scanner binaries are
not committed. A clean rebuild requires their original upstream availability;
retain the published image digest for operational independence. Byte-identical
image rebuilds are not promised (build metadata may vary), but all declared
inputs and version constraints are fixed.

## Licensing

Own source is Apache-2.0. Every redistributed component keeps its own license:
Python packages and collections carry their license files, and the Wolfi
packages' notices (which Wolfi packages do not ship) are in
`/usr/share/infra-toolchain/notices/`. The Corresponding Source of each release is
published as `ghcr.io/virgulimaginaria/infra-toolchain:<version>-source`.
[LICENSING.md](LICENSING.md) records the review, the obligations and the procedure.
