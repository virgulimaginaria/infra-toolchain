# Security policy

## Release status

1.0.0 (CI image) and 1.1.0 (CI image and AWX Execution Environment variant,
`infra-toolchain-awx-ee`, see the README) are released. The CI image of 1.1.0
is built from the same inputs as 1.0.0 and changes no part of its contract.

Publication requires a manual workflow dispatch on main with `publish=true`,
successful qualification of the exact images and explicit reviewer approval
of the `release` environment. Configure required reviewers and restrict the
environment to main; do not bypass or remove these protections. Authorization
applies to the specific workflow run and revision, not a persistent repository
flag. All vulnerability, secret, license, hermetic test, integrity and
immutable-tag gates remain in force.

Review (2026-12-28, AWX Execution Environment):

- Added packages, wheel hashes checked against PyPI: ansible-runner 2.4.3 (the
  latest release), pexpect 4.9.0, ptyprocess 0.7.0, python-daemon 3.1.2 and
  lockfile 0.12.2. No root filesystem package is added. `ssh-agent` and `ssh-add`
  already come with the locked OpenSSH client.
- The worker runs as UID 1000 without privileges. The image contains no
  credentials. AWX injects the job's credentials into the private data directory
  of each ephemeral job pod.
- `no_log` protection is a release gate. `tests/awx_ee_events.py` requires censored
  `no_log` results, and requires a canary value to be absent from the raw worker
  stream and from every processed artifact.
- AWX 24.6.1 runs ansible-runner from its development branch on the controller
  side. Compatibility of the job event stream with that controller is verified by
  acceptance in AWX, not by this repository's hermetic tests.

### 1.0.0 qualification record

The 1.0.0 candidate uses supported CPython 3.13 and Ansible Core 2.22.
The release required the unchanged hermetic image tests, full image scan,
downstream acceptance checks and operator authorization.
No scanner finding is suppressed.

Review (2026-12-27):

- The legacy Ansible Core 2.17 line was end-of-life and affected by
  [CVE-2026-11332](https://github.com/advisories/GHSA-w8p5-mx5w-cpqj).
  Ansible Core 2.22.1 is outside the advisory's affected ranges.
- The legacy community.general 9.5.0 pin was affected by
  [CVE-2025-14010](https://www.cve.org/CVERecord?id=CVE-2025-14010).
  The updated 14.1.0 collection is outside the published affected ranges.
- [CVE-2026-87874](https://access.redhat.com/security/cve/cve-2026-87874)
  concerns the community.general memcached cache plugin. The current source
  still includes this plugin. The optional python-memcached client is **not**
  installed or part of the toolchain contract, and no shared cache is configured.
  Do not enable this cache with untrusted writers; review the advisory before
  broadening the supported runtime.
- A local Trivy 0.77.0 scan of the independently installed Python 3.13
  virtual environment no longer reports the legacy Ansible Core vulnerability.

Review (2026-12-27, runtime base):

- The OCI qualification of the `python:3.13.18-trixie` base failed the gate
  with 428 high/critical findings: 5 in pip's vendored packages (msgpack,
  urllib3, setuptools/pkg_resources, declared by pip's own SBOM) and the rest
  in Debian packages. Most came from development packages the toolchain does
  not need, but the remainder (glibc, OpenSSH, Git, curl, krb5, util-linux,
  ncurses, perl, sqlite, expat, systemd) had no trixie fix, most marked
  `<no-dsa>` by the Debian security tracker. A slim Debian base still showed
  53 unfixed high findings before adding Git and SSH. A Debian runtime could not
  pass the unchanged gate, and the gate is not loosened.
- The runtime is now assembled from hash-pinned Wolfi packages
  (`dependencies/apk.lock`) on an empty root filesystem. apk authenticates
  them through the signed Wolfi index and the pinned Wolfi public key
  (`dependencies/wolfi-signing.rsa.pub`, identical to the key in the Wolfi
  base image and at packages.wolfi.dev). A local Trivy 0.77.0
  scan of the locked package set (as an SBOM) reported no findings at any
  severity. pip is removed from the runtime virtual environment after the
  offline installation and its `pip check`. The OCI image scan in CI remains
  the release evidence; an SBOM scan is not a substitute.
- Trivy's Wolfi detection depends on Wolfi's own security data. Wolfi is a
  rolling distribution: the lock must be refreshed and requalified regularly,
  and a refresh is a reviewed change.
- The `cgr.dev/chainguard/wolfi-base` digest only supplies apk to the
  installer stage. Chainguard's free tier publishes only the
  `latest` tag; retention of older digests is not guaranteed, so a rebuild of an
  old revision may require refreshing that digest. Released images remain
  available by their own digest.

The locked wheels and collections were installed with IPv4/IPv6 socket
creation denied. Plugin and syntax checks passed. Full playbook execution in the
development executor was blocked by the executor's denial of AF_UNIX sockets
(required by the Ansible local RPC manager). The actual Docker smoke tests
remain required; this limitation is not a waived test.

These are initial advisory findings, not an exhaustive vulnerability
assessment. The publication job requires successful scanning and an explicit
approval in the protected release environment. Do not loosen a gate to accommodate a legacy pin.

## Threat model and reporting

Build inputs are obtained over HTTPS from official upstream endpoints.
Versions and byte digests are fixed. Source/archive integrity verification is not a cryptographic signature
by the upstream project; Wolfi packages are additionally authenticated by apk
through the signed Wolfi index and the pinned Wolfi key. The installer base is pinned by manifest digest.

External pull requests receive read-only permissions. Release credentials are
available only to an authorized manual run on main in the release environment.
Do not give public-repository workflows access to private operational runners,
inventories, credentials or other internal systems. Treat arbitrary playbooks,
roles and plugins as executable code.

Report security issues privately through GitHub's private vulnerability
reporting feature if enabled, or contact the maintainers privately. Do not post
credentials, exploit details or sensitive infrastructure data in public issues.
