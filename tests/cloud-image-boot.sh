#!/usr/bin/env bash
# One release's real cloud image, end to end, the way the playbooks install it on Proxmox VE and then harden it:
#   - downloads the image the OS catalog pins (or takes it from the cache) and checks the catalog's checksum,
#   - renders the proxmox_vm role's own seed (cloud-user-data.j2, network-config.j2, meta-data.j2) for a static
#     address and no IPv6 (net6_mode none) on net0, and an extra card with mode none (net1, on a QEMU network of its
#     own, whose DHCP and router announcements would give it addresses), packs it as the CIDATA ISO the role
#     attaches (a SCSI CD-ROM, scsi30),
#   - boots the image on a copy of its disk in a VM set up as Proxmox sets up the role's VMs (q35, OVMF with
#     Secure Boot and Microsoft's keys, VirtIO SCSI and network, the seed on a SCSI CD-ROM) and waits for the
#     seed's poweroff, then boots it again without the seed, as provisioning does,
#   - checks what the first boot left: Secure Boot on, cloud-init disabled, the host name, the admin user's sudoers
#     file, the static IPv4 address and the one IPv4 default route, through net0, and no IPv6 address but the
#     link-local one though QEMU's network announces an IPv6 prefix (fec0::/64, its router fe80::2 and fec0::2); and
#     that net1 is up with no IPv4 address and no IPv6 address but the link-local one; and that cloud-init's
#     result.json reports no errors (provisioning stops on one),
#   - runs playbooks/baseline.yml twice (the second run must change nothing) and tests/verify-baseline.yml,
#     moves SSH to port 2222 and checks again; on the RHEL family it also checks SELinux is enforcing and allows
#     the new port,
#   - boots the image twice more, briefly (the seed's boot and the next one, no baseline), each on a disk and seed
#     of its own: with net6_mode auto (an address from QEMU's announcements and a default route through its
#     router) and with static (fec0::20/64 through fec0::2, and nothing from the announcements), net1 and
#     result.json checked as above on each.
# That is what the containers of tests/run.sh and tests/baseline.sh can't show: a real cloud-init first boot, a
# real kernel and firewall, Secure Boot with the vendor's shim, and SELinux enforcing.
# Needs Linux with KVM, qemu-system-x86, qemu-utils, ovmf, xorriso, curl, openssh-client, python3 with
# requirements-ci.txt and the Ansible collections. Used weekly by .github/workflows/cloud-images.yml.
# Usage: tests/cloud-image-boot.sh <OS catalog id> [work dir]
#   USAS_IMAGE_CACHE  a folder that keeps downloaded images (default: the work dir)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
OS="${1:?Usage: tests/cloud-image-boot.sh <OS catalog id> [work dir]}"
[[ "$OS" =~ ^[a-z][a-z0-9.-]{1,40}$ ]] || { echo "ERROR: '$OS' isn't an OS catalog id" >&2; exit 2; }
W="${2:-$(mktemp -d "${TMPDIR:-/tmp}/usas-cloud.XXXXXX")}"
mkdir -p "$W"
W="$(realpath "$W")"
CACHE="${USAS_IMAGE_CACHE:-$W}"
mkdir -p "$CACHE"
OVMF_CODE="${OVMF_CODE:-/usr/share/OVMF/OVMF_CODE_4M.secboot.fd}"
OVMF_VARS="${OVMF_VARS:-/usr/share/OVMF/OVMF_VARS_4M.ms.fd}"
# The VM's network card, matched by MAC address in network-config as provisioning matches it. Its static address
# is one QEMU's user network doesn't lease (its DHCP gives 10.0.2.15 behind 10.0.2.2), and SSH is forwarded to that
# address only: an image that ignored network-config and fell back to DHCP can't be reached. The test inventory
# reaches srv-01 on 127.0.0.1:2201 (and 2222 once the baseline moves SSH there).
VM_MAC=BC:24:11:00:00:98
VM_ADDRESS=10.0.2.20
# The extra card, net1, with mode none: on a QEMU user network of its own (10.0.3.0/24 and fec0:3::/64), so an
# address it wrongly takes can't disturb net0's SSH connection or be mistaken for one of net0's.
EXTRA_MAC=BC:24:11:00:00:99
FIRST_BOOT_TIMEOUT="${FIRST_BOOT_TIMEOUT:-900}"
qemu_pid=""
mock_pid=""

export TEST_TMP="$W"
export ANSIBLE_CONFIG="$ROOT/ansible.cfg"
export ANSIBLE_FORCE_COLOR=0
INV=(-i tests/inventory/hosts.yml)

stop_vm() {
  if [ -n "$qemu_pid" ] && kill -0 "$qemu_pid" 2>/dev/null; then
    kill "$qemu_pid" 2>/dev/null || true
    wait "$qemu_pid" 2>/dev/null || true
  fi
  qemu_pid=""
}
cleanup() {
  local status=$?
  stop_vm
  if [ -n "$mock_pid" ]; then kill "$mock_pid" 2>/dev/null || true; wait "$mock_pid" 2>/dev/null || true; fi
  if [ "$status" -ne 0 ]; then echo "FAILED (logs and the serial console in $W)" >&2; fi
}
trap cleanup EXIT
step() { printf '\n=== %s: %s\n' "$OS" "$*"; }

for tool in qemu-system-x86_64 qemu-img xorriso curl ssh ssh-keygen ssh-keyscan python3 ansible ansible-playbook openssl; do
  command -v "$tool" >/dev/null || { echo "ERROR: $tool is missing" >&2; exit 1; }
done
[ -r "$OVMF_CODE" ] && [ -r "$OVMF_VARS" ] || { echo "ERROR: no OVMF Secure Boot firmware at $OVMF_CODE" >&2; exit 1; }
if [ -w /dev/kvm ]; then ACCEL=(-accel kvm -cpu host); else
  echo "WARNING: no KVM, the boot will be very slow" >&2; ACCEL=(-accel tcg -cpu max); fi

# Runs a playbook and fails unless it succeeds; with --idempotent also fails if anything changed.
play() {
  local idempotent=false
  if [ "$1" = "--idempotent" ]; then idempotent=true; shift; fi
  local log; log="$(mktemp "$W/play.XXXXXX")"
  if ! ansible-playbook "${INV[@]}" "$@" >"$log" 2>&1; then
    cat "$log"; echo "ERROR: ansible-playbook $* failed" >&2; return 1
  fi
  sed -n '/PLAY RECAP/,$p' "$log"
  if $idempotent && grep -Eq 'changed=[1-9]' <(sed -n '/PLAY RECAP/,$p' "$log"); then
    grep -B3 -E '^changed:' "$log" || true
    echo "ERROR: second run of $* changed something" >&2; return 1
  fi
}
# The firewall limits SSH to 6 new connections in 30 s per source, and every connection comes from 10.0.2.2.
cool_down() { sleep 31; }
# By now the test has connected many times from one address within seconds (key scans, logins, checks), after which
# an image's SSH server may refuse the next login for a moment (likely PerSourcePenalties, OpenSSH 9.8 and later).
# So wait until Ansible itself can log in; the run that follows reuses the connection this leaves open. A server
# that keeps refusing still fails the test.
wait_for_login() {
  local out
  for login_tries in $(seq 1 12); do
    if out="$(ansible "${INV[@]}" srv-01 -m ansible.builtin.ping 2>&1)"; then return 0; fi
    printf 'login try %s of 12 failed:\n%s\n' "$login_tries" "$out"
    if (( login_tries < 12 )); then sleep 10; fi
  done
  printf '%s\n' "$out" >&2
  echo "ERROR: Ansible couldn't log in to the VM in 12 tries" >&2; return 1
}
# One shared connection per port (kept 60 s), so a port's checks need one login, not one each. The master ssh
# leaves behind moves its stdin, stdout and stderr to /dev/null, so $(on_vm ...) doesn't wait for it.
on_vm() { ssh -i "$W/id_ed25519" -p "${port:-2201}" -o UserKnownHostsFile="$W/known_hosts" \
  -o StrictHostKeyChecking=yes -o BatchMode=yes -o ControlMaster=auto -o ControlPath="$W/cm-%p" \
  -o ControlPersist=60 sysadmin@127.0.0.1 "$@"; }

step "Finding the image the OS catalog pins"
read -r URL CHECKSUM FILE OS_FAMILY < <(python3 - "$OS" <<'EOF'
import sys, yaml
catalog = yaml.safe_load(open("roles/os_catalog/vars/catalog.yml"))["os_catalog"]
entry = next((e for e in catalog if e["id"] == sys.argv[1]), None)
if entry is None or "cloud_image" not in entry["methods"]:
    sys.exit(f"the OS catalog has no cloud image for {sys.argv[1]}")
image = entry["methods"]["cloud_image"]
print(image["url"], image["checksum"], image["file"], entry["family"])
EOF
)
[[ "$URL" =~ ^https://[A-Za-z0-9./_+~-]+$ && "$CHECKSUM" =~ ^sha(256|512):[0-9a-f]+$ \
   && "$FILE" =~ ^[A-Za-z0-9._+-]+\.qcow2$ && "$OS_FAMILY" =~ ^(ubuntu|debian|rhel)$ ]] \
  || { echo "ERROR: unexpected catalog entry for $OS" >&2; exit 1; }
ALGO="${CHECKSUM%%:*}"
DIGEST="${CHECKSUM#*:}"
echo "$FILE ($ALGO) from $URL"

step "Downloading it, or taking it from the cache, and checking the catalog's checksum"
check() { echo "$DIGEST  $CACHE/$FILE" | "${ALGO}sum" -c --quiet -; }
if [ -f "$CACHE/$FILE" ] && check; then
  echo "cached copy matches"
else
  rm -f "$CACHE/$FILE"
  curl -fL --retry 3 --speed-limit 500000 --speed-time 60 -o "$CACHE/$FILE.part" "$URL"
  mv "$CACHE/$FILE.part" "$CACHE/$FILE"
  check || { rm -f "$CACHE/$FILE"; echo "ERROR: $FILE doesn't match the checksum the catalog pins" >&2; exit 1; }
fi

step "Rendering the role's seed"
ssh-keygen -q -t ed25519 -N "" -C test@ubuntu-server-auto-setup -f "$W/id_ed25519"
cp "$W/id_ed25519.pub" "$W/test.keys"
cat >"$W/render.yml" <<EOF
- name: Render the seed the way the proxmox_vm role does for a cloud image
  hosts: localhost
  gather_facts: false
  vars_files: [$ROOT/roles/proxmox_vm/defaults/main.yml, $ROOT/roles/proxmox_vm/vars/main.yml]
  tasks:
    - name: Render user-data, network-config and meta-data
      ansible.builtin.template:
        src: $ROOT/roles/proxmox_vm/templates/{{ item.src }}
        dest: "{{ seed_dir }}/{{ item.dest }}"
        mode: "0600"
      loop:
        - {src: cloud-user-data.j2, dest: user-data}
        - {src: network-config.j2, dest: network-config}
        - {src: meta-data.j2, dest: meta-data}
EOF
# make_seed <dir> <net6_mode>: in <dir>, the seed ISO for net0's static IPv4 address and that IPv6 mode (static:
# fec0::20/64 through QEMU's router, fec0::2) and net1 with mode none (as the role describes an extra card: no IPv6),
# a disk on the image (grown as provisioning grows it, vm_disk_gb) and the firmware's variables.
make_seed() {
  local dir="$1" mode="$2" address="" prefix="" gateway=""
  if [ "$mode" = static ]; then address=fec0::20; prefix=64; gateway=fec0::2; fi
  mkdir -p "$dir/seed"
  cat >"$dir/vars.json" <<EOF
{"inventory_hostname": "srv-01", "inventory_hostname_short": "srv-01", "pve_vmid": 4061,
 "admin_user": "sysadmin", "net_mode": "static", "net_dns": ["10.0.2.3"], "net_search": [],
 "os_catalog_selected": {"family": "$OS_FAMILY"}, "seed_dir": "$dir/seed",
 "provision_password_hash": "$(openssl passwd -6 test-password)",
 "provision_ssh_keys": ["$(cat "$W/id_ed25519.pub")"],
 "provision_nics": [{"key": "net0", "mode": "static", "mac": "$VM_MAC", "mtu": "", "address": "$VM_ADDRESS",
                     "prefix": 24, "gateway": "10.0.2.2", "ipv6_mode": "$mode", "ipv6_address": "$address",
                     "ipv6_prefix": "$prefix", "ipv6_gateway": "$gateway"},
                    {"key": "net1", "mode": "none", "mac": "$EXTRA_MAC", "mtu": "", "address": "", "prefix": "",
                     "gateway": "", "ipv6_mode": "none", "ipv6_address": "", "ipv6_prefix": "", "ipv6_gateway": ""}]}
EOF
  ansible-playbook -i localhost, -c local "$W/render.yml" -e "@$dir/vars.json" | sed -n '/PLAY RECAP/,$p'
  xorriso -as mkisofs -quiet -output "$dir/seed.iso" -volid CIDATA -joliet -rock \
    "$dir/seed/user-data" "$dir/seed/meta-data" "$dir/seed/network-config"
  rm -rf "$dir/seed" "$dir/vars.json"
  qemu-img create -q -f qcow2 -b "$CACHE/$FILE" -F qcow2 "$dir/disk.qcow2" 32G
  cp "$OVMF_VARS" "$dir/efivars.fd"
}
make_seed "$W" none
# Where start_vm finds the VM's disk and firmware variables.
vm_dir="$W"

# Starts the VM, with the guest agent's channel that Proxmox adds for agent=1 (the baseline starts the agent).
# Extra arguments are added to QEMU's.
start_vm() {
  local name="$1"; shift
  qemu-system-x86_64 -machine q35,smm=on "${ACCEL[@]}" -smp 2 -m 2048 -name "$name" \
    -global driver=cfi.pflash01,property=secure,value=on \
    -drive "if=pflash,format=raw,unit=0,readonly=on,file=$OVMF_CODE" \
    -drive "if=pflash,format=raw,unit=1,file=$vm_dir/efivars.fd" \
    -device virtio-scsi-pci,id=scsihw0 \
    -drive "if=none,id=drive-scsi0,file=$vm_dir/disk.qcow2,format=qcow2,discard=unmap" \
    -device scsi-hd,drive=drive-scsi0,bus=scsihw0.0,bootindex=1 \
    -netdev "user,id=net0,hostfwd=tcp:127.0.0.1:2201-$VM_ADDRESS:22,hostfwd=tcp:127.0.0.1:2222-$VM_ADDRESS:2222" \
    -device "virtio-net-pci,netdev=net0,mac=$VM_MAC" \
    -netdev user,id=net1,net=10.0.3.0/24,ipv6-net=fec0:3::/64 -device "virtio-net-pci,netdev=net1,mac=$EXTRA_MAC" \
    -device virtio-serial-pci,id=qga0 -chardev "socket,path=$W/qga.sock,server=on,wait=off,id=qga" \
    -device virtserialport,bus=qga0.0,chardev=qga,name=org.qemu.guest_agent.0 \
    -display none -serial "file:$W/serial-$name.log" "$@" &
  qemu_pid=$!
}

# The seed's boot (cloud-init sets the server up and powers it off), and the next one, without the seed, until SSH
# answers and the boot has finished.
first_boot() {
  start_vm "$1" -drive "if=none,id=drive-scsi30,file=$vm_dir/seed.iso,format=raw,media=cdrom,readonly=on" \
    -device scsi-cd,drive=drive-scsi30,bus=scsihw0.0,scsi-id=30
  local started=$SECONDS
  while kill -0 "$qemu_pid" 2>/dev/null; do
    if (( SECONDS - started > FIRST_BOOT_TIMEOUT )); then
      tail -n 40 "$W/serial-$1.log" >&2 || true
      echo "ERROR: the VM didn't power off within $FIRST_BOOT_TIMEOUT s" >&2; exit 1
    fi
    sleep 5
  done
  wait "$qemu_pid" || true
  qemu_pid=""
  echo "powered off after $(( SECONDS - started )) s"
}
next_boot() {
  start_vm "$1"
  rm -f "$W/known_hosts"
  for _ in $(seq 1 120); do
    ssh-keyscan -T 2 -p 2201 127.0.0.1 >"$W/known_hosts" 2>/dev/null && [ -s "$W/known_hosts" ] && break
    sleep 2
  done
  [ -s "$W/known_hosts" ] || { tail -n 40 "$W/serial-$1.log" >&2; echo "ERROR: no SSH on the VM" >&2; exit 1; }
  # sshd answers before systemd has finished booting; until then pam_nologin refuses every user but root.
  for _ in $(seq 1 60); do on_vm test ! -e /run/nologin 2>/dev/null && break; sleep 2; done
}
# ipv6_state [<regex>]: the VM's IPv6 addresses but the link-local ones and ::1, a line ---, and its IPv6 default
# routes (newer kernels print a nexthop id: default nhid <n> via ...). Read once no address is tentative (duplicate
# address detection still running) or dadfailed (another host has it), and the address <regex> matches is there, or
# without a <regex> once the router's announcement has had 20 s to arrive. Fails if that takes over a minute: an
# address that is still tentative or failed DAD can't be used.
ipv6_state() {
  local out waited=0
  while :; do
    out="$(on_vm 'ip -6 -o address show; echo ---; ip -6 route show default')"
    if ! grep -Eq 'tentative|dadfailed' <<<"$out" && { [ -n "${1:-}" ] && grep -Eq -- "$1" <<<"$out" \
       || { [ -z "${1:-}" ] && (( waited >= 20 )); }; }; then break; fi
    if (( waited >= 60 )); then
      printf '%s\n' "$out" >&2
      echo "ERROR: after a minute an IPv6 address is still tentative or failed DAD${1:+, or none matches $1}" >&2
      return 1
    fi
    sleep 2; waited=$(( waited + 2 ))
  done
  grep -v -e ' scope link ' -e '^1: lo ' <<<"$out" || true
}
# check_extra_card: net1 (mode none), found by its MAC address, is up, with no IPv4 address of any kind and no IPv6
# address but the link-local one. Read once it is up with a link-local address that is no longer tentative and
# QEMU's DHCP and router announcements have had 20 s to give it more; fails if it isn't up so within a minute.
check_extra_card() {
  local out waited=0
  while :; do
    # shellcheck disable=SC2016 # expanded on the VM
    out="$(on_vm 'for d in /sys/class/net/*; do if [ "$(cat "$d/address")" = '"${EXTRA_MAC,,}"' ]; then
      ip -o link show dev "${d##*/}"; ip -o address show dev "${d##*/}"; fi; done')"
    if grep -q ' state UP ' <<<"$out" && grep -q ' inet6 fe80::[0-9a-f:]*/64 scope link' <<<"$out" \
       && ! grep -Eq 'tentative|dadfailed' <<<"$out" && (( waited >= 20 )); then break; fi
    if (( waited >= 60 )); then
      printf '%s\n' "$out" >&2
      echo "ERROR: after a minute net1 (mode none) isn't up with a usable link-local IPv6 address" >&2; return 1
    fi
    sleep 2; waited=$(( waited + 2 ))
  done
  if grep -q ' inet ' <<<"$out" || grep ' inet6 ' <<<"$out" | grep -vq ' scope link '; then
    printf '%s\n' "$out" >&2
    echo "ERROR: net1 (mode none) has an IPv4 address or an IPv6 address but the link-local one" >&2; return 1
  fi
}
# check_cloud_init_result: the seed's boot left /var/lib/cloud/data/result.json, cloud-init's report of it, with no
# errors, as provisioning requires (roles/proxmox_vm/tasks/provision.yml). On an error, shows the end of
# cloud-init-output.log, which has the output of the seed's commands.
check_cloud_init_result() {
  local result
  if ! result="$(on_vm 'sudo -n cat /var/lib/cloud/data/result.json')"; then
    echo "ERROR: cloud-init left no /var/lib/cloud/data/result.json: it didn't finish the seed's boot" >&2; return 1
  fi
  if ! python3 -c 'import json, sys; sys.exit(json.load(sys.stdin)["v1"]["errors"] != [])' <<<"$result" 2>/dev/null; then
    printf '%s\n' "$result" >&2
    on_vm 'sudo -n tail -n 30 /var/log/cloud-init-output.log' >&2 || true
    echo "ERROR: cloud-init reported errors on the seed's boot (or result.json has no v1 errors list)" >&2; return 1
  fi
}

step "First boot with the seed: cloud-init sets the server up and powers it off"
first_boot first

step "Booting it again without the seed"
next_boot second

step "What the first boot left"
on_vm 'test -e /etc/cloud/cloud-init.disabled && sudo -n test -e /etc/sudoers.d/90-ansible-sysadmin && hostname' \
  | grep -qx srv-01 || { echo "ERROR: cloud-init didn't set up the server as the seed says" >&2; exit 1; }
check_cloud_init_result || exit 1
# net1 has mode none: no address, though QEMU's network would lease it one.
check_extra_card || exit 1
# The address and the one default route from network-config, not a lease (cloud-init skips all of it if it can't
# read it).
net="$(on_vm 'ip -4 -o address show scope global; ip -4 route show default')"
if ! grep -q " inet $VM_ADDRESS/24 " <<<"$net" || ! grep -q '^default via 10.0.2.2 ' <<<"$net" \
  || [ "$(grep -c '^default' <<<"$net")" != 1 ] || grep -q dynamic <<<"$net"; then
  printf '%s\n' "$net" >&2
  echo "ERROR: the VM doesn't have just network-config's static address and default route" >&2; exit 1
fi
# net6_mode none: QEMU's router announces fec0::/64, and the VM takes neither an address nor a route from it.
net6="$(ipv6_state)" || exit 1
if [ "$net6" != "---" ]; then
  printf '%s\n' "$net6" >&2; echo "ERROR: the VM has an IPv6 address or default route with net6_mode none" >&2; exit 1
fi
# The baseline deletes cloud-init's cached copies of the seed only when this says disabled (roles/common).
# Run as root, as the baseline runs it: on the RHEL family /run/cloud-init/cloud.cfg is root's only.
ci_status="$(on_vm 'sudo -n cloud-init status 2>&1; cloud-init --version 2>&1' || true)"
grep -q '^status: disabled' <<<"$ci_status" \
  || { printf '%s\n' "$ci_status" >&2; echo "ERROR: cloud-init status doesn't say disabled after the first boot" >&2; exit 1; }
# The firmware's SecureBoot variable: four attribute bytes, then 1 when Secure Boot is on.
sb="$(on_vm 'od -An -tu1 /sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c')"
[ "$(awk '{print $NF}' <<<"$sb")" = 1 ] || { echo "ERROR: the VM didn't boot with Secure Boot on ($sb)" >&2; exit 1; }
# shellcheck disable=SC2016 # expanded on the VM
family="$(on_vm '. /etc/os-release && echo "$ID $ID_LIKE"')"
case "$family" in *rhel*|*fedora*|*centos*) family=rhel ;; *) family=debian ;; esac

# The keys server that stands in for https://github.com/<user>.keys (tests/inventory/hosts.yml's github_keys_url).
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=127.0.0.1 \
  -keyout "$W/api.key" -out "$W/api.crt" >/dev/null 2>&1
python3 tests/mock_pve.py --cert "$W/api.crt" --key "$W/api.key" --keys-file "$W/test.keys" >"$W/mock.log" 2>&1 &
mock_pid=$!
sleep 2

step "The baseline: first run, second run, checks"
wait_for_login
# The SSH server's log, read on every run (so this step is known to work) and shown only after a refused login.
# The unit is sshd on the RHEL family and ssh on Debian and Ubuntu. It never fails the test.
ssh_log="$(ansible "${INV[@]}" srv-01 -b -m ansible.builtin.command \
  -a 'journalctl -b -u sshd -u ssh --no-pager -n 40' 2>&1)" || true
if (( login_tries > 1 )); then
  printf '\n--- SSH server log from the VM (the login took %s tries):\n%s\n---\n' "$login_tries" "$ssh_log"
fi
play playbooks/baseline.yml --limit srv-01
cool_down
play --idempotent playbooks/baseline.yml --limit srv-01
cool_down
play tests/verify-baseline.yml
cool_down

step "Move SSH to port 2222, check, rerun on the new port"
play playbooks/baseline.yml --limit srv-01 -e ssh_port=2222
cool_down
play tests/verify-baseline.yml -e expect_port=2222 -e ansible_port=2222
cool_down
play --idempotent playbooks/baseline.yml --limit srv-01 -e ssh_port=2222 -e ansible_port=2222
cool_down

if [ "$family" = rhel ]; then
  step "SELinux is enforcing, and sshd holds port 2222 under it"
  # sshd can only bind 2222 under enforcing SELinux once the baseline labelled the port ssh_port_t (seport), so
  # the checks above on port 2222 already prove the label; this makes sure SELinux was enforcing meanwhile.
  port=2222 on_vm getenforce | grep -qx Enforcing || { echo "ERROR: SELinux isn't enforcing" >&2; exit 1; }
  port=2222 on_vm 'ss -ltn' | grep -q ':2222 ' || { echo "ERROR: sshd isn't listening on 2222" >&2; exit 1; }
fi
# The other IPv6 modes: two more VMs from the image, each with a seed of its own and no baseline.
step "IPv6 auto: an address from the router's announcements and a default route through the router"
stop_vm
vm_dir="$W/ipv6-auto"
make_seed "$vm_dir" auto
first_boot ipv6-auto-first
next_boot ipv6-auto
check_cloud_init_result || exit 1
check_extra_card || exit 1
net6="$(ipv6_state ' inet6 fec0::[0-9a-f:]+/64 .*dynamic')" || exit 1
printf '%s\n' "$net6"
if ! grep -Eq ' inet6 fec0::[0-9a-f:]+/64 .*dynamic' <<<"$net6" || grep -Eq 'tentative|dadfailed' <<<"$net6" \
  || ! grep -Eq '^default (nhid [0-9]+ )?via fe80::2 ' <<<"$net6"; then
  echo "ERROR: with net6_mode auto the VM has no usable address or no default route from the announcements" >&2; exit 1
fi

step "IPv6 static: fec0::20/64 through fec0::2, nothing from the announcements"
stop_vm
vm_dir="$W/ipv6-static"
make_seed "$vm_dir" static
first_boot ipv6-static-first
next_boot ipv6-static
check_cloud_init_result || exit 1
check_extra_card || exit 1
net6="$(ipv6_state ' inet6 fec0::20/64 ')" || exit 1
printf '%s\n' "$net6"
if [ "$(grep -c ' inet6 ' <<<"$net6")" != 1 ] || ! grep -q ' inet6 fec0::20/64 ' <<<"$net6" \
  || grep -Eq 'tentative|dadfailed' <<<"$net6" \
  || [ "$(grep -c '^default' <<<"$net6")" != 1 ] || ! grep -Eq '^default (nhid [0-9]+ )?via fec0::2 ' <<<"$net6"; then
  echo "ERROR: with net6_mode static the VM doesn't have just fec0::20/64, usable, and a default route via fec0::2" >&2
  exit 1
fi
stop_vm
echo "=== $OS: the cloud image booted, the baseline passed, and each IPv6 mode did what it says"
