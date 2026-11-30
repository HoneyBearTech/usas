"""Which servers set their own SSH key settings (keysettings.py), with a stand-in for ansible-inventory: the
comparison with all's values, failures, the time limit, unreadable output, and when an answer is reused."""

import json
import logging
import os
from dataclasses import replace

import pytest
from usas_web import keysettings as ks
from usas_web.config import from_env

from .conftest import REPO, TOKEN_SECRET


def printed(hostvars, all_vars=None):
    """What the stand-in prints for both calls: the hosts' merged variables (--list) and all's own (--export)."""
    data = {"_meta": {"hostvars": hostvars}, "all": {"children": ["ungrouped"]}}
    if all_vars is not None:
        data["all"]["vars"] = all_vars
    return json.dumps(data)


@pytest.fixture
def env(tmp_path):
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "FAKE_INVENTORY_CALLS": str(tmp_path / "calls")}


@pytest.fixture
def check(tmp_path, fake_inventory, env):
    settings = replace(from_env({"USAS_PROJECT_DIR": str(REPO), "USAS_DATA_DIR": str(tmp_path / "data")}),
                       ansible_inventory=str(fake_inventory))
    settings.inventory_file.parent.mkdir(parents=True)
    settings.inventory_file.write_text("all:\n  hosts:\n    web-00:\n")
    settings.vault_password_file.write_text("vault password\n")
    found = ks.KeySettingsCheck(settings, lambda: dict(env))
    found.now = 1000.0
    found.clock = lambda: found.now
    return found


def calls(env):
    try:
        with open(env["FAKE_INVENTORY_CALLS"]) as fh:
            return fh.read().splitlines()
    except FileNotFoundError:
        return []


def test_a_server_sets_its_own_when_its_value_isnt_alls(check, env):
    env["FAKE_INVENTORY_OUTPUT"] = printed({
        "plain": {"github_user": "octocat", "admin_extra_ssh_keys": ["a"], "vm_cores": 4},
        "same": {"github_user": "octocat", "admin_extra_ssh_keys": ["a"]},  # set again, to all's value
        "other-user": {"github_user": "someone-else", "admin_extra_ssh_keys": ["a"]},
        "other-keys": {"github_user": "octocat", "admin_extra_ssh_keys": ["a", "b"]},
        "not-in-all": {"github_user": "octocat", "ssh_keys_exclusive": False},
        "no-vars": {},
    }, {"github_user": "octocat", "admin_extra_ssh_keys": ["a"], "vault_admin_password": "s3cret"})
    found = check.check()
    assert found.checked and found.hosts == {"other-user": {"github_user"}, "other-keys": {"admin_extra_ssh_keys"},
                                             "not-in-all": {"ssh_keys_exclusive"}}
    assert found.own(["plain", "other-keys", "missing", "not-in-all"]) == ["other-keys", "not-in-all"]
    # Both answers, from the saved inventory with the Vault password file (never the password itself).
    inventory, vault = str(check.settings.inventory_file), str(check.settings.vault_password_file)
    assert sorted(calls(env)) == [f"-i {inventory} --vault-password-file {vault} --list",
                                  f"-i {inventory} --vault-password-file {vault} --list --export"]
    assert all("vault password" not in c for c in calls(env))
    # Only which variables each host sets is kept: no values.
    assert "s3cret" not in repr(found) and "someone-else" not in repr(found)


def test_alls_values_are_compared_with_hosts_yml(check, env):
    # hosts.yml gives all the Defaults page's values; a group_vars/all file may override them.
    check.settings.inventory_file.write_text(
        "all:\n  vars:\n    github_user: !unsafe 'octocat'\n    admin_extra_ssh_keys:\n      - !unsafe 'a'\n"
        "    webui_authorize_ui_key: true\n    vm_cores: 2\n  hosts:\n    web-00:\n")
    same = {"github_user": "octocat", "admin_extra_ssh_keys": ["a"], "webui_authorize_ui_key": True, "vm_cores": 4}
    env["FAKE_INVENTORY_OUTPUT"] = printed({"web-00": same}, same)
    found = check.check()
    assert found.all_differs == frozenset() and found.own(["web-00"]) == []
    for changes, expected in (({"github_user": "someone-else"}, {"github_user"}),
                              ({"admin_extra_ssh_keys": ["a", "b"]}, {"admin_extra_ssh_keys"}),
                              ({"webui_authorize_ui_key": False, "ssh_keys_exclusive": False},
                               {"webui_authorize_ui_key", "ssh_keys_exclusive"}),  # one hosts.yml doesn't set
                              ({"vm_cores": 8}, set())):
        everywhere = {**same, **changes}
        env["FAKE_INVENTORY_OUTPUT"] = printed({"web-00": everywhere}, everywhere)
        found = check.check(fresh=True)
        assert found.all_differs == expected and found.own(["web-00"]) == [], changes
        assert "someone-else" not in repr(found)
    # One hosts.yml sets that Ansible's all doesn't have (it can't, but the comparison goes both ways).
    env["FAKE_INVENTORY_OUTPUT"] = printed({}, {"admin_extra_ssh_keys": ["a"], "webui_authorize_ui_key": True})
    assert check.check(fresh=True).all_differs == {"github_user"}


@pytest.mark.parametrize("text", ["all: [unclosed\n", b"\xff\xfe"])
def test_a_hosts_yml_that_cant_be_read_is_a_failure(check, env, text):
    if isinstance(text, bytes):
        check.settings.inventory_file.write_bytes(text)
    else:
        check.settings.inventory_file.write_text(text)
    assert check.check().own(["web-00"]) is None
    assert calls(env) == []


def test_all_without_vars_means_every_key_variable_is_a_servers_own(check, env):
    env["FAKE_INVENTORY_OUTPUT"] = printed({"web-00": {"github_user": "octocat"}, "web-01": {"vm_cores": 2}})
    assert check.check().own(["web-00", "web-01"]) == ["web-00"]


def test_a_run_inventory_is_read_too(check, env, tmp_path):
    extra = tmp_path / "run.inventory.yml"
    extra.write_text("all:\n  hosts:\n    vm-101:\n")
    check.check((extra,))
    assert calls(env)[0].startswith(f"-i {check.settings.inventory_file} -i {extra} --vault-password-file")


def test_no_inventory_yet_is_no_servers(check, env):
    check.settings.inventory_file.unlink()
    assert check.check().own(["web-00"]) == []
    assert calls(env) == []


@pytest.mark.parametrize("output", ["not json", "[]", '{"_meta": {}}', '{"_meta": {"hostvars": []}, "all": {}}',
                                    '{"_meta": {"hostvars": {}}, "all": {"vars": []}}',
                                    '{"_meta": {"hostvars": {"web-00": "x"}}, "all": {}}', "\xff"])
def test_unreadable_output_is_a_failure(check, env, output):
    env["FAKE_INVENTORY_OUTPUT"] = output
    found = check.check()
    assert not found.checked and found.own(["web-00"]) is None


def test_a_failure_says_nothing_ansible_inventory_printed(check, env, caplog):
    env["FAKE_INVENTORY_RC"] = "2"
    env["FAKE_INVENTORY_OUTPUT"] = printed({"web-00": {"vault_admin_password": "s3cret"}})
    with caplog.at_level(logging.DEBUG, logger="usas_web"):
        found = check.check()
    assert found.own(["web-00"]) is None
    assert caplog.messages == [f"{ks.FAILED} ansible-inventory exited with 2."]
    assert TOKEN_SECRET not in caplog.text and "s3cret" not in caplog.text  # its stderr and stdout


def test_a_program_that_doesnt_start_is_a_failure(check, tmp_path):
    check.command = str(tmp_path / "no-such-program")
    assert check.check().own(["web-00"]) is None


def test_ansible_inventory_has_a_time_limit(check, env, caplog):
    check.timeout = 0.5
    env["FAKE_INVENTORY_DELAY"] = "20"
    with caplog.at_level(logging.WARNING, logger="usas_web"):
        found = check.check()
    assert found.own(["web-00"]) is None
    assert caplog.messages == [f"{ks.FAILED} ansible-inventory took longer than 0.5 seconds."]


def test_an_answer_is_reused_while_nothing_it_reads_changed(check, env):
    env["FAKE_INVENTORY_OUTPUT"] = printed({"web-00": {"github_user": "someone-else"}}, {"github_user": "octocat"})
    assert check.check().own(["web-00"]) == ["web-00"]
    assert check.check().own(["web-00"]) == ["web-00"]
    check.now += 3600
    assert check.check().own(["web-00"]) == ["web-00"]
    assert len(calls(env)) == 2  # one check, both answers
    folder = check.settings.inventory_file.parent
    changes = [  # each with whether it asks again
        (lambda: check.settings.inventory_file.write_text("all:\n  hosts:\n    web-00:\n    web-01:\n"), True),
        (lambda: (folder / "group_vars" / "lab").mkdir(parents=True), False),  # an empty folder changes nothing
        (lambda: (folder / "group_vars" / "lab" / "keys.yml").write_text("github_user: lab\n"), True),
        (lambda: (folder / "group_vars" / "lab.yml").write_text("github_user: lab\n"), True),
        (lambda: (folder / "host_vars").mkdir(), False),
        (lambda: (folder / "host_vars" / "web-00.yml").write_text("github_user: x\n"), True),
        (lambda: (folder / "host_vars" / "web-00.yml").write_text("github_user: y\n"), True),  # same size
        (lambda: check.settings.vault_password_file.write_text("another password\n"), True),
    ]
    expected = len(calls(env))
    for i, (change, asks) in enumerate(changes):
        change()
        check.check()
        check.check()
        expected += 2 if asks else 0
        assert len(calls(env)) == expected, i
    # fresh: asked again, whatever was kept.
    check.check(fresh=True)
    assert len(calls(env)) == expected + 2


def test_a_change_during_the_check_asks_again(check, env, tmp_path):
    env["FAKE_INVENTORY_OUTPUT"] = printed({})
    original = check.environment

    def while_it_runs():  # the inventory is saved while ansible-inventory reads it
        check.settings.inventory_file.write_text("all:\n  hosts:\n    web-09:\n")
        return original()

    check.environment = while_it_runs
    check.check()
    check.environment = original
    check.check()
    assert len(calls(env)) == 4


def test_a_failure_is_shown_again_only_briefly(check, env):
    def checks():  # the --list calls: when one fails, the --export call beside it may be stopped before it starts
        return len([c for c in calls(env) if not c.endswith("--export")])

    env["FAKE_INVENTORY_RC"] = "1"
    assert check.check().own(["web-00"]) is None
    assert check.check().own(["web-00"]) is None
    assert checks() == 1  # the failure, shown again
    env["FAKE_INVENTORY_RC"] = "0"
    assert check.check(fresh=True).own(["web-00"]) == []  # Try again, and the start of a run: asked again
    env["FAKE_INVENTORY_RC"] = "1"
    check.check(fresh=True)
    check.now += ks.FAILED_TTL + 1
    assert check.check().own(["web-00"]) is None
    assert checks() == 4


def test_only_a_few_answers_are_kept(check, env, tmp_path):
    for i in range(ks.KEPT + 3):
        extra = tmp_path / f"run-{i}.inventory.yml"
        extra.write_text(f"all:\n  hosts:\n    vm-{i}:\n")
        check.check((extra,))
    assert len(check._kept) == ks.KEPT


def test_the_real_ansible_inventory_command_is_the_default():
    assert from_env({}).ansible_inventory == "ansible-inventory"
    assert from_env({"USAS_ANSIBLE_INVENTORY": "/opt/ansible-inventory"}).ansible_inventory == "/opt/ansible-inventory"


def test_a_values_unsafe_tag_isnt_a_difference(check, env):
    wrapped = {"github_user": {"__ansible_unsafe": "octocat"}, "admin_extra_ssh_keys": [{"__ansible_unsafe": "a"}]}
    env["FAKE_INVENTORY_OUTPUT"] = printed(
        {"web-00": {"github_user": "octocat", "admin_extra_ssh_keys": ["a"]}},  # written by hand without the tag
        wrapped)
    check.settings.inventory_file.write_text(
        "all:\n  vars:\n    github_user: !unsafe 'octocat'\n    admin_extra_ssh_keys:\n      - !unsafe 'a'\n")
    found = check.check()
    assert found.all_differs == frozenset() and found.own(["web-00"]) == []
    assert ks.plain({"a": {"__ansible_unsafe": "x"}, "b": {"c": 1}}) == {"a": "x", "b": {"c": 1}}
