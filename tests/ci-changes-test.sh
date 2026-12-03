#!/usr/bin/env bash
# Tests tests/ci-changes.sh, which picks the integration suites a CI run needs: each case makes a throwaway git
# repository with copies of the two test images, a pull request's change on a branch and the pull request merged
# into its base (the shape of CI's checkout), then runs the script there and checks its answers. Also checks that
# the script's systems are exactly the release stages of tests/images/ubuntu-target/Dockerfile, and that the script
# fails, with no answers, when git diff fails. Needs bash 4 or newer and git. Run in CI's lint job; see
# docs/testing.md.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SCRIPT="$ROOT/tests/ci-changes.sh"
TMP="$(mktemp -d "${TMPDIR:-/tmp}/usas-ci-changes.XXXXXX")"
trap 'rm -rf "$TMP"' EXIT

# The throwaway repositories ignore the user's git settings and identity.
export GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_AUTHOR_NAME=test GIT_AUTHOR_EMAIL=test@example.com GIT_COMMITTER_NAME=test
export GIT_COMMITTER_EMAIL=test@example.com

TARGET=tests/images/ubuntu-target/Dockerfile
PVE=tests/images/pve-node/Dockerfile
NEW_DIGEST="sha256:$(printf '0%.0s' {1..64})"

ALL_UPDATES='["ubuntu-22.04","ubuntu-24.04","ubuntu-26.04","debian-12","debian-13","centos-stream-9","centos-stream-10","rocky-9","rocky-10","alma-9","alma-10"]'
ALL_BASELINE='["ubuntu-22.04","ubuntu-24.04","debian-12","debian-13","centos-stream-9","centos-stream-10","rocky-9","rocky-10","alma-9","alma-10"]'
ALL_KUBERNETES='["ubuntu-26.04","debian-13","rocky-9"]'

# The base: the real test images and a few other files.
BASE="$TMP/base"
mkdir -p "$BASE/tests/images/ubuntu-target" "$BASE/tests/images/pve-node" "$BASE/docs"
cp "$ROOT/$TARGET" "$BASE/$TARGET"
cp "$ROOT/$PVE" "$BASE/$PVE"
echo "# Testing" >"$BASE/docs/testing.md"
echo "#!/bin/sh" >"$BASE/tests/run.sh"
git -C "$BASE" init -q -b main
git -C "$BASE" add -A
git -C "$BASE" commit -q -m base

failures=0
fail() { echo "FAIL: $*" >&2; failures=$((failures + 1)); }

# The answers the script must give: playbooks (true or false) and the JSON lists of the updates, baseline and
# Kubernetes jobs (each suite runs when its list isn't empty).
expect() {
  local playbooks="$1" updates="$2" baseline="$3" kubernetes="$4"
  runs() { if [ "$1" = "[]" ]; then echo false; else echo true; fi; }
  printf '%s\n' "playbooks=$playbooks" "updates=$(runs "$updates")" "baseline=$(runs "$baseline")" \
    "kubernetes=$(runs "$kubernetes")" "updates_os=$updates" "baseline_os=$baseline" "kubernetes_os=$kubernetes"
}
expect_all() { expect true "$ALL_UPDATES" "$ALL_BASELINE" "$ALL_KUBERNETES"; }
expect_none() { expect false "[]" "[]" "[]"; }

# A fresh copy of the base with a branch for the pull request; the case's changes are made in $REPO.
start() {
  REPO="$TMP/case-$1"
  git clone -q "$BASE" "$REPO"
  git -C "$REPO" switch -q -c pr
}

# Commits the case's changes, merges them into the base as GitHub's merge ref does (the base is the first parent),
# runs the script for EVENT (default pull_request) and compares its answers with $1.
check() {
  local name="$1" want="$2" event="${3:-pull_request}"
  git -C "$REPO" add -A
  git -C "$REPO" commit -q -m change
  git -C "$REPO" switch -q main
  git -C "$REPO" merge -q --no-ff --no-edit pr
  local out="$TMP/out-$name"
  : >"$out"
  if ! (cd "$REPO" && EVENT="$event" GITHUB_OUTPUT="$out" bash "$SCRIPT" >"$TMP/log-$name" 2>&1); then
    cat "$TMP/log-$name" >&2
    fail "$name: the script failed"
    return
  fi
  if [ "$(cat "$out")" != "$want" ]; then
    cat "$TMP/log-$name" >&2
    diff <(echo "$want") "$out" >&2 || true
    fail "$name: wrong answers"
    return
  fi
  echo "ok: $name"
}

# Commits and merges like check, then runs the script with the extra environment given (VAR=value ...) and
# checks that it fails, gives no answers and says why.
check_fails() {
  local name="$1"; shift
  git -C "$REPO" add -A
  git -C "$REPO" commit -q -m change
  git -C "$REPO" switch -q main
  git -C "$REPO" merge -q --no-ff --no-edit pr
  local out="$TMP/out-$name"
  : >"$out"
  if (cd "$REPO" && env EVENT=pull_request GITHUB_OUTPUT="$out" "$@" bash "$SCRIPT" >"$TMP/log-$name" 2>&1); then
    cat "$TMP/log-$name" >&2
    fail "$name: the script didn't fail"
    return
  fi
  if [ -s "$out" ]; then
    cat "$out" >&2
    fail "$name: the script failed but gave answers"
    return
  fi
  if ! grep -q "git diff failed" "$TMP/log-$name"; then
    cat "$TMP/log-$name" >&2
    fail "$name: the log doesn't say git diff failed"
    return
  fi
  echo "ok: $name"
}

# Gives a system's base image a new digest in the test target image.
bump() {
  sed -i -E "s/@sha256:[0-9a-f]{64} AS $1\$/@$NEW_DIGEST AS $1/" "$REPO/$TARGET"
  grep -q "@$NEW_DIGEST AS $1\$" "$REPO/$TARGET" || { echo "no FROM line for $1" >&2; exit 1; }
}

# Gives the mock Proxmox node's base image a new digest (both of its FROM lines).
bump_pve() {
  sed -i -E "s/^(FROM [^@]+)@sha256:[0-9a-f]{64}/\\1@$NEW_DIGEST/" "$REPO/$PVE"
  grep -q "@$NEW_DIGEST" "$REPO/$PVE" || { echo "no FROM line in $PVE" >&2; exit 1; }
}

start one-system
bump debian-12
check one-system "$(expect false '["debian-12"]' '["debian-12"]' '[]')"

start one-system-kubernetes
bump rocky-9
check one-system-kubernetes "$(expect false '["rocky-9"]' '["rocky-9"]' '["rocky-9"]')"

start two-systems
bump alma-10
bump centos-stream-9
check two-systems "$(expect false '["centos-stream-9","alma-10"]' '["centos-stream-9","alma-10"]' '[]')"

start debian-13-both-images
bump debian-13
bump_pve
check debian-13-both-images "$(expect true '["debian-13"]' '["debian-13"]' '["debian-13"]')"

start two-neighbouring-systems
bump debian-13
bump debian-12
check two-neighbouring-systems "$(expect false '["debian-12","debian-13"]' '["debian-12","debian-13"]' '["debian-13"]')"

start pve-node-alone
bump_pve
check pve-node-alone "$(expect true '[]' '[]' '[]')"

start ubuntu-26.04
bump ubuntu-26.04
check ubuntu-26.04 "$(expect_all)"

start ubuntu-26.04-and-another
bump ubuntu-26.04
bump debian-12
check ubuntu-26.04-and-another "$(expect_all)"

start not-a-from-line
bump debian-12
echo "RUN true" >>"$REPO/$TARGET"
check not-a-from-line "$(expect_all)"

start pve-node-not-a-from-line
bump_pve
echo "RUN true" >>"$REPO/$PVE"
check pve-node-not-a-from-line "$(expect_all)"

start target-stage
sed -i -E 's/^FROM .* AS target$/FROM ubuntu-22.04 AS target/' "$REPO/$TARGET"
check target-stage "$(expect_all)"

start git-server-stage
sed -i 's/^FROM ubuntu-26.04 AS git-server$/FROM ubuntu-24.04 AS git-server/' "$REPO/$TARGET"
check git-server-stage "$(expect_all)"

start moved-system
line="$(grep ' AS debian-12$' "$REPO/$TARGET")"
awk -v line="$line" '/ AS debian-12$/ { next } { print } /^FROM .* AS target$/ { target = 1 }
  target == 1 && /^ENV / { print line; target = 2 }' "$BASE/$TARGET" >"$REPO/$TARGET"
check moved-system "$(expect_all)"

start swapped-systems
awk '/ AS debian-13$/ { held = $0; next } { print } held != "" { print held; held = "" }' "$BASE/$TARGET" \
  >"$REPO/$TARGET"
check swapped-systems "$(expect_all)"

start pve-node-moved
awk '/^FROM [^ ]+$/ { held = $0; next } { print } held != "" { print held; held = "" }' "$BASE/$PVE" >"$REPO/$PVE"
check pve-node-moved "$(expect_all)"

start pve-node-swapped
release="$(grep '^FROM .* AS release$' "$BASE/$PVE")"
plain="$(grep '^FROM [^ ]*$' "$BASE/$PVE")"
awk -v release="$release" -v plain="$plain" '$0 == release { print plain; next } $0 == plain { print release; next }
  { print }' "$BASE/$PVE" >"$REPO/$PVE"
check pve-node-swapped "$(expect_all)"

start renamed-system
sed -i -E 's/ AS alma-9$/ AS alma-10/' "$REPO/$TARGET"
check renamed-system "$(expect_all)"

start removed-system
sed -i '/ AS debian-12$/d' "$REPO/$TARGET"
check removed-system "$(expect_all)"

start doubled-system
bump debian-12
line="$(grep ' AS debian-12$' "$REPO/$TARGET")"
echo "$line" >>"$REPO/$TARGET"
check doubled-system "$(expect_all)"

start mode-change
chmod +x "$REPO/$TARGET"
check mode-change "$(expect_all)"

start image-and-another-file
bump debian-12
echo "true" >>"$REPO/tests/run.sh"
check image-and-another-file "$(expect_all)"
grep -qx "Needs the integration suites: tests/run.sh" "$TMP/log-image-and-another-file" ||
  fail "image-and-another-file: the log doesn't name tests/run.sh"

start image-and-docs
bump debian-12
echo "More." >>"$REPO/docs/testing.md"
check image-and-docs "$(expect false '["debian-12"]' '["debian-12"]' '[]')"

start docs-only
echo "More." >>"$REPO/docs/testing.md"
check docs-only "$(expect_none)"

start moved-into-docs
git -C "$REPO" mv tests/run.sh docs/run.sh
check moved-into-docs "$(expect_all)"

start push
bump debian-12
check push "$(expect_all)" push

start manual-run
bump debian-12
check manual-run "$(expect_all)" workflow_dispatch

start bad-diff-base
bump debian-12
check_fails bad-diff-base DIFF_BASE=nope

# A git that fails only the -U0 diff of an image, after the list of files succeeded.
mkdir "$TMP/failing-git"
real_git="$(command -v git)"
cat >"$TMP/failing-git/git" <<EOF
#!/bin/sh
for arg in "\$@"; do [ "\$arg" = -U0 ] && exit 128; done
exec "$real_git" "\$@"
EOF
chmod +x "$TMP/failing-git/git"
start image-diff-fails
bump debian-12
check_fails image-diff-fails PATH="$TMP/failing-git:$PATH"

# The systems the script knows are the release stages of the real image (each FROM pinned to a digest), so a
# new system's image update can't be narrowed to a list that lacks it.
stages="$(sed -n -E 's/^FROM [^ ]+@sha256:[0-9a-f]{64} AS ([^ ]+)$/\1/p' "$ROOT/$TARGET" | sort)"
systems="$(sed -n -E 's/^updates_os=\[(.*)\]$/\1/p' "$TMP/out-push" | tr -d '"' | tr , '\n' | sort)"
if [ "$stages" = "$systems" ]; then
  echo "ok: the script's systems are the image's release stages"
else
  diff <(echo "$stages") <(echo "$systems") >&2 || true
  fail "the script's systems aren't the release stages of $TARGET"
fi

if [ "$failures" -gt 0 ]; then
  echo "$failures check(s) failed" >&2
  exit 1
fi
echo "All checks passed."
