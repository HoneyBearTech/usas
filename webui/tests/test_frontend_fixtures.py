"""The front end's tests use the API's real answers for the settings pages (webui/frontend/test/fixtures/
sections.json). This checks the file is still what the API answers, so the app's tests can't drift from the
server. When a role or schema.py changes a field, write the file again:
USAS_UPDATE_FIXTURES=1 python -m pytest tests/test_frontend_fixtures.py (see docs/testing.md)."""

import json
import os

from usas_web.store import dump_yaml, load_yaml, write_private

from .conftest import DEFAULTS, HARDENING, PROXMOX, REPO, post

FIXTURES = REPO / "webui" / "frontend" / "test" / "fixtures" / "sections.json"


def answers(ui) -> dict:
    post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_node": "hephaestus"})
    post(ui, "/defaults", {"action": "save", **DEFAULTS})
    post(ui, "/hardening", HARDENING)
    post(ui, "/clusters", {"cluster_count": "1", "clusters-0-name": "lab", "clusters-0-k8s_version": "v1.36.5+k3s1",
                           "clusters-0-k8s_api_vip": "10.0.0.99", "clusters-0-k8s_disable": "servicelb",
                           "clusters-0-k8s_flannel_backend": "vxlan", "clusters-0-k8s_server_taint": "on",
                           "clusters-0-k8s_secrets_encryption": "on", "clusters-0-k8s_token": "a" * 64})
    post(ui, "/servers", {"server_count": "2", "servers-0-name": "web-01", "servers-0-ansible_host": "10.0.0.61",
                          "servers-0-pve_vmid": "4061", "servers-0-firewall_ports": "443/tcp",
                          "servers-0-k8s_cluster": "lab", "servers-0-k8s_role": "server",
                          "servers-1-name": "db-01",
                          "servers-1-ansible_host": "10.0.0.70", "servers-1-pve_vmid": "4070",
                          "servers-1-vm_memory_mb": "8192", "servers-1-pve_node": "ares",
                          "servers-1-vm_os": "debian-13", "servers-1-vm_install_method": "cloud_image"})
    ui.app_state.store.save_cluster("olympus", {"hephaestus": "online", "ares": "online", "hermes": "offline"},
                                    {"local": "dir", "synology-nfs": "nfs, shared"}, ["synology-nfs"])
    data = {k: ui.get(f"/api/{k}").json() for k in ("proxmox", "defaults", "hardening", "servers", "updates",
                                                "clusters")}
    data["defaults"]["timezones"] = ["America/Chicago", "Etc/UTC", "Europe/Berlin"]  # a few are enough
    data["updates"]["timezones"] = data["defaults"]["timezones"]
    # Values set by hand in hosts.yml that the pages keep as written: their notes and the switches' three choices.
    path = ui.app_state.settings.inventory_file
    inventory = load_yaml(path.read_text())
    inventory["all"]["vars"].update(
        admin_sudo_nopasswd="false", hardening_sysctl_enabled=0, fail2ban_maxretry="{{ retries }}",
        vm_disk_encryption="{{ encrypt_all }}", net6_mode="{{ v6 }}", net_dns=["10.0.0.1", "{{ dns_two }}"],
        webui_authorize_ui_key="off")
    write_private(path, dump_yaml(inventory))
    data["kept"] = {k: ui.get(f"/api/{k}").json() for k in ("defaults", "hardening")}
    data["kept"]["defaults"]["timezones"] = data["defaults"]["timezones"]
    return data


def test_the_fixtures_are_what_the_api_answers(ui):
    live = answers(ui)
    if os.environ.get("USAS_UPDATE_FIXTURES"):
        FIXTURES.write_text(json.dumps(live, indent=1, ensure_ascii=False) + "\n")
    assert json.loads(FIXTURES.read_text()) == live
