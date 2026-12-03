#!/usr/bin/env python3
"""Fuzz target: the installer configuration (user-data and meta-data) and the VM's network cards, built from
inventory values.

Property: for any values the proxmox_vm role's checks accept (its own assert conditions, read from
roles/proxmox_vm/tasks/main.yml), the rendered user-data is valid YAML whose fields hold exactly those values
(nothing can add or change a key), the two shell commands it runs as root split into exactly the expected
words, each network card's Proxmox setting holds exactly the given options (a value can't add another), the
installed system matches every card by its MAC address, exactly one card has the IPv4 default route, and net0
alone has IPv6 settings: accept-ra only with net6_mode auto, its address and IPv6 default route only with static
(the IPv6 default routes are counted on their own: one with a static gateway, else none), and no IPv6 address,
gateway or DNS server is the unspecified address, the loopback or multicast. With disk encryption,
the passphrase is exactly the storage layout's password and the content of the installer's key file, the
enrollment script is the same for every input, and every passphrase the role accepts is 12 to 512 printable ASCII
characters without braces. A cloud image's seed (cloud-user-data.j2 and network-config.j2) is
valid YAML with the same network, user, keys and sudo, and nothing else an input could add; for each OS family,
as that family's cloud-init reads it (the RHEL family: auto as dhcp6, and its cards without IPv6 set to link-local
by one first-boot command, the same for every input, that gets their MAC addresses as arguments and runs last; the
extra cards with mode none, after the word no-ipv4, lose IPv4 too, and no other card does).
"""

import ipaddress
import re
import shlex
import sys

import atheris

with atheris.instrument_imports():
    import yaml

    import roles

TASKS = "roles/proxmox_vm/tasks/main.yml"
USER_DATA = roles.template("proxmox_vm", "user-data.j2")
META_DATA = roles.template("proxmox_vm", "meta-data.j2")
CLOUD_USER_DATA = roles.template("proxmox_vm", "cloud-user-data.j2")
NETWORK_CONFIG = roles.template("proxmox_vm", "network-config.j2")
PATTERNS = roles.role_vars("proxmox_vm")
REQUIRED = roles.assert_conditions(TASKS, "Check required variables")
FORMATS = roles.assert_conditions(TASKS, "Check the formats of values the installer uses")
IPV6 = roles.assert_conditions(TASKS, "Check the IPv6 settings and the DNS servers")
NIC_SETTINGS = roles.assert_conditions(TASKS, "Check the network card settings")
EXTRA_NIC = roles.assert_conditions(TASKS, "Check the extra network cards")
ONE_GATEWAY = roles.assert_conditions(TASKS, "Check that exactly one network card has the default route")
UNIQUE_MACS = roles.assert_conditions(TASKS, "Check that no two network cards share a MAC address")
ENCRYPTION = roles.assert_conditions(TASKS, "Check the disk encryption settings")
EXTRA_NICS = roles.set_fact_expression(TASKS, "provision_extra_nics")
EXTRA_NICS_VARS = roles.set_fact_raw_vars(TASKS, "provision_extra_nics")
NICS = roles.set_fact_expression(TASKS, "provision_nics", last=True)
NICS_VARS = roles.set_fact_raw_vars(TASKS, "provision_nics", last=True)
BRIDGE_CHARS = "vmbr019._-,= \n"
NUMBER_CHARS = "0123456789,= \n-"
NIC_KEYS = PATTERNS["provision_nic_keys"]
# Characters that could break YAML, the shell or a template, besides ordinary ones.
PASSPHRASE_ALPHABET = "aZ09 '\"#:-&*!%@`|>\\{}[],?\n\t\r\x00\x7f\u00e9"
# Every character the role accepts: printable ASCII but the braces.
PASSPHRASE_PRINTABLE = "".join(c for c in map(chr, range(0x20, 0x7F)) if c not in "{}")
ENROLL_SCRIPTS = set()
NIC_SCRIPTS = set()
FAMILIES = ("ubuntu", "debian", "rhel")


def bridge(fdp):
    if fdp.ConsumeIntInRange(0, 4) == 0:
        return roles.from_alphabet(fdp, BRIDGE_CHARS, 18)
    return "vmbr" + str(fdp.ConsumeIntInRange(0, 9999))


def number(fdp, low, high):
    """Mostly whole numbers around a range (as ints or strings), sometimes text, sometimes empty."""
    choice = fdp.ConsumeIntInRange(0, 9)
    if choice == 0:
        return ""
    if choice == 1:
        return roles.from_alphabet(fdp, NUMBER_CHARS, 6)
    value = fdp.ConsumeIntInRange(low - 2, high + 2)
    return value if fdp.ConsumeBool() else str(value)


def extra_nic(fdp):
    """Mostly cards the role accepts: the keys their mode needs, values mostly in range, now and then a wrong one."""
    nic = {"mode": fdp.PickValueInList(PATTERNS["provision_nic_modes"] * 3 + ["", "Static"])}
    if fdp.ConsumeIntInRange(0, 9) == 0:
        del nic["mode"]  # static by default
    static = nic.get("mode", "static") == "static"
    optional = {
        "bridge": (7, lambda: bridge(fdp)),
        "vlan": (5, lambda: number(fdp, 1, 4094)),
        "model": (3, lambda: fdp.PickValueInList(PATTERNS["provision_nic_models"] + ["virtio", "virtio,bridge=x"])),
        "mac": (3, lambda: roles.mac(fdp)),
        "mtu": (3, lambda: number(fdp, 576, 9216)),
        "address": (9 if static else 0, lambda: roles.ipv4(fdp)),
        "prefix": (9 if static else 0, lambda: number(fdp, 1, 32)),
        "gateway": (2 if static else 0, lambda: roles.ipv4(fdp)),
    }
    for key, (in_ten, make) in optional.items():
        if fdp.ConsumeIntInRange(0, 9) < max(in_ten, 1 if fdp.ConsumeIntInRange(0, 9) == 0 else 0):
            nic[key] = make()
    if fdp.ConsumeIntInRange(0, 15) == 0:
        nic[roles.from_alphabet(fdp, "vlan_tg", 8)] = "1"
    return nic


def passphrase(fdp):
    """Mostly passphrases the role accepts (YAML, shell and template characters included), sometimes not."""
    choice = fdp.ConsumeIntInRange(0, 3)
    if choice == 0:
        return roles.text(fdp, 60)
    if choice == 1:
        return roles.from_alphabet(fdp, PASSPHRASE_ALPHABET, 40)
    alphabet = PASSPHRASE_PRINTABLE if choice == 2 else PASSPHRASE_ALPHABET[:22]
    return "".join(alphabet[fdp.ConsumeIntInRange(0, len(alphabet) - 1)] for _ in range(fdp.ConsumeIntInRange(10, 60)))


def encryption(fdp, values):
    """Fills in the disk encryption values; returns False if the role would refuse them."""
    values.update({"vm_disk_encryption": fdp.ConsumeBool(), "vm_disk_passphrase": passphrase(fdp),
                   "vm_secure_boot": fdp.ConsumeIntInRange(0, 9) > 0})
    if not values["vm_disk_encryption"]:
        return True
    if fdp.ConsumeIntInRange(0, 9) > 0:
        values["autoinstall_storage_layout"] = "lvm"
    if not (roles.accepted(ENCRYPTION, {**PATTERNS, **values})
            and roles.matches(PATTERNS["provision_disk_passphrase_pattern"], values["vm_disk_passphrase"])):
        return False
    secret = values["vm_disk_passphrase"]
    assert 12 <= len(secret) <= 512 and all(" " <= c <= "~" and c not in "{}" for c in secret), secret
    return True


def proxmox_options(nic, setting):
    """A card's Proxmox setting, split into its options; each option must be there once."""
    first, *rest = setting.split(",")
    model, _, mac = first.partition("=")
    options = dict(option.split("=", 1) for option in rest)
    assert len(options) == len(rest), setting
    assert (model, mac) == (nic["model"], nic["mac"]), setting
    expected = {"bridge": nic["bridge"]}
    if str(nic["vlan"]):
        expected["tag"] = str(nic["vlan"])
    if str(nic["mtu"]):
        expected["mtu"] = str(nic["mtu"])
    assert options == expected, (setting, expected)


def expected_ethernet(nic, first, values, family=None):
    """A card as the autoinstall's user-data has it (family None), or as a cloud image's network-config has it for
    that OS family. IPv6 is net0's, from the net6_* values; the extra cards have none."""
    ipv6 = values["net6_mode"] if first else "none"
    eth = {"match": {"macaddress": nic["mac"].lower()}, "dhcp4": nic["mode"] == "dhcp",
           "dhcp6": family == "rhel" and ipv6 == "auto", "accept-ra": ipv6 == "auto"}
    default4 = "default" if family is None else "0.0.0.0/0"
    if nic["mode"] == "dhcp":
        eth["dhcp-identifier"] = "mac"
        if not first:
            eth["dhcp4-overrides"] = {"use-routes": False, "use-dns": False}
    elif nic["mode"] == "static":
        eth["addresses"] = [f"{nic['address']}/{nic['prefix']}"]
        if str(nic["gateway"]):
            eth["routes"] = [{"to": default4, "via": str(nic["gateway"])}]
    if ipv6 == "static":
        eth["addresses"] = eth.get("addresses", []) + [f"{values['net6_address']}/{values['net6_prefix']}"]
        if str(values["net6_gateway"]):
            eth["routes"] = eth.get("routes", []) + [{"to": "::/0", "via": str(values["net6_gateway"])}]
    if first and (nic["mode"] == "static" or values["net_dns"] or values["net_search"]):
        eth["nameservers"] = {"addresses": values["net_dns"], "search": values["net_search"]}
    if str(nic["mtu"]):
        eth["mtu"] = int(nic["mtu"])
    if not first:
        eth["optional"] = True
    return eth


def ipv6(fdp, values):
    """Fills in net0's IPv6 values and the DNS servers: mostly ones the role accepts, now and then a wrong one."""
    mode = fdp.PickValueInList(["none", "auto", "static", "static", "Static", "dhcp6"])
    values.update({
        "net6_mode": mode,
        "net6_address": roles.ipv6(fdp) if mode == "static" or fdp.ConsumeIntInRange(0, 9) == 0 else "",
        "net6_prefix": number(fdp, 1, 128) if fdp.ConsumeIntInRange(0, 3) else 64,
        "net6_gateway": roles.ipv6(fdp) if fdp.ConsumeBool() else "",
        "net_dns": [roles.ipv4(fdp) if fdp.ConsumeBool() else roles.ipv6(fdp)
                    for _ in range(fdp.ConsumeIntInRange(0, 3))] if fdp.ConsumeIntInRange(0, 5) else roles.text_list(fdp),
    })


def network(fdp, values):
    """Fills in the network values; returns False if the role would refuse them."""
    values.update({
        "net_mode": fdp.PickValueInList(["static", "static", "dhcp", "DHCP"]),
        "pve_bridge": bridge(fdp),
        "pve_vlan": number(fdp, 1, 4094) if fdp.ConsumeBool() else "",
        "net_mac": roles.mac(fdp),
        "vm_nic_model": fdp.PickValueInList(PATTERNS["provision_nic_models"]),
        "net_dhcp_timeout": 300,
        "vm_extra_nics": [extra_nic(fdp) for _ in range(fdp.ConsumeIntInRange(0, 3))],
    })
    if values["net_mode"] == "dhcp" and fdp.ConsumeBool():
        del values["ansible_host"]
    if values["vm_extra_nics"] and fdp.ConsumeBool() or fdp.ConsumeIntInRange(0, 9) == 0:
        values["net_gateway"] = ""  # an extra card may have the default route instead
    ipv6(fdp, values)
    context = {**PATTERNS, **values}
    if not (roles.accepted(REQUIRED, context) and roles.accepted(FORMATS, context) and roles.accepted(IPV6, context)
            and roles.accepted(NIC_SETTINGS, context)):
        return False
    # What the IPv6 check accepts: a mode the role knows, an address with static only, and every DNS server an IPv4
    # or IPv6 address; never ::, ::1 or a multicast address.
    assert values["net6_mode"] in ("none", "auto", "static"), values["net6_mode"]
    assert (values["net6_mode"] == "static") == bool(str(values["net6_address"])), values
    for address in [values["net6_address"], values["net6_gateway"], *values["net_dns"]]:
        assert str(address) == "" or ipaddress.ip_address(address), address
        if ":" in str(address):  # none a server can't use: ::, ::1, multicast (a link-local gateway is fine)
            ip = ipaddress.IPv6Address(address)
            assert not (ip.is_unspecified or ip.is_loopback or ip.is_multicast), address
    assert 1 <= int(values["net6_prefix"]) <= 128, values["net6_prefix"]
    context["provision_extra_nics"] = EXTRA_NICS.render({**context, **roles.render(EXTRA_NICS_VARS, context)})
    for index, item in enumerate(context["provision_extra_nics"]):
        if not roles.accepted(EXTRA_NIC, {**context, "item": item, "provision_nic_index": index}):
            return False
    if not roles.accepted(ONE_GATEWAY, context):
        return False
    context["provision_nics"] = []
    primary = None
    for index in range(1 + len(context["provision_extra_nics"])):
        # Ansible renders a loop's vars for each item, in order, from the variables so far.
        step = {**context, "provision_nic_index": index}
        for name, raw in NICS_VARS.items():
            step[name] = roles.render(raw, step)
            if name == "provision_primary_nic":
                primary = step[name]
                step["item"] = ([primary] + context["provision_extra_nics"])[index]
        context["provision_nics"] = NICS.render(step)
    if not roles.accepted(UNIQUE_MACS, context):
        return False
    values["provision_nics"] = context["provision_nics"]
    values["_primary"] = primary
    return True


def one_input(data):
    fdp = atheris.FuzzedDataProvider(data)
    values = {
        "autoinstall_locale": roles.text(fdp),
        "autoinstall_keyboard_layout": roles.text(fdp),
        "autoinstall_source_id": roles.text(fdp),
        "net_search": roles.text_list(fdp),
        "autoinstall_storage_layout": fdp.PickValueInList(["lvm", "direct", "zfs"]) if fdp.ConsumeBool() else roles.text(fdp),
        "admin_realname": roles.text(fdp, 60),
        "provision_password_hash": roles.text(fdp, 120),
        "provision_ssh_keys": roles.text_list(fdp, 3, 80),
        "autoinstall_packages": roles.text_list(fdp),
        "autoinstall_updates": roles.text(fdp),
        "admin_user": roles.username(fdp),
        "inventory_hostname": (host := roles.hostname(fdp)),
        "inventory_hostname_short": host,
        "ansible_host": roles.ipv4(fdp),
        "net_gateway": roles.ipv4(fdp),
        "net_prefix": fdp.ConsumeIntInRange(1, 32),
        "pve_vmid": fdp.ConsumeIntInRange(100, 999999999),
        # The values the required-variables check also looks at.
        "pve_api_host": "pve", "pve_api_token_id": "t", "pve_api_token_secret": "s", "pve_node": "pve",
        "github_user": "u", "admin_extra_ssh_keys": [], "admin_password": "p",
    }
    # The role refuses anything else before rendering (roles/proxmox_vm/tasks/main.yml).
    if not network(fdp, values) or not encryption(fdp, values):
        return
    encrypt, secret = values["vm_disk_encryption"], values["vm_disk_passphrase"]
    user, nics = values["admin_user"], values["provision_nics"]

    # Every card: its Proxmox setting holds exactly its options, and the MAC addresses are fixed and distinct.
    assert [nic["key"] for nic in nics] == [f"net{i}" for i in range(len(nics))]
    for nic in nics:
        assert re.fullmatch(r"[0-9A-F]{2}(:[0-9A-F]{2}){5}", nic["mac"]), nic
        proxmox_options(nic, nic["proxmox"])
    assert nics[0]["mac"].startswith("BC:24:11:") or nics[0]["mac"] == values["net_mac"].upper()

    doc = yaml.safe_load(USER_DATA.render(values))
    assert sorted(doc) == (["autoinstall", "write_files"] if encrypt else ["autoinstall"]), doc
    ai = doc["autoinstall"]
    assert ai["locale"] == values["autoinstall_locale"]
    assert ai["keyboard"] == {"layout": values["autoinstall_keyboard_layout"]}
    assert ai["source"] == {"id": values["autoinstall_source_id"]}
    assert ai["network"]["version"] == 2
    ethernets = ai["network"]["ethernets"]
    names = ["primary"] + [nic["key"] for nic in nics[1:]]
    assert sorted(ethernets) == sorted(names), ethernets
    for i, (nic, name) in enumerate(zip(nics, names, strict=True)):
        assert ethernets[name] == expected_ethernet(nic, i == 0, values), (ethernets[name], nic)
    if values["net_mode"] == "static":
        ipv4 = [a for a in ethernets["primary"]["addresses"] if ":" not in a]
        assert ipv4 == [f"{values['ansible_host']}/{values['net_prefix']}"], ethernets["primary"]
    routes = [r for eth in ethernets.values() for r in eth.get("routes", [])]
    assert len([r for r in routes if r["to"] == "default"]) + (values["net_mode"] == "dhcp") == 1, ethernets
    ipv6_routes = [r for r in routes if r["to"] == "::/0"]
    assert len(ipv6_routes) == (values["net6_mode"] == "static" and bool(str(values["net6_gateway"]))), ethernets
    assert all(r["to"] in ("default", "::/0") for r in routes), routes
    # Only net0 has IPv6, and only its own settings.
    for name, eth in ethernets.items():
        assert eth["accept-ra"] == (name == "primary" and values["net6_mode"] == "auto"), (name, eth)
        assert eth["dhcp6"] is False, eth
        v6 = [a for a in eth.get("addresses", []) if ":" in a]
        assert v6 == ([f"{values['net6_address']}/{values['net6_prefix']}"]
                      if name == "primary" and values["net6_mode"] == "static" else []), (name, eth)
    layout = {"name": values["autoinstall_storage_layout"]}
    if values["autoinstall_storage_layout"] == "lvm":
        layout["sizing-policy"] = "all"
    if encrypt:
        layout["password"] = secret
    assert ai["storage"] == {"layout": layout}
    assert ai["identity"] == {"hostname": host, "realname": values["admin_realname"], "username": user,
                              "password": values["provision_password_hash"]}
    assert ai["ssh"] == {"install-server": True, "allow-pw": False, "authorized-keys": values["provision_ssh_keys"]}
    packages = values["autoinstall_packages"]
    if values["net_mode"] == "dhcp":  # the address is read from the guest agent
        packages = list(dict.fromkeys(packages + ["qemu-guest-agent"]))
    if encrypt and "tpm2-tools" not in packages:  # dracut's tpm2-tss module needs the tpm2 tool
        packages = packages + ["tpm2-tools"]
    assert ai["packages"] == packages
    assert ai["updates"] == values["autoinstall_updates"]
    assert ai["shutdown"] == "poweroff"
    sudoers = f"/target/etc/sudoers.d/90-ansible-{user}"
    first, second, *rest = ai["late-commands"]
    assert shlex.split(first) == ["echo", f"{user} ALL=(ALL:ALL) NOPASSWD: ALL", ">", sudoers], first
    assert shlex.split(second) == ["chmod", "0440", sudoers], second
    assert rest == (["curtin in-target -- sh /run/usas/enroll-tpm2.sh", "rm -rf /run/usas"] if encrypt else []), rest
    if encrypt:
        key_file, script = doc["write_files"]
        assert key_file == {"path": "/run/usas/disk-key", "permissions": "0600", "content": secret}
        assert script["path"] == "/run/usas/enroll-tpm2.sh" and script["permissions"] == "0700", script
        ENROLL_SCRIPTS.add(script["content"])
        assert len(ENROLL_SCRIPTS) == 1, "the enrollment script depends on an input"

    meta = yaml.safe_load(META_DATA.render(values))
    assert meta == {"instance-id": f"{host}-{values['pve_vmid']}", "local-hostname": host}, meta

    # A cloud image's seed: the same network in a file of its own, the IPv4 default route spelled 0.0.0.0/0 (the RHEL
    # family's cloud-init can't read "default"), IPv6's auto as dhcp6 on the RHEL family, and the same user, keys and
    # sudo. The user-data is checked for one family; the RHEL family's first-boot command for every input.
    family = FAMILIES[values["pve_vmid"] % len(FAMILIES)]
    for each in FAMILIES:
        cloud_ethernets = {name: expected_ethernet(nic, i == 0, values, each)
                           for i, (nic, name) in enumerate(zip(nics, names, strict=True))}
        rendered = yaml.safe_load(NETWORK_CONFIG.render({**values, "os_catalog_selected": {"family": each}}))
        assert rendered == {"version": 2, "ethernets": cloud_ethernets}, (each, rendered)
        if each == family:
            text = CLOUD_USER_DATA.render({**values, "os_catalog_selected": {"family": each}})
    assert text.startswith("#cloud-config\n"), text[:40]
    cloud = yaml.safe_load(text)
    dhcp = values["net_mode"] == "dhcp"
    assert sorted(cloud) == sorted(["hostname", "preserve_hostname", "users", "disable_root", "ssh_pwauth",
                                    "write_files", "runcmd", "power_state"] + (["packages"] if dhcp else [])), cloud
    assert cloud["hostname"] == host and cloud["preserve_hostname"] is False
    assert cloud["users"] == [{"name": user, "gecos": values["admin_realname"], "shell": "/bin/bash",
                               "lock_passwd": False, "passwd": values["provision_password_hash"],
                               "ssh_authorized_keys": values["provision_ssh_keys"]}], cloud["users"]
    assert cloud["disable_root"] is True and cloud["ssh_pwauth"] is False
    assert cloud["write_files"] == [{"path": f"/etc/sudoers.d/90-ansible-{user}", "owner": "root:root",
                                     "permissions": "0440", "content": f"{user} ALL=(ALL:ALL) NOPASSWD: ALL\n"}]
    # The RHEL family: every card without IPv6 is set to link-local on the first boot, found by its MAC address;
    # an extra card with mode none loses IPv4 too (net0 can't have mode none). The command runs last, so its exit
    # status is runcmd's.
    ipv6_only = [nic["mac"].lower() for i, nic in enumerate(nics)
                 if (i > 0 or values["net6_mode"] == "none") and (i == 0 or nic["mode"] != "none")]
    no_ipv4 = [nic["mac"].lower() for i, nic in enumerate(nics) if i > 0 and nic["mode"] == "none"]
    if family == "rhel" and (ipv6_only or no_ipv4):
        touch, (sh, dash_c, script, name, *macs) = cloud["runcmd"]
        assert (sh, dash_c, name) == ("sh", "-c", "sh"), cloud["runcmd"]
        assert macs == ipv6_only + (["no-ipv4", *no_ipv4] if no_ipv4 else []), (macs, nics)
        NIC_SCRIPTS.add(script)
        assert len(NIC_SCRIPTS) == 1, "the first-boot network script depends on an input"
        assert "ipv6.method link-local" in script and "ipv4.method disabled" in script
    else:
        touch, = cloud["runcmd"]
    assert touch == ["touch", "/etc/cloud/cloud-init.disabled"], cloud["runcmd"]
    assert cloud["power_state"] == {"mode": "poweroff", "delay": "now", "condition": True}
    if dhcp:
        assert cloud["packages"] == ["qemu-guest-agent"]


def main():
    atheris.Setup(sys.argv, one_input)
    atheris.Fuzz()


if __name__ == "__main__":
    main()
