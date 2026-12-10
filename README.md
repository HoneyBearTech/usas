<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/usas-banner-dark.svg">
    <img alt="USAS, Unattended Server Auto-Setup: a shield with two server units, and the name" src="docs/images/usas-banner-light.svg" width="520">
  </picture>
</h1>

[![CI](https://github.com/HoneyBearTech/usas/actions/workflows/checks.yml/badge.svg)](https://github.com/HoneyBearTech/usas/actions/workflows/checks.yml)
[![CodeQL](https://github.com/HoneyBearTech/usas/actions/workflows/codeql.yml/badge.svg)](https://github.com/HoneyBearTech/usas/actions/workflows/codeql.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/HoneyBearTech/usas/badge)](https://scorecard.dev/viewer/?uri=github.com/HoneyBearTech/usas)
[![OpenSSF Best Practices](https://www.bestpractices.dev/projects/15740/badge)](https://www.bestpractices.dev/projects/15740)
[![OpenSSF Baseline](https://www.bestpractices.dev/projects/15740/baseline)](https://www.bestpractices.dev/projects/15740)
[![Fuzzing](https://github.com/HoneyBearTech/usas/actions/workflows/fuzz.yml/badge.svg)](https://github.com/HoneyBearTech/usas/actions/workflows/fuzz.yml)
[![Installer ISO](https://github.com/HoneyBearTech/usas/actions/workflows/installer-iso.yml/badge.svg)](https://github.com/HoneyBearTech/usas/actions/workflows/installer-iso.yml)
[![Cloud images](https://github.com/HoneyBearTech/usas/actions/workflows/cloud-images.yml/badge.svg)](https://github.com/HoneyBearTech/usas/actions/workflows/cloud-images.yml)
[![Release](https://img.shields.io/github/v/release/HoneyBearTech/usas?sort=semver)](https://github.com/HoneyBearTech/usas/releases/latest)
[![Docker Hub](https://img.shields.io/docker/v/honeybeartech/ubuntu-server-auto-setup?sort=semver&logo=docker&logoColor=white&label=Docker%20Hub)](https://hub.docker.com/r/honeybeartech/ubuntu-server-auto-setup)
[![Image size](https://img.shields.io/docker/image-size/honeybeartech/ubuntu-server-auto-setup?sort=semver&logo=docker&logoColor=white&label=image%20size)](https://hub.docker.com/r/honeybeartech/ubuntu-server-auto-setup/tags)
[![Docker pulls](https://img.shields.io/docker/pulls/honeybeartech/ubuntu-server-auto-setup?logo=docker&logoColor=white)](https://hub.docker.com/r/honeybeartech/ubuntu-server-auto-setup)
[![GHCR mirror](https://img.shields.io/badge/mirror-ghcr.io-2496ED?logo=github&logoColor=white)](https://github.com/HoneyBearTech/usas/pkgs/container/ubuntu-server-auto-setup)
[![Platforms](https://img.shields.io/badge/runs_on-Windows_%7C_Linux_%7C_macOS-2496ED?logo=docker&logoColor=white)](docs/web-ui.md)
[![License: MIT](https://img.shields.io/github/license/HoneyBearTech/usas)](LICENSE)
[![Ubuntu 22.04 | 24.04 | 26.04 LTS](https://img.shields.io/badge/Ubuntu-22.04_%7C_24.04_%7C_26.04_LTS-E95420?logo=ubuntu&logoColor=white)](#supported-versions)
[![Debian 12 | 13](https://img.shields.io/badge/Debian-12_%7C_13-A81D33?logo=debian&logoColor=white)](#supported-versions)
[![CentOS Stream, Rocky Linux, AlmaLinux 9 | 10](https://img.shields.io/badge/CentOS_Stream_%7C_Rocky_%7C_Alma-9_%7C_10-10B981?logo=rockylinux&logoColor=white)](#supported-versions)
[![Proxmox VE](https://img.shields.io/badge/Proxmox_VE-API-E57000?logo=proxmox&logoColor=white)](https://pve.proxmox.com/pve-docs/api-viewer/)
[![ansible-core 2.20](https://img.shields.io/badge/ansible--core-2.20.7%2B-1A1918?logo=ansible&logoColor=white)](https://docs.ansible.com/)

**Linux servers on Proxmox VE, installed hands-off and hardened: from Ansible, or from a web UI in one
container.**

USAS (Unattended Server Auto-Setup; the container image keeps its first name, ubuntu-server-auto-setup) is a set of
Ansible playbooks that install Ubuntu 22.04, 24.04 and 26.04 LTS, Debian 12 and 13, and CentOS Stream, Rocky
Linux and AlmaLinux 9 and 10 on fresh Proxmox VE VMs with no hands on the keyboard, load your GitHub SSH keys,
and apply a hardened baseline: UFW or firewalld, Fail2Ban, SSH hardening and automatic security updates. Every
release installs from its vendor's cloud image, and Ubuntu also from its installer ISO; the baseline also runs
on servers this project didn't install. Afterwards the updates playbook keeps the servers updated, a wave at a
time, with health checks and a report, by hand or on a schedule, and servers you put in a Kubernetes group become
a k3s cluster that USAS builds, upgrades and keeps patched one node at a time. Run the playbooks from a
checkout with `make`, or from the container image, whose web UI lays out every option and runs them for you,
on Windows, Linux or macOS.

> [!WARNING]
> **Provisioning creates VMs, and the installer wipes the target VM's disk.** `make provision` only
> touches VM IDs (`pve_vmid`) that don't exist yet, but a wrong ID or storage in your inventory still means
> a new VM and a freshly erased disk.
>
> **The baseline changes SSH and firewall settings, and can lock you out** if your inventory variables are
> wrong (the SSH port, the admin user, the GitHub user whose keys are installed, the firewall rules).
>
> Run against one host first with `LIMIT=<host>` (in the web UI: Limit), keep a console (the Proxmox web
> console) open, and try `ARGS="--check --diff"` (check mode) before a real run.

## Documentation

- [Quick start](docs/quick-start.md), [installing](docs/installing.md) (including the Proxmox API token
  and its privileges), [upgrading and backups](docs/upgrading.md) and
  [verifying releases](docs/verifying-releases.md). The [documentation index](docs/README.md) lists
  everything.
- [The web UI and the container image](docs/web-ui.md): starting it on Windows, Linux or macOS, what it
  stores, and how it is secured; its [accessibility](docs/accessibility.md).
- [Architecture](docs/architecture.md): the playbooks and roles, and how a VM goes from nothing to a
  hardened server.
- [Keeping servers updated](docs/updates.md): report and install package updates on every server,
  including ones this project didn't install, with opt-in reboots and health checks.
- [Kubernetes clusters](docs/kubernetes.md): k3s on the VMs, from an empty inventory to a running cluster,
  then upgrades, drain-aware updates, an optional handoff to Argo CD, and troubleshooting.
- [Security requirements](docs/security.md): what this project does and doesn't protect against, and the
  [assurance case](docs/assurance-case.md) behind it.
- [External interfaces](docs/interfaces.md): the inventory variables, the commands, and every system
  the playbooks talk to; [dependencies and vulnerability management](docs/dependencies.md).
- [Testing](docs/testing.md): the integration tests that run every playbook on every pull request, and how
  to run them yourself.
- [Roadmap](docs/roadmap.md): where the project is going, and what it won't do.
- [Support](SUPPORT.md): which versions get fixes, and for how long. [Changelog](CHANGELOG.md).
- [Contributing](CONTRIBUTING.md), [Code of Conduct](CODE_OF_CONDUCT.md), [Governance](GOVERNANCE.md) and
  [reporting a vulnerability](SECURITY.md).

## What it does

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/usas-flow-dark.svg">
  <img alt="Four steps: 1, the OS image, the vendor's cloud image or Ubuntu's installer ISO, checked on the node; 2, a Proxmox VM created through the API with a per-host seed ISO; 3, an unattended install with no keyboard, using cloud-init or autoinstall and your GitHub keys; 4, a hardened server with SSH, a firewall, Fail2Ban and automatic updates" src="docs/images/usas-flow-light.svg">
</picture>

Three playbooks, run from your own machine (the "control node") or from the container image, plus
`playbooks/site.yml` that runs all three in order:

1. **`playbooks/build-installer.yml`** runs on the Proxmox nodes your servers use (inventory group
   `proxmox_nodes`) over SSH as root, or as a user of its own without root's privileges (optional, set up once
   by `playbooks/prepare-node.yml`): once for a storage the cluster shares, on each node for a node-local one.
   It downloads the official `ubuntu-26.04.1-live-server-amd64.iso`, checks it against the checksum the
   project's OS catalog pins (taken from Ubuntu's `SHA256SUMS` after verifying Ubuntu's GPG signature on that
   file, when the catalog was built), and uses `xorriso` to build a copy whose GRUB menu adds the
   `autoinstall` kernel argument and a short timeout (without that argument the Ubuntu installer stops and
   asks before wiping disks). Both ISOs go into the node's ISO storage (`pve_iso_storage`, default `local`;
   the playbook asks Proxmox for its folder, so shared storage such as NFS works too).
2. **`playbooks/provision-vms.yml`** handles every host in the group `servers` whose VM (by
   `pve_vmid`) doesn't exist yet. It fetches your public keys from `https://github.com/<github_user>.keys`,
   renders the installer's answers (hostname, static IP, the admin user with a SHA-512 hashed password from
   Ansible Vault, your SSH keys, password SSH off, `qemu-guest-agent`), builds a small per-host seed ISO
   on the node, creates the VM through the Proxmox API (UEFI, q35, VirtIO SCSI) with both ISOs attached,
   and starts it. When the installer has finished and powered the VM off, it detaches both ISOs, deletes
   the seed ISO (it holds the password hash), starts the VM and waits for SSH. VMs that already exist are
   skipped, so reruns are safe.
3. **`playbooks/baseline.yml`** runs on the servers. It works on any existing Ubuntu 22.04, 24.04 or 26.04,
   Debian 12 or 13, CentOS Stream 9 or 10, Rocky Linux 9 or 10 or AlmaLinux 9 or 10 server, not only ones this
   project installed (UFW on Ubuntu and Debian, firewalld and SELinux on the RHEL family):
   - a package upgrade (`apt` or `dnf`, `pkg_upgrade`), hostname, timezone and, optionally, your own NTP
     servers;
   - the admin user, with its `authorized_keys` kept exactly in sync with your GitHub keys;
   - an SSH hardening drop-in: no root login, no passwords, and optionally a different port (which also
     switches off Ubuntu's socket-activated `ssh.socket` so the new port takes effect);
   - UFW or firewalld: deny incoming, rate-limited SSH, and any extra allow rules you list (IPv4 or IPv6
     sources);
   - Fail2Ban: an `sshd` jail on the systemd journal, banning through nftables, with longer bans for
     repeat offenders and an `ignoreip` list for your own networks;
   - automatic security updates (unattended-upgrades, or dnf-automatic on the RHEL family), and
     `qemu-guest-agent`;
   - the VM's extra data disks (`vm_extra_disks`), formatted while still blank and mounted by label;
   - optional, each off until you turn it on: kernel and network `sysctl` hardening, auditd rules,
     an AppArmor check, and notifications (unattended-upgrades reports and Fail2Ban bans by mail through an
     msmtp relay, or bans to an ntfy, Gotify, Slack or Discord webhook). See
     [docs/security.md](docs/security.md#optional-hardening-and-notifications).

Afterwards, **`playbooks/updates.yml`** keeps the servers updated, the ones this project installed and any
others you add to the group `other_servers`, on every release the baseline supports (Ubuntu, Debian and
the RHEL family). It never
configures a server: `make updates-check` reports what each would install (security, held and phased
packages included) and what its automatic updates already do. `make updates` installs the updates, a wave
of servers at a time, never two of an update group together. It reboots only with `updates_reboot: if_required`, inside a window you choose, and
holds the reboot on an encrypted VM after a Secure Boot update. It then checks each server's health and
starts no more servers after a failure. Every run writes a JSON report. See [docs/updates.md](docs/updates.md).

Servers in a `k8s_<cluster>_servers` or `k8s_<cluster>_agents` group are a Kubernetes cluster, and nothing
changes for the others. The baseline prepares them (k3s' ports open between the members only, kernel settings,
swap off), and **`playbooks/kubernetes.yml`** installs [k3s](https://k3s.io/) on them from a binary pinned by
its checksum: the servers one at a time, each first checking etcd's ports with those already in, the API on an
address [kube-vip](https://kube-vip.io/) moves between them, and addresses for LoadBalancer services. Its join
tokens come from the Vault, and the admin kubeconfig never leaves the servers. `make kubernetes-upgrade` moves
a cluster to a new k3s release one node at a time, each drained first; the updates playbook drains a member
before it reboots it and never reboots two of a cluster's servers at once. An optional last step hands the
cluster over to Argo CD and a Git repository of your own. See [docs/kubernetes.md](docs/kubernetes.md).

## What it won't do

- Touch an existing VM's disks: provisioning only creates VMs that don't exist yet.
- Manage your applications: it builds and hardens the servers and keeps them updated; what runs on them is yours.
- Run or deploy workloads on a Kubernetes cluster, or hold manifests, Helm values or GitOps state: that's a
  GitOps repository's job (Argo CD's, if you hand the cluster over to it), or yours.
- Install Kubernetes distributions other than k3s.
- Expose the Kubernetes API, Argo CD or anything else to the internet.
- Configure Proxmox HA rules: it checks that a cluster's servers are on different nodes, and leaves the HA
  rules to you (the API token has no privilege for them).

The full list, with the reasons, is in the [roadmap](docs/roadmap.md#what-ubuntu-server-auto-setup-will-not-do).

## Getting started

### With Docker: the web UI (Windows, Linux, macOS)

You need [Docker](https://docs.docker.com/get-started/get-docker/) (on Windows, Docker Desktop with the WSL 2
backend), a Proxmox API token with the privileges in
[docs/installing.md](docs/installing.md#2-create-the-proxmox-api-token), root SSH access to the Proxmox
node (the UI makes a key you add there; a [user without root's
privileges](docs/installing.md#6-optional-a-node-user-other-than-root) works too), and free static IP
addresses.

On Windows, download [`start.ps1`](start.ps1) and run it in PowerShell; it starts the container, shows the
setup code for the first sign-in and opens the browser:

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

Anywhere else (or on Windows without the script):

```sh
docker run -d --name usas --restart unless-stopped -p 127.0.0.1:8080:8080 -v usas-data:/data \
  honeybeartech/ubuntu-server-auto-setup
docker logs usas    # the setup code for the first sign-in
```

Then open <http://localhost:8080>, set a password, and work through the pages: Proxmox, SSH key, defaults,
servers, hardening, run. Your settings, the Vault and the SSH key live in the `usas-data` volume.
[`docker-compose.yml`](docker-compose.yml) does the same with extra hardening (a read-only root file
system, no capabilities). The same image is mirrored at `ghcr.io/honeybeartech/ubuntu-server-auto-setup`;
tags are `X.Y.Z`, `X.Y` and `latest`, for `linux/amd64` and `linux/arm64`, signed with cosign
([verifying releases](docs/verifying-releases.md)). `start.ps1 -Update` pulls a newer image, `-Verify`
checks its signature first, `-Stop` stops it and `-Port 8081` uses another port.
**The UI holds your Proxmox API token and a root SSH key: keep it on `127.0.0.1`** and read
[exposing it](docs/web-ui.md#exposing-it-beyond-localhost) before you publish it anywhere else.
[docs/web-ui.md](docs/web-ui.md) explains every step, where the data lives and how to back it up.

### The web UI

It opens in a dark theme; light, or your system's choice, is one click away and remembered for your
browser. It works down to a phone's width.

| | Dark (the default) | Light |
| --- | --- | --- |
| **Overview**: the steps, what is done, the recent runs | <img alt="The overview in the dark theme: five set-up steps as cards marked done or to do, and the recent runs with their status" src="docs/images/webui-overview-dark.png" width="400"> | <img alt="The overview in the light theme" src="docs/images/webui-overview-light.png" width="400"> |
| **Proxmox**: the node is picked from the cluster's nodes after a connection test | <img alt="The Proxmox page in the dark theme: the node name is a dropdown of the cluster's nodes with their status, beside the last connection test" src="docs/images/webui-proxmox-dark.png" width="400"> | <img alt="The Proxmox page in the light theme, with the node dropdown" src="docs/images/webui-proxmox-light.png" width="400"> |
| **A live run**: Ansible's output as it happens, coloured, with Stop | <img alt="A baseline run in progress in the dark theme: a Running badge, Stop the run, and the log streaming with coloured PLAY, TASK and skipping lines" src="docs/images/webui-run-live-dark.png" width="400"> | <img alt="A run in progress in the light theme" src="docs/images/webui-run-live-light.png" width="400"> |

### From a checkout: the command line

You need:

- a control node (Linux or macOS) with Python 3.12 or later (what ansible-core 2.20 needs) and `git`;
- one or more Proxmox VE 8 or 9 nodes that you can reach over SSH as `root` with a key (afterwards, optionally,
  as a [user without root's privileges](docs/installing.md#6-optional-a-node-user-other-than-root));
- a Proxmox API token with the privileges listed in [docs/installing.md](docs/installing.md#2-create-the-proxmox-api-token);
- free static IP addresses on the VMs' network (or a DHCP server there), and a GitHub account with your SSH public keys on it.

1. Get the code and install the dependencies in a virtual environment:

   ```sh
   git clone https://github.com/HoneyBearTech/usas.git
   cd usas
   python3 -m venv .venv && . .venv/bin/activate
   make deps
   ```

2. Create your inventory and your secrets (both files are gitignored):

   ```sh
   cp inventory/hosts.example.yml inventory/hosts.yml
   cp inventory/vault.example.yml inventory/group_vars/all/vault.yml
   $EDITOR inventory/hosts.yml inventory/group_vars/all/vault.yml
   ansible-vault encrypt inventory/group_vars/all/vault.yml
   ```

3. Run it against one new VM first:

   ```sh
   make build-installer ARGS=--ask-vault-pass
   make provision LIMIT=web-01 ARGS=--ask-vault-pass
   make baseline LIMIT=web-01 ARGS="--ask-vault-pass --check --diff"
   make baseline LIMIT=web-01 ARGS=--ask-vault-pass
   ```

   Once that host looks right, `make site ARGS=--ask-vault-pass` does everything for every host. The
   [quick start](docs/quick-start.md) walks through the same steps with more explanation.

## Usage

| Command | What it does |
| --- | --- |
| `make deps` | Install the Python packages (`requirements.txt`, `requirements-dev.txt`, `requirements-webui.in`) and the Ansible collections at the exact versions `requirements.yml` pins. |
| `make lint` | `yamllint .`, `ansible-lint` and `ruff check`. |
| `make syntax` | Syntax-check every playbook against the example inventory. |
| `make test` | Run the integration tests against containers and a mock Proxmox API (needs Docker; `PART=installer`, `baseline` or `options` runs one part; see [docs/testing.md](docs/testing.md)). |
| `make test-baseline`, `make test-updates`, `make test-kubernetes` | Run the baseline's, the updates playbook's or k3s' integration tests on one release (needs Docker; `OS=debian-12`, `rocky-9`, ... picks it). |
| `make fuzz` | Run the Atheris fuzz targets (Linux x86-64; needs `requirements-fuzz.txt`). |
| `make app` | Install the web UI app's npm packages and build it (needs Node 24). |
| `make webui-test` | Run the web UI's unit tests with coverage: the server's (pytest) and the app's (TypeScript check, Vitest). |
| `make webui-browser` | Run the web UI in Chromium: keyboard, focus, live regions and axe-core accessibility checks (after `make app`). |
| `make image`, `make smoke`, `make webui-vms` | Build the container image; build it and smoke-test it against the mock Proxmox API; build it and test the VMs page's runs against a systemd container. |
| `make catalog-check`, `make k3s-catalog-check` | Check every image the OS catalog pins, or every pin in the k3s catalog, against upstream again, and list newer releases (`make catalog` and `make k3s-catalog` pin them). |
| `make ui` | Build the app, then run the web UI from the checkout on <http://localhost:8080>, with its data in `.webui-data/`. |
| `make site` | Build the installer, provision missing VMs, apply the baseline. |
| `make prepare-node` | Optional, once, as root: set up `pve_ssh_user` on the Proxmox nodes so later runs need no root ([docs/installing.md](docs/installing.md#6-optional-a-node-user-other-than-root)). |
| `make build-installer` | Download and remaster the Ubuntu ISO on the Proxmox nodes the servers use. |
| `make provision` | Create and auto-install the VMs that don't exist yet. |
| `make baseline` | Apply the baseline to the servers. |
| `make keys` | Re-sync the admin user's GitHub keys only (after you add or remove a key on GitHub). |
| `make updates-check` | Report the package updates each server would get, changing nothing. |
| `make updates` | Install the package updates, with health checks; reboots only with `updates_reboot: if_required` ([docs/updates.md](docs/updates.md)). |
| `make kubernetes` | Build the k3s clusters of the `k8s_<cluster>_servers` and `_agents` groups, after the baseline ([docs/kubernetes.md](docs/kubernetes.md)). |
| `make kubernetes-upgrade` | Move each cluster to its `k8s_version`, one node at a time, servers first, each drained and uncordoned. |

Two variables apply to every target: `LIMIT=<host or group>` narrows the run (`--limit`), and
`ARGS="..."` passes anything else to `ansible-playbook`, for example `ARGS="--ask-vault-pass"`,
`ARGS="--vault-password-file ~/.config/usas-vault-pass"` or `ARGS="--check --diff"`. `INVENTORY=` points at
another inventory file (default `inventory/hosts.yml`).

## Configuration

Everything is configured through the inventory (`inventory/hosts.yml`, copied from
[`inventory/hosts.example.yml`](inventory/hosts.example.yml)) and the encrypted Vault file
(`inventory/group_vars/all/vault.yml`, copied from [`inventory/vault.example.yml`](inventory/vault.example.yml)).
The variables you are most likely to set are below. [docs/interfaces.md](docs/interfaces.md) describes them
in more detail, and every role lists all of its variables, with defaults and comments, in
`roles/<role>/defaults/main.yml` (`installer_iso`, `os_catalog`, `proxmox_vm`, `proxmox_node_user`,
`common`, `firewall`, `ssh_hardening`, `fail2ban`, `hardening`, `data_disks`, `updates`, `k3s`,
`kubernetes_node`).

**Secrets (Vault)**

| Variable | What it is |
| --- | --- |
| `vault_admin_password` | The admin user's password, for the console (and `sudo` if you turn passwordless sudo off). SSH stays key-only. |
| `vault_pve_api_token_id` | The Proxmox API token's name only (`automation`, not `ansible@pve!automation`). |
| `vault_pve_api_token_secret` | The token's secret (a UUID). |
| `vault_mail_relay_password`, `vault_fail2ban_webhook_url` | Optional: the mail relay's password and the Fail2Ban webhook URL (it usually holds a token). |
| `vault_disk_passphrase` | Optional: the disk encryption passphrase (`vm_disk_passphrase`), also the recovery key at the VM's console. |

**All hosts**

| Variable | Default | What it is |
| --- | --- | --- |
| `github_user` | (required) | The GitHub account whose public keys (`https://github.com/<user>.keys`) are installed for the admin user. |
| `admin_extra_ssh_keys` | `[]` | Extra public keys to install besides the GitHub ones. |
| `ssh_keys_exclusive` | `true` | Remove keys from `authorized_keys` that are no longer on GitHub or in `admin_extra_ssh_keys`. The run refuses to touch the file if it finds no keys at all. |
| `admin_user` | `sysadmin` | The admin user created by the installer and managed by the baseline. |
| `admin_password` | `""` | Set it to `"{{ vault_admin_password }}"`. Hashed (SHA-512) before it reaches the installer; the baseline only uses it when it has to create the user. |
| `admin_sudo_nopasswd` | `false` | Passwordless `sudo` for the admin user. The default removes the installer's passwordless `sudo` on the first baseline run; later runs use `ansible_become_password` (set to the admin password in the example inventory). |
| `timezone` | `Etc/UTC` | Any [tz database](https://en.wikipedia.org/wiki/List_of_tz_database_time_zones) name. |
| `time_sync_servers`, `time_sync_pools` | `[]`, `[]` | NTP servers and pools in place of the OS's own (chrony or systemd-timesyncd); empty leaves the OS's time sync alone. |
| `pve_api_host`, `pve_api_port` | `""`, `8006` | The Proxmox API. |
| `pve_api_user` | `ansible@pve` | The user that owns the API token. |
| `pve_api_token_id`, `pve_api_token_secret` | `""` | Set them to the Vault values. |
| `pve_validate_certs` | `true` | Verify the Proxmox API's TLS certificate. Leave it on; see [running it securely](#running-it-securely). |
| `pve_api_timeout` | `60` | Seconds each Proxmox API call may take (disk allocation can be slow). |

**Proxmox nodes** (group `proxmox_nodes`): each inventory host name must match the Proxmox node name, with
`ansible_host`; the group logs in as `pve_ssh_user` (`root` by default; see
[docs/installing.md](docs/installing.md#6-optional-a-node-user-other-than-root) for a user without root's
privileges). The ISO location is set by `pve_iso_storage` (default `local`); its
folder on the node is asked from Proxmox (`pvesm path`) unless you set `pve_iso_dir`. The installer ISO's release
follows each server's `vm_os` (a node builds one per release its servers use), and `ubuntu_point_release` (empty: the one the OS catalog pins, now `26.04.1`);
`installer_grub_timeout` (3 seconds) and `installer_iso_rebuild` (`false`) control the remastered ISO.

**New VMs** (group `servers`, used by `provision-vms.yml`; called `ubuntu_servers` before 0.7.0, which is
still read until 1.0)

| Variable | Default | What it is |
| --- | --- | --- |
| `vm_os` | `ubuntu-26.04` | The operating system, from the [OS catalog](docs/interfaces.md#the-os-catalog). Every release installs from its vendor's cloud image (`vm_install_method: cloud_image`); Ubuntu also from Ubuntu's installer ISO (`autoinstall`, the default). |
| `net_mode` | `static` | `static`, or `dhcp`: the address comes from your DHCP server and is read from the VM's guest agent. |
| `ansible_host` | (required for `static`) | The server's static IP address; the installer configures it. |
| `pve_vmid` | (required) | The Proxmox VM ID. Only IDs that don't exist anywhere in the cluster yet are created. |
| `pve_node` | (required) | The Proxmox node the VM is created on (and, through `pve_ssh_host`, the inventory host used to reach it over SSH). Set it for the group, and on a server to place it on another node of the same cluster. |
| `pve_storage` | `local-lvm` | The storage for the VM's disk and EFI disk (`pve_efidisk_format`: `raw`, or `qcow2` on directory storage). |
| `pve_bridge`, `pve_vlan` | `vmbr0`, `""` | The network bridge and an optional VLAN tag. |
| `vm_extra_nics` | `[]` | More network cards, each with a bridge, VLAN, and a static address, DHCP or none ([docs/interfaces.md](docs/interfaces.md#networks)). |
| `vm_cores`, `vm_memory_mb`, `vm_disk_gb` | `2`, `2048`, `32` | The VM's size. |
| `vm_extra_disks` | `[]` | Extra data disks, each `{size_gb, label, mount}` with an optional `storage` and `fs` (`ext4` or `xfs`); added empty after the install, then formatted and mounted by the baseline ([docs/interfaces.md](docs/interfaces.md#disks-and-placement)). |
| `vm_secure_boot` | `true` | Secure Boot: Microsoft's keys are pre-enrolled in the EFI disk, so the VM boots only signed code. `false` opts a new VM out. |
| `vm_disk_encryption` | `false` | Encrypt the root disk (LUKS2; Ubuntu 26.04 or newer, from the Ubuntu installer) and unlock it at boot with a vTPM, the passphrase (`vm_disk_passphrase: "{{ vault_disk_passphrase }}"`) kept as the recovery key. Read [what it protects](docs/security.md#secure-boot-and-disk-encryption) first. |
| `net_prefix`, `net_gateway` | `24`, (required for `static`) | The network prefix length and the default gateway. |
| `net_dns`, `net_search` | `[]`, `[]` | DNS servers (IPv4 or IPv6) and search domains. |
| `net6_mode` | `none` | IPv6 on the first card: `none`, `auto` (from the router's announcements) or `static` ([docs/interfaces.md](docs/interfaces.md#ipv6)). |
| `net6_address`, `net6_prefix`, `net6_gateway` | `""`, `64`, `""` | The static IPv6 address, its prefix length and the IPv6 gateway. |
| `autoinstall_storage_layout` | `lvm` | The installer's disk layout: `lvm`, `direct`, `zfs`, or `lvm-split`: separate volumes for /, /var, /var/log, /var/log/audit, /tmp, /home and swap, with restrictive mount options ([docs/interfaces.md](docs/interfaces.md#disk-layouts)). |
| `autoinstall_lvm_volumes` | `{root: 10, var: 6, var_log: 3, var_log_audit: 1, tmp: 2, home: 2, swap: 2}` | With `lvm-split`: each volume's size in whole GB. `root` is required; a folder left out lives on the nearest folder above it that has a volume (/ at the latest). |
| `vm_install_timeout` | `3600` | Seconds to wait for the installer to finish. |

**Baseline** (group `servers`, used by `baseline.yml`)

| Variable | Default | What it is |
| --- | --- | --- |
| `ssh_port` | `22` | The SSH port. Anything other than 22 switches sshd from `ssh.socket` to `ssh.service`; the firewall rule moves with it. |
| `ssh_allow_users` | `[]` | If set, only these users may log in over SSH (it must include `admin_user`; the run refuses otherwise). |
| `firewall_ssh_sources` | `[any]` | Where SSH is allowed from: `any`, or a list of IPv4 or IPv6 addresses and networks. |
| `firewall_allow` | `[]` | Extra firewall allow rules: `port`, `proto` (default `tcp`), optional `from` (an IPv4 or IPv6 address or network) and `comment`. |
| `firewall_ssh_limit_rate` | `30/m` | On firewalld (the RHEL family), the rate of new SSH connections allowed from all sources together; UFW limits each source on its own. |
| `fail2ban_enabled` | `true` | Install and configure Fail2Ban (from EPEL on the RHEL family). |
| `baseline_allow_unsupported` | `false` | Run the baseline on a release the OS catalog doesn't list (it stops otherwise), with a warning. |
| `fail2ban_ignoreip` | `[]` | Addresses and networks Fail2Ban never bans. Put your own management network here. |
| `fail2ban_bantime`, `fail2ban_maxretry` | `1h`, `5` | The first ban's length and the failures that trigger it; repeat offenders get longer bans, up to `fail2ban_bantime_maxtime` (`1w`). |
| `pkg_upgrade` | `dist` | The upgrade the baseline runs: `dist`, `safe`, `full` or `"no"`. |
| `reboot_if_required` | `false` | Reboot after upgrades when the server asks for it (otherwise the run reports it). |
| `unattended_upgrades_auto_reboot` | `false` | Let unattended upgrades reboot the server, at `unattended_upgrades_reboot_time` (`04:00`). |
| `hardening_sysctl_enabled`, `hardening_auditd_enabled`, `hardening_apparmor_enabled` | `false` | Optional extra hardening: kernel and network settings, audit rules, AppArmor kept on ([what each does](docs/security.md#optional-hardening-and-notifications)). |
| `unattended_upgrades_mail`, `fail2ban_destemail`, `fail2ban_webhook_url` | `""` | Where update reports and ban notices go. Mail needs a mail server on the server, or `mail_relay_enabled` with `mail_relay_host`. |

## Supported versions

| What | Supported |
| --- | --- |
| Installed on new VMs | Ubuntu Server 22.04, 24.04 and 26.04 LTS, Debian 12 and 13, CentOS Stream, Rocky Linux and AlmaLinux 9 and 10 (amd64; `vm_os` picks the release), from the vendor's cloud image, or for Ubuntu also by Ubuntu's installer (`vm_install_method`) |
| Hardened by the baseline | Ubuntu Server 22.04, 24.04 and 26.04 LTS, Debian 12 and 13, CentOS Stream, Rocky Linux and AlmaLinux 9 and 10 (the OS catalog's releases), including servers this project didn't install; it refuses others unless `baseline_allow_unsupported: true` |
| Hypervisor | Proxmox VE 8 and 9 |
| Control node (from a checkout) | Linux or macOS, Python 3.12 or later, ansible-core 2.20 (2.20.7 or later) |
| Container image | Windows (Docker Desktop with WSL 2), Linux and macOS; `linux/amd64` and `linux/arm64`; Python 3.14 and ansible-core 2.20 inside |

Each release's notes list the exact ansible-core and collection versions its checks ran with.
[SUPPORT.md](SUPPORT.md) says which releases get fixes, and for how long.

## Running it securely

- **Keep the Vault encrypted** and its password out of the repository: use `--ask-vault-pass`, or a
  password file outside the checkout (or `.vault-pass`, which is gitignored) with mode `0600`. Never commit
  `inventory/hosts.yml` or a plaintext `vault.yml`; both are gitignored.
- **Give the API token only the privileges in [docs/installing.md](docs/installing.md#2-create-the-proxmox-api-token)**,
  on a dedicated `ansible@pve` user with privilege separation, and rotate it if your control node may
  have been compromised.
- **Keep `pve_validate_certs: true`.** If your Proxmox node uses its self-signed certificate, add the
  cluster's CA (`/etc/pve/pve-root-ca.pem`) to your control node's trust store instead of turning
  verification off, or the API token can be intercepted.
- **Pin the Proxmox node's SSH host key and the API's certificate** before the first run: compare their
  fingerprints with the node's console instead of trusting whatever answers first
  ([docs/host-keys.md](docs/host-keys.md)).
- **Protect your GitHub account with two-factor authentication.** Whoever controls it controls which keys
  can log in to your servers: `make keys` and the baseline install exactly the keys GitHub lists.
- **Provision on a network you trust.** The control node learns a new VM's SSH host key by scanning it the
  first time the VM boots (trust on first use). Later port changes reuse the key read over the verified
  connection.
- **Sudo needs the admin password.** The installer grants passwordless `sudo` only so the first baseline
  run can work unattended; that run removes it, so a stolen SSH key alone isn't root. Keep
  `ansible_become_password` set to the admin password (as in the example inventory); set
  `admin_sudo_nopasswd: true` only if you accept that any authorized key is root. Ubuntu 26.04's `sudo` is
  sudo-rs, whose password prompt Ansible doesn't recognise yet, so the playbooks become root with the
  classic sudo it also ships (`/usr/bin/sudo.ws`); give your own playbooks
  `ansible_become_exe: /usr/bin/sudo.ws` for 26.04 servers too.
- **Put your own management network in `fail2ban_ignoreip`**, and double-check `ssh_port`,
  `firewall_ssh_sources` and `firewall_allow` before the first baseline run on a server that's already in use.
- **Seed files are temporary.** The seed ISO holds the password hash. Provisioning deletes it once the
  install finishes, and also when a run fails part-way. Only a run killed outright (Ctrl-C, lost control
  node) can leave `seed-<host>.iso` in the node's ISO storage; delete it by hand then. The baseline removes
  the installer's own copy of the answers (`/var/log/installer/autoinstall-user-data`) from the server.
- **Keep the web UI on localhost.** It can create VMs and change SSH and firewall settings everywhere, and
  its data volume holds a root SSH key and the API token. The documented command publishes it on
  `127.0.0.1` only; anyone who can reach it can try to sign in. Use a strong password (or require a
  passkey), back up the volume like a secret, and see [docs/web-ui.md](docs/web-ui.md#security) before
  exposing it.
- **A Kubernetes cluster is as safe as the Vault and its servers.** Whoever has the Vault (its join tokens) or
  root on any member controls the cluster, and whoever can merge to the branch Argo CD follows deploys to it:
  protect them alike. Keep `k8s_api_sources` to the addresses that need the API.
- What this project does and doesn't protect against is in [docs/security.md](docs/security.md).

## Previous version

Up to 2021 this repository held an interactive bash script (`setup.sh`) for Ubuntu 14.04 to 20.04. It was
replaced by these Ansible playbooks and is no longer maintained, but it is still in the git history: the
last commit that has it is
[`f2e802d`](https://github.com/HoneyBearTech/usas/tree/f2e802d).

## License

[MIT](LICENSE). The USAS mark, the banner and the diagrams in `docs/images/` are the project's own work under
the same license; their lettering is outlined from the Atkinson Hyperlegible Next and Mono fonts (SIL Open
Font License 1.1), which the web UI also uses.
