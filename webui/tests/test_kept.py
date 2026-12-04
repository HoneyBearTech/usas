"""A setting the page shows and you don't change is written back exactly as it was stored: switches set by hand as
text, templates, values a field can't show as it is. Only what you change is checked and rewritten, and anything
typed in a form is still written as !unsafe."""

import pytest
from usas_web.main import AS_WRITTEN
from usas_web.readings import Plain, Unsafe
from usas_web.store import _kind, dump_yaml, load_yaml, write_private

from .conftest import DEFAULTS, configure, post

SECTIONS = ("proxmox", "defaults", "hardening", "updates")
# A change on each page that has nothing to do with the switches.
OTHER_CHANGE = {"proxmox": ("pve_storage", "fast-ssd"), "defaults": ("timezone", "Europe/Paris"),
                "hardening": ("fail2ban_maxretry", "7"), "updates": ("updates_serial", "3")}
# Switches as they may be written by hand, and how the bool filter, the Proxmox modules, the updates role's
# true-or-false check and the /tmp switch's words read each.
TEXT_SWITCHES = {
    "false": ("off", "off", "off", "off"), "off": ("off", "off", "refused", "off"), "f": ("off", "off", "refused",
                                                                                           "refused"),
    "y": ("off", "on", "refused", "refused"), 0: ("off", "off", "refused", "off"),
    " true": ("off", "on", "refused", "refused"), "{{ switch_value }}": ("template",) * 4,
}
READINGS = {"on": "the playbooks read it as on", "off": "the playbooks read it as off",
            "refused": "the playbooks refuse this value", "template": "depends on the template"}


def get(c, path):
    return c.get(path, headers={"X-USAS-Page": path.removeprefix("/api") or "/"})


def all_vars(settings) -> dict:
    return load_yaml(settings.inventory_file.read_text())["all"]["vars"]


def hand_edit(settings, **values) -> None:
    """Sets all's vars in hosts.yml as written by hand (a plain str is written untagged)."""
    inventory = load_yaml(settings.inventory_file.read_text())
    inventory["all"]["vars"].update(values)
    write_private(settings.inventory_file, dump_yaml(inventory))


def forms(value):
    """A value with each string's form beside it: what must not change."""
    if isinstance(value, list):
        return [forms(v) for v in value]
    if isinstance(value, dict):
        return {str(k): forms(v) for k, v in value.items()}
    return (type(value).__name__ if isinstance(value, str) else _kind(value), value)


def browser_form(data: dict) -> dict:
    """What the page's form posts when nothing is touched: a tick box only when ticked (and its hidden __shown
    always), a switch set by hand as its first choice, every other field as shown, a secret empty."""
    form = {}
    for f in data["fields"]:
        value = data["values"][f["name"]]
        if f["kind"] == "bool":
            if value is True:
                form[f["name"]] = "on"
            elif value == AS_WRITTEN:
                form[f["name"]] = AS_WRITTEN
            if value != AS_WRITTEN:
                form[f["name"] + "__shown"] = "1"  # beside each tick box
        elif f["kind"] == "list" and f.get("choices"):
            form[f["name"]] = value.split("\n") if value else []
        elif f["kind"] != "secret":
            form[f["name"]] = value
    if "authorize_ui_key" in data:
        if data["authorize_ui_key"] != AS_WRITTEN:
            form["authorize_ui_key__shown"] = "1"
        if data["authorize_ui_key"] is True:
            form["authorize_ui_key"] = "on"
        elif data["authorize_ui_key"] == AS_WRITTEN:
            form["authorize_ui_key"] = AS_WRITTEN
    return form


def save_untouched(ui, section: str, **changes) -> dict:
    data = get(ui, f"/api/{section}").json()
    r = post(ui, f"/{section}", {**browser_form(data), "action": "save", **changes})
    assert r.status_code == 200, (section, r.json())
    return data


def switches(ui) -> dict[str, list[str]]:
    return {s: [f["name"] for f in get(ui, f"/api/{s}").json()["fields"] if f["kind"] == "bool"] for s in SECTIONS}


@pytest.fixture
def encrypting(ui):
    """Set up so that encryption's checks pass whatever its switches say (the lvm layout, a passphrase)."""
    configure(ui)
    r = post(ui, "/defaults", {**DEFAULTS, "action": "save", "vm_disk_passphrase": "correct horse staple 1"})
    assert r.status_code == 200, r.json()
    return ui


@pytest.mark.parametrize("written", list(TEXT_SWITCHES))
def test_switches_set_by_hand_are_kept_by_every_save(encrypting, settings, written):
    ui = encrypting
    names = switches(ui)
    assert sum(len(v) for v in names.values()) == 17
    every = [n for section in names.values() for n in section]
    hand_edit(settings, **dict.fromkeys(every, written), webui_authorize_ui_key=written)
    before = {name: forms(all_vars(settings)[name]) for name in [*every, "webui_authorize_ui_key"]}
    filters, module, strict, words = TEXT_SWITCHES[written]
    expected = {"pve_validate_certs": module, "updates_snapshot": strict, "updates_k8s_drain": strict,
                "updates_k8s_wait_longhorn": strict, "autoinstall_tmp_noexec": words}
    for section in SECTIONS:
        data = get(ui, f"/api/{section}").json()
        for name in names[section]:
            assert data["values"][name] == AS_WRITTEN, name
            note = data["notes"][name]
            assert note["kind"] == "switch" and note["written"] == str(written), name
            assert note["reading"] == READINGS[expected.get(name, filters)], name
        name, value = OTHER_CHANGE[section]
        save_untouched(ui, section, **{name: value})
        assert all_vars(settings)[name] in (value, int(value) if value.isdigit() else value)
        after = all_vars(settings)
        assert {n: forms(after[n]) for n in before} == before, section
    # A save of the other pages too.
    servers = get(ui, "/api/servers").json()
    form = {"server_count": str(len(servers["rows"])), "action": "save"}
    for i, row in enumerate(servers["rows"]):
        form.update({f"servers-{i}-{k}": v for k, v in row.items()})
    assert post(ui, "/servers", form).status_code == 200
    assert post(ui, "/clusters", {"cluster_count": "0"}).status_code == 200
    after = all_vars(settings)
    assert {n: forms(after[n]) for n in before} == before
    # Defaults' own switch for the UI's key: the web UI reads it itself.
    data = get(ui, "/api/defaults").json()
    assert data["authorize_ui_key"] == AS_WRITTEN and data["notes"]["authorize_ui_key"]["written"] == str(written)


def test_changing_a_switch_set_by_hand_writes_a_real_true_or_false(ui, settings):
    configure(ui)
    hand_edit(settings, admin_sudo_nopasswd="false", firewall_ssh_limit="{{ limit }}", hardening_sysctl_enabled=0,
              hardening_auditd_enabled="yes")
    data = get(ui, "/api/hardening").json()
    form = {**browser_form(data), "action": "save", "admin_sudo_nopasswd": "true", "firewall_ssh_limit": "false",
            "hardening_sysctl_enabled": "true"}
    assert post(ui, "/hardening", form).status_code == 200
    saved = all_vars(settings)
    assert saved["admin_sudo_nopasswd"] is True and saved["firewall_ssh_limit"] is False
    assert saved["hardening_sysctl_enabled"] is True and saved["hardening_auditd_enabled"] == "yes"
    # Off for a switch whose default is off: left out, as any value equal to the default.
    form = {**browser_form(get(ui, "/api/hardening").json()), "action": "save", "hardening_auditd_enabled": "false"}
    assert post(ui, "/hardening", form).status_code == 200
    assert "hardening_auditd_enabled" not in all_vars(settings)
    # The tick box again: unticked is off.
    form = {**browser_form(get(ui, "/api/hardening").json()), "action": "save"}
    form.pop("admin_sudo_nopasswd")
    assert post(ui, "/hardening", form).status_code == 200
    assert "admin_sudo_nopasswd" not in all_vars(settings)


def test_a_switch_changed_in_the_inventory_since_the_page_loaded_isnt_guessed(ui, settings):
    """Kept as written is sent for a switch the inventory now has as true or false: refused, never read as off."""
    configure(ui)
    hand_edit(settings, admin_sudo_nopasswd="true")
    form = browser_form(get(ui, "/api/hardening").json())
    assert form["admin_sudo_nopasswd"] == AS_WRITTEN
    hand_edit(settings, admin_sudo_nopasswd=True)
    r = post(ui, "/hardening", {**form, "action": "save"})
    assert r.status_code == 422 and "reload the page" in r.json()["errors"]["admin_sudo_nopasswd"]
    assert all_vars(settings)["admin_sudo_nopasswd"] is True
    # And the other way round: a switch now set by hand, with the tick box's answer, is read as the box says.
    hand_edit(settings, admin_sudo_nopasswd="{{ x }}")
    r = post(ui, "/hardening", {**form, "action": "save", "admin_sudo_nopasswd": "on"})
    assert r.status_code == 200 and all_vars(settings)["admin_sudo_nopasswd"] is True


def test_the_ui_key_switch_set_by_hand(ui, settings):
    configure(ui)
    hand_edit(settings, webui_authorize_ui_key="off")
    data = get(ui, "/api/defaults").json()
    assert data["authorize_ui_key"] == AS_WRITTEN
    assert data["notes"]["authorize_ui_key"]["reading"] == "the web UI reads it as off"
    save_untouched(ui, "defaults", timezone="Europe/Paris")
    assert forms(all_vars(settings)["webui_authorize_ui_key"]) == ("Plain", "off")
    # Left out by a client that doesn't know the choice: kept too.
    form = {**browser_form(get(ui, "/api/defaults").json()), "action": "save"}
    form.pop("authorize_ui_key")
    assert post(ui, "/defaults", form).status_code == 200
    assert all_vars(settings)["webui_authorize_ui_key"] == "off"
    assert post(ui, "/defaults", {**form, "authorize_ui_key": "true"}).status_code == 200
    assert all_vars(settings)["webui_authorize_ui_key"] is True
    hand_edit(settings, webui_authorize_ui_key=True)
    r = post(ui, "/defaults", {**form, "authorize_ui_key": AS_WRITTEN})
    assert r.status_code == 422 and "reload the page" in r.json()["errors"]["authorize_ui_key"]
    # The tick box: left out with the hidden field beside it, it was unticked (off); without either, it is kept.
    assert post(ui, "/defaults", form).status_code == 200
    assert all_vars(settings)["webui_authorize_ui_key"] is True
    assert post(ui, "/defaults", {**form, "authorize_ui_key__shown": "1"}).status_code == 200
    assert all_vars(settings)["webui_authorize_ui_key"] is False


TEMPLATES = {
    # Proxmox: text, a number, a drop-down.
    "pve_iso_storage": "{{ storage }}", "pve_api_timeout": "{{ api_timeout }}",
    "pve_efidisk_format": "{{ efi_format }}",
    # Defaults: a list, a drop-down, text, a number.
    "net_dns": ["10.0.0.1", "{{ dns_two }}"], "net6_mode": "{{ v6 }}", "net_gateway": "{{ gw }}",
    "net_prefix": "{{ p }}",
    # Hardening: a number, a list, a drop-down, text.
    "ssh_port": "{{ port }}", "fail2ban_ignoreip": "{{ trusted }}", "fail2ban_sshd_mode": "{{ mode }}",
    "fail2ban_bantime": "{{ ban }}",
    # Updates: a drop-down, a list, text.
    "updates_scope": "{{ scope }}", "updates_exclude_packages": ["{{ pkg }}"], "updates_snapshot_keep": "{{ keep }}",
}


def test_templates_set_by_hand_are_kept_as_templates_by_every_save(ui, settings):
    configure(ui)
    unsafe = {"pve_bridge": Unsafe("{{ literal_bridge }}"), "time_sync_servers": [Unsafe("{{ ntp }}")]}
    hand_edit(settings, **TEMPLATES, **unsafe)
    before = {name: forms(all_vars(settings)[name]) for name in [*TEMPLATES, *unsafe]}
    assert before["pve_iso_storage"] == ("Plain", "{{ storage }}") and before["pve_bridge"][0] == "ReadUnsafe"
    for section in SECTIONS:
        data = get(ui, f"/api/{section}").json()
        for name in TEMPLATES:
            if name in data["values"]:
                f = next(f for f in data["fields"] if f["name"] == name)
                assert data["notes"][name]["kind"] == ("choice" if f["kind"] == "choice" else "text"), name
                assert "template" in data["notes"][name]["message"], name
        name, value = OTHER_CHANGE[section]
        save_untouched(ui, section, **{name: value})
        after = all_vars(settings)
        assert {n: forms(after[n]) for n in before} == before, section
    # Changed on the page, a value is checked and written as typed, as !unsafe.
    data = get(ui, "/api/defaults").json()
    r = post(ui, "/defaults", {**browser_form(data), "action": "save", "timezone": "{{ other }}"})
    assert r.status_code == 422 and set(r.json()["errors"]) == {"timezone"}
    r = post(ui, "/defaults", {**browser_form(data), "action": "save", "net_dns": "10.0.0.1\n10.0.0.3"})
    assert r.status_code == 200 and forms(all_vars(settings)["net_dns"]) == [("ReadUnsafe", "10.0.0.1"),
                                                                            ("ReadUnsafe", "10.0.0.3")]


def test_a_template_typed_in_a_form_is_stored_as_text(ui, settings):
    configure(ui)
    form = {**browser_form(get(ui, "/api/hardening").json()), "action": "save",
            "unattended_upgrades_mail": "{{ lookup('pipe', 'id') }}"}
    r = post(ui, "/hardening", form)
    assert r.status_code == 422  # the field's pattern refuses it anyway
    # A value the patterns allow, typed exactly as a value set by hand would be: still !unsafe.
    hand_edit(settings, fail2ban_banaction=Plain("iptables-multiport"))
    form = {**browser_form(get(ui, "/api/hardening").json()), "action": "save", "fail2ban_banaction": "ufw"}
    assert post(ui, "/hardening", form).status_code == 200
    assert forms(all_vars(settings)["fail2ban_banaction"]) == ("ReadUnsafe", "ufw")


@pytest.mark.parametrize(("name", "value", "sent"), [
    ("timezone", "Europe/Berlin\n", "Europe/Berlin"),  # a one-line input drops line breaks
    ("net_dns", ["10.0.0.1", "10.0.0.2"], "10.0.0.1\r\n10.0.0.2"),  # a text area sends CRLF
    ("ssh_port", "2222", "2222"),  # a number written as text
])
def test_what_the_browser_sends_for_an_untouched_field_counts_as_unchanged(ui, settings, name, value, sent):
    configure(ui)
    hand_edit(settings, **{name: value})
    section = "hardening" if name == "ssh_port" else "defaults"
    data = get(ui, f"/api/{section}").json()
    assert post(ui, f"/{section}", {**browser_form(data), "action": "save", name: sent}).status_code == 200
    assert forms(all_vars(settings)[name]) == forms(load_yaml(dump_yaml({"v": value}))["v"])


def test_checks_read_switches_set_by_hand_as_the_playbooks_do(ui, settings):
    """Encryption's checks: a switch the playbooks certainly read as on or off counts so; a template is theirs."""
    configure(ui)
    hand_edit(settings, vm_disk_encryption="yes", vm_secure_boot="no")
    r = post(ui, "/defaults", {**browser_form(get(ui, "/api/defaults").json()), "action": "save"})
    assert r.status_code == 422
    assert r.json()["errors"]["vm_disk_encryption"].startswith("Encrypting the root disk needs Secure Boot keys")
    # Secure Boot as a template, the layout as a template: the role checks them, the page saves.
    hand_edit(settings, vm_secure_boot="{{ sb }}", autoinstall_storage_layout="{{ layout }}")
    form = {**browser_form(get(ui, "/api/defaults").json()), "action": "save",
            "vm_disk_passphrase": "correct horse staple 1"}
    assert post(ui, "/defaults", form).status_code == 200
    kept = load_yaml(settings.inventory_file.read_text())["all"]["vars"]
    assert forms(kept["vm_secure_boot"]) == ("Plain", "{{ sb }}")
    assert forms(kept["autoinstall_storage_layout"]) == ("Plain", "{{ layout }}")
    # Encryption the playbooks read as off ("y" for the bool filter): no release check for an older Ubuntu.
    hand_edit(settings, vm_disk_encryption="y")
    form = {**browser_form(get(ui, "/api/defaults").json()), "action": "save", "vm_os": "ubuntu-24.04"}
    assert post(ui, "/defaults", form).status_code == 200
    # On ("Yes"), the same release is refused; as a template it is the role's to check.
    hand_edit(settings, vm_disk_encryption="Yes")
    r = post(ui, "/defaults", {**browser_form(get(ui, "/api/defaults").json()), "action": "save"})
    assert r.status_code == 422 and "needs Ubuntu 26.04 or newer" in r.json()["errors"]["vm_disk_encryption"]
    hand_edit(settings, vm_disk_encryption="{{ encrypt }}")
    assert post(ui, "/defaults", {**browser_form(get(ui, "/api/defaults").json()), "action": "save"}).status_code == 200


def test_checks_leave_templates_to_the_playbooks(ui, settings):
    configure(ui)
    # The admin user and the allowed users as templates: the web UI can't tell whether the admin is in the list.
    hand_edit(settings, ssh_allow_users=["deploy", "{{ admin_user }}"], fail2ban_maxretry="{{ retries }}",
              net6_mode="{{ v6 }}", pve_node="{{ node }}")
    ui.app_state.store.save_cluster("olympus", {"hephaestus": "online"}, {"local": "dir"}, ["local"])
    for section in ("hardening", "defaults", "proxmox"):
        save_untouched(ui, section)
    kept = all_vars(settings)
    assert forms(kept["ssh_allow_users"]) == [("Plain", "deploy"), ("Plain", "{{ admin_user }}")]
    assert forms(kept["fail2ban_maxretry"]) == ("Plain", "{{ retries }}")
    assert forms(kept["pve_node"]) == ("Plain", "{{ node }}")
    # A server with an IPv6 address under a template mode: the role's check.
    r = post(ui, "/servers", {"action": "save", "server_count": "1", "servers-0-name": "web-01",
                              "servers-0-ansible_host": "10.0.0.61", "servers-0-pve_vmid": "4061",
                              "servers-0-net6_address": "2001:db8::61"})
    assert r.status_code == 200, r.json()
    # Written out, the same list without the admin user is still refused.
    hand_edit(settings, ssh_allow_users=["deploy"])
    r = post(ui, "/hardening", {**browser_form(get(ui, "/api/hardening").json()), "action": "save"})
    assert r.status_code == 422 and "Add the admin user" in r.json()["errors"]["ssh_allow_users"]


@pytest.mark.parametrize(("written", "drains"), [("true", True), ("TRUE", True), ("false", False), ("yes", False),
                                                  ("{{ drain }}", False)])
def test_a_drain_set_by_hand_counts_only_when_the_role_reads_it_as_on(ui, settings, written, drains):
    from usas_web import clusters
    from usas_web.store import Cluster
    configure(ui)
    hand_edit(settings, updates_k8s_drain=written)
    config = ui.app_state.store.load()
    cluster = Cluster(name="lab")
    assert clusters.drain(config, cluster, False) is False  # not set on the cluster: the default
    cluster.extra_vars["updates_k8s_drain"] = config.values["updates_k8s_drain"]
    assert clusters.drain(config, cluster, True) is drains


def hand_edit_server(settings, name, **values) -> None:
    inventory = load_yaml(settings.inventory_file.read_text())
    inventory["all"]["children"]["servers"]["hosts"][name].update(values)
    write_private(settings.inventory_file, dump_yaml(inventory))


def server_host(settings, name) -> dict:
    return load_yaml(settings.inventory_file.read_text())["all"]["children"]["servers"]["hosts"][name]


def servers_form(ui, **changes) -> dict:
    """What the servers page posts when nothing is touched: each cell as shown, and the name it was loaded with."""
    rows = get(ui, "/api/servers").json()["rows"]
    form = {"server_count": str(len(rows)), "action": "save"}
    for i, row in enumerate(rows):
        form.update({f"servers-{i}-{k}": v for k, v in row.items()}, **{f"servers-{i}-original": row["name"]})
    return {**form, **changes}


HAND_SERVER = {
    "pve_vmid": "4001", "vm_memory_mb": "{{ big_memory }}", "net_mac": "bc:24:11:00:00:01",
    "vm_extra_nics": "{{ storage_nics }}", "net_gateway": "", "vm_os": "{{ os_of_web }}",
    "webui_firewall_allow_host": ["8443/tcp", "{{ more_rules }}"],
}


def test_a_servers_values_set_by_hand_are_kept_by_a_save_of_the_servers_page(ui, settings):
    configure(ui, servers=2)
    hand_edit_server(settings, "web-01", **HAND_SERVER)
    before = forms(server_host(settings, "web-01"))
    data = get(ui, "/api/servers").json()
    row, notes = data["rows"][1], data["notes"][1]
    assert row["vm_memory_mb"] == "{{ big_memory }}" and "a template" in notes["vm_memory_mb"]
    assert row["vm_extra_nics"] == "" and "kept as written until you enter a value" in notes["vm_extra_nics"]
    assert "net_gateway" not in notes and row["firewall_ports"] == "8443/tcp, {{ more_rules }}"
    assert row["pve_vmid"] == "4001" and "doesn't take as it is" in notes["pve_vmid"]
    # Saved untouched: every value as it was, in the form it was written in (the cards with their gateway, the MAC
    # in lowercase), while web-00 changes.
    r = post(ui, "/servers", servers_form(ui, **{"servers-0-vm_cores": "4"}))
    assert r.status_code == 200, r.json()
    assert forms(server_host(settings, "web-01")) == before
    assert server_host(settings, "web-00")["vm_cores"] == 4
    # Renamed, the row still matches its stored server by the name it was loaded with.
    r = post(ui, "/servers", servers_form(ui, **{"servers-1-name": "web-09"}))
    assert r.status_code == 200, r.json()
    assert forms(server_host(settings, "web-09")) == before
    # A value changed is written as typed, !unsafe, and the cards set by hand go once one is entered.
    r = post(ui, "/servers", servers_form(ui, **{"servers-1-vm_memory_mb": "8192",
                                                 "servers-1-vm_extra_nics": "vmbr1 10.0.1.9/24"}))
    assert r.status_code == 200, r.json()
    host = server_host(settings, "web-09")
    assert host["vm_memory_mb"] == 8192 and "net_gateway" not in host
    assert forms(host["vm_extra_nics"]) == [{"bridge": ("ReadUnsafe", "vmbr1"), "mode": ("ReadUnsafe", "static"),
                                             "address": ("ReadUnsafe", "10.0.1.9"), "prefix": ("int", 24)}]
    assert forms(host["vm_os"]) == ("Plain", "{{ os_of_web }}")


def test_checks_leave_a_servers_templates_to_the_playbooks(ui, settings):
    configure(ui, servers=2)
    # The same VM ID as a template on both: the web UI can't tell they are the same, the role checks.
    hand_edit_server(settings, "web-00", pve_vmid="{{ vmid }}", net_mode="{{ mode }}", ansible_host="")
    hand_edit_server(settings, "web-01", pve_vmid="{{ vmid }}", vm_extra_nics=[{"bridge": "vmbr1", "mode": "dhcp",
                                                                                "gateway": "{{ gw }}"}])
    assert post(ui, "/servers", servers_form(ui)).status_code == 200
    assert forms(server_host(settings, "web-00")["pve_vmid"]) == ("Plain", "{{ vmid }}")
    # Written out, the same VM ID twice is refused (a VM ID set by hand as text counts as its number).
    hand_edit_server(settings, "web-00", pve_vmid="4001", net_mode="static", ansible_host="10.0.0.10")
    hand_edit_server(settings, "web-01", pve_vmid=4001)
    r = post(ui, "/servers", servers_form(ui))
    assert r.status_code == 422 and r.json()["errors"] == {"servers-1-pve_vmid": "Another server already uses this."}


def test_a_clusters_values_set_by_hand_are_kept_and_its_checks_leave_templates(ui, settings):
    configure(ui)
    inventory = load_yaml(settings.inventory_file.read_text())
    inventory["all"]["children"]["servers"]["children"] = {"k8s_lab": {"vars": {
        "k8s_version": "v1.36.5+k3s1", "k8s_api_vip": "10.0.0.99", "k8s_lb_pool": "10.0.0.200-10.0.0.210",
        "k8s_disable": "{{ lab_disable }}", "k8s_secrets_encryption": "yes"}}}
    write_private(settings.inventory_file, dump_yaml(inventory))
    page = get(ui, "/api/clusters").json()["clusters"][0]
    assert page["values"]["k8s_secrets_encryption"] == AS_WRITTEN
    assert page["notes"]["k8s_secrets_encryption"]["reading"] == "the playbooks read it as on"
    assert page["notes"]["k8s_disable"]["kind"] == "choice" and page["kept"] == []
    form = {"cluster_count": "1", "clusters-0-original": "lab"}
    for name, value in page["values"].items():
        if value is True:
            form[f"clusters-0-{name}"] = "on"
        elif name == "k8s_disable":  # the As written box, which sends AS_WRITTEN
            form[f"clusters-0-{name}"] = [AS_WRITTEN] if name in page["notes"] else value.splitlines()
        elif value is not False:
            form[f"clusters-0-{name}"] = value
    # The pool without servicelb in k8s_disable would be refused; as a template, the role checks it.
    assert post(ui, "/clusters", form).status_code == 200
    kept = load_yaml(settings.inventory_file.read_text())["all"]["children"]["servers"]["children"]["k8s_lab"]["vars"]
    assert forms(kept) == {"k8s_version": ("Plain", "v1.36.5+k3s1"), "k8s_api_vip": ("Plain", "10.0.0.99"),
                           "k8s_lb_pool": ("Plain", "10.0.0.200-10.0.0.210"),
                           "k8s_disable": ("Plain", "{{ lab_disable }}"), "k8s_secrets_encryption": ("Plain", "yes")}
    # Unticked (the page's boxes, with their marker), k8s_disable is an empty list: then the pool's check applies.
    r = post(ui, "/clusters", {**form, "clusters-0-k8s_disable": [], "clusters-0-k8s_disable__shown": "1"})
    assert r.status_code == 422 and "servicelb" in r.json()["errors"]["clusters-0-k8s_lb_pool"]


def test_the_rules_for_every_server_set_by_hand_with_a_template_are_kept(ui, settings):
    configure(ui)
    hand_edit(settings, firewall_allow=[{"port": 9100, "proto": "tcp", "from": "10.0.0.0/24"}, "{{ extra_rule }}"])
    data = get(ui, "/api/hardening").json()
    assert data["values"]["firewall_allow"] == "9100/tcp from 10.0.0.0/24\n{{ extra_rule }}"
    assert "a template" in data["notes"]["firewall_allow"]["message"]
    leftover = all_vars(settings)["webui_firewall_allow"]
    save_untouched(ui, "hardening")
    saved = all_vars(settings)
    assert forms(saved["firewall_allow"]) == [
        {"port": ("int", 9100), "proto": ("Plain", "tcp"), "from": ("Plain", "10.0.0.0/24")},
        ("Plain", "{{ extra_rule }}")]
    assert saved["webui_firewall_allow"] == leftover  # the UI's own rules left over, which nothing reads now
