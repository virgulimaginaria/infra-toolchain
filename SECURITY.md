# Security policy

## Release status

The initial 1.0.0 recipe preserves legacy compatibility pins. It is a
**blocked release candidate**, not a supported or recommended production
image. Do not publish or use it for credential-bearing automation until its
known risks have been resolved and the full OCI qualification passes.
`RELEASE_STATUS` is blocked; only a reviewed, authorized change may set it to
ready. No scanner finding is suppressed.

Known issues (reviewed 2026-12-27):

- [Ansible Core 2.17 reached end of life in November 2025](https://docs.ansible.com/projects/ansible-core/2.18/reference_appendices/release_and_maintenance.html).
- [CVE-2026-11332 / GHSA-w8p5-mx5w-cpqj](https://github.com/advisories/GHSA-w8p5-mx5w-cpqj)
  (high) affects 2.17.14; it concerns processing untrusted Ansible role
  requirements during role installation. This recipe only builds and installs
  trusted locked collections, but the distributed CLI would remain affected.
  A supported fixed version must be qualified before release.
- [CVE-2025-14010](https://www.cve.org/CVERecord?id=CVE-2025-14010)
  affects community.general 9.5.0; the affected 9.x range is fixed starting
  at 9.5.13. It involves potential disclosure of credentials in verbose
  output. Review and qualify a fixed collection before release.
- [CVE-2026-87874](https://access.redhat.com/security/cve/cve-2026-87874)
  concerns community.general memcached cache plugin deserialization in unsafe
  network configurations. Verify the upstream affected-version range and
  fixes during release review; no memcached client or shared cache is used
  by this recipe.

A local Trivy 0.77.0 scan of the independently installed CPython 3.11.18
virtual environment also reported high findings in bootstrap/vendor packages:
CVE-2026-23949 (jaraco.context), CVE-2025-47273 (setuptools) and
CVE-2026-24049 (wheel). These are not locked Ansible dependencies and their
presence/versions in the pinned OCI base must be established by the actual
image scan; do not assume the local Python distribution matches the OCI base.

These are initial advisory findings, not an exhaustive vulnerability
assessment. The publication job requires successful scanning and an explicit
release-review state. Do not loosen a gate to accommodate a legacy pin.

## Threat model and reporting

Build inputs are obtained over HTTPS from official upstream endpoints.
Versions and byte digests are fixed. The upstream ansible.posix tag is not
signed; source/archive integrity verification is not a cryptographic signature
by the upstream project. The Docker base is pinned by manifest digest.

External pull requests receive read-only permissions. Release credentials are
available only to an authorized manual run on main in the release environment.
Do not give public-repository workflows access to private operational runners,
inventories, credentials or other internal systems. Treat arbitrary playbooks,
roles and plugins as executable code.

Report security issues privately through GitHub's private vulnerability
reporting feature if enabled, or contact the maintainers privately. Do not post
credentials, exploit details or sensitive infrastructure data in public issues.
