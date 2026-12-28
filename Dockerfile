# SPDX-License-Identifier: Apache-2.0
# Keep the default in sync with dependencies/tools.lock.env (CI verifies it).
# The Wolfi base only supplies apk. The runtime root filesystem contains exactly
# the packages in dependencies/apk.lock, authenticated with the pinned Wolfi key.
ARG BASE_IMAGE=cgr.dev/chainguard/wolfi-base@sha256:f3f22dd33a836ed631db7bfa616c386e4b39c4763120b24ced9179f1720e2505
FROM ${BASE_IMAGE} AS rootfs
COPY dependencies/apk.lock dependencies/wolfi-signing.rsa.pub /locks/
COPY .cache/input/apk /input/apk
COPY scripts/install-rootfs.sh /install-rootfs.sh
RUN --network=none sh /install-rootfs.sh /locks /input/apk /rootfs

FROM scratch AS runtime-base
COPY --from=rootfs /rootfs/ /
ENV PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
    LANG="C.UTF-8"

FROM runtime-base AS builder
COPY dependencies /locks
COPY .cache/input/wheels /input/wheels
COPY .cache/input/sources /input/sources
COPY scripts/install-offline.py /install-offline.py
RUN --network=none python3.13 /install-offline.py --locks /locks --input /input --venv /opt/toolchain --collections /opt/ansible/collections

# AWX Execution Environment variant (docker build --target awx-ee). Same root filesystem,
# python.lock and collections as the CI image, plus dependencies/awx-ee/python.lock
# (ansible-runner). These stages are skipped by the default build, whose target remains
# the CI image: the last stage of this file.
FROM runtime-base AS builder-awx-ee
COPY dependencies /locks
COPY .cache/input/wheels /input/wheels
COPY .cache/input/sources /input/sources
COPY .cache/input/python-sdists /input/python-sdists
COPY scripts/install-offline.py /install-offline.py
RUN --network=none python3.13 /install-offline.py --locks /locks --input /input --venv /opt/toolchain --collections /opt/ansible/collections \
    --extra-lock awx-ee/python.lock --python-notices awx-ee/python-notices.json --notices-output /opt/python-notices

FROM runtime-base AS awx-ee
ARG VERSION
ARG REVISION
LABEL org.opencontainers.image.title="Infra Toolchain AWX Execution Environment" \
      org.opencontainers.image.description="Infra Toolchain with ansible-runner, for AWX job execution" \
      org.opencontainers.image.source="https://github.com/virgulimaginaria/infra-toolchain" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"
# HOME is the private data directory AWX streams the job into (ansible-runner worker
# --private-data-dir=/runner), as in the upstream AWX execution environment.
ENV PATH="/opt/toolchain/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
    ANSIBLE_COLLECTIONS_PATH="/opt/ansible/collections" \
    ANSIBLE_COLLECTIONS_SCAN_SYS_PATH="false" \
    PYTHONDONTWRITEBYTECODE="1" \
    HOME="/runner"
COPY --from=builder-awx-ee /opt/toolchain /opt/toolchain
COPY --from=builder-awx-ee /opt/ansible/collections /opt/ansible/collections
COPY --from=builder-awx-ee /opt/python-notices /usr/share/infra-toolchain/python-notices
COPY dependencies /usr/share/infra-toolchain/dependencies
COPY VERSION LICENSE LICENSING.md /usr/share/infra-toolchain/
COPY .cache/input/notices /usr/share/infra-toolchain/notices
COPY --chmod=0644 tests/smoke-test.sh tests/smoke.yml tests/check-notices.py tests/awx-ee-smoke.sh \
     tests/awx_ee_events.py /usr/share/infra-toolchain/tests/
# The job runs as the image user. OpenSSH and ssh-agent refuse a UID without a passwd
# entry, so the user exists: runner (1000), primary group root (0), home /runner.
RUN --network=none chmod 0755 /usr/share/infra-toolchain/tests \
    && chmod 0644 /usr/share/infra-toolchain/tests/* \
    && chmod -R a+rX /usr/share/infra-toolchain/python-notices \
    && ! grep -q '^[^:]*:[^:]*:1000:' /etc/passwd \
    && echo 'runner:x:1000:0:AWX job runner:/runner:/bin/sh' >> /etc/passwd \
    && mkdir /runner && chown 1000:0 /runner && chmod 0775 /runner
WORKDIR /runner
USER 1000
CMD ["ansible-runner", "--version"]

# CI image (default target). Keep this the last stage.
FROM runtime-base
ARG VERSION
ARG REVISION
LABEL org.opencontainers.image.title="Infra Toolchain" \
      org.opencontainers.image.description="Versioned infrastructure automation toolchain" \
      org.opencontainers.image.source="https://github.com/virgulimaginaria/infra-toolchain" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"
ENV PATH="/opt/toolchain/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin" \
    ANSIBLE_COLLECTIONS_PATH="/opt/ansible/collections" \
    ANSIBLE_COLLECTIONS_SCAN_SYS_PATH="false" \
    PYTHONDONTWRITEBYTECODE="1"
COPY --from=builder /opt/toolchain /opt/toolchain
COPY --from=builder /opt/ansible/collections /opt/ansible/collections
COPY dependencies /usr/share/infra-toolchain/dependencies
COPY VERSION LICENSE LICENSING.md /usr/share/infra-toolchain/
# License and notice files of the Wolfi packages (Wolfi packages ship none), extracted
# from the pinned upstream sources by scripts/prepare-sources.py.
COPY .cache/input/notices /usr/share/infra-toolchain/notices
# Explicit permissions: unprivileged users run these whatever the build host's umask.
# COPY --chmod also applies its mode to the directory it creates, so set both here:
# 0755 on the directory, 0644 on the files.
COPY --chmod=0644 tests/smoke-test.sh tests/smoke.yml tests/check-notices.py /usr/share/infra-toolchain/tests/
RUN --network=none chmod 0755 /usr/share/infra-toolchain/tests \
    && chmod 0644 /usr/share/infra-toolchain/tests/smoke-test.sh /usr/share/infra-toolchain/tests/smoke.yml \
       /usr/share/infra-toolchain/tests/check-notices.py
WORKDIR /workspace
CMD ["ansible", "--version"]
