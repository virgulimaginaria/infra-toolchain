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
