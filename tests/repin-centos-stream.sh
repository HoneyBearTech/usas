#!/bin/sh
# Repins a CentOS Stream stage of the test target image (tests/images/ubuntu-target/Dockerfile) whose digest
# quay.io no longer serves. quay.io deletes the image a CentOS Stream tag left behind within days of the tag
# moving, and `docker build` then fails at once ("failed to resolve source metadata ... not found").
# Renovate updates these digests daily and merges them by itself, so this is the fallback for the days its
# pull request hasn't merged yet: CI runs it before the CentOS Stream integration tests and builds from the
# tag's current digest, with a warning. A digest quay.io still serves is left alone, and so is one it can't be
# asked about (a network error): the build then fails or passes as it would have.
# Run by hand (`make repin-centos`) to repin for good: commit the change it makes.
# Usage: tests/repin-centos-stream.sh [<Dockerfile>]
set -eu

dockerfile=${1:-tests/images/ubuntu-target/Dockerfile}
tmp=$(mktemp)
trap 'rm -f "$tmp"' EXIT

grep -Eo '^FROM quay\.io/centos/centos:[A-Za-z0-9._-]+@sha256:[a-f0-9]{64}' "$dockerfile" | cut -d' ' -f2 |
while read -r ref; do
    tagged=${ref%@*}
    pinned=${ref#*@}
    if out=$(docker buildx imagetools inspect "${tagged%:*}@$pinned" 2>&1); then
        echo "$tagged: $pinned is still served"
        continue
    fi
    case $out in
        *"not found"*) ;;
        *) echo "warning: could not check $ref, left as it is: $out" >&2; continue ;;
    esac
    current=$(docker buildx imagetools inspect "$tagged" | awk '$1 == "Digest:" { print $2; exit }')
    case $current in
        sha256:????????????????????????????????????????????????????????????????) ;;
        *) echo "error: no digest for $tagged" >&2; exit 1 ;;
    esac
    sed "s|$tagged@$pinned|$tagged@$current|" "$dockerfile" >"$tmp"
    cat "$tmp" >"$dockerfile"
    msg="quay.io no longer serves $tagged@$pinned; repinned to $current"
    if [ -n "${GITHUB_ACTIONS:-}" ]; then
        echo "::warning file=$dockerfile::$msg for this run only (Renovate's daily digest update hasn't merged yet)"
    else
        echo "$msg: commit the change"
    fi
done
