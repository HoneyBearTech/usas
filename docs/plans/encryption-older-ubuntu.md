# Plan: refuse disk encryption on Ubuntu 22.04 and 24.04

## What Sean asked for

"Start the encryption check": find out whether disk encryption works on Ubuntu 22.04 and 24.04. After the
findings below, he chose to refuse encryption on those releases, clearly and before any VM is created.

## What we found

- **Encryption can't work on 22.04 or 24.04 today, and nothing stops you trying.** The role checks Secure Boot,
  the installer and the layout for `vm_disk_encryption`, but not the Ubuntu release
  (`roles/proxmox_vm/tasks/main.yml`, "Check the disk encryption settings"). The web UI doesn't either.
- **The install step that sets up the TPM unlock needs dracut**, which builds the startup image with the pieces
  that read the key from the TPM (`roles/proxmox_vm/templates/user-data.j2`, the `enroll-tpm2.sh` late-command).
  Ubuntu 26.04 ships dracut and its TPM pieces; the 22.04 and 24.04 server installers don't (their ISO
  manifests list only initramfs-tools, the older startup-image builder). The script stops at the first error, so the install fails partway.
- **The unlock tools are too old there as well.** On 22.04, systemd-cryptenroll (systemd 249) has no
  `--unlock-key-file`, which the install step uses. On 24.04 (systemd 255) it has no `--unlock-tpm2-device`, which
  the first-boot step that binds the key to Secure Boot uses (`roles/proxmox_vm/tasks/first_boot.yml`). Their
  startup tools (initramfs-tools) can't unlock a disk with a key from the TPM at all.
- **Only 26.04 has ever been tested with encryption** (the installer test on GitHub and the release checklist's
  encrypted case). So no encrypted VM on 22.04 or 24.04 can exist, and refusing them breaks nothing that works.

## What we'll change

1. **Refuse it in the provisioning role.** A new check in `roles/proxmox_vm/tasks/main.yml`, right after the
   existing "Check the disk encryption settings" (which already refuses cloud images and custom image URLs), refuses
   `vm_disk_encryption` when the server's Ubuntu release is older than 26.04. The release comes from the OS
   catalog entry the server uses (`os_catalog_selected`: its `family` and `version`), not a fixed list, so a newer
   release such as 28.04 passes without an edit; an entry that isn't Ubuntu or has no version is refused, never
   taken as new enough. The lowest release that works is a new value in `roles/proxmox_vm/vars/main.yml`, which
   the web UI and the tests read too. The message names the server and its release, and says encryption needs
   Ubuntu 26.04 or newer. Like the other checks, it runs before anything is created. The help text for
   `vm_disk_encryption` in `roles/proxmox_vm/defaults/main.yml` (also shown on the web UI's Defaults page) says
   so.
   *Checked by:* new refusal cases in the integration test (`tests/run.sh`) for 22.04 and 24.04, with both the
   `lvm` and `lvm-split` layouts, and one set through the older `ubuntu_release` setting, each confirming that no
   VM was created; the existing encrypted 26.04 VMs still provision; the fuzz target (which loads the encryption
   check by its task name) refuses encrypted inputs on older releases and still renders them on 26.04;
   `make lint`, `make syntax`, `make test` (the installer part), `make fuzz`.
2. **Refuse it in the web UI**, the way it already refuses encryption with a cloud image (`os_problems` in
   `webui/usas_web/main.py`). Each server is checked with the OS it really gets (its own on the Servers page, or
   the Default OS), on both the Servers and Defaults pages, and only when it's built with the Ubuntu installer (a
   cloud image is already refused for another reason). The Defaults page also refuses encryption together with a
   Default OS older than 26.04 even before any server is listed, since every server that doesn't pick its own OS
   gets it. The message says encryption needs Ubuntu 26.04 or newer. The web UI reads the lowest release from the
   role, and the catalog entries' versions from the catalog, as it already does for other catalog facts. No new
   way of working out a server's settings: the role's check stays the one that decides.
   *Checked by:* web UI tests for the refusal on both pages, before and after servers are listed, and for 26.04
   still allowed; the role-value test that requires every role value to be used or listed; regenerated page
   fixtures (the help text changes); `make webui-test`, `make webui-browser`.
3. **Docs.** `README.md` and `docs/interfaces.md` (`vm_disk_encryption`), `docs/security.md` (Secure Boot and
   disk encryption: which releases, and why), `docs/installing.md` (turning encryption on), `docs/web-ui.md`,
   `docs/testing.md` (the new refusal cases and fuzz property), the release checklist (the encrypted case stays on
   26.04; a web UI and a playbook refusal step for 24.04), and a CHANGELOG entry under Fixed saying encryption on
   22.04 and 24.04 is now refused before a VM is created, because it could never work there.
   *Checked by:* review; `make lint`.
4. **Job notes** (the CEO): `docs/pass-map.md`, `docs/decisions-log.md`, `docs/roadmap.md` (the roadmap item
   marked done, and a new open item: encryption with TPM unlock on 24.04, with clevis or dracut, as its own job if
   wanted).

The installer's seed for 26.04 doesn't change, so no new real install is needed; the installer test on GitHub
keeps covering 26.04.

## Who's on it

Engineer; QA; Security Officer; Auditor; a second security review (the change is about disk encryption); a
plain-English read of the final report.

## Risks

- Someone with `vm_disk_encryption` and an older `ubuntu_release` or `vm_os` now gets a refusal instead of a
  failed install. That is the point; the message says what to change.
- If the release can't be read from the catalog (an unknown `vm_os`), the existing catalog check already refuses
  it; the new check must not let that through as "new enough".

## Out of scope

- Making encryption work on 24.04 or 22.04 (clevis or dracut, and a first-boot step for older systemd): a
  possible later job.
- Encryption on cloud images (already refused), other layouts, existing VMs, anything under `.github/`.
