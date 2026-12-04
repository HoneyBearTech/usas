"""The inventory and the Vault the UI writes: readable by Ansible, user values never templated."""

import json
import os
import shutil
import stat
import subprocess
from dataclasses import replace
from pathlib import Path

import pytest
from usas_web.main import create_app
from usas_web.readings import Plain
from usas_web.schema import Schema
from usas_web.store import Config, ReadUnsafe, Store, Unsafe, dump_yaml, is_default, load_yaml, write_private

from .conftest import REPO, TOKEN_SECRET

ANSIBLE = shutil.which("ansible") or str(Path(os.sys.executable).with_name("ansible"))


@pytest.fixture
def store(settings):
    settings.data_dir.mkdir(parents=True)
    return Store(settings, Schema(REPO))


def sample(store) -> Config:
    config = Config()
    config.values.update({
        "pve_api_host": "pve.example.lan", "pve_node": "pve-1", "admin_user": "sysadmin",
        "timezone": "{{ lookup('pipe', 'touch /tmp/pwned') }}",  # can't come from the form; must stay data
        "ssh_port": 22, "net_dns": ["10.0.0.1"], "firewall_allow": [{"port": "80", "proto": "tcp"}],
        "admin_extra_ssh_keys": ["ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFAKE extra@laptop"],
    })
    config.secrets.update({"vault_admin_password": "p {{ w }}", "vault_pve_api_token_id": "automation",
                           "vault_pve_api_token_secret": TOKEN_SECRET})
    config.node_addresses = {"pve-1": "10.0.0.2"}
    config.servers = [
        {"name": "web-01", "ansible_host": "10.0.0.11", "pve_vmid": 4001, "vm_cores": 4, "vm_memory_mb": None,
         "firewall_ports": [{"port": "443", "proto": "tcp"}]},
        {"name": "db-01", "ansible_host": "10.0.0.12", "pve_vmid": 4002, "firewall_ports": []},
    ]
    return config


def test_round_trip(store):
    config = sample(store)
    store.save(config)
    loaded = store.load()
    assert loaded.values["pve_api_host"] == "pve.example.lan"
    assert loaded.values["firewall_allow"] == [{"port": "80", "proto": "tcp"}]
    assert loaded.secrets == config.secrets
    assert loaded.node_addresses == {"pve-1": "10.0.0.2"}
    assert loaded.servers[0] == {"name": "web-01", "ansible_host": "10.0.0.11", "pve_vmid": 4001, "vm_cores": 4,
                                 "firewall_ports": [{"port": "443", "proto": "tcp"}]}
    assert loaded.servers[1]["firewall_ports"] == []
    assert "ssh_port" not in loaded.values  # equal to the role default, so left out
    text = store.settings.inventory_file.read_text()
    assert "fail2ban_webhook_url" not in text and "mail_relay_password" not in text  # not saved, so not referred to
    config.secrets["vault_fail2ban_webhook_url"] = "https://ntfy.example.com/x?auth=tk"
    store.save(config)
    assert store.load().secrets == config.secrets
    text = store.settings.inventory_file.read_text()
    assert "fail2ban_webhook_url: '{{ vault_fail2ban_webhook_url }}'" in text and "auth=tk" not in text
    assert "mail_relay_password" not in text
    assert store.host_names() >= {"web-01", "db-01", "pve-1", "all", "servers"}


def test_files_are_private_and_the_vault_is_encrypted(store, settings):
    store.save(sample(store))
    for path in (settings.inventory_file, settings.vault_file, settings.vault_password_file):
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
    vault = settings.vault_file.read_text()
    assert vault.startswith("$ANSIBLE_VAULT;1.1;AES256")
    assert TOKEN_SECRET not in vault and TOKEN_SECRET not in settings.inventory_file.read_text()


def test_user_values_are_tagged_unsafe(store, settings):
    store.save(sample(store))
    text = settings.inventory_file.read_text()
    assert "timezone: !unsafe '{{ lookup(''pipe'', ''touch /tmp/pwned'') }}'" in text
    assert "admin_password: '{{ vault_admin_password }}'" in text
    assert "firewall_allow: '{{ webui_firewall_allow + (webui_firewall_allow_host | default([])) }}'" in text


def test_the_keys_url_placeholder_is_left_for_ansible(store, settings):
    # The Keys URL may hold {{ github_user }}: it's written as a template so the roles fill it in, but only when
    # the whole URL matches the field's pattern; any other template text stays data.
    config = sample(store)
    config.values.update({"github_user": "octocat", "github_keys_url": "http://mirror.lan/{{ github_user }}.keys"})
    store.save(config)
    text = settings.inventory_file.read_text()
    assert "github_keys_url: http://mirror.lan/{{ github_user }}.keys" in text
    assert store.load().values["github_keys_url"] == "http://mirror.lan/{{ github_user }}.keys"
    for url in ("http://mirror.lan/{{ lookup('pipe', 'id') }}.keys", "http://mirror.lan/{{ github_user }}{{ x }}",
                "http://mirror.lan/{% if 1 %}{{ github_user }}{% endif %}"):
        config.values["github_keys_url"] = url
        store.save(config)
        assert "github_keys_url: !unsafe " in settings.inventory_file.read_text(), url


@pytest.mark.skipif(not Path(ANSIBLE).exists(), reason="ansible isn't installed")
def test_ansible_fills_in_the_keys_url_placeholder(store, settings, tmp_path):
    config = sample(store)
    config.values.update({"github_user": "octocat", "github_keys_url": "http://mirror.lan/{{ github_user }}.keys"})
    store.save(config)
    env = {**os.environ, "ANSIBLE_CONFIG": str(REPO / "ansible.cfg")}
    result = subprocess.run(
        [ANSIBLE, "-i", str(settings.inventory_file), "--vault-password-file", str(settings.vault_password_file),
         "web-01", "-c", "local", "-m", "ansible.builtin.debug", "-a", "var=github_keys_url"],
        capture_output=True, text=True, env=env, cwd=tmp_path, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "http://mirror.lan/octocat.keys" in result.stdout


def test_the_ui_key_is_authorized_unless_turned_off(store, settings):
    settings.ssh_dir.mkdir()
    settings.ssh_key.with_suffix(".pub").write_text("ssh-ed25519 AAAAUIKEY ubuntu-server-auto-setup-webui\n")
    config = sample(store)
    store.save(config)
    assert "AAAAUIKEY" in settings.inventory_file.read_text()
    loaded = store.load()
    assert loaded.authorize_ui_key and loaded.values["admin_extra_ssh_keys"] == config.values["admin_extra_ssh_keys"]
    loaded.authorize_ui_key, loaded.ui_switch_changed = False, True  # unticked on the Defaults page
    store.save(loaded)
    assert "AAAAUIKEY" not in settings.inventory_file.read_text()
    assert store.load().authorize_ui_key is False


@pytest.mark.skipif(not Path(ANSIBLE).exists(), reason="ansible isn't installed")
def test_ansible_reads_the_inventory_without_templating_user_values(store, settings, tmp_path):
    store.save(sample(store))
    env = {**os.environ, "ANSIBLE_CONFIG": str(REPO / "ansible.cfg")}
    result = subprocess.run(
        [ANSIBLE, "-i", str(settings.inventory_file), "--vault-password-file", str(settings.vault_password_file),
         "web-01", "-c", "local", "-m", "ansible.builtin.debug",
         "-a", "msg={{ [timezone, admin_password, firewall_allow | length, pve_api_token_id, ansible_user] }}"],
        capture_output=True, text=True, env=env, cwd=tmp_path, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    out = result.stdout
    assert "lookup('pipe', 'touch /tmp/pwned')" in out and "p {{ w }}" in out
    assert "automation" in out and "sysadmin" in out
    assert not Path("/tmp/pwned").exists()


@pytest.mark.skipif(not Path(ANSIBLE).exists(), reason="ansible isn't installed")
def test_ansible_reads_text_that_looks_like_a_number_as_text(store, settings, tmp_path):
    # Ansible types an !unsafe scalar as if it had no quotes: an all-digit admin password became an int, and
    # provisioning stopped at "admin_password | length".
    config = sample(store)
    config.values["timezone"] = "0123"
    config.secrets["vault_admin_password"] = "123456"
    store.save(config)
    env = {**os.environ, "ANSIBLE_CONFIG": str(REPO / "ansible.cfg")}
    result = subprocess.run(
        [ANSIBLE, "-i", str(settings.inventory_file), "--vault-password-file", str(settings.vault_password_file),
         "web-01", "-c", "local", "-m", "ansible.builtin.debug",
         "-a", "msg={{ [admin_password, admin_password | type_debug, ansible_become_password | type_debug,"
               " timezone, timezone | type_debug] | join(',') }}"],
        capture_output=True, text=True, env=env, cwd=tmp_path, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert '"msg": "123456,str,str,0123,str"' in result.stdout


def test_a_vault_with_values_ansible_would_misread_is_written_again(store, settings):
    old = "---\nvault_admin_password: !unsafe '123456'\nvault_pve_api_token_id: !unsafe 'automation'\n"
    write_private(settings.vault_file, store._vault().encrypt(old.encode()))
    assert store.repair_secrets() is True
    plain = store._vault().decrypt(settings.vault_file.read_bytes()).decode()
    assert "vault_admin_password: '123456'" in plain and "vault_pve_api_token_id: !unsafe 'automation'" in plain
    assert store.read_secrets() == {"vault_admin_password": "123456", "vault_pve_api_token_id": "automation"}
    assert store.repair_secrets() is False  # nothing left to repair
    settings.vault_file.unlink()
    assert store.repair_secrets() is False


def test_a_configured_vault_password_file_must_exist(settings, tmp_path):
    custom = replace(settings, vault_password_file=tmp_path / "secret")
    custom.data_dir.mkdir(parents=True)
    store = Store(custom, Schema(REPO))
    with pytest.raises(RuntimeError, match="doesn't exist"):
        store.vault_password()
    (tmp_path / "secret").write_text("\n")
    with pytest.raises(RuntimeError, match="empty"):
        store.vault_password()
    (tmp_path / "secret").write_text("from a docker secret\n")
    assert store.vault_password() == b"from a docker secret"


def test_load_without_files(store):
    config = store.load()
    assert config.values == {} and config.servers == [] and config.secrets == {}


def test_yaml_helpers(tmp_path):
    text = dump_yaml({"a": Unsafe("{{ x }}"), "b": "{{ y }}", "c": [Unsafe("z")]})
    assert "a: !unsafe '{{ x }}'" in text and "b: '{{ y }}'" in text
    assert load_yaml(text) == {"a": "{{ x }}", "b": "{{ y }}", "c": ["z"]}
    # Text that would load as an int, an octal int, a float, a bool or null can't hold Jinja: plain strings.
    looks_typed = {"n": Unsafe("123456"), "o": Unsafe("0123"), "f": Unsafe("1.5"), "t": Unsafe("true"),
                   "y": Unsafe("yes"), "z": Unsafe("null"), "s": Unsafe("10.0.0.1")}
    text = dump_yaml(looks_typed)
    assert "n: '123456'" in text and "o: '0123'" in text and "f: '1.5'" in text and "t: 'true'" in text
    assert "y: 'yes'" in text and "z: 'null'" in text and "s: !unsafe '10.0.0.1'" in text
    assert load_yaml(text) == {k: str(v) for k, v in looks_typed.items()}
    path = tmp_path / "sub" / "f"
    write_private(path, "one")
    write_private(path, b"two")
    assert path.read_text() == "two" and stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in path.parent.iterdir()] == ["f"]


def test_servers_on_several_nodes(store):
    config = sample(store)
    config.servers[1]["pve_node"] = "pve-2"
    config.node_addresses = {"pve-1": "10.0.0.2", "pve-2": "10.0.0.3", "pve-old": "10.0.0.4", "pve-none": ""}
    store.save(config)
    inventory = load_yaml(store.settings.inventory_file.read_text())
    nodes = inventory["all"]["children"]["proxmox_nodes"]["hosts"]
    assert nodes == {"pve-1": {"ansible_host": "10.0.0.2", "ansible_user": "root"},
                     "pve-2": {"ansible_host": "10.0.0.3", "ansible_user": "root"},
                     "pve-old": {"ansible_host": "10.0.0.4", "ansible_user": "root"}}
    assert "pve_node: !unsafe 'pve-2'" in store.settings.inventory_file.read_text()
    loaded = store.load()
    assert loaded.servers[1]["pve_node"] == "pve-2" and "pve_node" not in loaded.servers[0]
    assert loaded.nodes_in_use() == ["pve-1", "pve-2"]
    assert loaded.node_names() == ["pve-1", "pve-2", "pve-old"]
    assert {"pve-1", "pve-2", "pve-old"} <= store.host_names()


def test_spread_groups_and_extra_disks_round_trip(store):
    config = sample(store)
    disks = [{"size_gb": 100, "label": "longhorn", "mount": "/var/lib/longhorn"},
             {"size_gb": 50, "storage": "fast-ssd", "label": "pg", "mount": "/srv/pg", "fs": "xfs"}]
    config.servers[0].update(vm_spread_group="k8s-lab-servers", vm_extra_disks=disks)
    store.save(config)
    text = store.settings.inventory_file.read_text()
    assert "vm_spread_group: !unsafe 'k8s-lab-servers'" in text and "label: !unsafe 'longhorn'" in text
    loaded = store.load()
    assert loaded.servers[0]["vm_spread_group"] == "k8s-lab-servers"
    assert loaded.servers[0]["vm_extra_disks"] == disks
    assert "kept" not in loaded.servers[0] and "vm_extra_disks" not in loaded.servers[1]


def test_spread_groups_and_extra_disks_set_by_hand_are_kept(store, settings):
    """A value the fields can't show stays as it was written, through the server's "kept"."""
    store.save(sample(store))
    inventory = load_yaml(settings.inventory_file.read_text())
    hosts = inventory["all"]["children"]["servers"]["hosts"]
    hosts["web-01"]["vm_spread_group"] = "{{ spread_name }}"
    hosts["web-01"]["vm_extra_disks"] = [{"size_gb": "100", "label": "data", "mount": "/srv/data"}]
    hosts["db-01"]["vm_extra_disks"] = "{{ db_disks }}"
    write_private(settings.inventory_file, dump_yaml(inventory))
    loaded = store.load()
    assert loaded.servers[0]["kept"] == {"vm_spread_group": "{{ spread_name }}",
                                         "vm_extra_disks": [{"size_gb": "100", "label": "data", "mount": "/srv/data"}]}
    assert "vm_spread_group" not in loaded.servers[0]
    assert loaded.servers[1]["kept"] == {"vm_extra_disks": "{{ db_disks }}"}
    store.save(loaded)
    assert load_yaml(settings.inventory_file.read_text())["all"]["children"]["servers"]["hosts"] == hosts
    # A value entered in the field replaces what was kept.
    loaded.servers[1]["vm_extra_disks"] = [{"size_gb": 10, "label": "db", "mount": "/srv/db"}]
    store.save(loaded)
    again = store.load().servers[1]
    assert again["vm_extra_disks"] == [{"size_gb": 10, "label": "db", "mount": "/srv/db"}] and "kept" not in again


def test_variables_set_in_host_vars(store, settings):
    folder = settings.inventory_file.parent / "host_vars"
    assert store.host_vars_set("web-01") == set()
    (folder / "db-01").mkdir(parents=True)
    (folder / "web-01.yml").write_text("vm_spread_group: lab\n")
    (folder / "web-01.yaml").write_text("- not a mapping\n")
    (folder / "db-01" / "disks.yml").write_text("vm_extra_disks: []\n")
    (folder / "db-01" / "vault").write_text("$ANSIBLE_VAULT;1.1;AES256\n6162\n")
    (folder / "db-01" / "notes.txt").write_text("vm_cores: 4\n")
    (folder / "db-01" / "bad.yml").write_text("a: [\n")
    assert store.host_vars_set("web-01") == {"vm_spread_group"}
    assert store.host_vars_set("db-01") == {"vm_extra_disks"}
    assert store.host_vars_set("../host_vars/web-01") == store.host_vars_set(".hidden") == set()


def test_an_inventory_from_before_0_7_0_keeps_its_names_until_the_rules_change(store, settings):
    # What the web UI wrote before 0.7.0: the group ubuntu_servers, ufw_* names, the point release field.
    store.save(sample(store))
    settings.inventory_file.write_text(dump_yaml({"all": {
        "vars": {"pve_api_host": "pve.example.lan", "ubuntu_point_release": "26.04.1", "ufw_ssh_limit": False,
                 "ufw_ssh_sources": ["10.0.0.0/8"], "webui_ufw_allow": [{"port": "80", "proto": "tcp"}],
                 "ufw_allow": "{{ webui_ufw_allow + (webui_ufw_allow_host | default([])) }}"},
        "children": {"ubuntu_servers": {"hosts": {"web-01": {
            "ansible_host": "10.0.0.11", "pve_vmid": 4001,
            "webui_ufw_allow_host": [{"port": "443", "proto": "tcp"}]}}}}}}))
    config = store.load()
    assert config.values["firewall_ssh_limit"] is False and config.values["firewall_ssh_sources"] == ["10.0.0.0/8"]
    assert config.values["firewall_allow"] == [{"port": "80", "proto": "tcp"}]
    assert config.servers[0]["firewall_ports"] == [{"port": "443", "proto": "tcp"}]
    store.save(config)
    text = settings.inventory_file.read_text()
    assert "ubuntu_servers" not in text and "firewall_" not in text
    inventory = load_yaml(text)["all"]
    # Unchanged, every variable stays under the name it was read by: the playbooks read the same.
    assert inventory["vars"]["ubuntu_point_release"] == "26.04.1"
    assert inventory["vars"]["ufw_ssh_limit"] is False and inventory["vars"]["ufw_ssh_sources"] == ["10.0.0.0/8"]
    assert inventory["vars"]["ufw_allow"] == "{{ webui_ufw_allow + (webui_ufw_allow_host | default([])) }}"
    assert inventory["children"]["servers"]["hosts"]["web-01"]["webui_ufw_allow_host"] == [
        {"port": "443", "proto": "tcp"}]
    # The rules changed on the Hardening page are the UI's under the new names, each server's own with them; the
    # SSH limit changed stays under its old name, which a server's own ufw_ssh_limit overrides.
    config = store.load()
    config.values["firewall_allow"] = [{"port": "81", "proto": "tcp"}]
    config.values["firewall_ssh_limit"] = True
    config.values["firewall_ssh_sources"] = ["10.1.0.0/16"]
    store.save(config)
    inventory = load_yaml(settings.inventory_file.read_text())["all"]
    combined = "{{ webui_firewall_allow + (webui_firewall_allow_host | default([])) }}"
    assert inventory["vars"]["firewall_allow"] == combined and "ufw_allow" not in inventory["vars"]
    assert inventory["vars"]["webui_firewall_allow"] == [{"port": "81", "proto": "tcp"}]
    assert "webui_ufw_allow" not in inventory["vars"]
    host = inventory["children"]["servers"]["hosts"]["web-01"]
    assert host["webui_firewall_allow_host"] == [{"port": "443", "proto": "tcp"}] and "webui_ufw_allow_host" not in host
    assert "ufw_ssh_limit" not in inventory["vars"]  # the default: the role's applies, and a server's own
    assert inventory["vars"]["ufw_ssh_sources"] == ["10.1.0.0/16"] and "firewall_ssh_sources" not in inventory["vars"]
    # Rules set by hand under the old name, without the UI's split, are kept too.
    settings.inventory_file.write_text(dump_yaml({"all": {"vars": {"ufw_allow": [{"port": "22", "proto": "tcp"}]}}}))
    assert store.load().values["firewall_allow"] == [{"port": "22", "proto": "tcp"}]


def test_a_server_and_the_default_os(store, settings):
    config = sample(store)
    config.values["vm_os"] = "ubuntu-24.04"
    config.servers[1]["vm_os"] = "ubuntu-22.04"
    store.save(config)
    inventory = load_yaml(settings.inventory_file.read_text())["all"]
    hosts = inventory["children"]["servers"]["hosts"]
    assert inventory["vars"]["vm_os"] == "ubuntu-24.04" and "vm_os" not in hosts["web-01"]
    assert hosts["db-01"]["vm_os"] == "ubuntu-22.04"
    loaded = store.load()
    assert loaded.values["vm_os"] == "ubuntu-24.04" and loaded.servers[1]["vm_os"] == "ubuntu-22.04"
    # The role's default isn't written.
    config.values["vm_os"] = "ubuntu-26.04"
    store.save(config)
    assert "vm_os" not in load_yaml(settings.inventory_file.read_text())["all"]["vars"]


def test_the_app_repairs_the_vault_when_it_starts(store, settings, caplog):
    old = "---\nvault_admin_password: !unsafe '123456'\n"
    write_private(settings.vault_file, store._vault().encrypt(old.encode()))
    with caplog.at_level("INFO", logger="usas_web"):
        create_app(settings)
    assert "Rewrote the Vault" in caplog.text
    assert "vault_admin_password: '123456'" in store._vault().decrypt(settings.vault_file.read_bytes()).decode()


# --- Values set by hand keep the form they were written in (readings.Plain and Unsafe) -------------------------

HAND_WRITTEN = """\
all:
  vars:
    pve_api_host: pve.example.lan
    pve_node: pve-1
    admin_user: sysadmin
    timezone: "{{ 'Etc/' ~ 'UTC' }}"
    github_user: !unsafe '{{ not_filled_in }}'
    net_dns: ["10.0.0.1", "{{ dns_two }}", !unsafe '{{ literal_dns }}']
    vm_disk_encryption: "{{ encrypt_all }}"
    admin_sudo_nopasswd: "false"
    firewall_ssh_limit: 1
    hardening_sysctl_enabled: 0
    admin_extra_ssh_keys: "{{ my_keys }}"
    firewall_allow: "{{ my_rules }}"
    webui_authorize_ui_key: "off"
  children:
    proxmox_nodes:
      hosts:
        pve-1: {ansible_host: "{{ node_address }}", ansible_user: root}
    servers:
      hosts:
        web-01:
          ansible_host: "{{ '10.0.0.' ~ 11 }}"
          pve_vmid: 4001
          pve_node: !unsafe '{{ literal_node }}'
          vm_spread_group: "{{ spread_name }}"
          vm_extra_nics: "{{ web_nics }}"
          net_gateway: ""
          webui_firewall_allow_host: [{port: "443", proto: tcp}]
      children:
        k8s_lab:
          vars:
            k8s_api_vip: "{{ lab_vip }}"
            k8s_server_taint: "false"
            k8s_api_sources: [!unsafe '{{ literal_source }}']
            lab_extra: "{{ 1 + 1 }}"
          children:
            k8s_lab_servers:
              vars: {member_var: "{{ 2 + 2 }}"}
              hosts: {web-01: {}}
            k8s_lab_agents: {hosts: {}}
"""


def write_by_hand(settings, text: str = HAND_WRITTEN) -> None:
    settings.inventory_file.parent.mkdir(parents=True, exist_ok=True)
    write_private(settings.inventory_file, text)


def test_strings_load_with_the_form_they_were_written_in():
    data = load_yaml("a: plain\nb: !unsafe '{{ x }}'\nc: [\"{{ y }}\", !unsafe 'z']\nd: 1\n")
    assert type(data["a"]) is Plain and type(data["b"]) is ReadUnsafe
    assert [type(v) for v in data["c"]] == [Plain, ReadUnsafe] and data["d"] == 1
    text = dump_yaml(data)
    assert "a: plain" in text and "b: !unsafe '{{ x }}'" in text and "- '{{ y }}'" in text and "- !unsafe 'z'" in text
    # A copy made by str(), a string method or a JSON round trip is plain str: written as !unsafe (fail closed).
    from usas_web.store import _mark
    for copy in (str(data["c"][0]), data["c"][0].strip(), json.loads(json.dumps(data))["c"][0], f"{data['a']}"):
        assert type(_mark(copy)) is Unsafe
    assert _mark(data["c"]) == data["c"] and type(_mark(data["c"])[0]) is Plain


def test_an_unchanged_inventory_is_written_back_as_it_was_read(store, settings):
    write_by_hand(settings)
    config = store.load()
    assert type(config.values["timezone"]) is Plain and type(config.values["github_user"]) is ReadUnsafe
    assert config.servers[0]["kept"] == {"vm_spread_group": "{{ spread_name }}", "vm_extra_nics": "{{ web_nics }}",
                                         "net_gateway": ""}
    store.save(config)
    saved = load_yaml(settings.inventory_file.read_text())["all"]
    original = load_yaml(HAND_WRITTEN)["all"]
    values = saved["vars"]
    for name in ("timezone", "github_user", "net_dns", "vm_disk_encryption", "admin_sudo_nopasswd",
                 "firewall_ssh_limit", "hardening_sysctl_enabled", "admin_extra_ssh_keys", "webui_authorize_ui_key"):
        assert values[name] == original["vars"][name], name
        assert _forms(values[name]) == _forms(original["vars"][name]), name
    # A template set by hand as the rules for every server stays where it is, without the servers' own rules.
    assert values["firewall_allow"] == "{{ my_rules }}" and type(values["firewall_allow"]) is Plain
    assert "webui_firewall_allow" not in values
    node = saved["children"]["proxmox_nodes"]["hosts"]["pve-1"]
    assert type(node["ansible_host"]) is Plain
    host = saved["children"]["servers"]["hosts"]["web-01"]
    for name in ("ansible_host", "pve_node", "vm_spread_group", "vm_extra_nics", "net_gateway"):
        expected = original["children"]["servers"]["hosts"]["web-01"][name]
        assert host[name] == expected and type(host[name]) is type(expected), name
    lab = saved["children"]["servers"]["children"]["k8s_lab"]
    expected = original["children"]["servers"]["children"]["k8s_lab"]
    assert _forms(lab["vars"]) == _forms(expected["vars"])
    assert _forms(lab["children"]["k8s_lab_servers"]["vars"]) == _forms(expected["children"]["k8s_lab_servers"]["vars"])
    # Loaded and saved again: nothing changes.
    before = settings.inventory_file.read_text()
    store.save(store.load())
    assert settings.inventory_file.read_text() == before


def _forms(value):
    """A value with each string's form (Plain or Unsafe) beside it."""
    if isinstance(value, list):
        return [_forms(v) for v in value]
    if isinstance(value, dict):
        return {str(k): _forms(v) for k, v in value.items()}
    return (type(value).__name__, value)


def test_values_typed_or_built_by_the_ui_are_written_unsafe_wherever_they_go(store, settings):
    """Anything not read from the inventory (a plain str) is !unsafe: settings, lists, server rows, cluster
    settings, node addresses."""
    write_by_hand(settings)
    config = store.load()
    typed = "{{ lookup('pipe', 'id') }}"
    config.values.update(timezone=typed, net_dns=["10.0.0.1", typed], vm_disk_encryption=typed,
                         admin_extra_ssh_keys=[typed], firewall_allow=[{"port": typed, "proto": "tcp"}])
    config.authorize_ui_key = typed
    config.servers[0].update(ansible_host=typed, pve_node=typed, vm_os=typed, vm_extra_disks=[{"label": typed}],
                             firewall_ports=[{"port": typed}])
    config.servers[0].pop("kept")
    config.node_addresses["pve-1"] = typed
    config.clusters[0].values["k8s_api_vip"] = typed
    config.clusters[0].extra_vars.pop("k8s_api_vip")
    store.save(config)
    text = settings.inventory_file.read_text()
    saved = load_yaml(text)["all"]

    def strings(value):
        if isinstance(value, list):
            return [s for v in value for s in strings(v)]
        if isinstance(value, dict):
            return [s for v in value.values() for s in strings(v)]
        return [value] if isinstance(value, str) and value == typed else []

    found = strings(saved)
    assert len(found) == 13 and all(type(s) is ReadUnsafe for s in found)


@pytest.mark.skipif(not Path(ANSIBLE).exists(), reason="ansible isn't installed")
def test_ansible_fills_in_kept_templates_and_never_the_unsafe_ones(store, settings, tmp_path):
    write_by_hand(settings)
    config = store.load()
    config.secrets.update({"vault_admin_password": "pw", "vault_pve_api_token_id": "automation",
                           "vault_pve_api_token_secret": TOKEN_SECRET})
    store.save(config)
    # What the templates refer to, set by hand beside the inventory (the UI keeps only the variables it knows).
    (settings.inventory_file.parent / "group_vars" / "all" / "hand.yml").write_text(
        "encrypt_all: true\ndns_two: 10.0.0.2\nmy_keys: []\nmy_rules: [{port: '8080', proto: tcp}]\n"
        "web_nics: []\nspread_name: lab\nnode_address: 10.0.0.2\nlab_vip: 10.0.0.50\n")
    env = {**os.environ, "ANSIBLE_CONFIG": str(REPO / "ansible.cfg")}
    result = subprocess.run(
        [ANSIBLE, "-i", str(settings.inventory_file), "--vault-password-file", str(settings.vault_password_file),
         "web-01", "-c", "local", "-m", "ansible.builtin.debug",
         "-a", "msg={{ [timezone, github_user, net_dns, vm_disk_encryption, admin_sudo_nopasswd, firewall_allow,"
               " pve_node, lab_extra, k8s_api_sources, member_var] | to_json }}"],
        capture_output=True, text=True, env=env, cwd=tmp_path, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    msg = json.loads(json.loads(result.stdout.split(" => ", 1)[1])["msg"])
    assert msg == ["Etc/UTC", "{{ not_filled_in }}", ["10.0.0.1", "10.0.0.2", "{{ literal_dns }}"], True, "false",
                   [{"port": "8080", "proto": "tcp"}], "{{ literal_node }}", 2,
                   ["{{ literal_source }}"], 4]


def test_a_value_equal_to_the_default_but_of_another_type_is_kept():
    assert is_default(False, False) and is_default([], []) and is_default("x", "x") and is_default(Plain("x"), "x")
    assert not is_default(0, False) and not is_default(1, True) and not is_default("false", False)
    assert not is_default(1.0, 1) and not is_default(None, "") and not is_default([0], [False])
    assert not is_default({"a": 1}, {"a": True}) and is_default({"a": [1]}, {"a": [1]})
    # Text marked !unsafe (or typed) equal to a template default would become that template if left out.
    assert not is_default(Unsafe("{{ x }}"), "{{ x }}") and not is_default("{{ x }}", "{{ x }}")
    assert is_default(Plain("{{ x }}"), "{{ x }}")


def test_hand_written_lists_are_kept_and_the_ui_key_added_where_it_can_be(store, settings):
    settings.ssh_dir.mkdir()
    settings.ssh_key.with_suffix(".pub").write_text("ssh-ed25519 AAAAUIKEY ubuntu-server-auto-setup-webui\n")
    write_by_hand(settings)
    config = store.load()
    assert config.values["admin_extra_ssh_keys"] == "{{ my_keys }}"  # not split into characters
    assert config.values["firewall_allow"] == "{{ my_rules }}" and config.authorize_ui_key == "off"
    store.save(config)
    assert "AAAAUIKEY" not in settings.inventory_file.read_text()  # read as off; a template can't take it anyway
    config.authorize_ui_key, config.ui_switch_changed = True, True  # On chosen on the Defaults page
    config.values["admin_extra_ssh_keys"] = [Plain("{{ more_keys }}"), "ssh-ed25519 AAAAUIKEY ubuntu-server"]
    store.save(config)
    keys = load_yaml(settings.inventory_file.read_text())["all"]["vars"]["admin_extra_ssh_keys"]
    assert keys == ["ssh-ed25519 AAAAUIKEY ubuntu-server-auto-setup-webui", "{{ more_keys }}",
                    "ssh-ed25519 AAAAUIKEY ubuntu-server"]
    assert [type(k) for k in keys] == [ReadUnsafe, Plain, ReadUnsafe]
    assert store.load().values["admin_extra_ssh_keys"] == ["{{ more_keys }}", "ssh-ed25519 AAAAUIKEY ubuntu-server"]


def test_firewall_rules_set_by_hand_under_either_name_are_the_rules(store, settings):
    write_by_hand(settings, dump_yaml({"all": {"vars": {"firewall_allow": [{"port": "22", "proto": "tcp"}],
                                                        "webui_firewall_allow": [{"port": "80", "proto": "tcp"}]}}}))
    assert store.load().values["firewall_allow"] == [{"port": "22", "proto": "tcp"}]  # what the playbooks read
    write_by_hand(settings, dump_yaml({"all": {"vars": {"ufw_allow": "{{ old_rules }}"}}}))
    config = store.load()
    assert config.values["firewall_allow"] == "{{ old_rules }}"
    store.save(config)
    saved = load_yaml(settings.inventory_file.read_text())["all"]["vars"]
    assert saved["ufw_allow"] == "{{ old_rules }}" and type(saved["ufw_allow"]) is Plain
    assert "webui_firewall_allow" not in saved and "firewall_allow" not in saved
    write_by_hand(settings, dump_yaml({"all": {"vars": {
        "firewall_allow": "{{ webui_firewall_allow + (webui_firewall_allow_host | default([])) }}"}}}))
    assert store.load().values["firewall_allow"] == []


def test_extra_network_cards_set_by_hand_are_kept_with_their_gateway(store, settings):
    store.save(sample(store))
    inventory = load_yaml(settings.inventory_file.read_text())
    hosts = inventory["all"]["children"]["servers"]["hosts"]
    hosts["web-01"].update(vm_extra_nics=["{{ nic_one }}"], net_gateway="")
    hosts["db-01"].update(vm_extra_nics=[{"bridge": "vmbr1", "mode": "dhcp", "queues": 4}])
    write_private(settings.inventory_file, dump_yaml(inventory))
    loaded = store.load()
    assert loaded.servers[0]["kept"] == {"vm_extra_nics": ["{{ nic_one }}"], "net_gateway": ""}
    assert loaded.servers[1]["kept"] == {"vm_extra_nics": [{"bridge": "vmbr1", "mode": "dhcp", "queues": 4}]}
    store.save(loaded)
    assert load_yaml(settings.inventory_file.read_text())["all"]["children"]["servers"]["hosts"] == hosts
    # Cards the field reads are the field's: an extra card with the default route sets net_gateway "" itself.
    loaded.servers[0].pop("kept")
    loaded.servers[0]["vm_extra_nics"] = [{"mode": "static", "bridge": "vmbr1", "address": "10.1.0.5", "prefix": 24,
                                           "gateway": "10.1.0.1"}]
    store.save(loaded)
    again = store.load()
    assert "kept" not in again.servers[0] and again.servers[0]["vm_extra_nics"][0]["gateway"] == "10.1.0.1"
    assert load_yaml(settings.inventory_file.read_text())["all"]["children"]["servers"]["hosts"]["web-01"][
        "net_gateway"] == ""
