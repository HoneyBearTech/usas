# Plan: an extra network card with no address gets none on the RHEL family

**What Sean asked for:** "yes, start the AlmaLinux 10 fix" - the bug found during the IPv6 work: on AlmaLinux 10,
an extra network card set to `mode: none` still gets an IPv4 address by DHCP.

## What we found

- `docs/interfaces.md` promises that an extra card with `mode: none` is "attached and up, without an address". The
  cloud-image install writes such a card into cloud-init's network configuration (`network-config.j2`) with
  `dhcp4: false` and no addresses.
- Ubuntu and Debian hand that to netplan, which keeps the card without an address. Rocky Linux 9's cloud-init
  writes old-style ifcfg files (`BOOTPROTO=none`), which also works. AlmaLinux 10's cloud-init writes
  NetworkManager keyfiles instead, and a keyfile with no IPv4 section means NetworkManager's default, which is
  DHCP. So the card gets an address from whatever DHCP server is on its network. Seen in a test boot during the
  IPv6 work; the other RHEL-family images (AlmaLinux 9, Rocky Linux 10, CentOS Stream 9 and 10) haven't been
  checked yet and may do the same.
- The IPv6 work already solved the same kind of problem for IPv6: on the RHEL family, a fixed first-boot command
  (`cloud-user-data.j2`) sets each card that should have no IPv6 to link-local, finding cards by their MAC
  address. The same place can set IPv4 too.
- The real-image boot test (`tests/cloud-image-boot.sh`) boots each image with one network card, so it can't see
  this bug. QEMU's test network hands out addresses by DHCP, so a second card on it would show the bug.

## What we'll change

1. **The fix (RHEL family, cloud-image installs).** The first-boot command also turns IPv4 off on every extra card
   with `mode: none` (NetworkManager's `ipv4.method disabled`). The card stays attached and up. Only those cards
   are touched: the first card and `static` or `dhcp` extra cards keep their IPv4, so the command is told
   separately which cards lose only IPv6 and which lose IPv4 too (two lists of MAC addresses, or two commands).
   The command text stays the same for every VM; only MAC addresses are passed to it. Ubuntu, Debian and the
   Ubuntu installer path are unchanged.
   - The command finds each card's saved NetworkManager settings by MAC address even when the card isn't
     connected yet (today's lookup asks for the card's active connection, which is empty on a card whose network
     has no DHCP server). If a card's settings can't be found or changed, the first boot reports an error instead
     of carrying on silently. This also hardens the existing IPv6 step, which uses the same lookup.
   - Checked by: the generated cloud-init files for a new RHEL-family test server with a `none` extra card (a
     separate test host next to the existing Debian one, without booting a real VM: `tests/inventory/hosts.yml`,
     `tests/run.sh`, `tests/verify-cloud-image.yml`); the fuzz target `tests/fuzz/fuzz_user_data.py` (which cards
     get IPv4 or IPv6 turned off, and that the command text doesn't depend on the input).
2. **The boot test sees it.** `tests/cloud-image-boot.sh` gives the VM a second network card with `mode: none` on
   its own QEMU network (a separate address range, so a wrongly given address can't disturb the first card's SSH
   connection). The card is in the VM's settings for every boot of the test, including the two IPv6 boots. On the
   boot after the first-boot setup, the test checks that the card is up with no IPv4 address of any kind and no
   IPv6 address but link-local. This runs for every cloud image in CI, so it also shows which other images had
   the bug.
   - Checked by: the boot test on at least one RHEL-family and one Debian or Ubuntu image locally, and on every
     image in CI; and that it fails on the old code for AlmaLinux 10.
3. **Docs.** `docs/interfaces.md` (under Networks, where `mode: none` is described, and the RHEL-family note on
   first-boot settings), the template comments, `docs/testing.md` (the boot test's second card, the new test host,
   the fuzz target's description), `CHANGELOG.md` (Fixed).
4. **Job notes** (kept by the team lead): `docs/pass-map.md`, `docs/decisions-log.md`, `docs/roadmap.md` (the item
   marked fixed).

The usual checks run as well: `make lint`, `make syntax`, `make test`, `make fuzz`, and `shellcheck` on the boot
test script.

## Who's on it

Engineer; QA; Security Officer; code audit; second security review; plain-English check of the final report.

## Risks

- **Existing VMs aren't changed.** The fix applies only to new VMs created from cloud images. A VM already
  created with this bug keeps its DHCP address on that card until someone changes it by hand. The CHANGELOG will
  say so, with the commands that fix it (change the card's settings, then reconnect
  the card or reboot the VM, since the address it already has stays until then).
- **A card someone relied on getting DHCP.** If anyone set `mode: none` and depended on the address it got
  anyway, it goes away on new VMs. `mode: dhcp` is the setting for that; the CHANGELOG will say so.
- **The boot test gets a second card.** It must not change which card Ansible connects through or the default
  route; the test checks both, as today.

## Out of scope

`mode: static` and `dhcp` extra cards (they already work), the Ubuntu installer path, existing VMs, IPv6 on extra
cards, anything under `.github/`.
