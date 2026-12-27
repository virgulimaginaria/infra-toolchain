# Infra Toolchain

A versioned, reproducible Linux automation toolchain for CI and local use.
Acquire dependencies once, install them offline, and distribute the resulting
OCI image through GitHub Container Registry (GHCR). No servers or permanent
workloads are required.

**Status:** 1.0.0 release candidate, not a released image. See
[SECURITY.md](SECURITY.md) for the release blocker.

## Contract

- Linux amd64, CPython 3.13.18 in the pinned official Python Debian trixie
  image. The full base intentionally supplies Git, SSH and common shell tools
  for automation tests that require repository history. No additional apt
  installation is performed.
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

## Build and qualify

Requirements: a disposable Linux amd64 host, Python 3.13, pip, curl, Git and
Docker with BuildKit. Internet access to PyPI, GitHub, the base registry and
scanner database is needed during **acquisition and qualification**, not for
installation or the hermetic smoke tests. Ansible Galaxy is not contacted.

```sh
# Run from a committed revision.
scripts/qualify-image.sh
```

The script verifies wheel SHA-256 hashes against the lock, downloads source
archives pinned to upstream commits and validates their SHA-256 hashes,
builds the collections using local sources and installs from local artifacts.
BuildKit disables networking for the dependency installation. Both root and
non-root smoke-test containers execute with networking disabled. The image
is scanned for vulnerabilities, secrets and licenses, and a CycloneDX SBOM
is written to artifacts/sbom.json, including explicit collection provenance.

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

In GitHub Actions use the same digest as the job container image (Linux hosted
runner), preserving the existing checkout and the complete consumer test
suite. The full base includes Git so checkout can retain commit history.
For local runs mount only the required workspace and use an appropriate
UID/GID where practical; never mount the Docker socket or mount credentials
unnecessarily. Network-enabled operational use is a separate choice.

## Release process

1. Review the locks, upstream licenses, advisories and qualification reports.
   The high/critical vulnerability and secret checks must pass. Scanner advisory
   coverage for Ansible collections is incomplete; review upstream advisories
   independently. Resolve the documented release blocker in a reviewed change.
2. Run qualification locally when possible, and use the read-only qualification
   workflow on the proposed change. Merge only through the repository's normal
   review and required checks.
3. Configure the GitHub environment named **release** with required reviewers
   and a main-only deployment branch rule; confirm package publishing
   permissions. Use a GitHub-hosted runner, never a private operational runner.
4. An authorized operator manually triggers the workflow on main with publish
   enabled. It tests and scans the image once, transfers the exact Docker
   archive to a separate environment-protected publishing job, checks the image
   ID and revision, publishes a fresh version tag, and attaches provenance and SBOM attestations to the digest.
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
monthly. Refresh versions only after checking consumer compatibility, dependency
closure, upstream provenance, licenses and hashes, then rerun the same tests.
Use an incremented semantic version for each new released image. No image
rebuilds are required merely to run tests or when Galaxy is unavailable.

Source archives are used because the specific upstream releases did not expose
collection tarball assets. A future upgrade may prefer original verified
artifacts. A commit pin plus SHA-256 protects against changed bytes but is
not an upstream signature. The source tarballs, wheels and scanner binaries are
not committed. A clean rebuild requires their original upstream availability;
retain the published image digest for operational independence. Byte-identical
image rebuilds are not promised (build metadata may vary), but all declared
inputs and version constraints are fixed.

## Licensing

Own source is Apache-2.0. Python packages and collections retain their original
licenses and notices; the base image retains its own distribution licenses.
The collection sources are built without removing licensing material. See the
installed packages, collection license files and SBOM/qualification reports.
