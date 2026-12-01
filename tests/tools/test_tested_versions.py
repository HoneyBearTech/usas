"""scripts/tested-versions.sh writes the release notes' "Tested with" section from requirements.yml's pins, and
fails, before it prints anything, when an installed collection's version differs from its pin, so a release can't
list versions it didn't test with. Run here against stand-in `ansible` and `ansible-galaxy` commands.
Run with `make catalog-test`."""

import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts" / "tested-versions.sh"
PINS = {c["name"]: c["version"] for c in yaml.safe_load((ROOT / "requirements.yml").read_text())["collections"]}

pytestmark = pytest.mark.skipif(shutil.which("jq") is None, reason="needs jq")

ANSIBLE = """#!/bin/sh
echo "ansible [core 2.20.10]"
echo "  python version = 3.12.1 (main) [GCC 13.2.0]"
"""
GALAXY = """#!/bin/sh
cat "$FAKE_COLLECTIONS"
"""


def run(tmp_path, installed, requirements=None):
    """Run the script with stand-in commands that report `installed` ({name: version}); (code, stdout, stderr)."""
    bindir = tmp_path / "bin"
    bindir.mkdir()
    for name, body in (("ansible", ANSIBLE), ("ansible-galaxy", GALAXY)):
        (bindir / name).write_text(body)
        (bindir / name).chmod(bindir.stat().st_mode | stat.S_IXUSR)
    (bindir / "python3").write_text(f'#!/bin/sh\nexec "{sys.executable}" "$@"\n')  # the interpreter that has PyYAML
    (bindir / "python3").chmod(0o755)
    listing = tmp_path / "collections.json"
    listing.write_text(json.dumps({"/x/ansible_collections": {n: {"version": v} for n, v in installed.items()}}))
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, root / "scripts" / SCRIPT.name)
    shutil.copy(ROOT / "requirements.yml", root / "requirements.yml")
    if requirements is not None:
        (root / "requirements.yml").write_text(requirements)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "FAKE_COLLECTIONS": str(listing)}
    done = subprocess.run(
        [str(root / "scripts" / SCRIPT.name)], env=env, capture_output=True, text=True, check=False
    )
    return done.returncode, done.stdout, done.stderr


def test_matching_versions_are_listed(tmp_path):
    code, out, err = run(tmp_path, PINS)
    assert code == 0, err
    assert "| ansible-core | 2.20.10 |" in out
    for name, version in PINS.items():
        assert f"| {name} | {version} |" in out
    assert "| Python (control node in CI) | 3.12.1 |" in out
    assert "pins" in out


def test_a_different_version_fails_before_printing(tmp_path):
    code, out, err = run(tmp_path, {**PINS, "community.general": "13.0.0"})
    assert code == 1
    assert out == ""
    assert "community.general is 13.0.0 here, but requirements.yml pins" in err


def test_an_older_version_fails_too(tmp_path):
    name = next(iter(PINS))
    code, out, err = run(tmp_path, {**PINS, name: "0.0.1"})
    assert (code, out) == (1, "")
    assert f"{name} is 0.0.1 here" in err


def test_a_missing_collection_fails(tmp_path):
    name = next(iter(PINS))
    code, out, err = run(tmp_path, {n: v for n, v in PINS.items() if n != name})
    assert (code, out) == (1, "")
    assert f"collection {name} is not installed" in err


def test_a_range_in_requirements_fails(tmp_path):
    ranged = "---\ncollections:\n  - name: ansible.posix\n    version: \">=2.0.0,<3.0.0\"\n"
    code, out, err = run(tmp_path, PINS, ranged)
    assert (code, out) == (1, "")
    assert "ansible.posix is not pinned to a plain 1.2.3 version" in err


def test_no_collections_fails(tmp_path):
    code, out, err = run(tmp_path, PINS, "---\ncollections: []\n")
    assert (code, out) == (1, "")
    assert "lists no collections" in err
