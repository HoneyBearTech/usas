#!/usr/bin/env bash
# Installs Ubuntu from the remastered ISO in VMs set up the way Proxmox VE sets up the role's VMs: q35, OVMF
# with Secure Boot and Microsoft's keys enrolled, a TPM 2.0 (swtpm) and the NoCloud seed, with the user-data
# the proxmox_vm role renders. Three installs, each on a fresh disk, TPM and firmware variables:
#   lvm            the lvm layout with vm_disk_encryption (the default layout),
#   lvm-split-luks the lvm-split layout (autoinstall_lvm_volumes' defaults) with vm_disk_encryption,
#   lvm-split      the lvm-split layout without encryption.
# For each encrypted one it boots the installed system and checks:
#   - the firmware booted the installer and the installed system with Secure Boot on (shim, GRUB, kernel signed),
#   - the root disk is LUKS2 with a TPM2 key slot, and its first boot needs nobody to type a passphrase,
#   - the role's first-boot tasks (roles/proxmox_vm/tasks/first_boot.yml, run here by Ansible as provisioning
#     runs them) bind that slot to PCR 7, and later boots and reboots stay unattended,
#   - after those tasks, no file on the installed disk holds the passphrase,
#   - the recovery path in docs/security.md works: with the TPM slot gone the passphrase unlocks the disk at
#     the console, and enrolling the TPM again brings back unattended boots.
# For each lvm-split one, after its first boot: every folder is its own volume of the right size, with the role's
# mount options and the permissions the lvm install has (/tmp 1777, /var/log/audit 0700), swap is on its volume,
# and the rest of the volume group is free. The unencrypted one stops there. Each install's time is printed.
# Needs Linux with KVM, qemu-system-x86, ovmf, swtpm, xorriso, openssh-client, python3 and Ansible (the role's
# template is rendered by Ansible). Used by .github/workflows/installer-iso.yml after tests/real-iso.sh.
# Usage: tests/secure-boot-install.sh <remastered ISO> [work dir]
# USAS_SB_CASES picks the installs (default "lvm lvm-split-luks lvm-split"); UBUNTU_CODENAME is the ISO's release
# (default resolute, Ubuntu 26.04), for the mirror check.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ISO="$(realpath "$1")"
W="${2:-$(mktemp -d "${TMPDIR:-/tmp}/usas-sb.XXXXXX")}"
mkdir -p "$W"
W="$(realpath "$W")"
OVMF_CODE="${OVMF_CODE:-/usr/share/OVMF/OVMF_CODE_4M.secboot.fd}"
OVMF_VARS="${OVMF_VARS:-/usr/share/OVMF/OVMF_VARS_4M.ms.fd}"
SSH_PORT=2299
# The installer matches the network card by its MAC address (provision_nics, as tasks/main.yml builds it).
VM_MAC=BC:24:11:00:00:99
INSTALL_TIMEOUT="${INSTALL_TIMEOUT:-1800}"
DISK_GB=32  # each install's disk, in GiB (the role's default vm_disk_gb)
CASES="${USAS_SB_CASES:-lvm lvm-split-luks lvm-split}"
UBUNTU_CODENAME="${UBUNTU_CODENAME:-resolute}"
# The installer's package mirror. Canonical's own servers have been slow or failing from the CI runners
# (apt-get update exiting 100, the kernel download stalling); the kernel.org mirror carries every pocket.
UBUNTU_MIRROR="${UBUNTU_MIRROR:-https://mirrors.edge.kernel.org/ubuntu}"
UBUNTU_SECURITY_MIRROR="${UBUNTU_SECURITY_MIRROR:-$UBUNTU_MIRROR}"
qemu_pid=""
swtpm_pid=""
C="$W"          # the current install's folder (disk, TPM, firmware variables, logs)
ENCRYPT=false   # whether the current install is encrypted
TIMES=()

stop_vm() {
  if [ -n "$qemu_pid" ] && kill -0 "$qemu_pid" 2>/dev/null; then
    echo "screendump $C/screen-last.ppm" | python3 "$W/monitor.py" "$C/monitor.sock" || true
    kill "$qemu_pid" 2>/dev/null || true
    wait "$qemu_pid" 2>/dev/null || true
  fi
  qemu_pid=""
  if [ -n "$swtpm_pid" ]; then kill "$swtpm_pid" 2>/dev/null || true; wait "$swtpm_pid" 2>/dev/null || true; fi
  swtpm_pid=""
}
cleanup() {
  local status=$?
  stop_vm
  if [ "$status" -ne 0 ]; then
    # The CI job keeps only the work folder's own *.log, *.ppm and luksdump.txt: the failing install's go there too
    # (none before the first install starts).
    local name="${CASE:-}"
    if [ -n "$name" ] && [ "$C" != "$W" ] && [ -d "$C" ]; then
      for f in "$C"/*.log "$C"/*.ppm; do
        if [ -f "$f" ]; then cp -f "$f" "$W/$name-$(basename "$f")" || true; fi
      done
      if [ -f "$C/luksdump.txt" ]; then cp -f "$C/luksdump.txt" "$W/luksdump.txt" || true; fi
      echo "FAILED (logs and screen dumps in $C, copied to $W as $name-*)" >&2
    else
      echo "FAILED (logs in $W)" >&2
    fi
  fi
  exit "$status"
}
trap cleanup EXIT
step() { printf '\n=== %s\n' "$*"; }

for tool in qemu-system-x86_64 qemu-img swtpm xorriso ssh ssh-keygen python3 ansible-playbook openssl; do
  command -v "$tool" >/dev/null || { echo "ERROR: $tool is missing" >&2; exit 1; }
done
[ -r "$OVMF_CODE" ] && [ -r "$OVMF_VARS" ] || { echo "ERROR: no OVMF Secure Boot firmware at $OVMF_CODE" >&2; exit 1; }
if [ -w /dev/kvm ]; then ACCEL=(-accel kvm -cpu host); else
  echo "WARNING: no KVM, the install will be very slow" >&2; ACCEL=(-accel tcg -cpu max); fi

# Sends one command to QEMU's monitor (used for screen dumps).
cat >"$W/monitor.py" <<'EOF'
import socket, sys, time
s = socket.socket(socket.AF_UNIX)
s.connect(sys.argv[1])
s.sendall(sys.stdin.read().encode() + b"\n")
time.sleep(1)
EOF
# Types the passphrase (from the environment) on the VM's screen, through QEMU's monitor.
cat >"$W/sendkeys.py" <<'EOF'
import os, socket, sys, time
s = socket.socket(socket.AF_UNIX)
s.connect(sys.argv[1])
for c in os.environ["DISK_PASSPHRASE"] + "\n":
    s.sendall(("sendkey " + ("ret" if c == "\n" else c) + "\n").encode())
    time.sleep(0.1)
time.sleep(1)
EOF
# Watches the serial console for the passphrase prompt and types the passphrase (from the environment). systemd
# writes the prompt in pieces and asks the console where its cursor is (ESC[6n) in between: the helper answers
# like a terminal would, and types only once the whole prompt is there, or the passphrase is read as something
# else and the unlock waits forever. With a fourth argument N it first types N wrong passphrases, each at a new
# prompt, so a run fails unless systemd asks again after each. It keeps logging for a few seconds after typing.
cat >"$W/type-passphrase.py" <<'EOF'
import os, socket, sys, time
s = socket.socket(socket.AF_UNIX)
s.connect(sys.argv[1])
s.settimeout(1)
seen, queries, answered, typed_at, after = b"", 0, 0, None, 0
wrong = int(sys.argv[4]) if len(sys.argv) > 4 else 0
deadline = time.time() + int(sys.argv[3])
with open(sys.argv[2], "ab") as log:
    while time.time() < deadline and (typed_at is None or time.time() < typed_at + 10):
        try:
            chunk = s.recv(4096)
        except socket.timeout:
            continue
        if not chunk:
            break
        log.write(chunk)
        log.flush()
        seen += chunk
        queries += chunk.count(b"\x1b[6n")
        while answered < queries:
            s.sendall(b"\x1b[24;80R")
            answered += 1
        prompt = seen.find(b"assphrase for", after)
        if typed_at is None and prompt >= 0 and (b"no echo)" in seen[prompt:] or b"): " in seen[prompt:]):
            time.sleep(1)
            if wrong:
                s.sendall(b"not-the-passphrase\r")
                print("typed a wrong passphrase at the prompt")
                wrong -= 1
                after = len(seen)
                continue
            s.sendall(os.environ["DISK_PASSPHRASE"].encode() + b"\r")
            print("typed the passphrase at the prompt")
            typed_at = time.time()
if typed_at is None:
    sys.exit("no passphrase prompt on the serial console" + (" after a wrong passphrase" if after else ""))
EOF

ssh-keygen -q -t ed25519 -N '' -C secure-boot-test -f "$W/id_ed25519"
DISK_PASSPHRASE="sbtest$(openssl rand -hex 16)"
export DISK_PASSPHRASE
printf '%s' "$DISK_PASSPHRASE" >"$W/passphrase"
cat >"$W/render.yml" <<EOF
- name: Render the seed the way the proxmox_vm role does
  hosts: localhost
  gather_facts: false
  vars_files: [$ROOT/roles/proxmox_vm/defaults/main.yml, $ROOT/roles/proxmox_vm/vars/main.yml]
  tasks:
    - name: Check the passphrase the way the role does
      ansible.builtin.assert:
        that: vm_disk_passphrase is match(provision_disk_passphrase_pattern)
      when: vm_disk_encryption
    - name: Render user-data and meta-data
      ansible.builtin.template:
        src: $ROOT/roles/proxmox_vm/templates/{{ item }}.j2
        dest: "{{ seed_dir }}/{{ item }}"
        mode: "0600"
      loop: [user-data, meta-data]
    # What the split install is checked against: the role's volumes, their sizes (its defaults) and mount options,
    # and the sizes of the partitions before the volume group's as the rendered seed gives them.
    - name: Write down the lvm-split layout's volumes
      vars:
        storage: "{{ (lookup('ansible.builtin.file', seed_dir ~ '/user-data') | from_yaml).autoinstall.storage }}"
        partitions: "{{ storage.config | default([]) | selectattr('type', 'eq', 'partition') | map(attribute='size') }}"
      ansible.builtin.copy:
        content: >-
          {{ {'volumes': provision_lvm_volumes, 'sizes': autoinstall_lvm_volumes,
              'partitions': partitions | list} | to_json }}
        dest: "{{ seed_dir }}/../volumes.json"
        mode: "0600"
EOF

# Renders the seed ISO for the current install: LAYOUT with or without encryption.
render_seed() {
  local layout="$1" passphrase=""
  if $ENCRYPT; then passphrase="$DISK_PASSPHRASE"; fi
  mkdir -p "$C/seed"
  cat >"$C/vars.json" <<EOF
{"inventory_hostname": "sb-test", "inventory_hostname_short": "sb-test", "pve_vmid": 100,
 "admin_user": "sysadmin", "ansible_host": "10.0.2.15", "net_prefix": 24, "net_gateway": "10.0.2.2",
 "net_dns": ["10.0.2.3"], "provision_password_hash": "$(openssl passwd -6 test-password)",
 "provision_ssh_keys": ["$(cat "$W/id_ed25519.pub")"], "vm_disk_encryption": $ENCRYPT,
 "vm_disk_passphrase": "$passphrase", "net_mode": "static",
 "autoinstall_storage_layout": "$layout", "seed_dir": "$C/seed",
 "provision_nics": [{"key": "net0", "mode": "static", "mac": "$VM_MAC", "mtu": "", "address": "10.0.2.15",
                     "prefix": 24, "gateway": "10.0.2.2"}]}
EOF
  ANSIBLE_CONFIG="$ROOT/ansible.cfg" ansible-playbook -i localhost, -c local "$W/render.yml" -e "@$C/vars.json" \
    | sed -n '/PLAY RECAP/,$p'
  # For the test only: the installer also records PCR 7 as it measured it, to compare with the installed
  # system's (the install changes Secure Boot variables, which is why the role binds the slot after the first
  # boot), and uses UBUNTU_MIRROR with retries instead of a mirror picked by geolocation. Everything else is
  # the role's seed as rendered.
  python3 - "$C/seed/user-data" "$UBUNTU_MIRROR" "$UBUNTU_SECURITY_MIRROR" "$ENCRYPT" <<'EOF'
import sys, yaml
with open(sys.argv[1]) as f:
    doc = yaml.safe_load(f)
if sys.argv[4] == "true":
    doc["autoinstall"]["late-commands"].append(
        "curtin in-target -- tpm2_pcrread sha256:7 > /target/var/log/usas-test-installer-pcr7.txt 2>&1 || true")
doc["autoinstall"]["apt"] = {
    "geoip": False,
    "primary": [{"arches": ["default"], "uri": sys.argv[2]}],
    "security": [{"arches": ["default"], "uri": sys.argv[3]}],
    "conf": 'Acquire::Retries "10";\n',
}
with open(sys.argv[1], "w") as f:
    f.write("#cloud-config\n" + yaml.safe_dump(doc, width=4096))
EOF
  xorriso -as mkisofs -quiet -output "$C/seed.iso" -volid CIDATA -joliet -rock "$C/seed/user-data" "$C/seed/meta-data"
  rm -rf "$C/seed" "$C/vars.json"
}

# Starts the VM (its TPM first, as Proxmox does). Extra arguments are added to QEMU's.
start_vm() {
  local name="$1"; shift
  rm -f "$C/swtpm.sock"
  swtpm socket --tpm2 --tpmstate "dir=$C/tpm" --ctrl "type=unixio,path=$C/swtpm.sock" \
    --log "file=$C/swtpm.log" &
  swtpm_pid=$!
  for _ in $(seq 1 50); do [ -S "$C/swtpm.sock" ] && break; sleep 0.1; done
  qemu-system-x86_64 -machine q35,smm=on "${ACCEL[@]}" -smp 2 -m 4096 -name "$name" \
    -global driver=cfi.pflash01,property=secure,value=on \
    -drive "if=pflash,format=raw,unit=0,readonly=on,file=$OVMF_CODE" \
    -drive "if=pflash,format=raw,unit=1,file=$C/efivars.fd" \
    -chardev "socket,id=chrtpm,path=$C/swtpm.sock" -tpmdev emulator,id=tpm0,chardev=chrtpm \
    -device tpm-tis,tpmdev=tpm0 \
    -device virtio-scsi-pci,id=scsihw0 \
    -drive "if=none,id=drive-scsi0,file=$C/disk.qcow2,format=qcow2,discard=unmap" \
    -device scsi-hd,drive=drive-scsi0,bus=scsihw0.0,bootindex=1 \
    -netdev "user,id=net0,hostfwd=tcp:127.0.0.1:$SSH_PORT-:22" -device "virtio-net-pci,netdev=net0,mac=$VM_MAC" \
    -display none -vga std -monitor "unix:$C/monitor.sock,server,nowait" "$@" &
  qemu_pid=$!
}

# Waits for the VM to power itself off, then stops its TPM.
wait_off() {
  local deadline=$((SECONDS + $1))
  while kill -0 "$qemu_pid" 2>/dev/null; do
    [ $SECONDS -lt $deadline ] || { echo "ERROR: the VM didn't power off within $1 s" >&2; exit 1; }
    sleep 5
  done
  wait "$qemu_pid" || true
  qemu_pid=""
  stop_vm
}

ssh_vm() {
  ssh -i "$W/id_ed25519" -p "$SSH_PORT" -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    -o LogLevel=ERROR -o ConnectTimeout=10 sysadmin@127.0.0.1 "$@"
}

wait_ssh() {
  local deadline=$((SECONDS + $1))
  while [ $SECONDS -lt $deadline ]; do
    if ssh_vm true 2>/dev/null; then return 0; fi
    kill -0 "$qemu_pid" 2>/dev/null || { echo "ERROR: the VM stopped" >&2; return 1; }
    sleep 5
  done
  echo "ERROR: no SSH within $1 s (if the screen dump shows a passphrase prompt, the TPM didn't unlock)" >&2
  return 1
}

boot_id() { ssh_vm cat /proc/sys/kernel/random/boot_id; }

# Waits for SSH; if an encrypted VM doesn't come up unattended, types the passphrase on its console to get in
# and show why, then fails.
wait_unattended() {
  wait_ssh "$1" && return 0
  echo "screendump $C/screen-stuck-$SECONDS.ppm" | python3 "$W/monitor.py" "$C/monitor.sock" || true
  $ENCRYPT || exit 1
  echo "Typing the passphrase on the console to find out why" >&2
  for _ in 1 2 3; do python3 "$W/sendkeys.py" "$C/monitor.sock"; wait_ssh 120 && break; done
  diagnose
  exit 1
}

reboot_vm() {
  local before; before="$(boot_id)"
  ssh_vm sudo systemctl reboot || true
  sleep 15
  wait_unattended "${1:-600}"
  [ "$(boot_id)" != "$before" ] || { echo "ERROR: the VM didn't reboot" >&2; exit 1; }
}

# What the installed system says about its disk, its TPM and its boots so far.
diagnose() {
  # shellcheck disable=SC2016 # expanded on the VM
  ssh_vm 'set -x; cat /etc/crypttab; sudo lsinitrd -f etc/crypttab; sudo lsinitrd | grep -E "tpm2|cryptsetup" | head -20
    sudo cryptsetup luksDump --dump-json-metadata "$(sudo blkid -t TYPE=crypto_LUKS -o device)"
    cat /var/log/usas-test-installer-pcr7.txt; sudo tpm2_pcrread sha256:7
    sudo journalctl -b -o short-monotonic --no-pager | grep -iE "tpm|cryptsetup|pcr|sbat|secure ?boot" | head -60
    dpkg -l shim-signed grub-efi-amd64-signed secureboot-db 2>/dev/null | tail -3
    sudo grep -hiE "late-commands|cryptenroll|enroll-tpm2" /var/log/installer/subiquity-server-debug.log | tail -20' || true
}

# Checks the LUKS header: two key slots (the passphrase's and the TPM's), and the TPM token's PCRs.
check_luks() {
  ssh_vm "sudo cryptsetup luksDump --dump-json-metadata $DEV" | python3 -c '
import json, sys
meta, pcrs = json.load(sys.stdin), json.loads(sys.argv[1])
tokens = [t for t in meta["tokens"].values() if t["type"] == "systemd-tpm2"]
assert len(meta["keyslots"]) == 2, meta["keyslots"].keys()
assert len(tokens) == 1 and tokens[0]["tpm2-pcrs"] == pcrs, tokens
print("LUKS2, key slots", sorted(meta["keyslots"]), "- TPM2 token on slot", tokens[0]["keyslots"], "bound to PCRs", pcrs)' "$1"
}

# The owner and permissions of the folders lvm-split gives volumes of their own.
FOLDERS="/var /var/log /var/log/audit /tmp /home"
folder_modes() {
  # shellcheck disable=SC2086 # a list of folders
  ssh_vm "for f in $FOLDERS; do sudo stat -c '%n %a %U:%G' \$f 2>/dev/null || echo \"\$f missing\"; done"
}

# Checks the lvm-split layout on the running VM against the role's volumes, sizes and mount options
# ($C/volumes.json), and the folders' permissions against the lvm install's ($W/lvm/modes.txt), if it ran.
check_split_layout() {
  ssh_vm 'sudo python3 -' >"$C/layout.json" <<'EOF'
import json, os, subprocess
def run(*args):
    return subprocess.run(args, capture_output=True, text=True).stdout
def report(*args):
    return json.loads(run(*args, "--reportformat", "json", "--units", "b", "--nosuffix"))["report"][0]
print(json.dumps({
    "mounts": json.loads(run("findmnt", "-J", "-l", "-o", "TARGET,SOURCE,FSTYPE,OPTIONS"))["filesystems"],
    "lvs": report("lvs", "-o", "lv_name,vg_name,lv_size,lv_dm_path")["lv"],
    "vgs": report("vgs", "-o", "vg_name,vg_size,vg_free")["vg"],
    "pvs": report("pvs", "-o", "pv_name,vg_name")["pv"],
    "swaps": [os.path.realpath(line.split()[0]) for line in open("/proc/swaps").read().splitlines()[1:]],
    "realpaths": {"/dev/mapper/" + n: os.path.realpath("/dev/mapper/" + n) for n in os.listdir("/dev/mapper")},
    "swap_img": os.path.exists("/swap.img"),
    "crypt": run("blkid", "-t", "TYPE=crypto_LUKS", "-o", "device").split(),
}))
EOF
  folder_modes | tee "$C/modes.txt"
  python3 - "$C/volumes.json" "$C/layout.json" "$C/modes.txt" "$W/lvm/modes.txt" "$ENCRYPT" "$DISK_GB" <<'EOF'
import json, os, re, sys
role, got = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
modes = dict(line.split(" ", 1) for line in open(sys.argv[3]).read().splitlines())
lvm_modes = (dict(line.split(" ", 1) for line in open(sys.argv[4]).read().splitlines())
             if os.path.exists(sys.argv[4]) else None)
encrypted = sys.argv[5] == "true"
GiB, MiB = 1024 ** 3, 1024 ** 2
disk = int(sys.argv[6]) * GiB
mounts = {m["target"]: m for m in got["mounts"]}
lvs = {lv["lv_name"]: lv for lv in got["lvs"] if lv["vg_name"] == "ubuntu-vg"}
errors = []
def check(ok, msg):
    if not ok:
        errors.append(msg)
sizes = role["sizes"]
check(set(lvs) == set(sizes), f"volumes {sorted(lvs)}, expected {sorted(sizes)}")
for name, size in sizes.items():
    lv, spec = lvs.get(name), role["volumes"][name]
    if lv is None:
        continue
    check(int(lv["lv_size"]) == size * GiB, f"{name}: {lv['lv_size']} bytes, expected {size} GiB")
    dm = got["realpaths"].get(lv["lv_dm_path"], lv["lv_dm_path"])
    if name == "swap":
        check(dm in got["swaps"], f"swap: {dm} isn't in use as swap ({got['swaps']})")
        continue
    m = mounts.get(spec["path"])
    check(m is not None, f"{spec['path']} isn't mounted")
    if m is None:
        continue
    check(got["realpaths"].get(m["source"], m["source"]) == dm and m["fstype"] == "ext4",
          f"{spec['path']} is {m['source']} ({m['fstype']}), expected the ext4 volume {lv['lv_dm_path']}")
    opts = set(m["options"].split(","))
    want = set(filter(None, spec["options"].split(",")))
    check(want <= opts, f"{spec['path']}: options {m['options']}, expected {spec['options']}")
    for o in {"nodev", "nosuid", "noexec"} - want:
        check(o not in opts, f"{spec['path']}: {o} isn't expected ({m['options']})")
check(got["swaps"] == [got["realpaths"].get(lvs["swap"]["lv_dm_path"])] if "swap" in lvs else not got["swaps"],
      f"swap in use: {got['swaps']}")
check(not got["swap_img"], "/swap.img exists")
for path, fstype in (("/boot", "ext4"), ("/boot/efi", "vfat")):
    m = mounts.get(path)
    check(m is not None and m["fstype"] == fstype and not m["source"].startswith("/dev/mapper/"),
          f"{path}: {m}, expected a {fstype} partition")
[vg] = [v for v in got["vgs"] if v["vg_name"] == "ubuntu-vg"]
free, total = int(vg["vg_free"]), int(vg["vg_size"])
# The volume group gets the disk but the EFI system partition and /boot (the seed's partitions of a fixed size, in
# GiB as curtin reads "1G"), less the partition table and alignment, the LUKS2 header (16 MiB) and LVM's metadata
# and extent rounding (a few MiB): at most HEADERS less.
HEADERS = 64 * MiB
fixed = [p for p in role["partitions"] if p != -1]
check(len(fixed) == 2 and all(re.fullmatch(r"[1-9][0-9]*G", str(p)) for p in fixed),
      f"the seed's partitions: {role['partitions']}, expected the EFI system partition's and /boot's sizes and -1")
expected = disk - sum(int(str(p)[:-1]) for p in fixed if re.fullmatch(r"[1-9][0-9]*G", str(p))) * GiB
check(expected - HEADERS <= total <= expected,
      f"ubuntu-vg: {total} bytes, expected the {disk // GiB} GiB disk less the boot partitions' {fixed}: "
      f"{expected - HEADERS} to {expected} bytes")
check(free == total - sum(sizes.values()) * GiB and free > 0,
      f"ubuntu-vg: {free} bytes free of {total}, expected all but the volumes' {sum(sizes.values())} GiB")
pvs = [p["pv_name"] for p in got["pvs"] if p["vg_name"] == "ubuntu-vg"]
if encrypted:
    check(len(got["crypt"]) == 1 and len(pvs) == 1 and pvs[0].startswith("/dev/mapper/"),
          f"the volume group should be on the one LUKS device {got['crypt']}, not {pvs}")
else:
    check(not got["crypt"] and len(pvs) == 1 and not pvs[0].startswith("/dev/mapper/"),
          f"the volume group should be on a partition, without LUKS, not {pvs} ({got['crypt']})")
check(modes.get("/tmp") == "1777 root:root", f"/tmp: {modes.get('/tmp')}, expected 1777 root:root")
check(modes.get("/var/log/audit") == "700 root:root", f"/var/log/audit: {modes.get('/var/log/audit')}, expected 700 root:root")
if lvm_modes is not None:
    for path in ("/var", "/var/log", "/home"):
        check(modes.get(path) == lvm_modes.get(path), f"{path}: {modes.get(path)}, the lvm install has {lvm_modes.get(path)}")
if errors:
    sys.exit("ERROR: " + "\nERROR: ".join(errors))
print(f"lvm-split: {', '.join(f'{n} {s} GiB' for n, s in sizes.items())}; {free / GiB:.2f} GiB of {total / GiB:.2f} free"
      f" in ubuntu-vg; mount options and permissions as expected")
EOF
}

step "Checking the package mirror ($UBUNTU_MIRROR)"
# A slow or failing mirror shows up here, before the install waits on it.
for path in "dists/$UBUNTU_CODENAME/InRelease" "dists/$UBUNTU_CODENAME-security/InRelease"; do
  curl -fsS -o /dev/null --max-time 60 -w "$path: HTTP %{http_code}, %{speed_download} bytes/s, %{time_total} s\n" \
    "$UBUNTU_MIRROR/$path"
done

# Installs the current case from the remastered ISO, on a fresh disk, TPM and firmware variables.
install_case() {
  local layout="$1"
  step "$CASE: rendering the role's user-data ($layout, $($ENCRYPT && echo encrypted || echo unencrypted))"
  mkdir -p "$C/tpm"
  render_seed "$layout"
  cp "$OVMF_VARS" "$C/efivars.fd"
  qemu-img create -q -f qcow2 "$C/disk.qcow2" "${DISK_GB}G"

  step "$CASE: installing from the remastered ISO under Secure Boot (the installer powers the VM off)"
  start_vm install -serial "file:$C/serial-install.log" \
    -drive "if=none,id=drive-ide2,media=cdrom,readonly=on,file=$ISO" -device ide-cd,drive=drive-ide2,bus=ide.0,bootindex=0 \
    -drive "if=none,id=drive-ide3,media=cdrom,readonly=on,file=$C/seed.iso" -device ide-cd,drive=drive-ide3,bus=ide.1
  local start=$SECONDS
  while kill -0 "$qemu_pid" 2>/dev/null; do
    if [ $((SECONDS - start)) -gt "$INSTALL_TIMEOUT" ]; then
      echo "ERROR: the install didn't finish within $INSTALL_TIMEOUT s" >&2
      exit 1
    fi
    if [ $(((SECONDS - start) % 300)) -lt 10 ]; then
      echo "screendump $C/screen-install-$((SECONDS - start)).ppm" | python3 "$W/monitor.py" "$C/monitor.sock" || true
    fi
    sleep 10
  done
  wait_off 10
  echo "$CASE: installed in $((SECONDS - start)) s"
  TIMES+=("$CASE: installed in $((SECONDS - start)) s")
}

# The encrypted install's checks, from its first boot: TPM unlocking, the first-boot tasks, the passphrase, the
# layout (lvm-split), reboots and recovery.
check_encrypted() {
  step "$CASE: first boot from the disk: the TPM unlocks it, nobody types a passphrase"
  start_vm installed -serial "file:$C/serial-boot.log"
  wait_unattended 600
  ssh_vm 'mokutil --sb-state; lsblk -o NAME,TYPE,FSTYPE,SIZE,MOUNTPOINTS'
  ssh_vm 'mokutil --sb-state' | grep -qx 'SecureBoot enabled'
  DEV="$(ssh_vm 'sudo blkid -t TYPE=crypto_LUKS -o device')"
  ssh_vm "sudo cryptsetup luksDump $DEV" | tee "$C/luksdump.txt"
  check_luks '[]'
  diagnose

  step "$CASE: the role's first-boot tasks bind the TPM slot to PCR 7"
  cat >"$W/first-boot.yml" <<EOF
- name: Run the role's first-boot tasks, as provisioning does
  hosts: all
  gather_facts: false
  vars_files: [$ROOT/roles/proxmox_vm/defaults/main.yml, $ROOT/roles/proxmox_vm/vars/main.yml]
  tasks:
    - name: First boot
      ansible.builtin.include_tasks: $ROOT/roles/proxmox_vm/tasks/first_boot.yml
EOF
  cat >"$W/first-boot-vars.json" <<EOF
{"ansible_port": $SSH_PORT, "ansible_user": "sysadmin", "ansible_ssh_private_key_file": "$W/id_ed25519",
 "ansible_ssh_common_args": "-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null", "vm_disk_encryption": true}
EOF
  ANSIBLE_CONFIG="$ROOT/ansible.cfg" ansible-playbook -i "127.0.0.1," "$W/first-boot.yml" -e "@$W/first-boot-vars.json" \
    | tee "$C/first-boot.log" | sed -n '/PLAY RECAP/,$p'
  grep -q 'failed=0' "$C/first-boot.log" || { cat "$C/first-boot.log"; exit 1; }
  check_luks '[7]'
  # shellcheck disable=SC2016 # expanded on the VM
  ssh_vm 'cat /etc/crypttab; for m in $(sudo dmsetup ls --target crypt | cut -f1); do sudo cryptsetup status "$m"; done'
  ssh_vm 'grep -E "^[^#].*tpm2-device=auto" /etc/crypttab' >/dev/null
  # The initrd's copy, which the boot reads, allows three passphrases (see the recovery step).
  ssh_vm 'sudo lsinitrd -f etc/crypttab | grep -E "^[^#].*,tries=5"' >/dev/null
  ssh_vm 'sudo lsinitrd 2>/dev/null | grep -E "etc/crypttab|libtss2-tcti-device|systemd-cryptsetup$" || true'
  ssh_vm 'sudo grep -h "Secure boot" /var/log/installer/installer-journal.txt 2>/dev/null | head -2 || true'

  step "$CASE: the passphrase is the recovery key, and after the first-boot tasks no file on the disk holds it"
  # Without --disable-external-tokens, cryptsetup unlocks with the TPM token first, and any passphrase "works".
  ssh_vm "sudo cryptsetup open --test-passphrase --disable-external-tokens --key-file=- $DEV" <"$W/passphrase"
  if printf 'not-the-passphrase' | ssh_vm "sudo cryptsetup open --test-passphrase --disable-external-tokens --key-file=- $DEV"; then
    echo "ERROR: a wrong passphrase opened the disk" >&2
    exit 1
  fi
  echo "the passphrase unlocks its key slot, and a wrong one doesn't"
  # grep exits 1 when no file matches, 0 when some do (it lists them) and 2 when it couldn't search. The root
  # shell on the VM turns that into its last line, so only a search that ran to the end, as root, and found
  # nothing says "clean"; a failed ssh, sudo or redirection here fails too.
  local scan="" scan_status=0
  scan="$(ssh_vm 'sudo sh -c "grep -rlF -f - / --exclude-dir=proc --exclude-dir=sys --exclude-dir=dev --exclude-dir=run
    case \$? in 1) echo passphrase-scan: clean ;; 0) echo passphrase-scan: found ;; *) echo passphrase-scan: error ;; esac"' \
    <"$W/passphrase" 2>"$C/passphrase-search.err")" || scan_status=$?
  if [ "$scan_status" -eq 0 ] && [ "$(printf '%s\n' "$scan" | tail -n 1)" = "passphrase-scan: clean" ]; then
    echo "no file holds the passphrase"
  else
    printf '%s\n' "$scan" >&2
    head -20 "$C/passphrase-search.err" >&2
    echo "ERROR: the disk passphrase is in the files above, or the search for it failed (ssh exit status $scan_status)" >&2
    exit 1
  fi

  check_layout

  step "$CASE: reboots unlock with the PCR 7 binding, without anyone too"
  reboot_vm 300
  reboot_vm 300
  check_luks '[7]'
  echo "rebooted twice unattended"

  step "$CASE: recovery: without the TPM key slot the passphrase unlocks at the console, also after two wrong ones; enrolling the TPM again restores unattended boots"
  # The kernel and the passphrase prompt go to the serial console too, where the test can answer it.
  ssh_vm 'sudo sed -i -E "s/^GRUB_CMDLINE_LINUX_DEFAULT=\"(.*)\"/GRUB_CMDLINE_LINUX_DEFAULT=\"\1 console=tty0 console=ttyS0,115200\"/" /etc/default/grub && sudo update-grub'
  ssh_vm "sudo systemd-cryptenroll --wipe-slot=tpm2 $DEV"
  ssh_vm sudo poweroff || true
  wait_off 300
  start_vm recovery -serial "unix:$C/serial.sock,server,nowait"
  sleep 2
  # Two wrong passphrases first: crypttab's tries=5 must leave three prompts (systemd 259 spends two of its tries
  # on the TPM and on looking for a key file).
  python3 "$W/type-passphrase.py" "$C/serial.sock" "$C/serial-recovery.log" 600 2
  # If the answer on the serial console didn't reach the prompt, type it on the screen, as for a stuck first boot.
  if ! wait_ssh 180; then
    echo "screendump $C/screen-recovery-$SECONDS.ppm" | python3 "$W/monitor.py" "$C/monitor.sock" || true
    echo "no SSH after typing on the serial console; typing on the screen"
    python3 "$W/sendkeys.py" "$C/monitor.sock"
    wait_ssh 420
  fi
  # The command docs/security.md gives (PASSWORD stands in for typing the recovery passphrase at its prompt).
  ssh_vm "sudo env PASSWORD=\"\$(cat)\" systemd-cryptenroll --wipe-slot=tpm2 --tpm2-device=auto --tpm2-pcrs=7 $DEV" <"$W/passphrase"
  reboot_vm
  ssh_vm "sudo cryptsetup luksDump $DEV" | grep -q systemd-tpm2
  echo "unattended again after enrolling the TPM again"
  ssh_vm sudo poweroff || true
  wait_off 300
}

# The lvm install's folders, for the split installs to compare with; the split installs' volumes.
check_layout() {
  if [ "$CASE" = lvm ]; then
    step "$CASE: the permissions of the folders lvm-split gives volumes of their own"
    folder_modes | tee "$C/modes.txt"
  else
    step "$CASE: each folder is its own volume, with its size, mount options and permissions; the rest is free"
    ssh_vm 'lsblk -o NAME,TYPE,FSTYPE,SIZE,MOUNTPOINTS; findmnt -t ext4,vfat -o TARGET,SOURCE,OPTIONS; swapon --show; sudo vgs'
    check_split_layout
  fi
}

for CASE in $CASES; do
  C="$W/$CASE"
  mkdir -p "$C"
  case "$CASE" in
    lvm) ENCRYPT=true; install_case lvm ;;
    lvm-split-luks) ENCRYPT=true; install_case lvm-split ;;
    lvm-split) ENCRYPT=false; install_case lvm-split ;;
    *) echo "ERROR: USAS_SB_CASES: no install called '$CASE'" >&2; exit 2 ;;
  esac
  case_start=$SECONDS
  if $ENCRYPT; then
    check_encrypted
  else
    step "$CASE: first boot from the disk"
    start_vm installed -serial "file:$C/serial-boot.log"
    wait_unattended 600
    ssh_vm 'mokutil --sb-state' | grep -qx 'SecureBoot enabled'
    check_layout
    ssh_vm sudo poweroff || true
    wait_off 300
  fi
  TIMES+=("$CASE: checked in $((SECONDS - case_start)) s")
  rm -f "$C/disk.qcow2"
done

step "Secure Boot, LUKS2 and TPM2 unlocking, and the disk layouts work with the remastered ISO"
printf '%s\n' "${TIMES[@]}"
