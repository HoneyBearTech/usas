#!/usr/bin/env python3
"""A small stand-in for the Proxmox VE API, for the integration tests.

It answers for a cluster of two nodes (NODES), each with its own ISO storages, and implements only the calls
that the proxmox_vm role and community.proxmox.proxmox_kvm make. It keeps VMs in memory, on the node each was
created on, and pretends to run the installer: after a VM's first start it reports "running" for a few status
polls, then "stopped" (the installer powering the VM off). VMs whose ID is in HANG_VMIDS never stop, to test
the role's failure path. Like Proxmox, a start request only starts a task: the VM's status stays "stopped"
until that task has been seen running and then finished.

Once an installed VM runs, its guest agent answers network-get-interfaces (after saying it isn't running
yet, as while the system boots): one interface per network card, with the card's MAC address. net0 of a VM
in DHCP_LEASES has that address; the others have only a link-local one, as with no DHCP server.

It also serves a public-keys file over plain HTTP, standing in for https://github.com/<user>.keys.

With --fixture-vms it also lists the fixed VMs in FIXTURE_VMS, for the web UI's VMs page: their configs and
their guest agents (network-get-interfaces, get-osinfo, get-host-name), including an agent that isn't
running, a slow one, one the token may not ask, Debian, an Ubuntu and a Fedora release the OS catalog doesn't
have, Windows, a template, a container, and hostile strings. Off by default, so the playbook tests see only the VMs they create.

To stand in for pveproxy restarting a worker, POST /mock/drop with JSON {"method": "GET", "path": "<regex>",
"when": "before" or "after", "times": 1} drops the next matching API calls: "before" closes the connection
without answering, "after" carries the call out (a VM is created) and then closes it without answering. The
dropped calls are listed in the state's "dropped".

To stand in for something in front of Proxmox that redirects, POST /mock/redirect with JSON {"method": "GET",
"path": "<regex>", "status": 302, "location": "<url>", "times": 1} answers the next matching API calls (after their
token was checked) with that redirect. They are listed in the state's "redirected". Point it at the plain HTTP port
below: every request that one gets is listed in "plain_http", with its Authorization header.

With --fixture-updates it lists the VMs of UPDATE_FIXTURE_VMS instead (or as well), the cluster tests/updates.sh
discovers with the usas_pve inventory plugin: on both nodes, with tags, a pool and an HA state, and one VM for each
reason the updates playbook leaves a VM alone. Their snapshots (GET, POST and DELETE .../snapshot, as tasks) are in
the state's "snapshots"; VM 4093 starts with the operator's own snapshots and an old one of the playbook's. POST
/mock/fixture with JSON {"vmid": 4093, "set": {"feature_snapshot": false}} changes a fixture VM while the mock
runs: feature_snapshot false says its disks can't have snapshots, forbid_snapshot true refuses snapshots as
Proxmox does when the token's role lacks VM.Snapshot.

Usage: mock_pve.py --cert CERT --key KEY --keys-file FILE [--port 8006] [--keys-port 8081] [--bind 127.0.0.1]
                   [--fixture-vms] [--fixture-updates] [--vm-target VMID=IPV4 ...]
The state (VMs, config changes, requests) is at GET /mock/state, for the tests' assertions.
"""

import argparse
import json
import re
import ssl
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TOKEN = "PVEAPIToken=ansible@pve!test=00000000-0000-4000-8000-000000000000"
# A cluster of two nodes. Each has the node-local "local" and the cluster's shared "synology-nfs" for ISO images;
# only the first also has "usb-iso", a node-local storage the second can't use. A VM lives on the node it was
# created on, and its calls must name that node, as in Proxmox.
NODES = ("pve-test", "pve-test-2")
NODE = NODES[0]  # where the fixture VMs live
NODE_STORAGES = {
    "pve-test": ("local", "local-lvm", "synology-nfs", "usb-iso"),
    "pve-test-2": ("local", "local-lvm", "synology-nfs"),
}
STORAGES = {
    "local": {"type": "dir", "content": "iso,vztmpl,backup", "shared": 0},
    "local-lvm": {"type": "lvmthin", "content": "images,rootdir", "shared": 0},
    "synology-nfs": {"type": "nfs", "content": "images,iso,import", "shared": 1},
    "usb-iso": {"type": "dir", "content": "iso", "shared": 0},
}
HANG_VMIDS = {4099}
POLLS_BEFORE_POWEROFF = 2
# Like Proxmox, /cluster/resources shows a VM's status as pvestatd last saw it: a few seconds behind a change.
RESOURCES_LAG_SECONDS = 3
# The address DHCP "gives" net0. The test server is a container reached on this machine, hence 127.0.0.1.
DHCP_LEASES = {4063: "127.0.0.1"}
FORBIDDEN_AGENT_VMIDS = {4066}  # the token may not ask these VMs' agents (no VM.GuestAgent.Audit)
AGENT_POLLS_BEFORE_READY = 1

LOCK = threading.Lock()
STATE = {"vms": {}, "requests": [], "drops": [], "dropped": [], "redirects": [], "redirected": [], "plain_http": [],
         "snapshots": {}}
FIXTURES = {"enabled": False, "updates": False}
# Keys of a fixture VM that only steer the mock, never listed in /cluster/resources.
MOCK_ONLY_KEYS = ("config", "agent", "type", "status", "node", "snapshots", "feature_snapshot", "forbid_snapshot")
# Used and total bytes of the storages, for /nodes/{node}/storage/{id}/status: local-lvm is nearly full.
STORAGE_USE = {"local-lvm": (90 * 2**30, 100 * 2**30), "synology-nfs": (400 * 2**30, 1000 * 2**30)}
# Snapshot names Proxmox accepts.
SNAPSHOT_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,39}")
SLOW_AGENT_SECONDS = 7  # longer than the web UI waits for one agent call


def _iface(name, *addresses, kind="ipv4"):
    return {"name": name, "hardware-address": "bc:24:11:00:00:01",
            "ip-addresses": [{"ip-address": a, "ip-address-type": kind, "prefix": 24} for a in addresses]}


def _ubuntu(version, codename):
    return {"id": "ubuntu", "name": "Ubuntu", "version-id": version, "pretty-name": f"Ubuntu {version} LTS",
            "version": f"{version} LTS ({codename})", "kernel-release": "6.17.0-5-generic", "machine": "x86_64"}


HOSTILE = "<img src=x onerror=alert(1)>\u202e\x1b[31mUbuntu\x00 " + "A" * 400
# vmid -> the resource entry's extra fields, the config, and the agent: (behaviour, interfaces, osinfo, name).
FIXTURE_VMS = {
    101: {"name": "web-2604", "tags": "ansible;ubuntu", "cpu": 0.12, "maxcpu": 4, "mem": 1_610_612_736,
          "maxmem": 4_294_967_296, "uptime": 86_400,
          "config": {"agent": "1", "ostype": "l26", "description": "Installed by ubuntu-server-auto-setup (Ubuntu 26.04.1)"},
          "agent": ("ok", [_iface("lo", "127.0.0.1"), _iface("docker0", "172.17.0.1"), _iface("eth1", "192.168.50.21"),
                           _iface("eth0", "10.10.10.21", "fe80::1", kind="ipv4"), _iface("eth0", "fd00::21", kind="ipv6")],
                    _ubuntu("26.04", "Resolute Raccoon"), "web-2604")},
    102: {"name": "db-2404", "cpu": 0.53, "maxcpu": 2, "mem": 3_221_225_472, "maxmem": 4_294_967_296, "uptime": 3600,
          "config": {"agent": "enabled=1,fstrim_cloned_disks=1", "ostype": "l26"},
          "agent": ("ok", [_iface("ens18", "10.10.10.22")], _ubuntu("24.04", "Noble Numbat"), "db-2404")},
    103: {"name": "agent-stopped", "maxcpu": 2, "mem": 1_073_741_824, "maxmem": 2_147_483_648, "uptime": 120,
          "config": {"agent": "1", "ostype": "l26"}, "agent": ("not-running",)},
    104: {"name": "no-agent", "maxcpu": 1, "mem": 536_870_912, "maxmem": 1_073_741_824, "uptime": 5000,
          "config": {"ostype": "l26", "ipconfig0": "ip=10.10.10.24/24,gw=10.10.10.1"}},
    105: {"name": "debian-13", "maxcpu": 2, "mem": 805_306_368, "maxmem": 2_147_483_648, "uptime": 7200,
          "config": {"agent": "1", "ostype": "l26"},
          "agent": ("ok", [_iface("ens18", "10.10.10.25")],
                    {"id": "debian", "version-id": "13", "pretty-name": "Debian GNU/Linux 13 (trixie)"}, "debian-13")},
    106: {"name": "windows-11", "maxcpu": 4, "mem": 6_442_450_944, "maxmem": 8_589_934_592, "uptime": 600,
          "config": {"agent": "1", "ostype": "win11"},
          "agent": ("ok", [_iface("Ethernet", "10.10.10.26")],
                    {"id": "mswindows", "version-id": "11", "pretty-name": "Windows 11 Pro"}, "WIN-11")},
    107: {"name": "srv-stopped", "status": "stopped", "tags": "ubuntu;ansible", "maxcpu": 2, "maxmem": 2_147_483_648,
          "config": {"agent": "1", "ostype": "l26", "description": "Installed by ubuntu-server-auto-setup (Ubuntu 26.04.1)"}},
    108: {"name": "ubuntu-template", "status": "stopped", "template": 1, "maxcpu": 2, "maxmem": 2_147_483_648,
          "config": {"agent": "1", "ostype": "l26", "template": 1}},
    109: {"name": "Bad_Name<b>", "tags": "<script>;ok", "maxcpu": 1, "mem": 268_435_456, "maxmem": 536_870_912,
          "uptime": 10, "config": {"agent": "1", "ostype": "l26"},
          "agent": ("ok", [_iface("eth0\u202e", "999.1.1.1", "10.10.10.29; rm -rf /", "169.254.1.1", "224.0.0.1",
                                  "10.10.10.29")],
                    {"id": "ubuntu", "version-id": "26.04", "pretty-name": HOSTILE}, "bad_host!")},
    110: {"name": "slow-agent", "maxcpu": 1, "mem": 268_435_456, "maxmem": 1_073_741_824, "uptime": 50,
          "config": {"agent": "1", "ostype": "l26"}, "agent": ("slow", [_iface("ens18", "10.10.10.30")],
                                                               _ubuntu("26.04", "Resolute Raccoon"), "slow-agent")},
    111: {"name": "agent-forbidden", "maxcpu": 1, "mem": 268_435_456, "maxmem": 1_073_741_824, "uptime": 50,
          "config": {"agent": "1", "ostype": "l26"}, "agent": ("forbidden",)},
    112: {"name": "jammy", "maxcpu": 1, "mem": 268_435_456, "maxmem": 1_073_741_824, "uptime": 50,
          "config": {"agent": "1", "ostype": "l26"},
          "agent": ("ok", [_iface("ens18", "10.10.10.32")], _ubuntu("22.04", "Jammy Jellyfish"), "jammy")},
    # Releases the OS catalog doesn't have: an Ubuntu release (needs an override) and another system (not supported).
    113: {"name": "plucky", "maxcpu": 1, "mem": 268_435_456, "maxmem": 1_073_741_824, "uptime": 50,
          "config": {"agent": "1", "ostype": "l26"},
          "agent": ("ok", [_iface("ens18", "10.10.10.33")],
                    {"id": "ubuntu", "version-id": "25.04", "pretty-name": "Ubuntu 25.04"}, "plucky")},
    114: {"name": "fedora-41", "maxcpu": 1, "mem": 268_435_456, "maxmem": 1_073_741_824, "uptime": 50,
          "config": {"agent": "1", "ostype": "l26"},
          "agent": ("ok", [_iface("ens18", "10.10.10.34")],
                    {"id": "fedora", "version-id": "41", "pretty-name": "Fedora Linux 41"}, "fedora-41")},
    200: {"name": "ct-dns", "type": "lxc", "maxcpu": 1, "mem": 67_108_864, "maxmem": 536_870_912, "uptime": 99_999},
}


# With --fixture-updates: the cluster tests/updates.sh discovers with the usas_pve inventory plugin. 4091 is the
# static upd-usas (on the other node than its inventory says nothing about); 4093 and 4094 are VMs nobody put in
# the inventory, reached through the test inventory's vm-4093 and vm-4094 (the containers); the rest are VMs the
# playbook must leave alone, one for each reason; 4087 is left out by the test's exclude.
UPDATE_FIXTURE_VMS = {
    4091: {"name": "upd-usas-pve", "node": "pve-test-2", "tags": "ubuntu;ansible",
           "config": {"agent": "1", "ostype": "l26", "description": "Installed by ubuntu-server-auto-setup (Ubuntu 26.04.1)",
                      "scsi0": "synology-nfs:4091/vm-4091-disk-0.qcow2,size=32G", "ide2": "none,media=cdrom"},
           "agent": ("ok", [_iface("ens18", "10.99.0.91")], _ubuntu("26.04", "Resolute Raccoon"), "upd-usas")},
    4092: {"name": "ct-cache", "type": "lxc"},
    4093: {"name": "legacy-web", "tags": "prod;web", "pool": "prod", "hastate": "started",
           "config": {"agent": "1", "ostype": "l26", "scsi0": "local-lvm:vm-4093-disk-0,size=32G"},
           # The operator's own (one named like the playbook's, without its description), and an old one of the
           # playbook's, which its clean-up deletes.
           "snapshots": [
               {"name": "before-upgrade", "description": "mine", "snaptime": 1_700_000_000, "vmstate": 0},
               {"name": "usas_upd_20200102_000000", "description": "copied by hand", "snaptime": 1_577_923_200,
                "vmstate": 0, "parent": "before-upgrade"},
               {"name": "usas_upd_20200101_000000", "snaptime": 1_577_836_800, "vmstate": 0,
                "description": "USAS updates run 20200101T000000Z-abcd; safe to delete after 2020-01-08\n"},
           ],
           "agent": ("ok", [_iface("ens18", "10.99.0.93")], _ubuntu("24.04", "Noble Numbat"), "legacy-web")},
    4094: {"name": "Legacy_DB", "tags": "prod",
           "config": {"agent": "1", "ostype": "l26"},
           "agent": ("ok", [_iface("ens18", "10.99.0.94")], _ubuntu("24.04", "Noble Numbat"), "legacy-db")},
    4095: {"name": "old-app", "status": "stopped", "tags": "prod", "config": {"agent": "1", "ostype": "l26"}},
    4096: {"name": "backing-up", "lock": "backup", "tags": "prod", "config": {"agent": "1", "ostype": "l26"},
           "agent": ("ok", [_iface("ens18", "10.99.0.96")], _ubuntu("24.04", "Noble Numbat"), "backing-up")},
    4097: {"name": "hands-off", "tags": "prod;usas-no-updates", "config": {"agent": "1", "ostype": "l26"},
           "agent": ("ok", [_iface("ens18", "10.99.0.97")], _ubuntu("24.04", "Noble Numbat"), "hands-off")},
    4098: {"name": "golden-image", "status": "stopped", "template": 1, "config": {"ostype": "l26", "template": 1}},
    4085: {"name": "win-desk", "tags": "prod", "config": {"agent": "1", "ostype": "win11"},
           "agent": ("ok", [_iface("Ethernet", "10.99.0.85")],
                     {"id": "mswindows", "version-id": "11", "pretty-name": "Windows 11 Pro"}, "WIN-DESK")},
    4086: {"name": "no-address", "tags": "prod", "config": {"ostype": "l26"}},
    4087: {"name": "scratch", "tags": "prod", "config": {"agent": "1", "ostype": "l26"},
           "agent": ("ok", [_iface("ens18", "10.99.0.87")], _ubuntu("24.04", "Noble Numbat"), "scratch")},
}


def fixture_vms():
    """The fixture VMs the mock lists: the VMs page's, the updates tests', or none."""
    return {**(FIXTURE_VMS if FIXTURES["enabled"] else {}), **(UPDATE_FIXTURE_VMS if FIXTURES["updates"] else {})}


def fixture_resources():
    data = []
    for vmid, vm in fixture_vms().items():
        kind = vm.get("type", "qemu")
        entry = {"vmid": vmid, "id": f"{kind}/{vmid}", "node": vm.get("node", NODE), "type": kind,
                 "status": vm.get("status", "running")}
        entry.update({k: v for k, v in vm.items() if k not in MOCK_ONLY_KEYS})
        data.append(entry)
    return data


def _parse_bool(value):
    """A Proxmox boolean (it accepts 1/0, yes/no, on/off and true/false in any case)."""
    lowered = str(value).lower()
    if lowered in ("1", "yes", "on", "true"):
        return True
    if lowered in ("0", "no", "off", "false"):
        return False
    raise ValueError(f"invalid boolean value '{value}'")


def _special_disks(config, vmid):
    """Checks efidisk0 and tpmstate0 as Proxmox does and stores them the way it does: the allocated volume, then
    the options (booleans as 1 or 0). Returns an error message, or None."""
    disk_number = 0
    for key in ("efidisk0", "tpmstate0"):
        if key not in config:
            continue
        storage_size, *options = config[key].split(",")
        storage, _, size = storage_size.partition(":")
        opts = dict(option.partition("=")[::2] for option in options)
        opts.pop("format", None)
        if not storage or size != "1":
            return f"{key}: expected <storage>:1 for a new volume, got '{storage_size}'"
        if key == "efidisk0":
            if config.get("bios") != "ovmf":
                return "efidisk0: only for bios=ovmf"
            try:
                keys = _parse_bool(opts.get("pre-enrolled-keys", "0"))
            except ValueError as err:
                return f"efidisk0: pre-enrolled-keys: {err}"
            if keys and opts.get("efitype") != "4m":
                return "efidisk0: pre-enrolled-keys needs efitype=4m"
            opts["pre-enrolled-keys"] = "1" if keys else "0"
        elif opts.get("version") not in ("v1.2", "v2.0"):
            return f"tpmstate0: version must be v1.2 or v2.0, got '{opts.get('version')}'"
        volume = f"{storage}:vm-{vmid}-disk-{disk_number}"
        disk_number += 1
        opts["size"] = "4M"
        config[key] = ",".join([volume, *(f"{k}={v}" for k, v in sorted(opts.items()))])
    return None


def storage_entry(name):
    """A storage as /storage lists it: "nodes" names the nodes that have it, unless every node does."""
    entry = {"storage": name, **STORAGES[name]}
    nodes = [n for n in NODES if name in NODE_STORAGES[n]]
    if len(nodes) < len(NODES):
        entry["nodes"] = ",".join(nodes)
    return entry


def set_status(vm, status):
    """Changes a VM's status, remembering the old one for /cluster/resources."""
    vm["listed"] = (vm["status"], time.time())
    vm["status"] = status


def listed_status(vm):
    """A VM's status as /cluster/resources shows it: the previous one for a few seconds after a change."""
    previous, since = vm.get("listed", (vm["status"], 0))
    return previous if time.time() - since < RESOURCES_LAG_SECONDS else vm["status"]


IMAGE_NAME_CHARS = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._+-"


def _import_from(config, node):
    """Checks a disk's import-from as Proxmox does: an image in Import content of a storage the node has, into a new
    volume (<storage>:0). Returns an error message, or None."""
    for key, value in config.items():
        if not re.fullmatch(r"(scsi|virtio|sata|ide)[0-9]+", key) or "import-from=" not in value:
            continue
        target, *options = value.split(",")
        source = dict(option.partition("=")[::2] for option in options)["import-from"]
        storage, _, volume = source.partition(":")
        if not target.endswith(":0"):
            return f"{key}: import-from needs a new volume (<storage>:0), got '{target}'"
        if storage not in NODE_STORAGES.get(node, []) or "import" not in STORAGES[storage]["content"].split(","):
            return f"{key}: storage '{storage}' doesn't allow Import content on {node}"
        name = volume.removeprefix("import/")
        if name == volume or not name.endswith(".qcow2") or name.strip(IMAGE_NAME_CHARS) or "/" in name:
            return f"{key}: '{source}' isn't an image in Import content"
    return None


def _new_disks(form, node):
    """Checks the new empty disks a config update adds (scsi1 and up, "<storage>:<size in GB>,..."), as Proxmox
    does: a storage of the node that allows disk images, and a serial of at most 20 safe characters. Returns an
    error message, or None."""
    for key, value in form.items():
        if not re.fullmatch(r"scsi([1-9]|[12][0-9]|30)", key):
            continue
        target, *options = value.split(",")
        storage, _, size = target.partition(":")
        if not size.isdigit():
            continue  # an existing volume
        if storage not in NODE_STORAGES.get(node, []) or "images" not in STORAGES[storage]["content"].split(","):
            return f"{key}: storage '{storage}' doesn't allow disk images on {node}"
        serial = dict(option.partition("=")[::2] for option in options).get("serial", "")
        if len(serial) > 20 or serial.strip("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"):
            return f"{key}: serial '{serial}' is longer than 20 characters or has other characters"
    return None


def upid(action, vmid, node=NODE):
    return f"UPID:{node}:0000AAAA:00BBBBBB:6700CCCC:{action}:{vmid}:ansible@pve!test:"


class PveHandler(BaseHTTPRequestHandler):
    server_version = "pve-api-daemon/3.0"

    def log_message(self, fmt, *args):  # keep test output readable
        pass

    silent = False  # the answer to this call is dropped (POST /mock/drop)

    def _reply(self, status, data=None):
        if self.silent:
            return
        body = json.dumps({"data": data} if status < 400 else {"errors": data}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json;charset=UTF-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _form(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode() if length else ""
        if self.headers.get("Content-Type", "").startswith("application/json"):
            return json.loads(raw or "{}")
        return {k: v[-1] for k, v in urllib.parse.parse_qs(raw, keep_blank_values=True).items()}

    def _route(self, method):
        url = urllib.parse.urlsplit(self.path)
        path = url.path
        if path == "/mock/state" and method == "GET":
            with LOCK:
                return self._reply(200, STATE)
        if path == "/mock/fixture" and method == "POST":
            change = self._form()
            with LOCK:
                fixture_vms()[int(change["vmid"])].update(change["set"])
            return self._reply(200, None)
        if path == "/mock/drop" and method == "POST":
            drop = self._form()
            with LOCK:
                STATE["drops"].append({"method": drop["method"], "path": drop["path"],
                                       "when": drop.get("when", "before"), "times": int(drop.get("times", 1))})
            return self._reply(200, None)
        if path == "/mock/redirect" and method == "POST":
            rule = self._form()
            with LOCK:
                STATE["redirects"].append({"method": rule["method"], "path": rule["path"],
                                           "status": int(rule.get("status", 302)), "location": rule["location"],
                                           "times": int(rule.get("times", 1))})
            return self._reply(200, None)
        if not path.startswith("/api2/json/"):
            return self._reply(404, {"path": "not found"})
        if self.headers.get("Authorization") != TOKEN:
            return self._reply(401, {"auth": "invalid token"})
        path = path[len("/api2/json") :]
        query = {k: v[-1] for k, v in urllib.parse.parse_qs(url.query).items()}
        form = self._form() if method in ("POST", "PUT") else {}
        with LOCK:
            STATE["requests"].append({"method": method, "path": path, "query": query, "form": form})
            drop = self._take_drop(method, path)
            redirect = self._take_redirect(method, path)
        if redirect:
            return self._redirect(*redirect)
        if drop:
            # Like a pveproxy worker that goes away: no answer, the connection just closes.
            self.close_connection = True
            self.silent = True
            if drop == "before":
                return None
        fixture = re.fullmatch(r"/nodes/([^/]+)/qemu/(\d+)/(config|agent/[a-z-]+|feature|snapshot(?:/[^/]+)?)", path)
        fixtures = fixture_vms()
        if fixture and int(fixture.group(2)) in fixtures:
            vm = fixtures[int(fixture.group(2))]
            if vm.get("node", NODE) != fixture.group(1):  # Proxmox looks for the config on the node the path names
                return self._reply(500, {"vmid": f"Configuration file 'nodes/{fixture.group(1)}/qemu-server/"
                                                 f"{fixture.group(2)}.conf' does not exist"})
            if fixture.group(3).startswith("snapshot") or fixture.group(3) == "feature":
                with LOCK:
                    return self._snapshots(method, int(fixture.group(2)), vm, fixture.group(3), query, form)
            if method == "GET":
                return self._fixture(vm, fixture.group(3))
        with LOCK:
            return self._dispatch(method, path, query, form)

    def _take_drop(self, method, path):
        """When the next call to drop matches this one: "before" or "after" (holding LOCK)."""
        for drop in STATE["drops"]:
            if drop["times"] > 0 and drop["method"] == method and re.fullmatch(drop["path"], path):
                drop["times"] -= 1
                STATE["dropped"].append({"method": method, "path": path, "when": drop["when"]})
                return drop["when"]
        return None

    def _take_redirect(self, method, path):
        """When the next call to redirect matches this one: (status, location) (holding LOCK)."""
        for rule in STATE["redirects"]:
            if rule["times"] > 0 and rule["method"] == method and re.fullmatch(rule["path"], path):
                rule["times"] -= 1
                STATE["redirected"].append({"method": method, "path": path, "status": rule["status"]})
                return rule["status"], rule["location"]
        return None

    def _redirect(self, status, location):
        self.send_response(status)
        self.send_header("Location", location)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _fixture(self, vm, what):
        """A fixture VM's config or one of its agent's answers, as Proxmox gives them."""
        if what == "config":
            return self._reply(200, {"name": vm["name"], **vm.get("config", {})})
        agent = vm.get("agent")
        if not vm.get("config", {}).get("agent") or agent is None and vm.get("status") == "stopped":
            return self._message(500, "No QEMU guest agent configured" if not vm.get("config", {}).get("agent")
                                 else f"VM {vm['name']} is not running")
        behaviour = agent[0] if agent else "not-running"
        if behaviour == "not-running":
            return self._message(500, "QEMU guest agent is not running")
        if behaviour == "forbidden":
            return self._message(403, "Permission check failed (/vms/111, VM.GuestAgent.Audit|VM.GuestAgent.Unrestricted)")
        if behaviour == "slow":
            time.sleep(SLOW_AGENT_SECONDS)
        _, interfaces, osinfo, host = agent
        results = {"agent/network-get-interfaces": interfaces, "agent/get-osinfo": osinfo,
                   "agent/get-host-name": {"host-name": host}}
        if what not in results:
            return self._reply(501, {"path": f"{what} is not implemented by the mock"})
        return self._reply(200, {"result": results[what]})

    def _snapshots(self, method, vmid, vm, what, query, form):
        """A fixture VM's snapshots: the feature check, the list, and taking and deleting one (as tasks)."""
        snapshots = STATE["snapshots"].setdefault(str(vmid), [dict(s) for s in vm.get("snapshots", [])])
        node = vm.get("node", NODE)
        if what == "feature" and method == "GET":
            if query.get("feature") != "snapshot":
                return self._reply(400, {"feature": "value must be snapshot, clone or copy"})
            return self._reply(200, {"hasFeature": int(vm.get("feature_snapshot", True)), "nodes": list(NODES)})
        if what == "snapshot" and method == "GET":
            current = {"name": "current", "description": "You are here!", "running": 1,
                       **({"parent": snapshots[0]["name"]} if snapshots else {})}
            return self._reply(200, [*snapshots, current])
        if method in ("POST", "DELETE") and vm.get("forbid_snapshot"):
            return self._message(403, f"Permission check failed (/vms/{vmid}, VM.Snapshot)")
        if what == "snapshot" and method == "POST":
            name = form.get("snapname", "")
            if not SNAPSHOT_NAME.fullmatch(name) or name == "current":
                return self._reply(400, {"snapname": "invalid format - invalid configuration ID"})
            if any(s["name"] == name for s in snapshots):
                return self._reply(500, {"snapname": f"snapshot name '{name}' already used"})
            if not vm.get("feature_snapshot", True):
                return self._reply(500, {"snapshot": "snapshot feature is not available"})
            snapshots.insert(0, {"name": name, "description": form.get("description", ""), "vmstate": int(form.get("vmstate", 0)),
                                 "snaptime": int(time.time())})
            return self._reply(200, upid("qmsnapshot", vmid, node))
        if what.startswith("snapshot/") and method == "DELETE":
            name = urllib.parse.unquote(what.split("/", 1)[1])
            if not any(s["name"] == name for s in snapshots):
                return self._reply(500, {"snapname": f"snapshot '{name}' does not exist"})
            snapshots[:] = [s for s in snapshots if s["name"] != name]
            return self._reply(200, upid("qmdelsnapshot", vmid, node))
        return self._reply(501, {"path": f"{method} {what} is not implemented by the mock"})

    def _agent_interfaces(self, vmid, vm):
        """What the guest agent of a VM the tests created reports: its cards, net0 with the DHCP lease if any."""
        if vm["status"] != "running":
            return self._message(500, f"VM {vmid} is not running")
        if vmid in FORBIDDEN_AGENT_VMIDS:
            return self._message(403, f"Permission check failed (/vms/{vmid}, VM.GuestAgent.Audit|VM.GuestAgent.Unrestricted)")
        vm["agent_polls"] += 1
        if not vm["installed"] or vm["agent_polls"] <= AGENT_POLLS_BEFORE_READY:
            return self._message(500, "QEMU guest agent is not running")
        interfaces = [{"name": "lo", "hardware-address": "00:00:00:00:00:00",
                       "ip-addresses": [{"ip-address": "127.0.0.1", "ip-address-type": "ipv4", "prefix": 8}]}]
        for key in sorted((k for k in vm["config"] if re.fullmatch(r"net[0-9]+", k)), key=lambda k: int(k[3:])):
            mac = vm["config"][key].split(",")[0].partition("=")[2].lower()
            index = int(key[3:])
            lease = DHCP_LEASES.get(vmid) if index == 0 else None
            addresses = [{"ip-address": lease, "ip-address-type": "ipv4", "prefix": 24}] if lease else [
                {"ip-address": f"169.254.{index}.{vmid % 250}", "ip-address-type": "ipv4", "prefix": 16}]
            addresses.append({"ip-address": f"fe80::{index}", "ip-address-type": "ipv6", "prefix": 64})
            interfaces.append({"name": f"ens{18 + index}", "hardware-address": mac, "ip-addresses": addresses})
        return self._reply(200, {"result": interfaces})

    def _message(self, status, message):
        if self.silent:
            return
        body = json.dumps({"data": None, "message": message + "\n"}).encode()
        self.send_response(status, message)
        self.send_header("Content-Type", "application/json;charset=UTF-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _dispatch(self, method, path, query, form):
        vms = STATE["vms"]
        if method == "GET" and path == "/version":
            return self._reply(200, {"version": "9.1.1", "release": "9.1", "repoid": "mock"})
        if method == "GET" and path == "/nodes":
            return self._reply(200, [{"node": n, "status": "online", "type": "node"} for n in NODES])
        if method == "GET" and path == "/storage":
            return self._reply(200, [storage_entry(name) for name in STORAGES])
        m = re.fullmatch(r"/nodes/([^/]+)/storage", path)
        if m and method == "GET":
            if m.group(1) not in NODES:
                return self._reply(500, {"node": f"no such node '{m.group(1)}'"})
            content = query.get("content")
            return self._reply(200, [
                {"storage": name, "active": 1, "enabled": 1, **STORAGES[name]}
                for name in NODE_STORAGES[m.group(1)] if not content or content in STORAGES[name]["content"].split(",")
            ])
        m = re.fullmatch(r"/nodes/([^/]+)/storage/([^/]+)/status", path)
        if m and method == "GET":
            if m.group(1) not in NODES or m.group(2) not in NODE_STORAGES[m.group(1)]:
                return self._reply(500, {"storage": f"storage '{m.group(2)}' does not exist"})
            used, total = STORAGE_USE.get(m.group(2), (0, 0))
            return self._reply(200, {"used": used, "total": total, "avail": total - used, "active": 1, "enabled": 1,
                                     **STORAGES[m.group(2)]})
        if method == "GET" and path == "/access/permissions":
            # The token's privileges on one path, as Proxmox VE 9 answers for a role like docs/installing.md's.
            m = re.fullmatch(r"/vms/(\d+)", query.get("path", ""))
            privileges = ["VM.Allocate", "VM.Audit", "VM.Config.Disk", "VM.PowerMgmt", "Datastore.AllocateSpace"]
            if not (m and int(m.group(1)) in FORBIDDEN_AGENT_VMIDS):
                privileges.append("VM.GuestAgent.Audit")
            return self._reply(200, {query.get("path", "/"): dict.fromkeys(privileges, 1)})
        if method == "GET" and path == "/cluster/status":
            return self._reply(200, [{"type": "cluster", "name": "mock-cluster", "nodes": len(NODES), "quorate": 1}]
                               + [{"type": "node", "name": n, "online": 1, "local": int(n == NODE)} for n in NODES])
        if method == "GET" and path == "/cluster/resources":
            if query.get("type", "vm") != "vm":  # only VMs here: no nodes, storages or pools
                return self._reply(200, [])
            data = [
                {"vmid": int(v), "name": vm["config"].get("name", ""), "node": vm["node"], "type": "qemu",
                 "status": listed_status(vm), "id": f"qemu/{v}"}
                for v, vm in vms.items()
            ]
            data += fixture_resources()
            return self._reply(200, data)
        m = re.fullmatch(r"/nodes/([^/]+)/tasks/([^/]+)/(status|log)", path)
        if m and method == "GET":
            if m.group(3) == "log":
                return self._reply(200, [{"n": 1, "t": "TASK OK"}])
            task = urllib.parse.unquote(m.group(2))
            _, _, _, _, _, action, vmid, *_ = task.split(":")
            vm = vms.get(vmid)
            if action == "qmstart" and vm and "starting" in vm:
                # The first poll finds the start task still running; the next one finds the VM started.
                if vm["starting"] > 0:
                    vm["starting"] -= 1
                    return self._reply(200, {"status": "running", "upid": task})
                del vm["starting"]
                set_status(vm, "running")
            return self._reply(200, {"status": "stopped", "exitstatus": "OK", "upid": task})
        m = re.fullmatch(r"/nodes/([^/]+)/qemu", path)
        if method == "POST" and m and m.group(1) in NODES:
            node = m.group(1)
            vmid = str(form.get("vmid"))
            if vmid in vms:
                return self._reply(500, {"vmid": f"VM {vmid} already exists"})
            config = dict(form)
            error = _special_disks(config, vmid) or _import_from(config, node)
            if error:
                return self._reply(400, {"config": error})
            for key in [k for k in config if re.fullmatch(r"net[0-9]+", k)]:
                model, _, rest = config[key].partition(",")
                if "=" not in model:  # Proxmox adds a MAC address to a card that has none
                    config[key] = f"{model}=BC:24:11:{int(key[3:]):02d}:{int(vmid) // 100 % 100:02d}:{int(vmid) % 100:02d},{rest}"
            vms[vmid] = {"node": node, "config": config, "status": "stopped", "starts": 0, "polls": 0,
                         "installed": False, "config_updates": [], "agent_polls": 0}
            return self._reply(200, upid("qmcreate", vmid, node))
        m = re.fullmatch(r"/nodes/([^/]+)/qemu/(\d+)/(config|resize|status/current|status/start|agent/network-get-interfaces)",
                         path)
        if not m:
            return self._reply(501, {"path": f"{method} {path} is not implemented by the mock"})
        node, vmid, action = m.group(1), m.group(2), m.group(3)
        vm = vms.get(vmid)
        if vm is None or vm["node"] != node:  # Proxmox looks for the VM's config on the node the path names
            return self._reply(500, {"vmid": f"Configuration file 'nodes/{node}/qemu-server/{vmid}.conf' does not exist"})
        if action == "config" and method == "GET":
            return self._reply(200, vm["config"])
        if action == "config" and method == "PUT":
            deleted = {key.strip() for key in form.get("delete", "").split(",") if key.strip()}
            if deleted & set(form):
                return self._reply(400, {"delete": f"can't delete and set {', '.join(sorted(deleted & set(form)))}"})
            error = _new_disks(form, node)
            if error:
                return self._reply(400, {"config": error})
            vm["config_updates"].append(form)
            for key in filter(None, form.get("delete", "").split(",")):
                vm["config"].pop(key.strip(), None)
            vm["config"].update({k: v for k, v in form.items() if k != "delete"})
            return self._reply(200, None)
        if action == "resize" and method == "PUT":
            # Proxmox VE 9 answers with a task; only an absolute size larger than the disk's is taken here.
            disk, size = form.get("disk", ""), form.get("size", "")
            digits = size[:-1]
            if disk not in vm["config"] or not (size.endswith("G") and digits.isdigit() and not digits.startswith("0")
                                                and len(digits) <= 6):
                return self._reply(400, {"size": f"can't resize {disk!r} to {size!r}"})
            vm.setdefault("resized", []).append({"disk": disk, "size": size})
            return self._reply(200, upid("resize", vmid, node))
        if action == "agent/network-get-interfaces" and method == "GET":
            return self._agent_interfaces(int(vmid), vm)
        if action == "status/start" and method == "POST":
            vm["starting"] = 1
            vm["starts"] += 1
            vm["polls"] = 0
            return self._reply(200, upid("qmstart", vmid, node))
        if action == "status/current" and method == "GET":
            # First boot is the installer: power off after a few polls, unless this VM is meant to hang.
            if vm["status"] == "running" and vm["starts"] == 1 and int(vmid) not in HANG_VMIDS:
                vm["polls"] += 1
                if vm["polls"] > POLLS_BEFORE_POWEROFF:
                    set_status(vm, "stopped")
                    vm["installed"] = True
            return self._reply(200, {"status": vm["status"], "vmid": int(vmid), "qmpstatus": vm["status"]})
        return self._reply(501, {"path": f"{method} {path} is not implemented by the mock"})

    def do_GET(self):  # noqa: N802 (http.server naming)
        self._route("GET")

    def do_POST(self):  # noqa: N802
        self._route("POST")

    def do_PUT(self):  # noqa: N802
        self._route("PUT")

    def do_DELETE(self):  # noqa: N802
        self._route("DELETE")


class KeysHandler(BaseHTTPRequestHandler):
    keys = b""

    def log_message(self, fmt, *args):
        pass

    def do_GET(self):  # noqa: N802
        with LOCK:
            STATE["plain_http"].append({"path": self.path, "authorization": self.headers.get("Authorization")})
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(self.keys)))
        self.end_headers()
        self.wfile.write(self.keys)


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--cert", required=True)
    parser.add_argument("--key", required=True)
    parser.add_argument("--keys-file", required=True)
    parser.add_argument("--port", type=int, default=8006)
    parser.add_argument("--keys-port", type=int, default=8081)
    # The web UI smoke test runs the mock in its own container, reached by name (tests/webui-smoke.sh).
    parser.add_argument("--bind", default="127.0.0.1")
    parser.add_argument("--fixture-vms", action="store_true", help="also list the fixed VMs of FIXTURE_VMS")
    # The VMs page's integration test (tests/webui-vms.sh): running Ubuntu VMs whose guest agent reports the
    # given address, such as a test container's. Two VM IDs with one address make a guest that lies about it.
    parser.add_argument("--vm-target", action="append", default=[], metavar="VMID=IPV4",
                        help="also list a running Ubuntu 26.04 VM whose agent reports this address")
    parser.add_argument("--fixture-updates", action="store_true", help="also list UPDATE_FIXTURE_VMS")
    args = parser.parse_args()
    FIXTURES["enabled"] = args.fixture_vms or bool(args.vm_target)
    if not args.fixture_vms:
        FIXTURE_VMS.clear()
    for target in args.vm_target:
        vmid, _, address = target.partition("=")
        FIXTURE_VMS[int(vmid)] = {
            "name": f"app-{vmid}", "maxcpu": 2, "mem": 536_870_912, "maxmem": 2_147_483_648, "uptime": 300,
            "config": {"agent": "1", "ostype": "l26"},
            "agent": ("ok", [_iface("lo", "127.0.0.1"), _iface("eth0", address)], _ubuntu("26.04", "Resolute Raccoon"),
                      f"app-{vmid}")}
    FIXTURES["updates"] = args.fixture_updates

    with open(args.keys_file, "rb") as fh:
        KeysHandler.keys = fh.read()
    keys_server = ThreadingHTTPServer((args.bind, args.keys_port), KeysHandler)
    threading.Thread(target=keys_server.serve_forever, daemon=True).start()

    api = ThreadingHTTPServer((args.bind, args.port), PveHandler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(args.cert, args.key)
    api.socket = context.wrap_socket(api.socket, server_side=True)
    print(f"mock Proxmox API on https://{args.bind}:{args.port}, keys on http://{args.bind}:{args.keys_port}", flush=True)
    api.serve_forever()


if __name__ == "__main__":
    main()
