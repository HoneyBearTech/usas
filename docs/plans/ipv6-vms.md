# Plan: ipv6-vms

## What Sean asked for

"yes, start the IPv6 job": the roadmap item "Optional IPv6 network configuration" (Provisioning), for the VMs
the project creates. "More disk layouts", the other half of that roadmap line, is not part of this job.

## What we found

- **New VMs get IPv4 only, but "off" isn't quite off.** Every network card is written with `dhcp6: false`
  (`roles/proxmox_vm/templates/user-data.j2` for the Ubuntu installer, `network-config.j2` for the cloud
  images), and `docs/interfaces.md` says "IPv6 isn't configured yet". But `dhcp6: false` doesn't stop a VM from
  taking an IPv6 address from the router's announcements (SLAAC). On a network whose router announces IPv6, a
  new VM can already have an IPv6 address nobody asked for, and with the default `firewall_ssh_sources: [any]`
  SSH answers on it.
- **The address Ansible uses stays IPv4.** `ansible_host`, the DHCP lookup through the guest agent, the
  inventory plugin, the web UI's VMs page and the k3s roles all expect IPv4. Keeping it that way keeps this job
  to the VM's network settings, the firewall and the web UI's fields, and leaves IPv6-only VMs for later.
- **Proxmox itself needs nothing new.** The project writes its own network settings into the installer's and
  the cloud image's seed; the Proxmox API only sees the card (model, MAC, bridge, VLAN).
- **The RHEL family's firewall can't take an IPv6 source today.** With firewalld, a source in
  `firewall_ssh_sources` or a rule's `from` is always written as an IPv4 rule
  (`roles/firewall/tasks/RedHat.yml:27, 47`), so an IPv6 source would make an invalid rule. On Ubuntu and
  Debian, UFW takes both, but whether UFW filters IPv6 at all (`IPV6=yes` in `/etc/default/ufw`) is left to
  the package's default, which the baseline never checks.

## What we'll change

1. **A new, opt-in setting for the VM's first card**, `net6_mode` (in `roles/proxmox_vm`), next to the IPv4
   settings, which stay as they are:
   - `none` (the default): no IPv6 address, and the VM ignores the router's IPv6 announcements, so "no IPv6"
     really means none. **This is a change for new VMs**: on a network with IPv6, a VM created after this
     change no longer picks up an address on its own; `net6_mode: auto` brings that back. VMs that already
     exist are never touched (provisioning never changes an existing VM).
   - `auto`: the address comes from the router's announcements (SLAAC). No DHCPv6.
   - `static`: a fixed address, `net6_address` with `net6_prefix` (default 64), and, if `net6_gateway` is set,
     an IPv6 default route through it. Without a gateway the VM only reaches IPv6 addresses on its own network.
   - The settings are split the way the IPv4 ones are: the mode and the address per server, the prefix and
     the gateway as shared defaults that a server can override. Like `net_gateway` today, a shared
     `net6_gateway` is simply not used by a server whose IPv6 mode isn't `static`, rather than refused.
   - DNS servers (`net_dns`) may be IPv4 or IPv6, checked by one new pattern that accepts either.
   - Extra cards (`vm_extra_nics`) stay IPv4-only and also ignore IPv6 announcements, so a second card can't
     add an unplanned IPv6 route.
   - Bad values are refused before anything is created, with a plain message: an address that isn't IPv6, a
     prefix outside 1-128, an IPv6 address on a server whose mode isn't `static`. The "exactly one default
     route" check stays an IPv4 check; the IPv6 default route is separate and optional.
   - Checked by: new cases in the integration tests (`make test`; `tests/verify-network.yml` and
     `tests/verify-cloud-image.yml` read what is written for each mode, and each refused value); the
     independent model in the fuzz test (`tests/fuzz/fuzz_user_data.py`) updated, with IPv4 and IPv6 default
     routes counted separately; a second run changes nothing.
2. **The same settings in both install paths**: the Ubuntu installer (netplan) and the cloud images (Debian,
   CentOS Stream, Rocky Linux, AlmaLinux). Each system's network tools read IPv6 settings differently: the RHEL
   family's (NetworkManager, through cloud-init) take the IPv6 mode from the kind of address, not from the
   "accept announcements" setting Ubuntu uses. So the settings are written per system family where needed (the
   template is told the image's family), and the IPv6 default route as `::/0`, which the RHEL family reads, like
   today's `0.0.0.0/0`. On the RHEL family `none` may also switch off the link-local address; either way it has
   no usable IPv6 address.
   - Checked by: the real-image boot test (`tests/cloud-image-boot.sh`), which CI already runs for every cloud
     image when these files change. Besides today's full boot, each image boots twice more, briefly, on its own
     temporary disk and seed (no extra baseline run, so the test stays within its time limit), on QEMU's
     built-in network, which has IPv6 and router announcements: once with `auto`, once with `static` (an
     address in QEMU's IPv6 network, its router as the gateway). Today's full boot uses `none`. The test waits
     until the address is ready and reads `ip -6 -o address` and `ip -6 route show default`: no global IPv6
     address with `none`, one from the announcements with `auto`, the fixed address and a default route with
     `static`. The Ubuntu installer's settings are checked by the integration tests, and on real Proxmox by the
     release checklist.
3. **The firewall treats IPv6 like IPv4** (`roles/firewall`):
   - Every source in `firewall_ssh_sources` and every rule's `from` is checked first (`any`, or an IPv4 or IPv6
     address or network); anything else is refused before a rule is written. Today the RHEL family writes
     them into firewalld's rules unchecked.
   - RHEL family: an IPv6 source becomes an IPv6 rule instead of an invalid IPv4 one. The Kubernetes role's
     list of firewalld rules to keep (`roles/kubernetes_node`) writes them the same way.
   - Ubuntu and Debian: the baseline makes sure UFW filters IPv6 (`IPV6=yes`), before it writes the SSH rule,
     and reloads UFW when it had to change it, so the IPv6 copy of every rule exists before IPv6 filtering
     starts. Where the kernel has IPv6 switched off, it leaves the setting alone (UFW can't load IPv6 rules
     there). `--check` still works on a fresh server.
   - Nothing becomes more open: a list of IPv4-only sources keeps SSH closed over IPv6; `any` (the default)
     opens SSH on both, as it already does for any IPv6 address a server has.
   - Checked by: the baseline integration tests (`tests/baseline.sh`, `tests/verify-baseline.yml`) on every
     supported system, reading the rules each firewall really has for an IPv4 source, an IPv6 source and `any`;
     a malformed source refused; a Ubuntu case that starts from `IPV6=no` and ends with `IPV6=yes`, the IPv6
     SSH rule in place and a second run changing nothing.
4. **Kubernetes members stay IPv4.** k3s, its firewall rules and the cluster address keep using IPv4 only. A
   member may have IPv6 for other things; the docs say k3s doesn't use it. Nothing about k3s opens on IPv6.
   - Checked by: the existing Kubernetes test passes unchanged; a test case that a member with `net6_mode`
     still gets IPv4-only k3s rules.
5. **The web UI**:
   - Servers page: the IPv6 mode and address per server; Defaults page, in its Network group: the IPv6 prefix
     and gateway, and the default IPv6 mode. DNS servers may be IPv6. The same rules as the playbooks, taken
     from the role as for every field, and the same checks when a server's row is saved.
   - The firewall fields (SSH sources, rules' `from`, Docker rules) accept IPv6 sources, like the playbooks.
   - Checked by: the web UI tests (`make webui-test`), including refused values and the page fixtures, and the
     browser test.
6. **Docs**: `docs/interfaces.md` (the new settings, and that extra cards and k3s stay IPv4),
   `inventory/hosts.example.yml` and the README's settings table, `docs/security.md` (router announcements are
   now ignored unless `auto`, and the firewall's IPv6 handling), `docs/testing.md` (the boot test's IPv6
   checks), `docs/release-checklist.md` (a test VM with `auto` and one with `static` on real Proxmox, when the
   test network has IPv6), and the CHANGELOG ("Unreleased", including the change for new VMs under `none` and
   UFW's IPv6 setting on existing servers).
   - Checked by: `make lint`; the docs' examples use documentation addresses (`2001:db8::/32`) only.
7. **Record the job** in docs/pass-map.md, docs/decisions-log.md (why IPv6 sits next to IPv4 rather than
   replacing it, why `none` now ignores router announcements) and docs/roadmap.md (the IPv6 half of the item
   done, disk layouts still open).

Also run: `make lint`, `make syntax`, `make test`, `make webui-test`, `make webui-browser`, `make fuzz`, and
every check on GitHub, including the real-image boot test for every cloud image.

## Who's on it

Researcher (done), Engineer, QA, two security reviews, a code audit, plan review and a plain-English check of what
you'll read.

## Risks

- **`none` changes what new VMs do on an IPv6 network.** Anyone who relied on new VMs picking up an IPv6
  address by themselves needs `net6_mode: auto`. The CHANGELOG says so. Existing VMs keep what they have.
- **Each system reads IPv6 settings its own way.** Debian's and the RHEL family's tools may need different
  wording from Ubuntu's; the real-image boot test catches that for each image, but if one system can't do a
  mode cleanly, that mode is refused for that system with a plain message rather than half-working.
- **The tests can't show a real router.** The boot test's virtual network announces IPv6 like a router does,
  but your network's router, prefix and DNS are only checked in the release checklist on real Proxmox, which
  needs IPv6 on the test VLAN.
- **UFW's IPv6 setting on existing servers.** If a server you already run had `IPV6=no`, the next baseline run
  turns it on (it's on by default on Ubuntu and Debian). That adds filtering where there was none: an IPv6
  service you reach today without a rule would then need one. On a server with Docker rules, UFW's IPv6 Docker
  rules start to apply too. The CHANGELOG says so.
- **The web UI work is the biggest part by number of files**, though each field follows the existing pattern.

## Out of scope

- IPv6 on extra cards (`vm_extra_nics`) and VMs that have only IPv6 (`ansible_host` as an IPv6 address): later
  roadmap items if wanted.
- DHCPv6, and k3s with IPv6 (dual-stack clusters).
- More disk layouts (the rest of the roadmap line).
- Anything under `.github/`.
