#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# Run on a disposable Linux amd64 host with Docker/BuildKit and Python 3.13.
set -euo pipefail
cd "$(dirname "$0")/.."
source dependencies/tools.lock.env
version="$(cat VERSION)"
revision="$(git rev-parse HEAD)"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
[[ "$revision" =~ ^[0-9a-f]{40}$ ]]
# Do not label a dirty build with a clean revision.
test -z "$(git status --porcelain --untracked-files=normal)" || { echo "Commit the source before qualification"; exit 1; }
grep -Fx "ARG BASE_IMAGE=$BASE_IMAGE" Dockerfile
python3 -m unittest discover -s tests -p 'test_*.py' -v
image="infra-toolchain-qualification:$version"
source_image="infra-toolchain-qualification:$version-source"
mkdir -p artifacts .cache
scripts/prepare-dependencies.sh
# Corresponding Source and the license notices that go into the image (see LICENSING.md).
# The published source cache of this lock is read anonymously when it exists; every
# artifact is verified as from upstream, and upstream serves anything it lacks.
# Only an unavailable cache (exit 3) falls back; a damaged one fails qualification.
cache_args=()
cache_status=0
scripts/source-cache.sh pull .cache/source-cache || cache_status=$?
case "$cache_status" in
0) cache_args=(--cache .cache/source-cache) ;;
3) echo "Acquiring the Corresponding Source from upstream" ;;
*) exit "$cache_status" ;;
esac
python3 scripts/prepare-sources.py "${cache_args[@]}"
DOCKER_BUILDKIT=1 docker build --platform linux/amd64 --network=none \
    --build-arg "BASE_IMAGE=$BASE_IMAGE" --build-arg "VERSION=$version" \
    --build-arg "REVISION=$revision" --tag "$image" .
docker run --rm --network none "$image" bash /usr/share/infra-toolchain/tests/smoke-test.sh
# Verify non-root operation as well; no privileged mode or host filesystem mounts.
docker run --rm --network none --user 10001:10001 "$image" bash /usr/share/infra-toolchain/tests/smoke-test.sh
docker run --rm --network none "$image" python3 /usr/share/infra-toolchain/tests/check-notices.py
# ansible.builtin.unarchive needs GNU tar: `tar` must be GNU tar, not the BusyBox applet.
docker run --rm --network none --user 10001:10001 "$image" \
    sh -c 'test "$(readlink -f "$(command -v tar)")" = /usr/bin/tar && tar --version | head -n 1 | grep -q "GNU tar"'
docker image inspect "$image" --format '{{.Id}}' > artifacts/image-id.txt

# AWX Execution Environment variant: same root filesystem, locks and inputs, plus
# dependencies/awx-ee/python.lock. Its tests run as the image user (runner, 1000:0),
# as AWX runs the job, with networking disabled.
awx_image="infra-toolchain-awx-ee-qualification:$version"
DOCKER_BUILDKIT=1 docker build --platform linux/amd64 --network=none --target awx-ee \
    --build-arg "BASE_IMAGE=$BASE_IMAGE" --build-arg "VERSION=$version" \
    --build-arg "REVISION=$revision" --tag "$awx_image" .
docker run --rm --network none "$awx_image" bash /usr/share/infra-toolchain/tests/awx-ee-smoke.sh
docker run --rm --network none "$awx_image" python3 /usr/share/infra-toolchain/tests/check-notices.py
docker run --rm --network none "$awx_image" \
    sh -c 'test "$(readlink -f "$(command -v tar)")" = /usr/bin/tar && tar --version | head -n 1 | grep -q "GNU tar"'
mkdir -p artifacts/awx-ee
docker image inspect "$awx_image" --format '{{.Id}}' > artifacts/awx-ee/image-id.txt

# The Corresponding Source image, released next to the binary image (same registry, tag
# <version>-source). It also carries this project's own source at the qualified revision.
git archive --format=tar.gz --prefix="infra-toolchain-$revision/" --output \
    ".cache/corresponding-source/infra-toolchain-$revision.tar.gz" "$revision"
cp LICENSE LICENSING.md .cache/corresponding-source/
DOCKER_BUILDKIT=1 docker build --platform linux/amd64 --network=none --tag "$source_image" \
    --label "org.opencontainers.image.title=Infra Toolchain Corresponding Source" \
    --label "org.opencontainers.image.description=Corresponding Source of infra-toolchain $version" \
    --label "org.opencontainers.image.source=https://github.com/virgulimaginaria/infra-toolchain" \
    --label "org.opencontainers.image.version=$version" \
    --label "org.opencontainers.image.revision=$revision" \
    --file - .cache/corresponding-source <<'SOURCE'
FROM scratch
COPY . /source/
SOURCE
docker image inspect "$source_image" --format '{{.Id}}' > artifacts/source-image-id.txt
cp .cache/corresponding-source/SOURCES.json .cache/corresponding-source/THIRD-PARTY-NOTICES.md artifacts/

scanner="$(mktemp -d .cache/scanner.XXXXXXXX)"
trap 'rm -rf "$scanner"' EXIT
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' --retry 3 \
    "https://github.com/aquasecurity/trivy/releases/download/v$TRIVY_VERSION/trivy_${TRIVY_VERSION}_Linux-64bit.tar.gz" \
    --output "$scanner/trivy.tar.gz"
echo "$TRIVY_SHA256  $scanner/trivy.tar.gz" | sha256sum --check
tar -xzf "$scanner/trivy.tar.gz" -C "$scanner" trivy
trivy="$scanner/trivy"
"$trivy" --version
# Scan source without checking private repositories or ignored acquisition files.
"$trivy" fs --scanners secret --skip-dirs .git --skip-dirs .cache --skip-dirs artifacts \
    --exit-code 1 --format json --output "$scanner/source-secrets.json" .
"$trivy" image --image-src docker --scanners secret --image-config-scanners secret --exit-code 1 \
    --format json --output "$scanner/image-secrets.json" "$image"
# Trivy downloads its advisory DB at qualification time; no database needed in the runtime.
# --list-all-pkgs keeps package results even when they have no findings (checked by the gate).
"$trivy" image --image-src docker --scanners vuln,license --list-all-pkgs \
    --license-full --format json --output artifacts/image-security.json "$image"
"$trivy" image --image-src docker --format cyclonedx --output artifacts/sbom.json "$image"
python3 scripts/review-reports.py artifacts/sbom.json artifacts/image-security.json
# The same gates for the AWX Execution Environment variant.
"$trivy" image --image-src docker --scanners secret --image-config-scanners secret --exit-code 1 \
    --format json --output "$scanner/awx-ee-image-secrets.json" "$awx_image"
"$trivy" image --image-src docker --scanners vuln,license --list-all-pkgs \
    --license-full --format json --output artifacts/awx-ee/image-security.json "$awx_image"
"$trivy" image --image-src docker --format cyclonedx --output artifacts/awx-ee/sbom.json "$awx_image"
python3 scripts/review-reports.py artifacts/awx-ee/sbom.json artifacts/awx-ee/image-security.json \
    dependencies/awx-ee/python.lock
# A successful scan is necessary but not sufficient for release. No security bypass.
