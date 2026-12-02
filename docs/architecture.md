# Architecture

ubuntu-server-auto-setup is a set of Ansible playbooks and roles run from one machine, the control node.
The playbooks have no server, daemon, database or agent of their own: each run reads the inventory and the
Vault, talks to Proxmox and the servers, and exits. The control node can be your own machine with a
checkout, or the project's container image, whose small web UI writes the inventory and the Vault and runs
the same playbooks ([below](#the-web-ui-and-the-container-image)). The security reasoning behind this
design is in the [assurance case](assurance-case.md); the interfaces it uses are listed in
[interfaces.md](interfaces.md).

## Components

```text
 control node (you)                      Proxmox VE nodes (one cluster)        new / existing servers
 ------------------                      ------------------                    ----------------------
 inventory/hosts.yml        SSH (root)   ISO storage                            Ubuntu LTS (or Debian, RHEL family)
 Vault (encrypted)  ───────────────────▶ ubuntu-26.04.1-live-server-amd64.iso   admin user + GitHub keys
 ansible-playbook                        ...-autoinstall.iso (remastered)        sshd drop-in, UFW or firewalld,
   │                                     seed-<host>.iso (temporary)             Fail2Ban, automatic
   │  HTTPS + API token                  VM <pve_vmid> (UEFI, q35, VirtIO)       upgrades, qemu-guest-agent
   ├────────────────────────────────────▶ Proxmox API                                 ▲
   │                                                                                  │ SSH (admin user, key)
   ├──────────────────────────────────────────────────────────────────────────────────┘
   │  HTTPS
   ├──▶ github.com/<github_user>.keys     (public SSH keys)
   └──▶ releases.ubuntu.com (from the Proxmox node: the ISO, checked against the OS catalog's checksum)
```

| Part | What it is | Where |
| --- | --- | --- |
| Inventory | Hosts, groups and variables: which Proxmox nodes, which servers, their IPs, VM IDs and sizes, and the baseline settings. | `inventory/hosts.yml` (gitignored; example in `inventory/hosts.example.yml`) |
| Vault | The admin password and the Proxmox API token, encrypted with Ansible Vault. | `inventory/group_vars/all/vault.yml` (gitignored; example in `inventory/vault.example.yml`) |
| Playbooks | `build-installer.yml`, `provision-vms.yml`, `baseline.yml`, and `site.yml` that imports all three; `updates.yml`, for servers that already run; `kubernetes.yml`, for k3s clusters on servers the baseline has prepared; `prepare-node.yml`, once. | `playbooks/` |
| `os_catalog` | The OS catalog (`vars/catalog.yml`: every supported release's images, pinned by URL and checksum) and shared defaults: the Ubuntu release, ISO names and URLs, and the ISO storage location. | `roles/os_catalog/` |
| `tools/update_os_catalog.py` | Builds and checks the OS catalog from the vendors' indexes, verifying their signatures with `gpgv` against pinned fingerprints. Run by the maintainer (`make catalog`) and weekly in CI; never during a playbook run. | `tools/` |
| `tools/update_k3s_catalog.py` | Builds and checks the k3s catalog (`roles/k3s/vars/catalog.yml`) from what k3s and kube-vip publish on GitHub and GHCR: binaries' SHA-256 and images' digests; and Helm's and Argo CD's chart's SHA-256 from their signed files (`gpgv`, keys in `tools/k3s-catalog-keys/`). Run by the maintainer (`make k3s-catalog`) and weekly in CI; never during a playbook run. | `tools/` |
| `installer_iso` | Downloads and verifies the Ubuntu ISO on a Proxmox node and remasters it for hands-off installs, and downloads and verifies the cloud images. | `roles/installer_iso/` |
| `proxmox_vm` | Creates one VM per host through the Proxmox API, from the installer ISO or a cloud image, with a per-host seed ISO, and waits for the install; then adds any extra disks. Checks every host's placement first, spread groups included. | `roles/proxmox_vm/` |
| `common` | Packages and upgrades (apt or dnf), hostname, timezone, the admin user, sudo, GitHub keys, automatic updates (unattended-upgrades or dnf-automatic, and their optional mail report), an optional msmtp mail relay, the guest agent, EPEL on the RHEL family when Fail2Ban or the relay needs it. | `roles/common/` |
| `data_disks` | The VM's extra disks (`vm_extra_disks`): each found by its serial, formatted only while blank, mounted by label with `nofail`. Its checks (`tasks/check.yml`) are the ones `proxmox_vm` runs before it adds the disks to a new VM. | `roles/data_disks/` |
| `firewall` | UFW on Ubuntu and Debian, firewalld on the RHEL family: default policies, SSH (rate-limited), extra allow rules. | `roles/firewall/` |
| `ssh_hardening` | The sshd drop-in, the optional port change (labelled for SELinux on the RHEL family) and the switch from `ssh.socket`. | `roles/ssh_hardening/` |
| `fail2ban` | The `sshd` jail (from EPEL on the RHEL family), and optional ban notifications by mail or webhook. | `roles/fail2ban/` |
| `hardening` | Optional, each part off by default: kernel and network `sysctl` settings, auditd rules, AppArmor kept on (Ubuntu and Debian). | `roles/hardening/` |
| `kubernetes_node` | Only on servers in a `k8s_<cluster>_servers` or `_agents` group: firewall rules for k3s from each other member's address (the rules worked out, and stale ones found, in a filter plugin), the kernel modules and settings, swap off, Longhorn's prerequisites, and k3s' SELinux policy on the RHEL family. It doesn't install k3s. | `roles/kubernetes_node/` |
| `k3s` | For `playbooks/kubernetes.yml` only: checks every member of a cluster (`tasks/check.yml`), installs the k3s binary from its catalog (`vars/catalog.yml`, pinned by SHA-256), its unit, `config.yaml` and, on servers, kube-vip's manifests (`tasks/install.yml`); the playbook then starts the first server (`tasks/start.yml`), joins the others one at a time after checking etcd's ports (`tasks/join.yml`) and checks the nodes (`tasks/finish.yml`). An upgrade (`--tags upgrade`) takes the cluster's lock (`tasks/upgrade_lock.yml`), upgrades one node at a time (`tasks/upgrade.yml`: drain, hand over the VIP, replace the binary, restart, uncordon) and releases it (`tasks/upgrade_unlock.yml`). With `k8s_bootstrap_argocd`, an install ends by installing Helm, Argo CD and the root Application once (`tasks/argocd.yml`). Which server starts the cluster, each node's configuration, the join checks, whether a release is a step forward, and Argo CD's values and root Application are worked out in a filter plugin. | `roles/k3s/` |
| `updates` | For `playbooks/updates.yml` only: lists and installs package updates on existing servers, reboots them when asked, checks their health and writes the report; never configures a server. One task file per OS family and step (`tasks/pending/`, `apply/`, `reboot_required/`, `auto_updates/`), with the parsing in a filter plugin. The plan play puts the servers into waves (`tasks/plan.yml`, `usas_update_plan`: group and node limits) and the update play takes its `serial` from them. With `updates_snapshot`, a Proxmox snapshot before each VM's update and the clean-up of its own old ones (`tasks/snapshot*.yml`), waiting for Proxmox's tasks with `proxmox_vm`'s `tasks/wait_task.yml`. A Kubernetes member is drained before its reboot and uncordoned after (`tasks/k8s_drain.yml`, `k8s_uncordon.yml`), through `k3s kubectl` on a server of its cluster. | `roles/updates/` |
| `Makefile` | Short commands for the playbooks (`make site`, `make provision`, ...), with `LIMIT=` and `ARGS=`. | `Makefile` |
| Web UI | Forms for the inventory and the Vault, the SSH key and host keys, and runs of the playbooks with a live log. | `webui/usas_web/` |
| Container image | ansible-core, the collections, the playbooks, roles and shared plugin code, and the web UI. | `Dockerfile`, `docker-compose.yml`, `start.ps1` |

## How a server is built

### 1. The installer ISO and cloud images (`build-installer.yml`, on the nodes the servers use, over SSH as `pve_ssh_user`)

One inventory places VMs on the nodes of one Proxmox VE cluster: each server names its node (`pve_node`, the
group's value by default), and one API endpoint answers for every node. The first play plans, without
connecting to any host:

- every server in the run needs its release's ISO in its ISO storage on its node (with no server in the run,
  every node in the run in its own `pve_iso_storage`), or, installing from a cloud image, that image in the
  same storage's Import content (`<storage>/import`), which the storage must allow;
- the API's node list must contain every server's node, and each node's ISO storages
  (`/nodes/<node>/storage?content=iso`) the storage that server uses; one error names every wrong host;
- a storage Proxmox marks `shared` (NFS, CIFS, CephFS) is one folder for the whole cluster, so the ISO is built
  there once, by the first node (by name) that uses it; a node-local storage (`local`) gets it on every node
  that uses it (`roles/proxmox_vm/filter_plugins/pve_cluster.py`, which the web UI's Run page uses too);
- the nodes chosen join the group `pve_iso_build`, each with its storages.

The second play runs on `pve_iso_build`. It first reaches every node over SSH with strict host-key checking,
and stops with one message naming each node that didn't answer, before any node builds. Then each node:

The playbooks log in to the node as root by default. With the optional node user (`prepare-node.yml`,
which runs once as root), they log in as a user with no sudo that can write only to its work directory and
the ISO and Import folders (through ACL entries), and read the ISO storage's folder from the file
`prepare-node.yml` recorded, because `pvesm` runs for root only.

1. Install `xorriso` and `gpgv` on the node (as root), or check that they are installed (as the node user).
2. Take the ISO's checksum from the OS catalog (`roles/os_catalog/vars/catalog.yml`), which pins the point
   release it names, for example `ubuntu-26.04.1-live-server-amd64.iso`. `tools/update_os_catalog.py` took
   that checksum from Ubuntu's `SHA256SUMS` after checking Ubuntu's signature on it, when the catalog was
   built; the run doesn't fetch `SHA256SUMS`.
3. Only for a point release the catalog doesn't pin (`ubuntu_point_release`): fetch `SHA256SUMS` and its
   signature `SHA256SUMS.gpg` from `releases.ubuntu.com` over HTTPS, check the signature with `gpgv` against
   the Ubuntu CD image signing key that ships with the role (`files/ubuntu-cdimage-keyring.gpg`), stop unless
   it is a good signature by the key with the pinned fingerprint (`installer_signing_fingerprint`), and pick
   the ISO's line from that verified file (stop if it isn't there).
4. For each ISO storage the node builds for: download the ISO into it, verifying that checksum (`get_url`
   with `checksum`; a copy that's already there is kept only if it has it), and then:
5. If the remastered ISO doesn't exist yet (or `installer_iso_rebuild` is set): extract `boot/grub/grub.cfg`,
   add the `autoinstall` kernel argument to the installer entries and shorten the GRUB timeout, check that
   the argument is really there, and write a new ISO with `xorriso`, replaying the original boot records
   (BIOS and UEFI). Without the `autoinstall` argument, Ubuntu's installer stops and asks before it wipes a
   disk, even when it has an autoinstall configuration.
6. For each cloud image, and each storage it goes in: download it into the storage's Import folder,
   verifying the checksum the OS catalog pins (`sha256:` or, for Debian, `sha512:`; `get_url` with
   `checksum`, a copy that's already there kept only if it has it). The node downloads it, not Proxmox:
   Proxmox's own `download-url` would need a broader API token (`Datastore.AllocateTemplate`).

### 2. The VM (`provision-vms.yml`, on `servers`, from the control node)

For each host, after checking that the required variables are set, and for all hosts at once that each
node is in the cluster and each ISO storage allows ISO images (and Import content, for a cloud image) on its
node:

1. List the cluster's VMs through the API; if `pve_vmid` exists anywhere, report it and **skip the host**.
   Every node that gets a new VM must answer over SSH with a trusted host key; one error names each that
   doesn't, before any VM is created. A release built for x86-64-v3 (Rocky Linux 10, CentOS Stream 10) also
   needs a CPU type that offers it and a node CPU with AVX2, BMI2, FMA and MOVBE (read from
   `/proc/cpuinfo`).
2. Fetch the public keys from `https://github.com/<github_user>.keys`, add `admin_extra_ssh_keys`, keep
   only lines that look like public keys, and stop if none are left.
3. Hash the admin password with SHA-512 crypt on the control node.
4. On the VM's own node, write the seed's files into a `0700` directory under
   `/var/tmp/ubuntu-server-auto-setup/` and pack them into `seed-<host>.iso` (volume label `CIDATA`, the
   cloud-init NoCloud convention), mode `0600`.
   - **Ubuntu's installer** (`vm_install_method: autoinstall`): `user-data` and `meta-data`. The `user-data`
     sets the hostname, the network configuration, the disk layout, the admin user with the password hash,
     the authorized keys, password SSH off, the packages (`qemu-guest-agent`), security updates during
     install, passwordless sudo for the admin user, and `shutdown: poweroff`.
   - **A cloud image** (`cloud_image`): `user-data`, `meta-data` and `network-config`. The `user-data`
     (cloud-init's own format) sets the hostname, the admin user with the password hash and the authorized
     keys, password SSH off, passwordless sudo in `/etc/sudoers.d/90-ansible-<user>`, `qemu-guest-agent` with
     DHCP, disables cloud-init for later boots (`/etc/cloud/cloud-init.disabled`) and powers the VM off. The
     `network-config` has the same cards and settings as the installer's, each matched by its MAC address.
5. Create the VM through the API (`community.proxmox.proxmox_kvm`): OVMF (UEFI) with an EFI disk, q35,
   VirtIO SCSI single with one disk, a VirtIO NIC on `pve_bridge` (optionally tagged), the guest agent
   enabled. With the installer: an empty disk, the installer ISO and the seed ISO as CD-ROMs, and the boot
   order disk then installer. With a cloud image: the disk imported from the image in the ISO storage's Import
   content (`import-from`), grown to `vm_disk_gb`, the seed ISO as the only CD-ROM (a SCSI one, `scsi30`: some
   cloud kernels, such as Debian 12's, have no SATA driver for q35's IDE drives), and the boot order disk.
6. Start the VM. The installer (or cloud-init, on the image's first boot) finds the seed ISO, sets the system
   up without asking, and powers the VM off. The playbook polls the VM's status until it is stopped (up to
   `vm_install_timeout`).
7. Remove the CD-ROMs, set the boot order to the disk only, delete the seed ISO and its directory on the
   node, and start the VM.
8. Wait for SSH on port 22, replace the control node's `known_hosts` entry for the IP with the new host
   key (scanned once, trust on first use), and wait until Ansible can log in as the admin user (cloud-init
   finishes creating the user and keys on first boot).

### 3. The baseline (`baseline.yml`, on `servers`, as the admin user with sudo)

1. If `ssh_port` isn't 22, probe it; connect on whichever of `ssh_port` and 22 answers, so the same inventory
   works before and after the port change.
2. Gather facts and check the server's release against the OS catalog: stop before changing anything on a
   release the catalog doesn't list, unless `baseline_allow_unsupported` is set; warn about a release past the
   end of its standard support.
3. `common`: wait for cloud-init, run the upgrade (`pkg_upgrade`), install base packages, set the hostname,
   `/etc/hosts` and timezone, create or update the admin user (the password only when the user is created),
   set passwordless sudo (or remove it), install the GitHub keys (exclusive by default, refusing to write an
   empty list), configure automatic updates, delete the installer's and cloud-init's copies of the password
   hash, and reboot or report a pending reboot.
4. `firewall`: allow (rate-limit) SSH on `ssh_port` from `firewall_ssh_sources` and add `firewall_allow` rules
   **before** enabling UFW, so the running session survives; then set the default policies and enable it. On
   the RHEL family the same settings become firewalld rich rules in the `public` zone.
5. `ssh_hardening`: refuse to continue if `ssh_allow_users` would lock out the admin user; install
   `/etc/ssh/sshd_config.d/00-hardening.conf` (validated with `sshd -t`), and for a custom port enable
   `ssh.service` and disable `ssh.socket`; on the RHEL family, label a custom port `ssh_port_t` for SELinux
   first; restart sshd; if the port changed, add a `known_hosts` entry for the new port from the host key read
   over the existing connection, reconnect on the new port, and only then remove the port 22 firewall rule.
6. `fail2ban`: write `/etc/fail2ban/jail.local` with the `sshd` jail on the systemd journal, on `ssh_port`,
   with incremental bans and `fail2ban_ignoreip`, and, when asked for, a mail (`action_mw`) and a webhook
   action (`/etc/fail2ban/action.d/usas-webhook.conf`, root-only) for every ban.
7. `hardening`: only what is turned on: the `sysctl` drop-in, applied and checked live; auditd with its rules
   loaded by `augenrules` (or left for the next reboot when they are immutable); AppArmor enabled (Ubuntu and
   Debian), with complain-mode profiles reported. Parts that are off have their files removed.

`site.yml` runs the three playbooks in that order. `make keys` runs only the `ssh_keys` tasks of the
baseline.

## The web UI and the container image

```text
 browser ──HTTP, 127.0.0.1:8080──▶ container "usas" (UID 10001)                 /data volume
 the app (React, built into        ┌──────────────────────────────────────┐      ────────────
 static/app): pages, forms,        │ uvicorn + FastAPI (usas_web)         │────▶ inventory/hosts.yml
 live log; JSON from /api/*        │   page shell, /api/*, sign-in, CSRF, │      inventory/group_vars/all/
                                   │   host check, server-side validation │
                                   │   schema: fields from roles/*/       │        vault.yml (Ansible Vault)
                                   │     defaults and vars                │      .vault-pass
                                   │   runner ──argv──▶ ansible-playbook ─┼──▶   ssh/ (key, known_hosts)
                                   │   ssh-keyscan, ssh (host key, CA)    │      pve-ca.pem, ca-bundle.pem
                                   │ /app: ansible.cfg, playbooks, roles, │      auth.json, runs/
                                   │       collections                    │
                                   └──────────────────────────────────────┘
                                     │ the same connections as the control node above:
                                     └─▶ Proxmox API (HTTPS), Proxmox node and servers (SSH), github.com
```

| Part | What it does | Where |
| --- | --- | --- |
| `schema.py` | Builds the form fields from the roles: each field's default and help text from `roles/<role>/defaults/main.yml`, its allowlist pattern or allowed values from `roles/<role>/vars/main.yml`. Fails at startup if a field names a variable or pattern no role has. | `webui/usas_web/schema.py` |
| `store.py` | Reads and writes `inventory/hosts.yml` (every typed value tagged `!unsafe`, so Ansible never templates it, except text that would load as a number, boolean or null, which is written as a plain quoted string) and the Vault-encrypted `vault.yml`, atomically, mode `0600`. | `webui/usas_web/store.py` |
| `auth.py` | The password (argon2id), the first-run setup code, in-memory sessions, CSRF tokens, throttling of failed sign-ins. | `webui/usas_web/auth.py` |
| `passkeys.py` | Passkeys (WebAuthn, through py_webauthn): the options for the browser, single-use challenges tied to the session, checking registrations and sign-ins (origin, RP ID, user verification, signature counter), `passkeys.json` and "Require a passkey". | `webui/usas_web/passkeys.py` |
| `runner.py` | Runs `ansible-playbook` with an argument list, one run at a time (a thread lock and `runs/.lock` across processes), writes the output (with the Vault's values masked) and the run's details to `runs/`; a run may bring a second inventory, `--tags` from an allowlist per playbook and extra variables from an allowlist. `callback_plugins/usas_summary.py` writes each host's result to `runs/<id>.hosts.json`. | `webui/usas_web/runner.py` |
| `usas_pve` (inventory plugin) | For the updates playbook: every VM of the cluster, merged with the static inventory by `pve_vmid`, others as `vm-<vmid>` pinned by host key alias, those to leave alone in `usas_pve_skipped`; shares the parser below. | `plugins/inventory/usas_pve.py` |
| `vms.py` | The VMs page's parsing of what Proxmox and the guest agents report. The code lives in `plugins/module_utils/usas_vms.py`, shared with the playbooks' own plugins so the page can't drift from them; `vms.py` loads it from the project. | `plugins/module_utils/usas_vms.py`, `webui/usas_web/vms.py` |
| `sshkeys.py`, `remote.py` | The UI's key pair, scanning and trusting the node's host key, VMs' host keys pinned per cluster and VM ID (`usas-<cluster>-<vmid>`, `HostKeyAlias`), the cluster CA; the Proxmox connection test, the SSH keys download (the keys a run installs, collected as the playbook collects them, for the Defaults and Run pages), and the VMs page's listing (`VmLister`). | `webui/usas_web/` |
| `keysettings.py` | Which servers set their own SSH key settings: runs `ansible-inventory --list` (each host's merged variables) and `--list --export` (the `all` group's own) on the saved inventory with the Vault password file and `--playbook-dir playbooks` (whose `group_vars/` and `host_vars/` outrank the inventory's), as a run reads it, and keeps only which key variables each host has with a value other than `all`'s, and which of `all`'s differ from the Defaults page's (`all`'s vars in `hosts.yml`), as `group_vars/all/` can make them. Reused until a file it depends on changes (the inventory folder, the playbooks' `group_vars/` and `host_vars/`, the Vault password file; links followed, and where each one leads counts; each real folder read once however many links lead to it, at most 20,000 entries); a failure, a timeout (30 seconds, after which every process it started is ended), unreadable output, more than 32 MB, or a file that can't be read means "couldn't check", never "none". | `webui/usas_web/keysettings.py` |
| `vmplan.py`, `audit.py` | The VMs page's runs of the baseline or the updates playbook: which VMs, as which inventory hosts (a server's own, or `vm-<vmid>` in `usas_vms` with none of the Vault's secrets), the run's inventory, an updates run's allowlisted choices, the warnings for the review and the plan's digest for the check-first gate (pure, fuzzed); the audit log `/data/audit.jsonl`. | `webui/usas_web/` |
| `main.py`, `templates/app.html` | The JSON API behind every page and form (the same field names and checks the forms always had), the HTML shell every page URL answers with, the guard middleware (allowed hosts, sessions, Origin checks, the CSRF header, security headers), the live log as server-sent events. | `webui/usas_web/` |
| The app | The pages in the browser: React and TypeScript, built by Vite into `static/app` (one script, one stylesheet, the fonts; names carry a hash of their contents). Design tokens in `src/styles/tokens.css`; a small router over the History API; the log viewer reads the server-sent events. It only shows what the server answers: every check is the server's. | `webui/frontend/` |

How a run works: the app posts the run form to `/api/run`; the runner checks the limit against the inventory's host and
group names and starts `ansible-playbook -i /data/inventory/hosts.yml --vault-password-file
/data/.vault-pass [--check] [--diff] [--limit=...] playbooks/<playbook>.yml` from `/app`, with
`ANSIBLE_CONFIG=/app/ansible.cfg` and, if a cluster CA was saved, `SSL_CERT_FILE` and
`REQUESTS_CA_BUNDLE` pointing at the bundle with that CA. The inventory points Ansible at the UI's key
(`ansible_ssh_private_key_file`) and its `known_hosts` (`StrictHostKeyChecking=yes`), and adds the UI's
public key to `admin_extra_ssh_keys`, so the baseline can log in to the servers it installed. The browser
follows the log through `/runs/<id>/stream`.

The image is built in three stages. The first, from `node:24-slim` (pinned by digest), runs `npm ci` on the
app's lock file and builds the app; only the built files and the licences of what they contain go on. The
other two are from `python:3.14-slim` (pinned by digest; Python 3.14 is the newest that ansible-core 2.20
supports); the runtime image carries no pip, Node or npm: the second installs the hash-pinned
`requirements-webui.txt` (wheels only) into a virtual environment and the collections from `requirements.yml`
(exact versions); the third adds `openssh-client` and `tzdata`, the security updates published since the base
image, the playbooks, roles and web UI, and runs as UID 10001 with everything it writes in `/data`. Release
builds are multi-architecture (`linux/amd64`, `linux/arm64`).

## Key properties

- **Idempotent and safe to rerun.** Existing VMs are never touched by provisioning; the ISO is downloaded
  and built once; a second baseline run reports no changes.
- **Ordered to avoid lockouts.** The firewall opens the SSH port before it is enabled; the new SSH port is
  opened and verified before port 22 is closed; the key sync refuses to empty `authorized_keys`; the sshd
  drop-in is validated before it is installed.
- **Secrets stay on the control node and in Vault.** The password reaches the node only as a hash, in
  files readable by root only, deleted at the end of provisioning. Tasks that handle the token or the hash
  are hidden from the output (`pve_hide_secrets`, `no_log`).
- **No inbound network exposure during install.** The installer reads its configuration from a local
  CD-ROM image, not from a network datasource.
- **Works on servers it didn't install.** The baseline only assumes Ubuntu 22.04, 24.04 or 26.04, Debian 12 or
  13, CentOS Stream, Rocky Linux or AlmaLinux 9 or 10, and an account that can `sudo`. It goes by the server's
  facts (distribution and release), not by `vm_os`: each role loads its settings for the OS family, then the
  distribution, then the release (`vars/Debian.yml`, `vars/Ubuntu.yml`, ...), each overriding the one before.

## Technology

| Choice | Why |
| --- | --- |
| Ansible (ansible-core 2.20) | Agentless over SSH, idempotent modules, and Ansible Vault for the few secrets. No controller to run. |
| Ubuntu autoinstall (Subiquity) with a NoCloud seed ISO | Ubuntu's own unattended installer; a local seed needs no web server and exposes nothing on the network. |
| Remastering with `xorriso` | Adds one kernel argument while keeping Ubuntu's signed boot chain and boot records; no custom kernel or initrd. |
| `community.proxmox` and the Proxmox API with a token | A token with a narrow role instead of root credentials for VM management; the `uri` module covers what the collection doesn't (start, status, detach). |
| UFW or firewalld, Fail2Ban, OpenSSH drop-ins, unattended-upgrades or dnf-automatic | The tools each distribution ships and documents (Fail2Ban from EPEL on the RHEL family), so the result is ordinary, inspectable configuration of that distribution. |
| GitHub `.keys` endpoint | One place to manage the keys for every server; removing a key there removes it everywhere at the next sync. |
| FastAPI with a JSON API, and a React app built by Vite | The server stays small and Python, with every check in one place (`schema.py`, the same patterns as the roles); the app gives a modern interface (live log, inline errors, dark and light themes) as plain static files, so the Content Security Policy stays `'self'` only. The build runs only in a stage of the image; its npm packages are locked with integrity hashes and checked like the Python ones ([dependencies.md](dependencies.md)). |
| One container image with Docker volumes | Runs the same on Windows (Docker Desktop with WSL 2), Linux and macOS; Ansible doesn't run natively on Windows. |
