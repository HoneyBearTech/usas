# Plan: a split LVM disk layout, with free space left for later

**What Sean asked for:** "start the disk layouts job", choosing "1 and 2" for the roadmap's "more disk layouts":
(1) separate partitions for `/var`, `/var/log`, `/var/log/audit`, `/tmp` and `/home` on LVM, with sizes you can
change, for VMs built with Ubuntu's installer ISO; (2) choose the root size and leave the rest of the disk free in
LVM for later.

## What we found

- Today `autoinstall_storage_layout` offers Ubuntu installer's three ready-made layouts: `lvm` (the default),
  `direct` and `zfs`. The `lvm` layout gives the whole disk to one root volume (`sizing-policy: all`); the
  installer has no setting for a root size, so the only lever would be its `scaled` policy (root gets half of a
  20-200 GB disk), which isn't a size you choose.
- Anything beyond the ready-made layouts needs the installer's full storage description (`storage: config:`, a list
  of the disk, its partitions, the LVM volume group, each volume, its file system and where it's mounted). Disk
  encryption is then written as its own step in that list instead of the ready-made layout's `password`.
- Disk encryption (`vm_disk_encryption`) works only with `lvm` today. Its first-boot steps find the one LUKS
  partition by itself and don't care how the volume group is split, so they should work unchanged with a split
  layout - the real install test has to show it.
- Only one test runs the real Ubuntu installer: the weekly "Installer ISO" job (and on pull requests that change
  the templates), which installs Ubuntu 26.04 with the encrypted `lvm` layout in about 17 minutes of its 90-minute
  limit. It doesn't look at partitions or mounts. Ubuntu 22.04 and 24.04 are never installed by a test.
- Nothing in the project sets mount options for `/tmp` today. auditd is installed only by the optional hardening
  role (`hardening_auditd_enabled`). The data-disk role refuses to mount an extra disk over the system's folders,
  but its list doesn't have `/var/log/audit`.
- The roadmap says the project won't claim CIS or STIG conformance; this is a "CIS-style" layout, documented as
  such.

## What we'll change

1. **A new layout, `lvm-split`** (Ubuntu installer only; cloud images keep the vendor's layout). The installer
   builds:
   - the EFI system partition and an unencrypted `/boot`, as the `lvm` layout does (needed for Secure Boot and,
     with encryption, to boot);
   - one LVM volume group on the rest of the disk, on LUKS2 when `vm_disk_encryption` is on;
   - a volume for `/` and, by default, separate volumes for `/var`, `/var/log`, `/var/log/audit`, `/tmp` and
     `/home`, plus a swap volume, with the sizes in a new setting, `autoinstall_lvm_volumes` (whole GB; for
     example `{root: 10, var: 6, var_log: 3, var_log_audit: 1, tmp: 2, home: 2, swap: 2}`). `root` is required;
     every size is a whole number of at least 1 GB (root at least a few GB, enough for Ubuntu Server). Leaving a
     folder out keeps it on `/`, and leaving `swap` out means no swap, so `{root: 20}` alone is "a root of 20 GB,
     no separate folders, the rest free" - Sean's option 2.
   - **Swap:** with a hand-written layout the installer no longer makes its usual swap file on `/`, so swap gets its
     own volume instead (2 GB by default; Kubernetes nodes still turn swap off, as today).
   - **Whatever the volumes don't use stays free in the volume group**, to grow any of them later
     (`lvextend --resizefs`; documented).
   - Mount options, which limit what a full or tampered folder can be used for: `nodev` (no device files),
     `nosuid` (programs there can't gain root's rights) and `noexec` (programs there can't be run at all). `/tmp`,
     `/var/log` and `/var/log/audit` get all three; `/var` and `/home` get `nodev,nosuid`. `noexec` on `/tmp` can be
     turned off with a new setting (`autoinstall_tmp_noexec`, default on) for software that runs programs from
     `/tmp`.
   - Each new folder keeps the owner and permissions Ubuntu gives it without a separate volume (for example,
     everyone can create files in `/tmp` but only delete their own; only root can read `/var/log/audit`), not the
     defaults of a freshly made file system.
   - The boot partitions take about 3 GB. The defaults (26 GB of volumes) fit the default 32 GB disk with a few GB
     left free. Before anything is created, provisioning refuses sizes that don't fit `vm_disk_gb`, a missing
     `root`, unknown folder names and sizes that aren't whole numbers of at least 1 GB, with a message that gives
     the sum. The layout name itself is now checked too (`lvm`, `lvm-split`, `direct` or `zfs`), not only with
     encryption.
   - Swap behaves as with the `lvm` layout.
   - `lvm`, `direct` and `zfs` produce exactly what they produce today, so existing inventories don't change. Like
     encryption, the layout applies to new VMs only; nothing touches an existing VM's disk.
   - Encryption is allowed with `lvm` or `lvm-split` (the role's check and the web UI's). The disk passphrase must
     not be left anywhere on the installed system (the installer's saved configuration is already removed; any new
     copy the full storage description leaves is removed too, and the real install test checks for it).
   - The data-disk role also refuses `/var/log/audit` as an extra disk's mount point.
   - Wherever the passphrase-free installer settings are removed today (the provisioning role and the baseline's
     `common` role), any new copy is removed too.
   - Checked by: the generated installer settings for new test servers with `lvm-split` (encrypted and not, default
     and custom sizes, a root-only case) and the refusals, in `tests/run.sh` and a verify file; `srv-01` and
     `srv-luks` still render exactly as before; the fuzz target `tests/fuzz/fuzz_user_data.py` models the new
     layout and checks that no inventory value changes its structure.
2. **A real install of the new layout.** `tests/secure-boot-install.sh` (the "Installer ISO" job, Ubuntu 26.04)
   installs twice more after today's encrypted `lvm` install, each on a fresh disk, TPM and firmware settings:
   `lvm-split` with encryption and without. After each first boot it checks that each folder is its own volume
   with the right size, mount options and permissions, swap is on, and the expected space is free in the volume
   group; the encrypted one also that the TPM unlocks the disk at boot, the recovery passphrase still works, and
   the passphrase is nowhere on the disk (the unencrypted one skips the reboot and recovery steps). The job's
   workflow file doesn't change; it already runs on template changes. Today's whole job takes about 17 minutes
   of its 90-minute limit; two more installs should fit, but the margin is watched and the test prints each
   install's time.
   - Checked by: that job on the pushed branch. It can't run on this machine (no hardware virtualisation); the
     Engineer tries one install under software emulation if time allows, preferably on Ubuntu 24.04, which CI
     doesn't install. ("Software emulation" means without the hardware speed-up, so it runs very slowly.)
3. **Web UI.** The Defaults page's Installation section offers `lvm-split` (the layout choices now come from the
   role, not a copy), a field for the volume sizes, typed like `root 10, var 6, var_log 3, var_log_audit 1, tmp 2,
   home 2, swap 2`, and the `/tmp` noexec switch, taking their defaults and patterns from the role. Sizes that
   don't fit a server's disk are refused when saving Defaults and when saving Servers (a server's disk size is set
   there), for servers built with the installer; the encryption check accepts `lvm-split`. Hand-edited inventory
   values are read without breaking the page.
   - Checked by: new and updated web UI tests (the sizes field, the refusals on both pages, encryption with
     `lvm-split`), the regenerated test fixtures, `make webui-test` and `make webui-browser`, and the smoke test if
     the image changes.
4. **Docs.** `README.md`, `docs/interfaces.md` (the new layout, its settings and how to grow a volume), `docs/security.md` (what
   the split and mount options protect against and what they don't; "CIS-style", no conformance claim; encryption
   with the new layout), `docs/testing.md`, `docs/web-ui.md`, `inventory/hosts.example.yml`, the role's defaults
   comments, `docs/release-checklist.md` (a new `lvm-split` case on real Proxmox, on Ubuntu 24.04), and
   `CHANGELOG.md` (Added).
5. **Job notes** (kept by the team lead): `docs/pass-map.md`, `docs/decisions-log.md`, `docs/roadmap.md`.

The usual checks run as well: `make lint`, `make syntax`, `make test`, `make fuzz`, the web UI tests, and
`shellcheck` on the changed test scripts.

## Who's on it

Engineer; QA; Security Officer; code audit; second security review; plain-English check of the final report.

## Risks

- **A hand-written layout instead of the installer's ready-made one.** The installer's own `lvm` layout is well
  tested; ours is only as good as our test. The real install test covers Ubuntu 26.04 in CI; 22.04 and 24.04 rely
  on the installer's storage format being the same across releases, plus the release checklist's real-Proxmox case
  on 24.04.
- **`noexec` on `/tmp` can break software** that unpacks and runs programs there. Default on, as hardening guides
  ask, with a switch to turn it off; the docs say so.
- **Small volumes fill up.** A separate `/var` holds container images and databases (Docker, k3s), and `/var/log`
  holds logs. The defaults are modest and the docs say how to grow a volume from the free space; anyone running
  k3s or Docker should size `/var` up.
- **The disk passphrase in the storage description.** It has to be written out in the installer's settings (as
  today, in the seed ISO that's removed after install). The test checks it isn't left on the installed disk.

## Out of scope

Cloud-image VMs (their layout is the vendor's), `direct` and `zfs`, `/var/tmp` and other folders not asked for,
changing existing VMs, a default other than `lvm`, anything under `.github/`.
