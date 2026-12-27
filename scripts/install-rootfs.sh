#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Assemble a root filesystem exclusively from the locked Wolfi packages, offline.
# Runs in the pinned Wolfi base (busybox sh and apk).
#   $1  directory with apk.lock and the pinned wolfi-signing.rsa.pub
#   $2  local repository prepared by scripts/prepare-dependencies.sh:
#       x86_64/APKINDEX.tar.gz (signed Wolfi index) and the locked packages
#   $3  root filesystem to create
set -eu
locks="$1" repo="$2" root="$3"
packages="$repo/x86_64"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
grep -v -e '^#' -e '^$' "$locks/apk.lock" > "$work/sums"
( cd "$packages" && sha256sum -c "$work/sums" )
awk '{print $2}' "$work/sums" | sort > "$work/expected"
( cd "$packages" && ls -1 | grep -vx 'APKINDEX.tar.gz' ) | sort > "$work/present"
cmp -s "$work/expected" "$work/present" || { echo "Package inputs differ from apk.lock"; exit 1; }
sed -E 's/^(.+)-([^-]+-r[0-9]+)\.apk$/\1=\2/' "$work/expected" > "$work/world"
mkdir -p "$root/etc/apk/keys"
cp "$locks/wolfi-signing.rsa.pub" "$root/etc/apk/keys/"
# apk verifies the index signature against the pinned key and each package against the
# index checksums; --allow-untrusted is never used. Every locked package is requested
# at its exact version, so apk cannot substitute another version or provider.
apk add --root "$root" --initdb --arch x86_64 --no-network --no-cache \
    --repositories-file /dev/null --repository "$repo" $(cat "$work/world")
apk --root "$root" info -v | sort > "$work/installed"
sed 's/\.apk$//' "$work/expected" | cmp -s - "$work/installed" \
    || { echo "Installed packages differ from apk.lock"; diff "$work/installed" "$work/expected" || true; exit 1; }
mkdir -p "$root/tmp"
chmod 1777 "$root/tmp"
