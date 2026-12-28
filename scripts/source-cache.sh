#!/usr/bin/env bash
# SPDX-License-Identifier: Apache-2.0
# The source cache: verified Corresponding Source artifacts of one source lock, kept as
# an OCI image in GHCR so that qualification does not depend on every upstream host.
# See LICENSING.md ("Source cache").
#
#   source-cache.sh key [LOCK|-]       cache key of a source lock (default: the current one)
#   source-cache.sh pull DIR [KEY]     anonymous pull and extraction; exit 3 if unavailable
#   source-cache.sh build DIR [PREV]   complete cache for the current lock, verified offline
#                                      (PREV: an earlier extracted cache, to save downloads)
#   source-cache.sh image DIR          local image of a built cache, tagged with its key
#   source-cache.sh push               publish that image; never overwrites a cache
#
# pull needs no credentials and uses none. push needs a registry login with package
# write access: the operator's, or the source-cache workflow's GITHUB_TOKEN.
set -euo pipefail
cd "$(dirname "$0")/.."
IMAGE="${SOURCE_CACHE_IMAGE:-ghcr.io/virgulimaginaria/infra-toolchain-sources}"
local_image="infra-toolchain-sources"

key() { python3 scripts/prepare-sources.py --print-cache-key "$@"; }

command="${1:-}"
shift || true
case "$command" in
key)
    key "$@"
    ;;
pull)
    dir="$1"
    cache_key="${2:-$(key)}"
    config="$(mktemp -d)"
    container=""
    trap 'rm -rf "$config"; [ -z "$container" ] || docker rm "$container" > /dev/null' EXIT
    # An empty Docker configuration: no credential is used, so this works only for a
    # publicly readable cache, as in qualification.
    if ! DOCKER_CONFIG="$config" docker pull --quiet --platform linux/amd64 "$IMAGE:lock-$cache_key" > /dev/null; then
        echo "No readable source cache $IMAGE:lock-$cache_key"
        exit 3
    fi
    container="$(docker create --platform linux/amd64 "$IMAGE:lock-$cache_key" /none)"
    rm -rf "$dir"
    mkdir -p "$(dirname "$dir")"
    docker cp "$container:/cache" "$dir"
    # Transport check only: every artifact is verified again as it is used.
    python3 - "$dir" "$cache_key" <<'PY'
import sys
from pathlib import Path
import importlib.util
spec = importlib.util.spec_from_file_location("prepare_sources", "scripts/prepare-sources.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
module.verify_cache(Path(sys.argv[1]), sys.argv[2])
PY
    echo "Source cache $cache_key extracted to $dir"
    ;;
build)
    dir="$1"
    previous="${2:-}"
    python3 scripts/prepare-sources.py --write-cache "$dir" ${previous:+--cache "$previous"}
    ;;
image)
    dir="$1"
    cache_key="$(key)"
    test "$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["cache_key"])' "$dir/MANIFEST.json")" = "$cache_key" \
        || { echo "$dir is not the cache of the current lock"; exit 1; }
    revision="$(git rev-parse HEAD)"
    DOCKER_BUILDKIT=1 docker build --platform linux/amd64 --network=none --tag "$local_image:lock-$cache_key" \
        --label "org.opencontainers.image.title=Infra Toolchain source cache" \
        --label "org.opencontainers.image.description=Verified Corresponding Source artifacts of source lock $cache_key" \
        --label "org.opencontainers.image.source=https://github.com/virgulimaginaria/infra-toolchain" \
        --label "org.opencontainers.image.revision=$revision" \
        --label "org.opencontainers.image.licenses=NOASSERTION" \
        --file - "$dir" <<'CACHE'
FROM scratch
COPY . /cache/
CACHE
    echo "Built $local_image:lock-$cache_key"
    ;;
push)
    cache_key="$(key)"
    tag="lock-$cache_key"
    if docker manifest inspect "$IMAGE:$tag" > /dev/null 2> manifest-error.txt; then
        echo "Source cache $tag already exists; it is never overwritten"
        rm -f manifest-error.txt
        exit 0
    fi
    # Never treat auth or connectivity failures as absence.
    grep -Eiq 'manifest unknown|name unknown|no such manifest|not found' manifest-error.txt \
        || { cat manifest-error.txt; rm -f manifest-error.txt; echo "Could not establish cache absence"; exit 1; }
    rm -f manifest-error.txt
    docker tag "$local_image:$tag" "$IMAGE:$tag"
    docker push "$IMAGE:$tag" | tee push.log
    digest="$(sed -nE 's/^.*digest: (sha256:[0-9a-f]{64}) size: [0-9]+$/\1/p' push.log | tail -1)"
    rm -f push.log
    [[ "$digest" =~ ^sha256:[0-9a-f]{64}$ ]]
    echo "Published source cache $IMAGE:$tag ($IMAGE@$digest)"
    ;;
*)
    sed -n '3,16p' "$0"
    exit 2
    ;;
esac
