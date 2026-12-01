"""requirements.yml pins every Ansible collection to one exact version (1.2.3), so CI, the release, the container
image and `make deps` all install the versions that were tested. A range, a missing version, a second entry for
a collection or an empty list fails here; Renovate moves the pins one pull request at a time.
Run with `make catalog-test`."""

import pathlib
import re

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parents[2]
PLAIN_VERSION = re.compile(r"\d+\.\d+\.\d+")


def pin_problems(text):
    """Return what is wrong with a requirements.yml's text, one sentence per problem (empty when it is fine)."""
    data = yaml.safe_load(text)
    collections = data.get("collections") if isinstance(data, dict) else None
    if not collections:
        return ["lists no collections"]
    problems, seen = [], set()
    for item in collections:
        name = item.get("name") if isinstance(item, dict) else None
        if not isinstance(name, str):
            problems.append(f"an entry has no name: {item!r}")
            continue
        if name in seen:
            problems.append(f"{name} appears twice")
        seen.add(name)
        version = item.get("version")
        if version is None:
            problems.append(f"{name} has no version")
        elif not isinstance(version, str) or not PLAIN_VERSION.fullmatch(version):
            problems.append(f"{name} is {version!r}, not a plain 1.2.3 version")
    return problems


def test_the_collections_are_pinned_exactly():
    assert pin_problems((ROOT / "requirements.yml").read_text()) == []


GOOD = """---
collections:
  - name: community.general
    version: "12.6.8"
  - name: ansible.posix
    version: "2.2.2"
"""


def test_a_good_file_passes():
    assert pin_problems(GOOD) == []


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("---\ncollections: []\n", "lists no collections"),
        ("---\n", "lists no collections"),
        ("---\nroles:\n  - name: x\n", "lists no collections"),
        (GOOD.replace('"12.6.8"', '">=12.0.0,<13.0.0"'), "community.general is '>=12.0.0,<13.0.0'"),
        (GOOD.replace('"12.6.8"', '">=12.6.8"'), "community.general is '>=12.6.8'"),
        (GOOD.replace('"12.6.8"', '"*"'), "community.general is '*'"),
        (GOOD.replace('    version: "12.6.8"\n', ""), "community.general has no version"),
        (GOOD.replace('"12.6.8"', '"12.6"'), "community.general is '12.6'"),
        (GOOD.replace('"12.6.8"', '"12.6.8-rc1"'), "community.general is '12.6.8-rc1'"),
        (GOOD.replace('"12.6.8"', '"v12.6.8"'), "community.general is 'v12.6.8'"),
        (GOOD.replace('"2.2.2"', "2.2"), "ansible.posix is 2.2"),
        (GOOD + '  - name: ansible.posix\n    version: "2.2.2"\n', "ansible.posix appears twice"),
        (GOOD + '  - version: "1.0.0"\n', "an entry has no name"),
    ],
)
def test_each_mistake_is_caught(text, expected):
    problems = pin_problems(text)
    assert any(expected in problem for problem in problems), problems
