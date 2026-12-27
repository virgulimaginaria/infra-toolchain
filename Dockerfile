# SPDX-License-Identifier: Apache-2.0
# Keep the default in sync with dependencies/tools.lock.env (CI verifies it).
ARG BASE_IMAGE=python:3.11.18-bookworm@sha256:518f3ae28bcdfb56cdc13b4e00b3a39e4d3e89cfbeed2c3dc445705cf3a21672
FROM ${BASE_IMAGE} AS builder
COPY dependencies /locks
COPY .cache/input /input
COPY scripts/install-offline.py /install-offline.py
RUN --network=none python /install-offline.py --locks /locks --input /input --venv /opt/toolchain --collections /opt/ansible/collections

FROM ${BASE_IMAGE}
ARG VERSION
ARG REVISION
LABEL org.opencontainers.image.title="Infra Toolchain" \
      org.opencontainers.image.description="Versioned infrastructure automation toolchain" \
      org.opencontainers.image.source="https://github.com/virgulimaginaria/infra-toolchain" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}"
ENV PATH="/opt/toolchain/bin:${PATH}" \
    ANSIBLE_COLLECTIONS_PATH="/opt/ansible/collections" \
    ANSIBLE_COLLECTIONS_SCAN_SYS_PATH="false" \
    PIP_NO_INDEX="1" \
    PIP_DISABLE_PIP_VERSION_CHECK="1" \
    PYTHONDONTWRITEBYTECODE="1"
COPY --from=builder /opt/toolchain /opt/toolchain
COPY --from=builder /opt/ansible/collections /opt/ansible/collections
COPY dependencies /usr/share/infra-toolchain/dependencies
COPY VERSION LICENSE /usr/share/infra-toolchain/
COPY tests/smoke-test.sh tests/smoke.yml /usr/share/infra-toolchain/tests/
WORKDIR /workspace
CMD ["ansible", "--version"]
