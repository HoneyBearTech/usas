"""A value stored in the inventory that a save didn't change on its page is written back exactly as stored: its
value, its type, whether it is a template or !unsafe, and that it is there at all (even at the role default)."""

import json
import os
import subprocess
from pathlib import Path

import pytest
from usas_web import clusters, status, vmplan
from usas_web import main as m
from usas_web.readings import Plain
from usas_web.store import dump_yaml, load_yaml, write_private

from .conftest import PROXMOX, REPO, TOKEN_SECRET, configure, post
from .test_app import fake_pve
from .test_kept import (
    all_vars,
    browser_form,
    forms,
    get,
    hand_edit,
    hand_edit_server,
    save_untouched,
    server_host,
    servers_form,
)
from .test_store import ANSIBLE

VERSION = "v1.36.5+k3s1"
COMBINED = "{{ webui_firewall_allow + (webui_firewall_allow_host | default([])) }}"


def inventory(settings) -> dict:
    return load_yaml(settings.inventory_file.read_text())


def hand_edit_inventory(settings, edit) -> None:
    data = inventory(settings)
    edit(data)
    write_private(settings.inventory_file, dump_yaml(data))


def hand_edit_raw(settings, **lines: str) -> None:
    """Sets all's vars in hosts.yml to YAML written by hand as it is (text tagged !unsafe, say)."""
    text = settings.inventory_file.read_text()
    data = load_yaml(text)
    for name in lines:
        data["all"]["vars"].pop(name, None)
    text = dump_yaml(data)
    added = "".join(f"    {name}: {value}\n" for name, value in lines.items())
    write_private(settings.inventory_file, text.replace("all:\n  vars:\n", "all:\n  vars:\n" + added, 1))


def add_cluster(ui) -> None:
    r = post(ui, "/clusters", {"cluster_count": "1", "clusters-0-original": "", "clusters-0-name": "lab",
                               "clusters-0-k8s_version": VERSION})
    assert r.status_code == 200, r.json()


def cluster_vars(settings, name="lab") -> dict:
    return inventory(settings)["all"]["children"]["servers"]["children"][f"k8s_{name}"].get("vars") or {}


def save_every_page(ui) -> None:
    for section in ("proxmox", "defaults", "hardening", "updates"):
        save_untouched(ui, section)
    r = post(ui, "/servers", servers_form(ui))
    assert r.status_code == 200, r.json()


def ansible_var(settings, tmp_path, host: str, expression: str):
    """What Ansible reads for expression on host from the saved inventory."""
    env = {**os.environ, "ANSIBLE_CONFIG": str(REPO / "ansible.cfg")}
    result = subprocess.run(
        [ANSIBLE, "-i", str(settings.inventory_file), "--vault-password-file", str(settings.vault_password_file),
         host, "-c", "local", "-m", "ansible.builtin.debug", "-a", "msg={{ " + expression + " | to_json }}"],
        capture_output=True, text=True, env=env, cwd=tmp_path, check=False)
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(json.loads(result.stdout.split(" => ", 1)[1])["msg"])


needs_ansible = pytest.mark.skipif(not Path(ANSIBLE).exists(), reason="ansible isn't installed")


# --- 1. A value kept because unchanged is written even at the role default --------------------------------------


def test_values_at_the_default_set_by_hand_stay_until_changed(ui, settings):
    configure(ui)
    add_cluster(ui)
    hand_edit(settings, firewall_ssh_limit=True, admin_sudo_nopasswd=False)
    hand_edit_server(settings, "web-00", vm_extra_nics=[], net_mode="static")
    hand_edit_inventory(settings, lambda d: d["all"]["children"]["servers"]["children"]["k8s_lab"]["vars"].update(
        k8s_secrets_encryption=True))
    save_every_page(ui)
    r = post(ui, "/clusters", {"cluster_count": "1", "clusters-0-original": "lab", "clusters-0-name": "lab",
                               "clusters-0-k8s_secrets_encryption__shown": "1",
                               "clusters-0-k8s_secrets_encryption": "on"})
    assert r.status_code == 200, r.json()
    saved = all_vars(settings)
    assert saved["firewall_ssh_limit"] is True and saved["admin_sudo_nopasswd"] is False
    host = server_host(settings, "web-00")
    assert host["vm_extra_nics"] == [] and host["net_mode"] == "static"
    assert cluster_vars(settings)["k8s_secrets_encryption"] is True
    # Changed to the default on its page, a value is left out, as before.
    form = browser_form(get(ui, "/api/hardening").json())
    form.pop("firewall_ssh_limit")  # unticked
    assert post(ui, "/hardening", {**form, "action": "save"}).status_code == 200
    assert all_vars(settings)["firewall_ssh_limit"] is False
    save_untouched(ui, "hardening", firewall_ssh_limit="on")
    assert "firewall_ssh_limit" not in all_vars(settings)


# --- 2. Text tagged !unsafe is written back as read -------------------------------------------------------------


def test_text_tagged_unsafe_keeps_its_tag_and_so_its_type(ui, settings):
    configure(ui)
    hand_edit_raw(settings, pve_api_port="!unsafe '0123'", admin_sudo_nopasswd="!unsafe 'true'")
    save_every_page(ui)
    text = settings.inventory_file.read_text()
    assert "pve_api_port: !unsafe '0123'" in text and "admin_sudo_nopasswd: !unsafe 'true'" in text
    # Text typed in a form that would load as another type is still written as a quoted string.
    save_untouched(ui, "defaults", timezone="Etc/UTC", github_user="0123")
    assert type(all_vars(settings)["github_user"]) is Plain and all_vars(settings)["github_user"] == "0123"


# --- 3. Variables the UI has no field for -----------------------------------------------------------------------


@needs_ansible
def test_variables_without_a_field_are_kept_for_the_templates_that_use_them(ui, settings, tmp_path):
    configure(ui)
    hand_edit(settings, admin_user="sysadmin", encrypt_all=True,
              vm_disk_encryption=Plain("{{ encrypt_all | default(false) }}"), ubuntu_release="24.04",
              vm_disk_passphrase=Plain("{{ vault_custom_recovery }}"))
    save_every_page(ui)
    saved = all_vars(settings)
    assert saved["encrypt_all"] is True and saved["ubuntu_release"] == "24.04"
    assert forms(saved["vm_disk_passphrase"]) == ("Plain", "{{ vault_custom_recovery }}")
    assert ansible_var(settings, tmp_path, "web-00", "vm_disk_encryption") is True


def test_a_passphrase_saved_on_the_page_replaces_one_set_by_hand(ui, settings):
    configure(ui)
    hand_edit(settings, vm_disk_passphrase=Plain("{{ vault_custom_recovery }}"))
    save_untouched(ui, "defaults", vm_disk_passphrase="correct horse staple 1")
    assert all_vars(settings)["vm_disk_passphrase"] == "{{ vault_disk_passphrase }}"


def test_the_nodes_user_set_by_hand_as_a_template_stays_one(ui, settings):
    configure(ui)
    hand_edit(settings, pve_ssh_user=Plain("{{ node_user_from_elsewhere }}"))
    r = post(ui, "/ssh", {"action": "address", "node": "pve-1", "node_address": "10.0.0.2"})
    assert r.status_code == 200, r.json()
    node = inventory(settings)["all"]["children"]["proxmox_nodes"]["hosts"]["pve-1"]
    assert forms(node["ansible_user"]) == ("Plain", "{{ node_user_from_elsewhere }}")
    assert forms(all_vars(settings)["pve_ssh_user"]) == ("Plain", "{{ node_user_from_elsewhere }}")


def test_a_servers_variables_without_a_column_are_kept(ui, settings):
    configure(ui)
    hand_edit_server(settings, "web-00", ufw_ssh_limit=False, my_note=Plain("{{ x }}"))
    r = post(ui, "/servers", servers_form(ui))
    assert r.status_code == 200, r.json()
    host = server_host(settings, "web-00")
    assert host["ufw_ssh_limit"] is False and forms(host["my_note"]) == ("Plain", "{{ x }}")


# --- 4. Firewall rules set by hand --------------------------------------------------------------------------------


@needs_ansible
def test_firewall_rules_set_by_hand_never_take_a_servers_leftover_rules(ui, settings, tmp_path):
    configure(ui)  # web-00 has 443/tcp of its own
    hand_edit(settings, firewall_allow=[], admin_user="sysadmin")
    assert ansible_var(settings, tmp_path, "web-00", "firewall_allow") == []
    save_every_page(ui)
    assert all_vars(settings)["firewall_allow"] == []
    assert ansible_var(settings, tmp_path, "web-00", "firewall_allow") == []
    # A list set by hand: still just the list.
    hand_edit(settings, firewall_allow=[{"port": "22", "proto": "tcp"}])
    save_every_page(ui)
    assert ansible_var(settings, tmp_path, "web-00", "firewall_allow") == [{"port": "22", "proto": "tcp"}]
    # Changed on the Hardening page, the rules would be the UI's, with web-00's own left over: refused (see
    # test_unrelated_saves), and nothing changes.
    r = post(ui, "/hardening", {**browser_form(get(ui, "/api/hardening").json()), "action": "save",
                                "firewall_allow": "80/tcp"})
    assert r.status_code == 422 and "web-00" in r.json()["errors"]["firewall_allow"]
    assert ansible_var(settings, tmp_path, "web-00", "firewall_allow") == [{"port": "22", "proto": "tcp"}]


def test_an_unsafe_copy_of_the_ui_template_is_text_not_the_uis_rules(ui, settings):
    configure(ui)
    hand_edit(settings, webui_firewall_allow=[{"port": "23", "proto": "tcp"}])
    hand_edit_raw(settings, firewall_allow=f"!unsafe '{COMBINED}'")
    data = get(ui, "/api/hardening").json()
    assert data["values"]["firewall_allow"] == COMBINED and "firewall_allow" in data["notes"]
    save_every_page(ui)
    saved = all_vars(settings)
    assert forms(saved["firewall_allow"]) == ("ReadUnsafe", COMBINED)
    assert saved["webui_firewall_allow"] == [{"port": "23", "proto": "tcp"}]


def test_a_template_of_the_rules_naming_the_uis_variable_is_kept_as_written(ui, settings):
    configure(ui)
    variant = "{{ webui_firewall_allow + [{'port': '8080', 'proto': 'tcp'}] }}"
    hand_edit(settings, firewall_allow=Plain(variant), webui_firewall_allow=[{"port": "23", "proto": "tcp"}])
    save_every_page(ui)
    saved = all_vars(settings)
    assert forms(saved["firewall_allow"]) == ("Plain", variant)
    assert saved["webui_firewall_allow"] == [{"port": "23", "proto": "tcp"}]  # not a copy of the template


def test_rules_under_the_old_name_set_by_hand_stay_there(ui, settings):
    configure(ui)
    data = inventory(settings)
    data["all"]["vars"].pop("firewall_allow")
    data["all"]["vars"].pop("webui_firewall_allow")
    data["all"]["vars"]["ufw_allow"] = [{"port": "22", "proto": "tcp"}]
    write_private(settings.inventory_file, dump_yaml(data))
    save_every_page(ui)
    saved = all_vars(settings)
    assert saved["ufw_allow"] == [{"port": "22", "proto": "tcp"}] and "firewall_allow" not in saved


def test_the_servers_note_says_their_rules_wait_for_the_rules_set_by_hand(ui, settings):
    configure(ui)
    hand_edit(settings, firewall_allow=[])
    notes = get(ui, "/api/servers").json()["notes"][0]
    assert "firewall_allow is set by hand" in notes["firewall_ports"]


# --- 5. The web UI's own switch -----------------------------------------------------------------------------------


@pytest.mark.parametrize("written", [None, "", 0.0, "f", "n", " true", "{{ x }}"])
def test_the_ui_key_is_added_only_where_the_switch_clearly_asks_for_it(ui, settings, written):
    configure(ui)
    assert post(ui, "/ssh", {"action": "generate"}).status_code == 200
    key = ui.get("/api/ssh").json()["public_key"]
    assert key in str(all_vars(settings)["admin_extra_ssh_keys"])
    hand_edit(settings, webui_authorize_ui_key=Plain(written) if isinstance(written, str) else written,
              admin_extra_ssh_keys=[])
    data = get(ui, "/api/defaults").json()
    assert "the web UI reads it as off" in data["notes"]["authorize_ui_key"]["message"]
    save_every_page(ui)
    assert all_vars(settings)["admin_extra_ssh_keys"] == []


def test_defaults_save_with_the_ui_key_set_by_hand(ui, settings):
    configure(ui)
    hand_edit(settings, webui_authorize_ui_key="yes")
    data = get(ui, "/api/defaults").json()
    assert "the web UI reads it as on" in data["notes"]["authorize_ui_key"]["message"]
    save_untouched(ui, "defaults")
    assert all_vars(settings)["webui_authorize_ui_key"] == "yes"


# --- 12. Renames ---------------------------------------------------------------------------------------------------


def test_renaming_a_server_keeps_what_was_set_by_hand_for_it(ui, settings):
    configure(ui)
    add_cluster(ui)
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-k8s_cluster": "lab", "servers-0-k8s_role": "server"}))
    assert r.status_code == 200, r.json()
    hand_edit_inventory(settings, lambda d: d["all"]["children"]["servers"]["children"]["k8s_lab"]["children"][
        "k8s_lab_servers"]["hosts"].update({"web-00": {"node_label": "fast"}}))
    hand_edit_server(settings, "web-00", vm_extra_nics=[], my_note="kept")
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-name": "web-10"}))
    assert r.status_code == 200, r.json()
    host = server_host(settings, "web-10")
    assert host["vm_extra_nics"] == [] and host["my_note"] == "kept"
    members = inventory(settings)["all"]["children"]["servers"]["children"]["k8s_lab"]["children"]["k8s_lab_servers"]
    assert members["hosts"] == {"web-10": {"node_label": "fast"}}


def test_two_servers_swapping_names_keep_their_own_values(ui, settings):
    configure(ui, servers=2)
    hand_edit_server(settings, "web-00", my_note="was web-00")
    hand_edit_server(settings, "web-01", my_note="was web-01")
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-name": "web-01", "servers-1-name": "web-00",
                                                 "servers-0-ansible_host": "10.0.0.11",
                                                 "servers-1-ansible_host": "10.0.0.10"}))
    assert r.status_code == 200, r.json()
    assert server_host(settings, "web-01")["my_note"] == "was web-00"
    assert server_host(settings, "web-00")["my_note"] == "was web-01"



def test_a_server_and_its_cluster_membership_survive_two_clusters_swapping_names(ui, settings):
    configure(ui, servers=2)
    r = post(ui, "/clusters", {"cluster_count": "2", "clusters-0-original": "", "clusters-0-name": "red",
                               "clusters-1-original": "", "clusters-1-name": "blue",
                               "clusters-0-k8s_version": VERSION, "clusters-1-k8s_version": VERSION})
    assert r.status_code == 200, r.json()
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-k8s_cluster": "red", "servers-0-k8s_role": "server",
                                                 "servers-1-k8s_cluster": "blue", "servers-1-k8s_role": "server"}))
    assert r.status_code == 200, r.json()
    store = ui.app_state.store
    config = store.load()
    config.secrets.update(vault_k8s_token_red="red-token", vault_k8s_token_blue="blue-token")
    store.save(config)
    r = post(ui, "/clusters", {"cluster_count": "2", "clusters-0-original": "red", "clusters-0-name": "blue",
                               "clusters-1-original": "blue", "clusters-1-name": "red"})
    assert r.status_code == 200, r.json()
    config = store.load()
    assert {s["name"]: s["k8s_cluster"] for s in config.servers} == {"web-00": "blue", "web-01": "red"}
    assert config.secrets["vault_k8s_token_blue"] == "red-token"
    assert config.secrets["vault_k8s_token_red"] == "blue-token"


def test_two_rows_naming_the_same_saved_cluster_dont_both_take_its_values(ui, settings):
    configure(ui)
    add_cluster(ui)
    hand_edit_inventory(settings, lambda d: d["all"]["children"]["servers"]["children"]["k8s_lab"]["vars"].update(
        lab_extra="only once"))
    r = post(ui, "/clusters", {"cluster_count": "2", "clusters-0-original": "lab", "clusters-0-name": "lab",
                               "clusters-1-original": "lab", "clusters-1-name": "lab2",
                               "clusters-1-k8s_version": VERSION})
    assert r.status_code == 200, r.json()
    groups = inventory(settings)["all"]["children"]["servers"]["children"]
    assert groups["k8s_lab"]["vars"]["lab_extra"] == "only once" and "lab_extra" not in groups["k8s_lab2"]["vars"]


# --- 6. The UI's key and extra keys set by hand as a template ----------------------------------------------------


def test_the_ui_key_isnt_counted_for_extra_keys_set_as_a_template(ui, settings, monkeypatch):
    configure(ui)
    assert post(ui, "/ssh", {"action": "generate"}).status_code == 200
    hand_edit(settings, admin_extra_ssh_keys=Plain("{{ my_keys }}"))
    r = post(ui, "/defaults", {"action": "preview", "github_user": "", "github_keys_url": "",
                               "admin_extra_ssh_keys": "{{ my_keys }}"})
    assert r.status_code == 200, r.json()
    assert not any("web UI" in str(k) for k in r.json()["keys"]["keys"]), r.json()["keys"]
    fake_pve(monkeypatch)
    plan = {"vmid": ["101"], "preset": "full", "vm-101-address": "10.0.0.51", "vm-101-user": "ubuntu"}
    r = post(ui, "/vms/plan", plan)
    assert r.status_code == 422 and "locking it out" in r.json()["errors"]["selection"]


# --- 7. A switch left out of a form -------------------------------------------------------------------------------


def test_a_switch_left_out_of_a_form_is_kept_and_one_sent_unticked_is_off(ui, settings):
    configure(ui)
    save_untouched(ui, "hardening", admin_sudo_nopasswd="on")
    assert all_vars(settings)["admin_sudo_nopasswd"] is True
    r = post(ui, "/hardening", {"action": "save", "fail2ban_maxretry": "7"})  # an API client's partial form
    assert r.status_code == 200, r.json()
    saved = all_vars(settings)
    assert saved["admin_sudo_nopasswd"] is True and saved["fail2ban_maxretry"] == 7
    r = post(ui, "/hardening", {"action": "save", "admin_sudo_nopasswd__shown": "1"})
    assert r.status_code == 200 and "admin_sudo_nopasswd" not in all_vars(settings)  # off, the default
    r = post(ui, "/defaults", {"action": "save"})
    assert r.status_code == 200 and all_vars(settings)["webui_authorize_ui_key"] is True
    r = post(ui, "/defaults", {"action": "save", "authorize_ui_key__shown": "1"})
    assert r.status_code == 200 and all_vars(settings)["webui_authorize_ui_key"] is False


# --- 8. The UI's own Proxmox calls ---------------------------------------------------------------------------------


@pytest.mark.parametrize("variable", ["pve_api_port", "pve_api_host"])
def test_the_ui_doesnt_call_proxmox_where_a_template_says(ui, settings, monkeypatch, variable):
    configure(ui)
    hand_edit(settings, **{variable: Plain("{{ from_elsewhere }}")})
    calls = []
    fake_pve(monkeypatch, calls=calls)
    monkeypatch.setattr(m, "test_proxmox", lambda *a: calls.append(a))
    r = get(ui, "/api/vms")
    assert r.status_code == 409 and variable in r.json()["error"] and r.json()["setup"] == "/proxmox"
    data = get(ui, "/api/proxmox").json()
    form = {k: v for k, v in PROXMOX.items() if k != "pve_api_token_secret"}
    r = post(ui, "/proxmox", {**form, variable: data["values"][variable], "action": "test",
                              "pve_validate_certs__shown": "1", "pve_validate_certs": "on"})
    assert r.status_code == 200 and variable in r.json()["test_error"]
    r = post(ui, "/vms/plan", {"vmid": ["101"], "preset": "full"})
    assert r.status_code == 409 and variable in r.json()["error"]
    assert calls == [] and TOKEN_SECRET not in r.text


@pytest.mark.parametrize(("written", "verify"), [("false", False), ("'false'", True), ("'no'", True),
                                                 ("'{{ x }}'", True), ("!unsafe 'false'", True), ("''", True)])
def test_the_ui_verifies_certificates_unless_told_false_itself(ui, settings, monkeypatch, written, verify):
    configure(ui)
    hand_edit_raw(settings, pve_validate_certs=written)
    note = get(ui, "/api/proxmox").json()["notes"].get("pve_validate_certs")
    assert (note is None) if written == "false" else "own API calls verify" in note["message"]
    calls = []
    fake_pve(monkeypatch, calls=calls)
    assert get(ui, "/api/vms").status_code == 200
    assert (calls[0][1]["verify"] is not False) is verify


@pytest.mark.parametrize("written", ["", "null"])
def test_the_proxmox_page_says_a_blank_certificate_setting_is_refused(ui, settings, written):
    configure(ui)
    hand_edit_raw(settings, pve_validate_certs=written)
    note = get(ui, "/api/proxmox").json()["notes"]["pve_validate_certs"]
    assert note["reading"] == "the playbooks refuse this value"
    assert "(the playbooks refuse this value)" in note["message"]


# --- 9. A cached storage list and a storage set as a template -------------------------------------------------------


def test_a_storage_set_as_a_template_doesnt_block_proxmox_saves(ui, settings):
    configure(ui)
    ui.app_state.store.save_cluster("lab", {"pve-1": "online"}, {"local": "dir"})
    hand_edit(settings, pve_iso_storage=Plain("{{ iso_storage }}"))
    save_untouched(ui, "proxmox", pve_storage="fast-ssd")
    assert forms(all_vars(settings)["pve_iso_storage"]) == ("Plain", "{{ iso_storage }}")


# --- 10. A set of choices set by hand: As written is its own choice --------------------------------------------------


def test_a_clusters_components_as_written_and_the_same_component_ticked_differ(ui, settings):
    configure(ui)
    add_cluster(ui)
    hand_edit_inventory(settings, lambda d: d["all"]["children"]["servers"]["children"]["k8s_lab"]["vars"].update(
        k8s_disable="servicelb"))
    data = get(ui, "/api/clusters").json()["clusters"][0]
    assert data["notes"]["k8s_disable"]["written"] == "servicelb"
    base = {"cluster_count": "1", "clusters-0-original": "lab", "clusters-0-name": "lab"}
    assert post(ui, "/clusters", {**base, "clusters-0-k8s_disable": [m.AS_WRITTEN]}).status_code == 200
    assert cluster_vars(settings)["k8s_disable"] == "servicelb"
    r = post(ui, "/clusters", {**base, "clusters-0-k8s_disable": [m.AS_WRITTEN, "traefik"]})
    assert r.status_code == 422 and "As written" in r.json()["errors"]["clusters-0-k8s_disable"]
    assert post(ui, "/clusters", {**base, "clusters-0-k8s_disable": ["servicelb"]}).status_code == 200
    assert "k8s_disable" not in cluster_vars(settings)  # a real [servicelb], the role default


# --- 11, 16. Values set by hand that pages used to fail on --------------------------------------------------------


def test_pages_show_odd_values_set_by_hand_as_written(ui, settings, monkeypatch):
    configure(ui)
    add_cluster(ui)
    hand_edit(settings, net_dns=5, ssh_allow_users=1.5, firewall_allow=[{"port": 443}])
    hand_edit_inventory(settings, lambda d: d["all"]["children"]["servers"]["children"]["k8s_lab"]["vars"].update(
        k8s_disable=7))
    defaults = get(ui, "/api/defaults").json()
    assert defaults["values"]["net_dns"] == "5" and "net_dns" in defaults["notes"]
    assert get(ui, "/api/hardening").json()["values"]["ssh_allow_users"] == "1.5"
    cluster = get(ui, "/api/clusters").json()["clusters"][0]
    assert "k8s_disable" in cluster["notes"]
    save_every_page(ui)
    saved = all_vars(settings)
    assert saved["net_dns"] == 5 and saved["ssh_allow_users"] == 1.5 and saved["firewall_allow"] == [{"port": 443}]
    assert vmplan.rule_text({"port": 443}) == "443/tcp"
    fake_pve(monkeypatch)
    r = post(ui, "/vms/plan", {"vmid": ["101"], "preset": "full", "vm-101-address": "10.0.0.51",
                               "vm-101-user": "ubuntu"})
    assert r.status_code in (200, 422) and "Internal" not in r.text


# --- 13. VM IDs set by hand ----------------------------------------------------------------------------------------


def test_vm_ids_set_by_hand_are_read_as_numbers_or_left_out():
    found = status.summary("1", None, [], [], [{"name": "a", "pve_vmid": "{{ x }}"}, {"name": "b", "pve_vmid": "7"}],
                           [], 0.0)
    assert found["servers"]["total"] == 2
    config = m.Config(servers=[{"name": "web-01", "pve_vmid": "101", "k8s_cluster": "lab", "k8s_role": "agent"}],
                      clusters=[clusters.Cluster(name="lab")])
    assert clusters.membership(config, 101, [])["inventory"] is True
    assert clusters.drain_warnings(config, [(101, "web-01")], {}, False) == [
        "web-01 is an agent of Kubernetes cluster lab, and draining is off (updates_k8s_drain): its pods aren't moved "
        "before the update, and a reboot stops them."]


# --- 14. Switches written as "" ------------------------------------------------------------------------------------


def test_a_switch_written_empty_is_read_as_the_playbooks_read_it(ui, settings, monkeypatch):
    configure(ui)
    r = post(ui, "/defaults", {"action": "save", "vm_disk_passphrase": "correct horse staple 1",
                               "autoinstall_storage_layout": "lvm"})
    assert r.status_code == 200, r.json()
    hand_edit(settings, vm_secure_boot=Plain(""), vm_disk_encryption=True, updates_k8s_drain=Plain(""))
    r = post(ui, "/defaults", {"action": "save", "timezone": "Etc/UTC"})
    assert r.status_code == 422 and "Secure Boot" in r.json()["errors"]["vm_disk_encryption"]
    add_cluster(ui)
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-k8s_cluster": "lab", "servers-0-k8s_role": "server"}))
    assert r.status_code == 200, r.json()
    fake_pve(monkeypatch)
    rows = {row["vmid"]: row for row in get(ui, "/api/vms").json()["vms"]}
    assert rows[4000]["k8s"]["drain"] is False


# --- 15. An SSH node address and a list of choices with a repeat ------------------------------------------------------


def test_a_nodes_address_set_as_a_template_is_kept_when_saved_unchanged(ui, settings):
    configure(ui)
    assert post(ui, "/ssh", {"action": "address", "node": "pve-1", "node_address": "10.0.0.2"}).status_code == 200
    hand_edit_inventory(settings, lambda d: d["all"]["children"]["proxmox_nodes"]["hosts"]["pve-1"].update(
        ansible_host=Plain("{{ node_address }}")))
    node = get(ui, "/api/ssh").json()["nodes"][0]
    r = post(ui, "/ssh", {"action": "address", "node": "pve-1", "node_address": node["address"]})
    assert r.status_code == 200, r.json()
    saved = inventory(settings)["all"]["children"]["proxmox_nodes"]["hosts"]["pve-1"]
    assert forms(saved["ansible_host"]) == ("Plain", "{{ node_address }}")


def test_components_listed_twice_by_hand_are_kept_by_another_change(ui, settings):
    configure(ui)
    add_cluster(ui)
    hand_edit_inventory(settings, lambda d: d["all"]["children"]["servers"]["children"]["k8s_lab"]["vars"].update(
        k8s_disable=["servicelb", "servicelb"]))
    r = post(ui, "/clusters", {"cluster_count": "1", "clusters-0-original": "lab", "clusters-0-name": "lab",
                               "clusters-0-k8s_disable": ["servicelb"], "clusters-0-k8s_api_vip": "10.0.0.50"})
    assert r.status_code == 200, r.json()
    assert cluster_vars(settings)["k8s_disable"] == ["servicelb", "servicelb"]
