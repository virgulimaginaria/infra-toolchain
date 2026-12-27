#!/bin/sh
# SPDX-License-Identifier: Apache-2.0
# Assemble a root filesystem exclusively from the locked Wolfi packages, offline.
# Runs in the pinned Wolfi base (busybox sh and apk); no repository is configured.
set -eu
lock="$1" input="$2" root="$3"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
grep -v -e '^#' -e '^$' "$lock" > "$work/sums"
( cd "$input" && sha256sum -c "$work/sums" )
awk '{print $2}' "$work/sums" | sort > "$work/expected"
( cd "$input" && ls -1 ) | sort > "$work/present"
cmp -s "$work/expected" "$work/present" || { echo "Package inputs differ from apk.lock"; exit 1; }
mkdir -p "$root/etc/apk"
cp -R /etc/apk/keys "$root/etc/apk/keys"
# apk verifies each package signature against the Wolfi key; --allow-untrusted is never used.
# The locked set must be dependency-complete: apk has no repository to fall back on.
apk add --root "$root" --initdb --no-network --no-cache $(sed "s|^|$input/|" "$work/expected")
mkdir -p "$root/tmp"
chmod 1777 "$root/tmp"
