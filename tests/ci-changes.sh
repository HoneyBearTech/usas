#!/usr/bin/env bash
# Works out which integration suites a CI run needs, for the changes job of .github/workflows/checks.yml.
# A push or a manual run needs every suite. A pull request needs none when it changes only files the suites never
# read (the list below), and only some when it just swaps base images of the test images for newer ones: every
# other file it changes is on that list, every changed line of tests/images/ubuntu-target/Dockerfile is the
# "FROM <image> AS <system>" line of one of the systems below (the same systems on the removed and the added
# lines), and every changed line of tests/images/pve-node/Dockerfile is a FROM line. Then a changed system runs
# only its own updates, baseline and Kubernetes jobs, a changed ubuntu-26.04 (the default system, which many
# tests use) runs everything, and a changed mock Proxmox node runs the playbooks job and its task coverage.
# Anything it doesn't recognise runs everything. A git command that fails fails the script, and so the changes
# job and the "Integration tests" check.
#
# Keep the lists below in step with the supported systems: the stages of tests/images/ubuntu-target/Dockerfile,
# and the releases tests/updates.sh, tests/baseline.sh and tests/kubernetes.sh test in CI. A new test that builds
# a test image needs a look here too. tests/ci-changes-test.sh checks the script (docs/testing.md).
#
# Environment:
#   EVENT          the event that started the run (github.event_name); only pull_request can skip anything
#   GITHUB_OUTPUT  the file the answers are added to (as GitHub Actions sets it; none: only the log)
#   DIFF_BASE      what the change is compared with (default HEAD^1: a pull request's checkout is the pull
#                  request merged into its base, so its first parent is the base)
#   DIFF_HEAD      the change (default HEAD)
# Run it in the repository. Answers: playbooks, updates, baseline and kubernetes (true or false: does the suite
# run), and updates_os, baseline_os and kubernetes_os (the JSON list of systems each of those jobs runs on).
# Needs bash 4 or newer (mapfile) and git.
set -euo pipefail

# The systems: the stages of tests/images/ubuntu-target/Dockerfile named after a release.
SYSTEMS=(ubuntu-22.04 ubuntu-24.04 ubuntu-26.04 debian-12 debian-13 centos-stream-9 centos-stream-10 rocky-9
  rocky-10 alma-9 alma-10)
# The updates job's releases: all of them.
UPDATES_OS=(ubuntu-22.04 ubuntu-24.04 ubuntu-26.04 debian-12 debian-13 centos-stream-9 centos-stream-10 rocky-9
  rocky-10 alma-9 alma-10)
# The baseline job's: tests/run.sh covers Ubuntu 26.04; these are the other releases the baseline supports.
BASELINE_OS=(ubuntu-22.04 ubuntu-24.04 debian-12 debian-13 centos-stream-9 centos-stream-10 rocky-9 rocky-10
  alma-9 alma-10)
# The Kubernetes job's.
KUBERNETES_OS=(ubuntu-26.04 debian-13 rocky-9)
# The system that runs everything when its base image changes.
DEFAULT_SYSTEM=ubuntu-26.04

TARGET_IMAGE=tests/images/ubuntu-target/Dockerfile
PVE_IMAGE=tests/images/pve-node/Dockerfile

EVENT="${EVENT:-}"
OUT="${GITHUB_OUTPUT:-/dev/null}"
DIFF_BASE="${DIFF_BASE:-HEAD^1}"
DIFF_HEAD="${DIFF_HEAD:-HEAD}"

# Writes the answers: playbooks (true or false), then the systems of the updates, baseline and Kubernetes jobs.
answer() {
  local playbooks="$1"; shift
  local -a updates=() baseline=() kubernetes=()
  local os
  for os in "${UPDATES_OS[@]}"; do if wanted "$os" "$@"; then updates+=("$os"); fi; done
  for os in "${BASELINE_OS[@]}"; do if wanted "$os" "$@"; then baseline+=("$os"); fi; done
  for os in "${KUBERNETES_OS[@]}"; do if wanted "$os" "$@"; then kubernetes+=("$os"); fi; done
  {
    echo "playbooks=$playbooks"
    echo "updates=$(yes_no "${#updates[@]}")"
    echo "baseline=$(yes_no "${#baseline[@]}")"
    echo "kubernetes=$(yes_no "${#kubernetes[@]}")"
    echo "updates_os=$(json "${updates[@]}")"
    echo "baseline_os=$(json "${baseline[@]}")"
    echo "kubernetes_os=$(json "${kubernetes[@]}")"
  } | tee -a "$OUT"
  exit 0
}

# Every suite, on every system.
everything() { answer true "${SYSTEMS[@]}"; }

# Is $1 one of the rest?
wanted() {
  local os="$1" one; shift
  for one in "$@"; do [ "$one" = "$os" ] && return 0; done
  return 1
}

yes_no() { if [ "$1" -gt 0 ]; then echo true; else echo false; fi; }

# A JSON list of the arguments (system names, which need no escaping).
json() {
  local list="" one
  for one in "$@"; do list+="${list:+,}\"$one\""; done
  echo "[$list]"
}

# git diff with the arguments given (DIFF_BASE, DIFF_HEAD and any path). A failure stops the script (non-zero
# exit, no answers), so the changes job fails rather than skip suites it couldn't check.
git_diff() {
  if ! git diff --no-renames --no-color --no-ext-diff "$@"; then
    echo "Can't compare $DIFF_BASE with $DIFF_HEAD: git diff failed, so nothing is decided." >&2
    exit 1
  fi
}

# The changed lines of one file, each with its + or -; nothing for a change with no lines (a mode change, a
# binary file).
changed_lines() {
  local diff
  diff="$(git_diff -U0 "$DIFF_BASE" "$DIFF_HEAD" -- "$1")" || exit 1
  awk '/^diff / { hunk = 0; next } /^@@/ { hunk = 1; next } hunk && /^[-+]/ { print }' <<<"$diff"
}

if [ "$EVENT" != pull_request ]; then
  echo "Not a pull request ($EVENT): every suite runs."
  everything
fi

# Any file not listed here runs every suite. --no-renames: a file moved onto the list still counts where it was.
names="$(git_diff --name-only "$DIFF_BASE" "$DIFF_HEAD")" || exit 1
files=()
if [ -n "$names" ]; then mapfile -t files <<<"$names"; fi
all=false
images=()
for file in "${files[@]}"; do
  case "$file" in
    "$TARGET_IMAGE" | "$PVE_IMAGE") images+=("$file") ;;
    webui/* | docs/* | tests/fuzz/* | tests/webui-*.sh | tests/webui_*.py) ;;
    .github/ISSUE_TEMPLATE/* | .github/PULL_REQUEST_TEMPLATE.md | .github/CODEOWNERS) ;;
    .github/workflows/codeql.yml | .github/workflows/dco.yml | .github/workflows/dependency-review.yml) ;;
    .github/workflows/fuzz.yml | .github/workflows/scorecard.yml) ;;
    */*) echo "Needs the integration suites: $file"; all=true ;;
    *.md | Dockerfile | start.ps1 | docker-compose.yml | renovate.json | LICENSE) ;;
    requirements-webui.* | requirements-fuzz.*) ;;
    *) echo "Needs the integration suites: $file"; all=true ;;
  esac
done
if [ "$all" = true ]; then everything; fi
if [ "${#images[@]}" -eq 0 ]; then
  echo "The change touches nothing the integration suites test."
  answer false
fi

# Only base images changed? The changed lines aren't echoed: they come from the pull request, and a line the
# runner reads as a workflow command must not reach the log.
playbooks=false
removed=()
added=()
for file in "${images[@]}"; do
  text="$(changed_lines "$file")" || exit 1
  lines=()
  if [ -n "$text" ]; then mapfile -t lines <<<"$text"; fi
  if [ "${#lines[@]}" -eq 0 ]; then
    echo "Needs the integration suites: $file (changed, but no line of it)"
    everything
  fi
  for line in "${lines[@]}"; do
    sign="${line:0:1}"
    text="${line:1}"
    if [ "$file" = "$PVE_IMAGE" ]; then
      if [[ ! "$text" =~ ^FROM[[:space:]] ]]; then
        echo "Needs the integration suites: $file (a changed line isn't a FROM line)"
        everything
      fi
      playbooks=true
      continue
    fi
    if [[ ! "$text" =~ ^FROM\ [^[:space:]]+\ AS\ ([^[:space:]]+)$ ]] || ! wanted "${BASH_REMATCH[1]}" "${SYSTEMS[@]}"; then
      echo "Needs the integration suites: $file (a changed line isn't a system's FROM line)"
      everything
    fi
    if [ "$sign" = - ]; then removed+=("${BASH_REMATCH[1]}"); else added+=("${BASH_REMATCH[1]}"); fi
  done
done

# The same systems, as many times each, on the removed and the added lines: no system added, removed, renamed or
# doubled.
removed_sorted="$(printf '%s\n' ${removed[@]+"${removed[@]}"} | sort)"
added_sorted="$(printf '%s\n' ${added[@]+"${added[@]}"} | sort)"
if [ "$removed_sorted" != "$added_sorted" ]; then
  echo "Needs the integration suites: $TARGET_IMAGE (adds, removes, renames or doubles a system)"
  everything
fi
changed=(${added[@]+"${added[@]}"})
if [ "${#changed[@]}" -gt 0 ]; then
  if wanted "$DEFAULT_SYSTEM" "${changed[@]}"; then
    echo "Needs the integration suites: $TARGET_IMAGE ($DEFAULT_SYSTEM, which many tests use)"
    everything
  fi
  echo "Only these systems' base images change: ${changed[*]}"
fi
if [ "$playbooks" = true ]; then echo "The mock Proxmox node's base image changes: the playbooks job runs."; fi
answer "$playbooks" ${changed[@]+"${changed[@]}"}
