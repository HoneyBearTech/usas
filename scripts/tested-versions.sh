#!/usr/bin/env bash
# Prints a Markdown section with the exact ansible-core and Ansible collection versions installed here, for
# the release notes: the release workflow runs it in the job that installs requirements-ci.txt and
# requirements.yml and runs the checks. The collections are the ones requirements.yml pins, each at the
# version Ansible loads (the first one on its collections path); it fails, before it prints anything, if that
# differs from the pin. Needs ansible-core, the collections, python3 with PyYAML (ansible-core brings it) and jq.
# Usage: scripts/tested-versions.sh   (from anywhere; reads the repository's ansible.cfg and requirements.yml)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

# "ansible [core 2.20.10]" on the first line.
core="$(ansible --version | sed -n '1s/^ansible \[core \([^]]*\)\].*/\1/p')"
python="$(ansible --version | sed -n 's/^ *python version = \([^ ]*\).*/\1/p')"
: "${core:?ansible --version printed no ansible-core version}" "${python:?ansible --version printed no Python version}"

# The pins, "name version" per line, read as YAML; a collection without a plain 1.2.3 version fails here.
pins="$(python3 - <<'PY'
import re
import sys

import yaml

with open("requirements.yml") as handle:
    collections = (yaml.safe_load(handle) or {}).get("collections") or []
if not collections:
    sys.exit("error: requirements.yml lists no collections")
for item in collections:
    name, version = str(item.get("name")), str(item.get("version"))
    if not re.fullmatch(r"[a-z0-9_]+\.[a-z0-9_]+", name) or not re.fullmatch(r"\d+\.\d+\.\d+", version):
        sys.exit(f"error: requirements.yml: {name} is not pinned to a plain 1.2.3 version (found {version})")
    print(name, version)
PY
)"
# Exits non-zero when it finds no collections at all; the loop below then names the missing ones.
installed="$(ansible-galaxy collection list --format json 2>/dev/null || echo "{}")"

# Every collection is checked against its pin before anything is printed, so a failure leaves no half a section.
rows=""
while read -r name pinned; do
  version="$(jq -r --arg n "$name" '[.[] | .[$n].version // empty] | first // empty' <<<"$installed")"
  if [[ -z "$version" ]]; then
    echo "error: collection $name is not installed (make deps, or ansible-galaxy collection install -r requirements.yml)" >&2
    exit 1
  fi
  if [[ "$version" != "$pinned" ]]; then
    echo "error: collection $name is $version here, but requirements.yml pins $pinned (make deps replaces it)" >&2
    exit 1
  fi
  rows+="| ${name} | ${version} |"$'\n'
done <<<"$pins"

cat <<EOF
## Tested with

The release's checks (lint, playbook syntax check, the web UI's unit tests) ran with these versions:
ansible-core as pinned in \`requirements-ci.txt\`, and the collections at the exact versions \`requirements.yml\`
pins. The script that writes this section fails if an installed collection differs from its pin, so a release
only lists versions it was checked with.

| Component | Version |
| --- | --- |
| ansible-core | ${core} |
${rows}| Python (control node in CI) | ${python} |
EOF
