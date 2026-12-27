# Engineering guidelines

- Keep this project generic, public and documented in English. Never add
  private inventories, credentials, topology, internal operations or consumer tests.
- Scope the toolchain to demonstrated requirements; retain qualified version
  pins unless an update is reviewed. Preserve licenses and provenance.
- Acquisition may use upstream registries and sources; installation and
  hermetic qualification must not require network or Ansible Galaxy.
- Prefer local validation. Consolidate related changes; avoid unnecessary CI.
- Keep publishing separate from untrusted changes and use immutable digests.
- Do not open pull requests, merge branches, publish images or perform
  deployments without explicit operator authorization.
- Never suppress security checks to ship an incompatible or vulnerable image.
