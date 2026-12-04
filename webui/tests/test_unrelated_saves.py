"""What the playbooks read from the inventory is the same before and after a save that didn't change it on its page:
no save turns a security setting off, opens a port or widens access by itself. Each test names the setting set by hand
that a save used to change or drop, and what the pages, the previews and the runs make of it."""

import json
import os
import subprocess

import pytest
from usas_web import clusters, vmplan
from usas_web.readings import Plain
from usas_web.store import dump_yaml, write_private

from .conftest import PROXMOX, REPO, configure, post
from .test_app import UPDATES_FORM, fake_pve, finished, pinned, schedule_form, updates_check
from .test_kept import all_vars, forms, get, hand_edit, hand_edit_server, save_untouched, server_host, servers_form
from .test_store import ANSIBLE
from .test_untouched import (
    add_cluster,
    hand_edit_inventory,
    hand_edit_raw,
    inventory,
    needs_ansible,
    save_every_page,
)

COMBINED = "{{ webui_firewall_allow + (webui_firewall_allow_host | default([])) }}"
# What roles/firewall reads, with its defaults (firewall_allow: "{{ ufw_allow }}", ufw_allow: [] and so on), which an
# ad-hoc command doesn't load.
RUN = subprocess.run  # the real one: the VMs page's tests stand in for ssh-keyscan through subprocess.run
RULES = "firewall_allow if firewall_allow is defined else (ufw_allow | default([]))"
SSH_LIMIT = "firewall_ssh_limit if firewall_ssh_limit is defined else (ufw_ssh_limit | default(true))"
SSH_SOURCES = "firewall_ssh_sources if firewall_ssh_sources is defined else (ufw_ssh_sources | default(['any']))"


def read(settings, tmp_path, host: str, expression: str, *more, admin_user: bool = True):
    """What Ansible reads for expression on host from the saved inventory (and more inventories after it). With
    admin_user, the admin user is given on the command line, which the login needs whatever else is tested."""
    env = {**os.environ, "ANSIBLE_CONFIG": str(REPO / "ansible.cfg")}
    inventories = [arg for path in (settings.inventory_file, *more) for arg in ("-i", str(path))]
    result = RUN(
        [ANSIBLE, *inventories, "--vault-password-file", str(settings.vault_password_file), host, "-c", "local",
         *(["-e", "admin_user=sysadmin"] if admin_user else []),
         "-m", "ansible.builtin.debug", "-a", "msg={{ (" + expression + ") | to_json }}"],
        capture_output=True, text=True, env=env, cwd=tmp_path, check=False)
    assert result.returncode == 0 and " => " in result.stdout, result.stdout + result.stderr
    return json.loads(json.loads(result.stdout.split(" => ", 1)[1])["msg"])




# --- The groups' variables and groups the UI doesn't model --------------------------------------------------------


@needs_ansible
def test_a_switch_set_on_the_servers_group_stays_on(ui, settings, tmp_path):
    configure(ui)
    hand_edit(settings, vm_disk_encryption=Plain("{{ encrypt_all | default(false) }}"))

    def edit(data):
        children = data["all"]["children"]
        children["servers"]["vars"]["encrypt_all"] = True
        children["servers"]["vars"]["ansible_user"] = "sysadmin"  # the UI's, written out by hand
        children["servers"]["children"] = {"monitoring": {"hosts": {"web-00": None}}}
        children["proxmox_nodes"] = {"vars": {"ansible_port": 2222}, "hosts": {
            "pve-1": {"ansible_host": "10.0.0.2", "ansible_user": "root",
                      "ansible_python_interpreter": "/usr/bin/python3"}}}
        children["backup"] = {"hosts": {"nas": {"ansible_host": "10.0.0.5"}}}
        data["all"]["hosts"] = {"jump": {"ansible_host": "10.0.0.6"}}

    hand_edit_inventory(settings, edit)
    assert read(settings, tmp_path, "web-00", "vm_disk_encryption") is True
    save_every_page(ui)
    assert read(settings, tmp_path, "web-00", "vm_disk_encryption") is True
    saved = inventory(settings)["all"]
    servers = saved["children"]["servers"]
    assert servers["vars"]["encrypt_all"] is True
    assert forms(servers["vars"]["ansible_user"]) == ("Plain", "sysadmin")
    assert servers["vars"]["ansible_become_password"] == "{{ vault_admin_password }}"
    assert servers["children"]["monitoring"] == {"hosts": {"web-00": None}}
    nodes = saved["children"]["proxmox_nodes"]
    assert nodes["vars"] == {"ansible_port": 2222}
    assert nodes["hosts"]["pve-1"]["ansible_python_interpreter"] == "/usr/bin/python3"
    assert saved["children"]["backup"] == {"hosts": {"nas": {"ansible_host": "10.0.0.5"}}}
    assert saved["hosts"] == {"jump": {"ansible_host": "10.0.0.6"}}


# --- The SSH limit and sources under their names before 0.7.0 -----------------------------------------------------


@needs_ansible
def test_a_servers_own_ssh_limit_under_the_old_name_still_wins(ui, settings, tmp_path):
    configure(ui)
    data = inventory(settings)
    data["all"]["vars"].update(ufw_ssh_limit=False, ufw_ssh_sources=["any"])
    data["all"]["children"]["servers"]["hosts"]["web-00"].update(ufw_ssh_limit=True, ufw_ssh_sources=["10.0.0.0/8"])
    write_private(settings.inventory_file, dump_yaml(data))
    before = [read(settings, tmp_path, "web-00", name) for name in (SSH_LIMIT, SSH_SOURCES)]
    assert before == [True, ["10.0.0.0/8"]]
    save_every_page(ui)
    saved = all_vars(settings)
    assert saved["ufw_ssh_limit"] is False and "firewall_ssh_limit" not in saved
    assert [read(settings, tmp_path, "web-00", n) for n in (SSH_LIMIT, SSH_SOURCES)] == before
    # Changed on the Hardening page, the new value goes where the role looks first, and the server's own still wins.
    save_untouched(ui, "hardening", firewall_ssh_sources="198.51.100.0/24")
    assert all_vars(settings)["ufw_ssh_sources"] == ["198.51.100.0/24"]
    assert [read(settings, tmp_path, "web-00", n) for n in (SSH_LIMIT, SSH_SOURCES)] == before


# --- Firewall rules: a save that changes none changes nothing the playbooks read ----------------------------------


@needs_ansible
def test_a_servers_leftover_rules_stay_inactive_without_the_template(ui, settings, tmp_path):
    configure(ui)  # web-00 has 443/tcp of its own
    data = inventory(settings)
    del data["all"]["vars"]["firewall_allow"]
    write_private(settings.inventory_file, dump_yaml(data))
    assert read(settings, tmp_path, "web-00", RULES) == []
    save_every_page(ui)
    assert "firewall_allow" not in all_vars(settings)
    assert read(settings, tmp_path, "web-00", RULES) == []


@needs_ansible
def test_the_template_with_no_rules_still_hides_a_servers_own_ufw_allow(ui, settings, tmp_path):
    configure(ui)
    data = inventory(settings)
    data["all"]["vars"]["webui_firewall_allow"] = []
    host = data["all"]["children"]["servers"]["hosts"]["web-00"]
    del host["webui_firewall_allow_host"]
    host["ufw_allow"] = [{"port": "9999", "proto": "tcp"}]
    write_private(settings.inventory_file, dump_yaml(data))
    assert read(settings, tmp_path, "web-00", RULES) == []
    save_every_page(ui)
    assert all_vars(settings)["firewall_allow"] == COMBINED
    assert read(settings, tmp_path, "web-00", RULES) == []


@needs_ansible
def test_rules_set_by_hand_keep_the_variables_they_read(ui, settings, tmp_path):
    configure(ui)
    hand_template = "{{ [{'port': '22', 'proto': 'tcp'}] + (webui_ufw_allow_host | default([])) }}"

    def edit(data):
        data["all"]["vars"]["firewall_allow"] = Plain(hand_template)
        host = data["all"]["children"]["servers"]["hosts"]["web-00"]
        host["webui_ufw_allow_host"] = host.pop("webui_firewall_allow_host")

    hand_edit_inventory(settings, edit)
    before = read(settings, tmp_path, "web-00", RULES)
    assert before == [{"port": "22", "proto": "tcp"}, {"port": "443", "proto": "tcp"}]
    save_every_page(ui)
    host = server_host(settings, "web-00")
    assert "webui_ufw_allow_host" in host and "webui_firewall_allow_host" not in host
    assert read(settings, tmp_path, "web-00", RULES) == before


@needs_ansible
def test_the_uis_template_under_the_old_names_reads_its_own_variables(ui, settings, tmp_path):
    configure(ui)

    def edit(data):
        variables = data["all"]["vars"]
        del variables["firewall_allow"]
        variables["ufw_allow"] = Plain("{{ webui_ufw_allow + (webui_ufw_allow_host | default([])) }}")
        variables["webui_ufw_allow"] = [{"port": "80", "proto": "tcp"}]
        variables["webui_firewall_allow"] = [{"port": "8443", "proto": "tcp"}]  # left over: nothing reads it
        host = data["all"]["children"]["servers"]["hosts"]["web-00"]
        host["webui_ufw_allow_host"] = host.pop("webui_firewall_allow_host")

    hand_edit_inventory(settings, edit)
    assert get(ui, "/api/hardening").json()["values"]["firewall_allow"] == "80/tcp"
    before = read(settings, tmp_path, "web-00", RULES)
    save_every_page(ui)
    assert read(settings, tmp_path, "web-00", RULES) == before
    saved = all_vars(settings)
    assert saved["webui_ufw_allow"] == [{"port": "80", "proto": "tcp"}] and "firewall_allow" not in saved


# --- A VMs page run gives the playbooks the rules the preview shows -----------------------------------------------


@needs_ansible
def test_a_vms_run_adds_its_rules_to_those_the_inventory_gives(ui, settings, tmp_path, monkeypatch):
    pinned(ui, monkeypatch)
    hand_edit(settings, firewall_allow=[], webui_firewall_allow=[{"port": "8443", "proto": "tcp"}])
    form = {"vmid": ["101"], "preset": "full", "vm-101-address": "10.0.0.51", "vm-101-user": "ubuntu",
            "vm-101-ufw": "443/tcp"}
    reviewed = post(ui, "/vms/plan", form).json()
    assert any("every server: none" in w for w in reviewed["plan"]["warnings"]), reviewed["plan"]["warnings"]
    run = finished(ui, post(ui, "/vms/run", {"plan_id": reviewed["plan_id"], "mode": "check"}).json()["run"]["id"])
    run_inventory = ui.app_state.runner.path(run.id, ".inventory.yml")
    assert read(settings, tmp_path, "vm-101", RULES, run_inventory) == [{"port": "443", "proto": "tcp"}]
    # Rules set by hand as a template: copied for the run as written, and shown as written.
    hand_edit(settings, firewall_allow=Plain("{{ [{'port': '25', 'proto': 'tcp'}] }}"))
    reviewed = post(ui, "/vms/plan", form).json()
    assert any("(set by hand in the inventory)" in w for w in reviewed["plan"]["warnings"])
    run = finished(ui, post(ui, "/vms/run", {"plan_id": reviewed["plan_id"], "mode": "check"}).json()["run"]["id"])
    run_inventory = ui.app_state.runner.path(run.id, ".inventory.yml")
    assert read(settings, tmp_path, "vm-101", RULES, run_inventory) == [
        {"port": "25", "proto": "tcp"}, {"port": "443", "proto": "tcp"}]


def test_rules_for_every_server_that_arent_a_list_dont_break_the_vms_page(ui, settings, monkeypatch):
    pinned(ui, monkeypatch)
    for written in (7, True):
        hand_edit(settings, firewall_allow=written)
        r = post(ui, "/vms/plan", {**UPDATES_FORM, "preset": "full"})
        assert r.status_code == 200, r.text
        assert any(f"{json.dumps(written)} (set by hand" in w for w in r.json()["plan"]["warnings"])


def test_a_schedule_that_cant_be_planned_is_refused_not_lost(ui, monkeypatch):
    check = updates_check(ui, monkeypatch)
    assert post(ui, "/updates/schedules", schedule_form(check.id)).status_code == 200
    [schedule] = ui.app_state.schedules.load()

    def broken(*args, **kwargs):
        raise TypeError("unexpected")

    monkeypatch.setattr(vmplan, "build", broken)
    assert ui.app_state.scheduler.run(schedule, "manual") == ""
    assert ui.app_state.schedules.load()[0].last_outcome.startswith("Refused: the web UI couldn't make the plan")


# --- References to the Vault set by hand --------------------------------------------------------------------------


def test_references_to_the_vault_set_by_hand_stay_until_the_secret_is_changed(ui, settings):
    configure(ui)
    r = post(ui, "/defaults", {**browser_defaults(ui), "action": "save",
                               "vm_disk_passphrase": "correct horse staple 1"})
    assert r.status_code == 200, r.json()
    hand_edit(settings, vm_disk_passphrase=Plain("{{ vault_custom_recovery }}"),
              admin_password=Plain("{{ vault_other_password }}"))
    save_every_page(ui)
    saved = all_vars(settings)
    assert forms(saved["vm_disk_passphrase"]) == ("Plain", "{{ vault_custom_recovery }}")
    assert forms(saved["admin_password"]) == ("Plain", "{{ vault_other_password }}")
    # The UI's own reference, with the value in a file next to the inventory (not in the UI's Vault), stays too.
    r = post(ui, "/defaults", {**browser_defaults(ui), "action": "save", "vm_disk_passphrase__clear": "on"})
    assert r.status_code == 200, r.json()
    assert forms(all_vars(settings)["vm_disk_passphrase"]) == ("Plain", "{{ vault_custom_recovery }}")
    hand_edit(settings, vm_disk_passphrase=Plain("{{ vault_disk_passphrase }}"))
    save_every_page(ui)
    assert all_vars(settings)["vm_disk_passphrase"] == "{{ vault_disk_passphrase }}"
    # Changed on its page, the secret is the UI's again.
    save_untouched(ui, "defaults", admin_password="another pass 2")
    assert all_vars(settings)["admin_password"] == "{{ vault_admin_password }}"


def test_encryption_with_a_passphrase_set_by_hand_doesnt_block_other_saves(ui, settings):
    configure(ui)
    hand_edit(settings, vm_disk_encryption=True, vm_secure_boot=True, autoinstall_storage_layout="lvm",
              vm_disk_passphrase=Plain("{{ vault_custom_recovery }}"))
    save_untouched(ui, "defaults", timezone="Europe/Paris")
    assert all_vars(settings)["timezone"] == "Europe/Paris"


def browser_defaults(ui) -> dict:
    from .test_kept import browser_form
    return browser_form(get(ui, "/api/defaults").json())


# --- The UI's own Proxmox calls -----------------------------------------------------------------------------------


@pytest.mark.parametrize("written", ["''", "null", "'port'"])
def test_an_api_port_set_but_unreadable_stops_the_uis_calls(ui, settings, monkeypatch, written):
    configure(ui)
    hand_edit_raw(settings, pve_api_port=written)
    calls = []
    fake_pve(monkeypatch, calls=calls)
    r = get(ui, "/api/vms")
    assert r.status_code == 409 and "pve_api_port" in r.json()["error"]
    assert calls == []


def test_an_api_host_set_empty_stops_the_connection_test(ui, settings, monkeypatch):
    from usas_web import main as m
    configure(ui)
    hand_edit_raw(settings, pve_api_host="null")
    calls = []
    monkeypatch.setattr(m, "test_proxmox", lambda *a: calls.append(a))
    form = {k: v for k, v in PROXMOX.items() if k not in ("pve_api_host", "pve_api_token_secret")}
    r = post(ui, "/proxmox", {**form, "action": "test"})
    assert r.status_code in (200, 422) and calls == []


# --- AllowUsers set by hand as text -------------------------------------------------------------------------------


def test_allowed_users_set_as_text_get_a_warning(ui, settings):
    configure(ui)
    hand_edit(settings, ssh_allow_users="sysadmin")
    data = get(ui, "/api/hardening").json()
    assert "letter by letter" in data["notes"]["ssh_allow_users"]["message"]
    save_untouched(ui, "hardening", fail2ban_maxretry="6")
    assert all_vars(settings)["ssh_allow_users"] == "sysadmin"  # not rewritten


# --- A cluster's components left out of a form --------------------------------------------------------------------


def test_a_cluster_post_without_its_components_keeps_them(ui, settings):
    configure(ui)
    add_cluster(ui)
    r = post(ui, "/clusters", {"cluster_count": "1", "clusters-0-original": "lab", "clusters-0-name": "lab",
                               "clusters-0-k8s_disable__shown": "1",
                               "clusters-0-k8s_disable": ["traefik", "servicelb"]})
    assert r.status_code == 200, r.json()
    r = post(ui, "/clusters", {"cluster_count": "1", "clusters-0-original": "lab", "clusters-0-name": "lab",
                               "clusters-0-k8s_api_vip": "10.0.0.99"})
    assert r.status_code == 200, r.json()
    group = inventory(settings)["all"]["children"]["servers"]["children"]["k8s_lab"]["vars"]
    assert set(group["k8s_disable"]) == {"traefik", "servicelb"} and group["k8s_api_vip"] == "10.0.0.99"
    # The page's boxes, none ticked: none.
    r = post(ui, "/clusters", {"cluster_count": "1", "clusters-0-original": "lab", "clusters-0-name": "lab",
                               "clusters-0-k8s_disable__shown": "1"})
    assert r.status_code == 200, r.json()
    assert inventory(settings)["all"]["children"]["servers"]["children"]["k8s_lab"]["vars"]["k8s_disable"] == []


# --- The extra keys and the UI's own key --------------------------------------------------------------------------


def test_extra_keys_set_to_null_stay_null_and_the_ui_key_isnt_counted(ui, settings, monkeypatch):
    configure(ui)
    assert post(ui, "/ssh", {"action": "generate"}).status_code == 200
    hand_edit(settings, admin_extra_ssh_keys=None)
    save_every_page(ui)
    assert all_vars(settings)["admin_extra_ssh_keys"] is None
    r = post(ui, "/defaults", {"action": "preview"})
    assert not any(k["source"] == "ui" for k in r.json()["keys"]["keys"])
    fake_pve(monkeypatch)
    plan = {"vmid": ["101"], "preset": "full", "vm-101-address": "10.0.0.51", "vm-101-user": "ubuntu"}
    r = post(ui, "/vms/plan", plan)
    assert r.status_code == 422 and "locking it out" in r.json()["errors"]["selection"]
    # Changed on the page (the switch ticked again), the keys are the UI's.
    form = browser_defaults(ui)
    form.pop("authorize_ui_key", None)
    assert post(ui, "/defaults", {**form, "action": "save"}).status_code == 200
    save_untouched(ui, "defaults", authorize_ui_key="on")
    key = ui.get("/api/ssh").json()["public_key"]
    assert all_vars(settings)["admin_extra_ssh_keys"] == [key]


def test_the_ui_key_stays_in_the_keys_while_the_switch_is_a_template(ui, settings):
    configure(ui)
    assert post(ui, "/ssh", {"action": "generate"}).status_code == 200
    key = ui.get("/api/ssh").json()["public_key"]
    assert all_vars(settings)["admin_extra_ssh_keys"] == [key]
    hand_edit(settings, webui_authorize_ui_key=Plain("{{ ui_on }}"))
    save_untouched(ui, "hardening", fail2ban_maxretry="6")
    assert all_vars(settings)["admin_extra_ssh_keys"] == [key]


# --- Keys set as a template in the previews -----------------------------------------------------------------------


def test_keys_set_as_a_template_are_shown_and_dont_block_a_run(ui, settings):
    configure(ui)
    hand_edit(settings, github_user="", admin_extra_ssh_keys=Plain("{{ team_keys }}"), webui_authorize_ui_key=False)
    r = post(ui, "/defaults", {"action": "preview"})
    assert r.json()["keys"]["templated"] == ["{{ team_keys }}"]
    keys = get(ui, "/api/run").json()["keys"]
    assert keys["templated"] == ["{{ team_keys }}"] and not keys["blocked"] and not keys["no_keys"]
    assert keys["warnings"]["templated"] == ["{{ team_keys }}"] and keys["confirm"]
    hand_edit(settings, admin_extra_ssh_keys=[Plain("{{ one_key }}")])
    assert get(ui, "/api/run").json()["keys"]["templated"] == ["{{ one_key }}"]


# --- First setup --------------------------------------------------------------------------------------------------


@needs_ansible
def test_first_setup_at_the_default_admin_user_writes_it(ui, settings, tmp_path):
    configure(ui)
    assert all_vars(settings)["admin_user"] == "sysadmin"
    assert read(settings, tmp_path, "web-00", "ansible_user", admin_user=False) == "sysadmin"


# --- A server's gateway set by hand -------------------------------------------------------------------------------


def test_a_servers_gateway_set_by_hand_stays_with_its_cards(ui, settings):
    configure(ui)
    hand_edit_server(settings, "web-00", vm_extra_nics=[{"bridge": "vmbr1", "mode": "static", "address": "10.1.0.5",
                                                         "prefix": 24, "gateway": "10.1.0.1"}],
                     net_gateway=Plain("{{ web_gateway }}"))
    assert "vm_extra_nics" not in get(ui, "/api/servers").json()["notes"][0]  # the field shows the card
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-vm_cores": "4"}))
    assert r.status_code == 200, r.json()
    assert forms(server_host(settings, "web-00")["net_gateway"]) == ("Plain", "{{ web_gateway }}")


def test_a_static_servers_own_gateway_counts(ui, settings):
    configure(ui)
    data = inventory(settings)
    data["all"]["vars"].pop("net_gateway")
    data["all"]["children"]["servers"]["hosts"]["web-00"]["net_gateway"] = "10.0.0.1"
    write_private(settings.inventory_file, dump_yaml(data))
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-vm_cores": "4"}))
    assert r.status_code == 200, r.json()
    assert server_host(settings, "web-00")["net_gateway"] == "10.0.0.1"


# --- Addresses set by hand ----------------------------------------------------------------------------------------


def test_addresses_set_by_hand_as_null_or_a_number_stay_as_written(ui, settings):
    configure(ui)

    def edit(data):
        data["all"]["children"]["servers"]["hosts"]["web-00"].update(ansible_host=None, net_mode="dhcp")
        data["all"]["children"]["proxmox_nodes"] = {"hosts": {"pve-1": {"ansible_host": None, "ansible_user": "root"},
                                                              "pve-2": {"ansible_host": 0, "ansible_user": "root"}}}

    hand_edit_inventory(settings, edit)
    save_every_page(ui)
    assert post(ui, "/servers", servers_form(ui, **{"servers-0-vm_cores": "4"})).status_code == 200
    assert server_host(settings, "web-00")["ansible_host"] is None
    nodes = inventory(settings)["all"]["children"]["proxmox_nodes"]["hosts"]
    assert nodes["pve-1"]["ansible_host"] is None and nodes["pve-2"]["ansible_host"] == 0
    hand_edit_server(settings, "web-00", ansible_host=0, net_mode="static")
    save_every_page(ui)
    assert server_host(settings, "web-00")["ansible_host"] == 0


@pytest.mark.parametrize("written", [" 10.0.0.2 ", "{{ node_address }} "])
def test_a_nodes_padded_address_is_kept_when_saved_as_shown(ui, settings, written):
    configure(ui)
    hand_edit_inventory(settings, lambda d: d["all"]["children"].update(proxmox_nodes={"hosts": {"pve-1": {
        "ansible_host": Plain(written), "ansible_user": "root"}}}))
    address = next(n["address"] for n in get(ui, "/api/ssh").json()["nodes"] if n["name"] == "pve-1")
    r = post(ui, "/ssh", {"action": "address", "node": "pve-1", "node_address": address})
    assert r.status_code == 200, r.json()
    node = inventory(settings)["all"]["children"]["proxmox_nodes"]["hosts"]["pve-1"]
    assert forms(node["ansible_host"]) == ("Plain", written)


# --- A partial Proxmox form ---------------------------------------------------------------------------------------


def test_a_proxmox_post_without_the_saved_token_keeps_it(ui, settings):
    configure(ui)
    r = post(ui, "/proxmox", {"action": "save", "pve_storage": "fast-ssd"})
    assert r.status_code == 200, r.json()
    assert all_vars(settings)["pve_storage"] == "fast-ssd"
    assert ui.app_state.store.load().secrets["vault_pve_api_token_id"] == "automation"


# --- A server's node set by hand as a list ------------------------------------------------------------------------


def test_a_servers_node_set_as_a_list_doesnt_break_a_save(ui, settings):
    configure(ui)
    hand_edit_server(settings, "web-00", pve_node=["pve-1", "pve-2"])
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-vm_cores": "4"}))
    assert r.status_code == 200, r.json()
    assert server_host(settings, "web-00")["pve_node"] == ["pve-1", "pve-2"]


# --- Drain set on the server itself -------------------------------------------------------------------------------


@needs_ansible
def test_the_drain_preview_reads_a_servers_own_setting(ui, settings, tmp_path):
    configure(ui)
    add_cluster(ui)
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-k8s_cluster": "lab", "servers-0-k8s_role": "server"}))
    assert r.status_code == 200, r.json()
    hand_edit(settings, updates_k8s_drain=True)
    hand_edit_server(settings, "web-00", updates_k8s_drain=False)
    assert read(settings, tmp_path, "web-00", "updates_k8s_drain") is False
    config = ui.app_state.store.load()
    cluster = config.clusters[0]
    assert clusters.drain(config, cluster, True, 4000) is False
    assert clusters.drain_warnings(config, [(4000, "web-00")], {}, True)


# --- The k3s version set as a template ----------------------------------------------------------------------------


def test_a_k3s_version_set_as_a_template_counts_on_the_run_page(ui, settings):
    configure(ui)
    add_cluster(ui)
    hand_edit_inventory(settings, lambda d: d["all"]["children"]["servers"]["children"]["k8s_lab"]["vars"].update(
        k8s_version=Plain("{{ lab_version }}")))
    [entry] = get(ui, "/api/run").json()["kubernetes"]["clusters"]
    assert not any("k3s version" in need for need in entry["needs"]) and entry["version"] == "{{ lab_version }}"


# --- A VM ID set by hand as text tagged !unsafe -------------------------------------------------------------------


def test_a_vm_id_tagged_unsafe_is_the_same_vm_in_the_plan_as_in_the_listing(ui, settings, monkeypatch):
    pinned(ui, monkeypatch)
    data = inventory(settings)
    data["all"]["children"]["servers"]["hosts"]["web-00"]["pve_vmid"] = 4000
    write_private(settings.inventory_file, dump_yaml(data).replace("pve_vmid: 4000", "pve_vmid: !unsafe '0145'"))
    listing = get(ui, "/api/vms").json()
    assert next(v for v in listing["vms"] if v["vmid"] == 101)["k8s"] is None
    r = post(ui, "/vms/plan", {**UPDATES_FORM})
    assert r.status_code == 200, r.text
    [target] = r.json()["plan"]["targets"]
    assert (target["name"], target["static"]) == ("web-00", True)


# --- An OS the catalog doesn't know, set by hand ------------------------------------------------------------------


@pytest.mark.parametrize("written", [{"vm_install_method": "lvm"}, {"vm_os": "off"}, {"vm_os": 22}])
def test_an_os_set_by_hand_that_the_catalog_lacks_doesnt_block_saves(ui, settings, written):
    configure(ui)
    hand_edit(settings, **written)
    save_untouched(ui, "defaults", timezone="Europe/Paris")
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-vm_cores": "4"}))
    assert r.status_code == 200, r.json()
    assert all(all_vars(settings)[k] == v for k, v in written.items())
    # Changed to something the catalog refuses, it is checked.
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-vm_os": "almalinux-10",
                                                 "servers-0-vm_install_method": "autoinstall"}))
    assert r.status_code == 422


# --- The SSH limit and sources changed on the Hardening page --------------------------------------------------------


@needs_ansible
def test_a_changed_ssh_limit_applies_where_both_names_were_set(ui, settings, tmp_path):
    """all sets both names: the new one is read. Changed to the default, it is written, not left out: else the old
    name's value would still apply."""
    configure(ui)
    hand_edit(settings, firewall_ssh_limit=False, ufw_ssh_limit=False, firewall_ssh_sources=["10.0.0.0/8"],
              ufw_ssh_sources=["10.0.0.0/8"])
    assert [read(settings, tmp_path, "web-00", n) for n in (SSH_LIMIT, SSH_SOURCES)] == [False, ["10.0.0.0/8"]]
    save_untouched(ui, "hardening", firewall_ssh_limit="on", firewall_ssh_sources="any")
    assert [read(settings, tmp_path, "web-00", n) for n in (SSH_LIMIT, SSH_SOURCES)] == [True, ["any"]]
    saved = all_vars(settings)
    assert saved["ufw_ssh_limit"] is False  # as stored: the new name, written, hides it as before


@needs_ansible
def test_a_changed_ssh_limit_leaves_a_servers_own_under_the_old_name_in_force(ui, settings, tmp_path):
    configure(ui, servers=2)

    def edit(data):
        for name in ("firewall_ssh_limit", "ufw_ssh_limit", "firewall_ssh_sources", "ufw_ssh_sources"):
            data["all"]["vars"].pop(name, None)
        data["all"]["children"]["servers"]["hosts"]["web-00"].update(ufw_ssh_limit=True,
                                                                     ufw_ssh_sources=["10.0.0.0/8"])

    hand_edit_inventory(settings, edit)
    form = browser_defaults_of(ui, "hardening")
    form.pop("firewall_ssh_limit", None)  # unticked: off for every server
    r = post(ui, "/hardening", {**form, "firewall_ssh_sources": "198.51.100.0/24"})
    assert r.status_code == 200, r.json()
    assert [read(settings, tmp_path, "web-00", n) for n in (SSH_LIMIT, SSH_SOURCES)] == [True, ["10.0.0.0/8"]]
    assert [read(settings, tmp_path, "web-01", n) for n in (SSH_LIMIT, SSH_SOURCES)] == [False, ["198.51.100.0/24"]]


def browser_defaults_of(ui, section: str) -> dict:
    from .test_kept import browser_form
    return {**browser_form(get(ui, f"/api/{section}").json()), "action": "save"}


# --- The UI's own key while other keys are edited -----------------------------------------------------------------
OTHER_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEXvN4hTFWhqcLvuKq0xEuTCHUoOfNUzvN0MXnXT1uSb other"


def test_editing_other_keys_doesnt_add_the_ui_key_the_keys_lacked(ui, settings):
    from .conftest import EXTRA_KEY
    configure(ui)
    assert post(ui, "/ssh", {"action": "generate"}).status_code == 200
    hand_edit(settings, admin_extra_ssh_keys=[EXTRA_KEY], webui_authorize_ui_key=True)
    form = browser_defaults(ui)
    assert "authorize_ui_key" not in form  # shown unticked: the keys lack it
    form["admin_extra_ssh_keys"] = OTHER_KEY
    r = post(ui, "/defaults", {**form, "action": "preview"})
    assert not any(k["source"] == "ui" for k in r.json()["keys"]["keys"])
    assert post(ui, "/defaults", {**form, "action": "save"}).status_code == 200
    assert all_vars(settings)["admin_extra_ssh_keys"] == [OTHER_KEY]
    # Ticked, the key is added and the switch says so.
    save_untouched(ui, "defaults", authorize_ui_key="on")
    key = ui.get("/api/ssh").json()["public_key"]
    assert all_vars(settings)["admin_extra_ssh_keys"] == [key, OTHER_KEY]
    assert all_vars(settings)["webui_authorize_ui_key"] is True


@pytest.mark.parametrize("switch", [False, "off", Plain("{{ ui_on }}")], ids=["false", "off", "template"])
def test_editing_other_keys_doesnt_remove_the_ui_key_the_keys_held(ui, settings, switch):
    from .conftest import EXTRA_KEY
    configure(ui)
    assert post(ui, "/ssh", {"action": "generate"}).status_code == 200
    key = ui.get("/api/ssh").json()["public_key"]
    hand_edit(settings, admin_extra_ssh_keys=[key, EXTRA_KEY], webui_authorize_ui_key=switch)
    form = {**browser_defaults(ui), "admin_extra_ssh_keys": OTHER_KEY}
    r = post(ui, "/defaults", {**form, "action": "preview"})
    assert any(k["source"] == "ui" for k in r.json()["keys"]["keys"])
    assert post(ui, "/defaults", {**form, "action": "save"}).status_code == 200
    saved = all_vars(settings)
    assert saved["admin_extra_ssh_keys"] == [key, OTHER_KEY]
    assert saved["webui_authorize_ui_key"] == switch


# --- Leftover rules on a server whose rules didn't change ---------------------------------------------------------


def without_rules_for_every_server(data) -> None:
    for name in ("firewall_allow", "ufw_allow", "webui_firewall_allow", "webui_ufw_allow"):
        data["all"]["vars"].pop(name, None)


@needs_ansible
@pytest.mark.parametrize("own", [None, [{"port": "9999", "proto": "tcp"}]], ids=["leftover", "own-ufw-allow"])
def test_changing_one_servers_rules_doesnt_turn_on_anothers(ui, settings, tmp_path, own):
    configure(ui, servers=2)  # each has 443/tcp of its own

    def edit(data):
        without_rules_for_every_server(data)
        if own:
            data["all"]["children"]["servers"]["hosts"]["web-01"]["ufw_allow"] = own

    hand_edit_inventory(settings, edit)
    before = read(settings, tmp_path, "web-01", RULES)
    assert before == (own or [])
    text = settings.inventory_file.read_text()
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-firewall_ports": "8080/tcp"}))
    assert r.status_code == 422, r.json()
    message = r.json()["errors"]["servers-1-firewall_ports"]
    assert "web-01" in message and "443/tcp" in message
    assert settings.inventory_file.read_text() == text
    # Its rules cleared in the same save, it counts as changed: it gets the rules shown, none of its own.
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-firewall_ports": "8080/tcp",
                                                 "servers-1-firewall_ports": ""}))
    assert r.status_code == 200, r.json()
    assert read(settings, tmp_path, "web-00", RULES) == [{"port": "8080", "proto": "tcp"}]
    assert read(settings, tmp_path, "web-01", RULES) == []


@needs_ansible
def test_changing_the_rules_for_every_server_doesnt_turn_on_a_servers_leftover(ui, settings, tmp_path):
    configure(ui)  # web-00 has 443/tcp of its own

    def edit(data):
        without_rules_for_every_server(data)
        data["all"]["vars"]["firewall_allow"] = [{"port": "22", "proto": "tcp"}]  # set by hand: 443 is left over

    hand_edit_inventory(settings, edit)
    assert read(settings, tmp_path, "web-00", RULES) == [{"port": "22", "proto": "tcp"}]
    form = browser_defaults_of(ui, "hardening")
    r = post(ui, "/hardening", {**form, "firewall_allow": "80/tcp"})
    assert r.status_code == 422
    assert "web-00" in r.json()["errors"]["firewall_allow"] and "443/tcp" in r.json()["errors"]["firewall_allow"]
    assert read(settings, tmp_path, "web-00", RULES) == [{"port": "22", "proto": "tcp"}]
    # Its leftover cleared on the Servers page first (nothing changes for it), the rules apply.
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-firewall_ports": ""}))
    assert r.status_code == 200, r.json()
    assert read(settings, tmp_path, "web-00", RULES) == [{"port": "22", "proto": "tcp"}]
    r = post(ui, "/hardening", {**browser_defaults_of(ui, "hardening"), "firewall_allow": "80/tcp"})
    assert r.status_code == 200, r.json()
    assert read(settings, tmp_path, "web-00", RULES) == [{"port": "80", "proto": "tcp"}]


# --- The SSH limit and sources set by hand elsewhere: where the UI can't be sure, it refuses ---------------------


def changed_sources(ui, sources: str = "198.51.100.0/24"):
    return post(ui, "/hardening", {**browser_defaults_of(ui, "hardening"), "firewall_ssh_sources": sources})


@needs_ansible
def test_ssh_sources_set_for_every_server_in_group_vars_are_refused_not_hidden(ui, settings, tmp_path):
    configure(ui)
    folder = settings.inventory_file.parent / "group_vars" / "all"
    write_private(folder / "ssh.yml", "ufw_ssh_sources: [any]\n")
    text = settings.inventory_file.read_text()
    r = changed_sources(ui)
    assert r.status_code == 422 and "group_vars/all/ssh.yml" in r.json()["errors"]["firewall_ssh_sources"]
    assert settings.inventory_file.read_text() == text
    assert read(settings, tmp_path, "web-00", SSH_SOURCES) == ["any"]


@needs_ansible
@pytest.mark.parametrize("place", ["web-00.json", "web-00/more/ssh.yml", "all.hosts"])
def test_a_servers_own_ssh_sources_wherever_set_still_win(ui, settings, tmp_path, place):
    configure(ui, servers=2)
    own = ["10.0.0.5/32"]
    if place == "all.hosts":
        hand_edit_inventory(settings, lambda data: data["all"].update(hosts={"web-00": {"ufw_ssh_sources": own}}))
    else:
        path = settings.inventory_file.parent / "host_vars" / place
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"ufw_ssh_sources": own}))
    assert read(settings, tmp_path, "web-00", SSH_SOURCES) == own
    r = changed_sources(ui)
    assert r.status_code == 200, r.json()
    assert read(settings, tmp_path, "web-00", SSH_SOURCES) == own
    assert read(settings, tmp_path, "web-01", SSH_SOURCES) == ["198.51.100.0/24"]


@needs_ansible
def test_ssh_sources_set_as_a_template_reading_a_servers_own_are_refused(ui, settings, tmp_path):
    configure(ui, servers=2)

    def edit(data):
        data["all"]["vars"].update(firewall_ssh_sources=Plain("{{ ufw_ssh_sources }}"), ufw_ssh_sources=["any"])
        data["all"]["children"]["servers"]["hosts"]["web-00"]["ufw_ssh_sources"] = ["10.0.0.5/32"]

    hand_edit_inventory(settings, edit)
    assert read(settings, tmp_path, "web-00", SSH_SOURCES) == ["10.0.0.5/32"]
    r = changed_sources(ui)
    assert r.status_code == 422 and "web-00" in r.json()["errors"]["firewall_ssh_sources"]
    assert read(settings, tmp_path, "web-00", SSH_SOURCES) == ["10.0.0.5/32"]


@pytest.mark.parametrize("kind", ["folder", "encrypted"])
def test_vars_that_cant_be_read_refuse_a_changed_ssh_setting_and_nothing_else(ui, settings, kind):
    if kind == "folder" and os.geteuid() == 0:
        pytest.skip("root reads any folder")
    configure(ui)
    folder = settings.inventory_file.parent / "group_vars" / "unrelated"
    folder.mkdir(parents=True)
    if kind == "encrypted":
        (folder / "secret.yml").write_text("$ANSIBLE_VAULT;1.1;AES256\n6162636465666768\n")
    else:
        folder.chmod(0)
    try:
        save_untouched(ui, "hardening", fail2ban_maxretry="6")  # unrelated: as before
        r = changed_sources(ui)
        assert r.status_code == 422 and "group_vars/unrelated" in r.json()["errors"]["firewall_ssh_sources"]
    finally:
        folder.chmod(0o755)


# --- A server's rules set by hand as a template ---------------------------------------------------------------


@needs_ansible
def test_a_firewall_variable_isnt_moved_under_a_template_set_by_hand(ui, settings, tmp_path):
    configure(ui, servers=2)

    def edit(data):
        without_rules_for_every_server(data)
        host = data["all"]["children"]["servers"]["hosts"]["web-01"]
        host["webui_ufw_allow_host"] = host.pop("webui_firewall_allow_host")  # left over, under the old name
        host["firewall_allow"] = Plain("{{ webui_firewall_allow_host | default([]) }}")

    hand_edit_inventory(settings, edit)
    assert read(settings, tmp_path, "web-01", RULES) == []
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-firewall_ports": "8080/tcp"}))
    assert r.status_code == 422, r.json()
    assert "template set by hand" in r.json()["errors"]["servers-1-firewall_ports"]
    assert read(settings, tmp_path, "web-01", RULES) == []


def test_the_error_goes_to_the_servers_row_after_a_blank_row(ui, settings):
    configure(ui, servers=2)
    hand_edit_inventory(settings, without_rules_for_every_server)
    form = servers_form(ui, **{"servers-0-firewall_ports": "8080/tcp"})
    shifted = {"server_count": str(int(form["server_count"]) + 1), "action": "save"}
    for key, value in form.items():
        if key.startswith("servers-"):
            _, i, column = key.split("-", 2)
            shifted[f"servers-{int(i) + 1}-{column}"] = value
    r = post(ui, "/servers", shifted)
    assert r.status_code == 422
    assert set(r.json()["errors"]) == {"servers-2-firewall_ports"}  # web-01's row, after the blank row and web-00


def test_a_rule_without_a_port_is_named_as_written(ui, settings):
    configure(ui)

    def edit(data):
        without_rules_for_every_server(data)
        data["all"]["vars"]["firewall_allow"] = [{"port": "22", "proto": "tcp"}]
        data["all"]["children"]["servers"]["hosts"]["web-00"]["webui_firewall_allow_host"] = [{"proto": "icmp"}]

    hand_edit_inventory(settings, edit)
    r = post(ui, "/hardening", {**browser_defaults_of(ui, "hardening"), "firewall_allow": "80/tcp"})
    message = r.json()["errors"]["firewall_allow"]
    assert r.status_code == 422 and "None/" not in message and '"proto": "icmp"' in message


def test_the_servers_note_says_how_to_change_the_rules_set_by_hand(ui, settings):
    configure(ui)
    hand_edit(settings, firewall_allow=[{"port": "22", "proto": "tcp"}])
    note = get(ui, "/api/servers").json()["notes"][0]["firewall_ports"]
    assert "clear them here" in note and "once the rules for every server are saved" not in note


# --- The UI's own key and extra keys set as a template --------------------------------------------------------


def test_replacing_keys_set_as_a_template_doesnt_add_the_ui_key(ui, settings, monkeypatch):
    configure(ui)
    assert post(ui, "/ssh", {"action": "generate"}).status_code == 200
    hand_edit(settings, admin_extra_ssh_keys=Plain("{{ team_keys }}"), webui_authorize_ui_key=True)
    form = {**browser_defaults(ui), "admin_extra_ssh_keys": OTHER_KEY}  # the box as shown
    r = post(ui, "/defaults", {**form, "action": "preview"})
    assert not any(k["source"] == "ui" for k in r.json()["keys"]["keys"])
    assert post(ui, "/defaults", {**form, "action": "save"}).status_code == 200
    assert all_vars(settings)["admin_extra_ssh_keys"] == [OTHER_KEY]
    assert "authorize_ui_key" not in form  # shown unticked: a template counts as without the UI's key


def test_the_overview_counts_the_ui_key_only_when_the_servers_get_it(ui, settings):
    configure(ui)
    assert post(ui, "/ssh", {"action": "generate"}).status_code == 200
    hand_edit(settings, github_user="", admin_extra_ssh_keys=[], webui_authorize_ui_key=True)

    def keys_step():
        return next(s for s in get(ui, "/api/overview").json()["steps"] if s["href"] == "/defaults")["done"]

    assert keys_step() is False  # the switch is on, but the keys lack the UI's key
    hand_edit(settings, admin_extra_ssh_keys=[ui.get("/api/ssh").json()["public_key"]])
    assert keys_step() is True
