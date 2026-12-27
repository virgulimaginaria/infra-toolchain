# Security policy

## Release status

The 1.0.0 candidate uses supported CPython 3.13 and Ansible Core 2.22.
`RELEASE_STATUS` remains blocked until the unchanged hermetic image tests,
full image scan and downstream acceptance checks pass and a release is authorized.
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
  It still reports CVE-2025-47273 (high) against setuptools 70.3.0, identified
  in pip's vendoring metadata; pip includes vendored pkg_resources, but there
  is no separately installed setuptools distribution. The candidate gate
  fails closed. Inspect the actual OCI image and resolve the finding before
  release; do not assume the local Python distribution matches the OCI base.

The locked wheels and collections were installed with IPv4/IPv6 socket
creation denied. Plugin and syntax checks passed. Full playbook execution in the
development executor was blocked by the executor's denial of AF_UNIX sockets
(required by the Ansible local RPC manager). The actual Docker smoke tests
remain required; this limitation is not a waived test.

These are initial advisory findings, not an exhaustive vulnerability
assessment. The publication job requires successful scanning and an explicit
release-review state. Do not loosen a gate to accommodate a legacy pin.

## Threat model and reporting

Build inputs are obtained over HTTPS from official upstream endpoints.
Versions and byte digests are fixed. Source/archive integrity verification is not a cryptographic signature
by the upstream project. The Docker base is pinned by manifest digest.

External pull requests receive read-only permissions. Release credentials are
available only to an authorized manual run on main in the release environment.
Do not give public-repository workflows access to private operational runners,
inventories, credentials or other internal systems. Treat arbitrary playbooks,
roles and plugins as executable code.

Report security issues privately through GitHub's private vulnerability
reporting feature if enabled, or contact the maintainers privately. Do not post
credentials, exploit details or sensitive infrastructure data in public issues.
