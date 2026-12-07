# External interfaces

Every way people and other software interact with ubuntu-server-auto-setup, what each one expects and
produces, and where it's specified. Its interface is the inventory you write and the commands you run;
the container image adds a web UI that writes the same inventory and runs the same commands. There is no
API for other programs. What should be reachable from where is described in the
[assurance case](assurance-case.md#attack-surface).

## Interfaces the project offers

| Interface | Who uses it | Specification |
| --- | --- | --- |
| Inventory variables | the operator, in `inventory/hosts.yml` | [below](#inventory-variables); every role's `roles/<role>/defaults/main.yml` |
| Vault variables | the operator, in `inventory/group_vars/all/vault.yml` | [below](#vault-variables); `inventory/vault.example.yml` |
| Inventory groups | the operator | [below](#inventory-groups) |
| Make targets | the operator | [below](#commands); `make help` |
| Playbooks | the operator, or other automation calling `ansible-playbook` | [below](#commands) |
| Tags | the operator (`ARGS="--tags ..."`) | [below](#commands) |
| The cluster inventory (`inventory/pve.usas_pve.yml`, plugin `usas_pve`) | the operator, for the updates playbook | [below](#the-cluster-inventory); `inventory/pve.usas_pve.example.yml`; [updates.md](updates.md#every-vm-on-the-cluster) |
| The updates report (`<run id>.json` in `updates_report_dir`) | the operator, or other automation reading it | [below](#the-updates-report); [updates.md](updates.md#the-report) |
| The web UI (the USAS app and its JSON API on port 8080) | the operator, in a browser | [below](#the-web-ui); [web-ui.md](web-ui.md) |
| The status API (`GET /api/status`, off by default) | dashboards such as Heimdall, with the status token | [below](#the-status-api); [web-ui.md](web-ui.md#dashboards-heimdall) |
| The container image and its settings (environment variables, the `/data` volume) | the operator, with Docker | [below](#the-web-ui); [web-ui.md](web-ui.md#settings) |
| `start.ps1` | the operator, on Windows | [web-ui.md](web-ui.md#starting-it); `Get-Help .\start.ps1` |

### Inventory groups

| Group | Members | Connection |
| --- | --- | --- |
| `proxmox_nodes` | each Proxmox VE node the servers use; the inventory host name must equal the Proxmox node name | SSH as `pve_ssh_user` (`ansible_user: "{{ pve_ssh_user }}"`), `root` unless `prepare-node.yml` set up another user; `prepare-node.yml` itself logs in as `root` |
| `pve_iso_build` | made by `build-installer.yml` while it runs: the nodes that build the installer ISO | as in `proxmox_nodes` |
| `servers` | each server, new or existing | SSH as `admin_user` with sudo (`ansible_user: "{{ admin_user }}"`) |
| `k8s_<cluster>_servers`, `k8s_<cluster>_agents` | a Kubernetes cluster's servers and agents, inside `servers` (cluster name `^[a-z][a-z0-9-]{0,30}\Z`, a server in at most one of these groups). They tag the VM `usas-k8s-<cluster>-server` or `-agent` when it's created, and the baseline prepares each member for k3s ([Kubernetes nodes](#kubernetes-nodes)); `playbooks/kubernetes.yml` installs k3s on them ([Kubernetes clusters](#kubernetes-clusters)) | as in `servers` |
| `ubuntu_servers` | the group's name before 0.7.0: still read, with `servers`, until 1.0 (each run says so) | as in `servers` |
| `other_servers` | servers this project didn't install, for the updates playbook only | SSH as their own `ansible_user`, with passwordless sudo or a sudo password of their own (never the Vault admin password unless `updates_allow_shared_become_password`) |
| `usas_pve_vms` | made by the cluster inventory (`usas_pve`): VMs of the cluster that aren't in the static inventory, as `vm-<vmid>`, to update | SSH with the group's own login (`group_vars/usas_pve_vms.yml`), host key pinned as `usas-<cluster>-<vmid>` (`HostKeyAlias`) |
| `usas_pve_skipped` | made by the cluster inventory: VMs the updates playbook reports but never contacts (containers, templates, stopped, locked, Windows, no address, tag `usas-no-updates`) | none |
| `pve_node_<node>`, `pve_tag_<tag>`, `pve_pool_<pool>` | made by the cluster inventory, for every VM it lists (names lowercased, other characters as `_`) | as above |
| `usas_updates_targets`, `usas_updates_ready` | made by `updates.yml` while it runs: the servers in the run, and those with something to install | as in `servers`, `ubuntu_servers` and `other_servers` |
| `usas_vms` | only in a web UI run's own inventory (`runs/<id>.inventory.yml`): the VMs picked on the VMs page that aren't servers in the inventory, named `vm-<vmid>`; `baseline.yml` runs on `servers:ubuntu_servers:usas_vms`, and `updates.yml` includes `usas_vms` too | SSH as the user chosen for the VM, with passwordless sudo and none of the Vault's secrets (the variables below are set to `""` for them: `admin_password`, `ansible_become_password`, `mail_relay_password`, `fail2ban_webhook_url`); host keys pinned as `usas-<cluster>-<vmid>` (`HostKeyAlias`) |

### Inventory variables

The variables below are the project's interface: names and meanings change only in a minor release before
1.0 (with an "Upgrading" note in the [changelog](../CHANGELOG.md)) and in a major release after it. The
full list, with every default and a comment for each, lives in each role's `defaults/main.yml`:
`roles/os_catalog`, `roles/installer_iso`, `roles/proxmox_vm`, `roles/proxmox_node_user`, `roles/common`, `roles/firewall`,
`roles/ssh_hardening`, `roles/fail2ban`, `roles/hardening` and `roles/updates`. Where a role's default and the example inventory differ, the
example shows a typical value.

**Shared by provisioning and the baseline**

| Variable | Default | Meaning |
| --- | --- | --- |
| `admin_user` | `sysadmin` | The admin account. |
| `admin_password` | `""` | Its password, normally `"{{ vault_admin_password }}"`. Required to provision; the baseline uses it only when it creates the user. |
| `github_user` | `""` | Whose keys from `https://github.com/<user>.keys` are authorized. Required (or `admin_extra_ssh_keys`). |
| `github_keys_url` | `https://github.com/<github_user>.keys` | Where the public keys are fetched from (the tests point it at a local file). |
| `admin_extra_ssh_keys` | `[]` | More public keys, one per list item. |
| `ssh_port` | `22` | The SSH port the baseline configures, opens in UFW and watches with Fail2Ban. |

**Operating system** (`os_catalog`; per server, or for all servers)

| Variable | Default | Meaning |
| --- | --- | --- |
| `vm_os` | `ubuntu-26.04` | The server's operating system: an id from the [OS catalog](#the-os-catalog): `ubuntu-22.04`, `ubuntu-24.04`, `ubuntu-26.04`, `debian-12`, `debian-13`, `centos-stream-9`, `centos-stream-10`, `rocky-9`, `rocky-10`, `alma-9`, `alma-10`. A release past its `eol` still installs, with a warning. Until 1.0, a server whose inventory sets `ubuntu_release` gets `ubuntu-<that release>`. |
| `vm_install_method` | `autoinstall` | How it's installed: `autoinstall`, Ubuntu's installer ISO (Ubuntu only; the disk layouts and disk encryption need it), or `cloud_image` (every family): the vendor's cloud image, copied into the VM's disk, grown to `vm_disk_gb` and set up by cloud-init on its first boot, in about a minute. Provisioning then reads cloud-init's report of that boot (`/var/lib/cloud/data/result.json`) and stops with a message if it lists an error or is missing; the VM is left as it is. A cloud image needs Import content on `pve_iso_storage` (Datacenter → Storage → Content: Import, Proxmox VE 8.2 or later), a `vm_disk_gb` at least the image's own size, and no `vm_disk_encryption`. Rocky Linux 10 and CentOS Stream 10 need an x86-64-v3 CPU: `vm_cpu_type` `host` (or `x86-64-v3`) on a node whose CPU has AVX2 (Intel Haswell, AMD Excavator and later); they're refused otherwise, before the VM is created. AlmaLinux 10's image runs on older CPUs. |
| `vm_os_image_url`, `vm_os_image_sha256`, `vm_os_family` | `""` | An image the catalog doesn't have (`cloud_image` only): an `https://` URL of a `.qcow2`, `.img` or `.raw` image (no query string), its SHA-256 in lowercase hexadecimal, and its family (`ubuntu`, `debian` or `rhel`; not needed when `vm_os` is in the catalog). The image is checked against that checksum only, so take both from a source you trust. |

Every server's settings are checked before anything is created or downloaded: `vm_os` must be in the catalog
(or come with an image), the install method must suit it, and `ubuntu_release` may only agree with it.

**Ubuntu installer ISOs** (`os_catalog`, `installer_iso`)

| Variable | Default | Meaning |
| --- | --- | --- |
| `ubuntu_release` | from `vm_os` | The Ubuntu release of the installer ISO, and the release directory on the mirror: `vm_os`'s for an Ubuntu `vm_os`. Before 0.7.0 it chose the release; it's still read until 1.0 (then `vm_os` follows it), but setting `vm_os` is the way now. |
| `ubuntu_point_release` | `""` | The point release whose ISO is downloaded. Empty means the one the OS catalog pins for `ubuntu_release` (26.04.1 today), checked against the catalog's checksum. Any other point release is checked against Ubuntu's signed `SHA256SUMS` at run time. With `vm_disk_encryption` it must be `ubuntu_release` or one of its point releases (such as `26.04.1`). Deprecated: it's read until 1.0. |
| `ubuntu_iso_base_url` | `https://releases.ubuntu.com/{{ ubuntu_release }}` | Where the ISO comes from; any mirror works for the point release the catalog pins, since the catalog's checksum decides. For another point release, `SHA256SUMS` and its signature `SHA256SUMS.gpg` come from here too, so the mirror must publish all three. |
| `pve_iso_storage` | `local` | The Proxmox storage for the installer and seed ISOs. It must allow ISO images (Datacenter → Storage → Content: ISO image) on each node that uses it. The installer ISO is built once in a storage the cluster shares (such as NFS), and on every node that uses a node-local one. |
| `pve_iso_dir` | `""` | The storage's folder on the node. Empty means it is asked from Proxmox (`pvesm path`, or for a user other than root the answer `prepare-node.yml` recorded), such as `/var/lib/vz/template/iso` for `local` or `/mnt/pve/<id>/template/iso` for NFS; set it only to override that. |
| `installer_work_dir` | `/var/tmp/ubuntu-server-auto-setup` | Scratch space on the node (ISO build, seed files). It must be a folder of `pve_ssh_user`'s, mode `0700`. |
| `pve_ssh_user` | `root` | The user the playbooks log in to the Proxmox nodes as (a lowercase Linux user name); the `proxmox_nodes`' `ansible_user` must match, which the roles check. Any other user than `root` needs `prepare-node.yml` first, on every node the servers use; the roles then read the ISO storage's folder from `/etc/ubuntu-server-auto-setup/iso-dirs.json` (`pvesm` runs for root only), check they can write to it, and check that `xorriso` and `gpgv` are installed instead of installing them. |
| `installer_grub_timeout` | `3` | Seconds the installer's GRUB menu waits. |
| `installer_iso_rebuild` | `false` | Rebuild the remastered ISO even if it exists. |
| `installer_isos` | `[]` | Set by `build-installer.yml` on each node it chooses: the installer ISOs that node builds (one per Ubuntu release its servers use with `autoinstall`) and in which ISO storages. Empty means the node's own release in `pve_iso_storage`; don't set it yourself. |
| `installer_signing_keyring` | `ubuntu-cdimage-keyring.gpg` | The binary OpenPGP keyring `SHA256SUMS.gpg` is checked against, on the control node: a file in `roles/installer_iso/files/` or an absolute path. The default holds only Ubuntu's CD image signing key. |
| `installer_signing_fingerprint` | `843938DF228D22F7B3742BC0D94AA3F0EFE21092` | The full fingerprint of the key that must have signed `SHA256SUMS` (Ubuntu CD Image Automatic Signing Key (2012), as published at [ubuntu.com](https://ubuntu.com/tutorials/how-to-verify-ubuntu)). Change it, with the keyring, only for a mirror that signs its own `SHA256SUMS`. |

**The node user** (`proxmox_node_user`, used by `playbooks/prepare-node.yml` only)

| Variable | Default | Meaning |
| --- | --- | --- |
| `proxmox_node_user_ssh_keys` | `[]` | Public keys that may log in as `pve_ssh_user`, one `authorized_keys` line each; they replace whatever was there. Required. |
| `proxmox_node_user_iso_storages` | `["{{ pve_iso_storage }}"]` | The ISO storages the user may write to; each gets an ACL entry on its ISO folder, and is recorded in `/etc/ubuntu-server-auto-setup/iso-dirs.json`. |
| `proxmox_node_user_home` | `/var/lib/<pve_ssh_user>` | The user's home directory. |
| `prepare_node_login_user` | `root` | Who `prepare-node.yml` logs in as (with `--become` if not root). |

**Proxmox API and VMs** (`proxmox_vm`)

| Variable | Default | Meaning |
| --- | --- | --- |
| `pve_api_host`, `pve_api_port` | `""`, `8006` | The Proxmox API endpoint: any member of the cluster, which answers for all its nodes. One inventory uses one cluster. It must be the address the API itself answers on: the playbooks' own API calls and the cluster inventory refuse a redirect instead of following it with the token. |
| `pve_api_user` | `ansible@pve` | The token's user. |
| `pve_api_token_id`, `pve_api_token_secret` | `""` | The token's name and secret, from the Vault. |
| `pve_validate_certs` | `true` | Verify the API's TLS certificate. |
| `pve_hide_secrets` | `true` | Hide the token and the password hash from task output; turn off only while debugging. |
| `pve_node` | `""` | The node the VM is created on (required): set it for the group as the default, and on a server to place that VM on another node of the same cluster. Checked against the cluster's nodes (case-sensitive) before anything is created. |
| `pve_api_timeout` | `60` | Seconds one Proxmox API request may take before it fails (the Proxmox modules' own default is 5, too short while disks are allocated). |
| `pve_ssh_host` | `"{{ pve_node }}"` | The inventory host, in `proxmox_nodes`, used to reach that node over SSH. |
| `pve_vmid` | `""` | The VM ID (required, fixed per host). |
| `pve_storage`, `pve_efidisk_format` | `local-lvm`, `raw` | Storage for the VM's disk and its 4 MB EFI disk, and the EFI disk's format (`qcow2` on directory storage). |
| `pve_tpmstate_storage` | `"{{ pve_storage }}"` | With `vm_disk_encryption`, the storage for the 4 MB vTPM state volume. On another storage than the disk, a copy of the disks' storage alone doesn't hold what unlocks them ([security.md](security.md#secure-boot-and-disk-encryption)). |
| `pve_bridge`, `pve_vlan` | `vmbr0`, `""` | Bridge and optional VLAN tag (1-4094) of the first network card, `net0`. |
| `pve_tags` | `[<distribution>, ansible]` | Proxmox tags on the VM; the distribution is `vm_os` without its release (`ubuntu`, `debian`, `centos-stream`, `rocky`, `alma`). A server in a `k8s_<cluster>_servers` or `_agents` group also gets `usas-k8s-<cluster>-server` or `-agent`. New VMs only. |
| `pve_tag_node` | `true` | Also tag a new VM with the node it's created on, `pve_node` in lower case (such as `pve1`), so after a migration its tags still say which node it belongs on. New VMs only: to tag an existing VM, add the tag in Proxmox (the VM's **Tags**, or `qm set <vmid> --tags "<its tags>;<node>"` on its node). |
| `vm_spread_group` | `""` | Servers sharing this name (letters, digits, `.`, `_`, `-`) must have their VMs on different nodes ([disks and placement](#disks-and-placement)). |
| `vm_cores`, `vm_sockets`, `vm_cpu_type` | `2`, `1`, `host` | CPU. |
| `vm_memory_mb`, `vm_disk_gb` | `2048`, `32` | Memory and disk size. |
| `vm_extra_disks` | `[]` | More disks, `scsi1` and up, formatted and mounted by the baseline ([disks and placement](#disks-and-placement)). New VMs only. |
| `vm_secure_boot` | `true` | Secure Boot: the EFI disk gets Microsoft's keys pre-enrolled (`pre-enrolled-keys=1`), so the VM boots only signed code (Ubuntu's shim, GRUB and kernel; the kernel then refuses unsigned modules). New VMs only; `false` gives an EFI disk without keys. |
| `vm_disk_encryption` | `false` | Install the root file system on LUKS2 (the volume group of the `lvm` or `lvm-split` layout), with a vTPM (`tpmstate0`, TPM 2.0) that unlocks it at boot while the Secure Boot state (PCR 7) is the one measured at the VM's first boot; the passphrase stays enrolled as the recovery key. Needs Ubuntu 26.04 or newer (a `vm_os` older than that, an `ubuntu_point_release` of another release, or an overridden `ubuntu_iso_name` or `installer_iso_name`, is refused before the VM is created) from the Ubuntu installer, `vm_secure_boot: true` and `autoinstall_storage_layout: lvm` or `lvm-split`. New VMs only, but every server's settings are checked: turning it on for a group that already holds VMs on Ubuntu 22.04 or 24.04 makes their provisioning runs stop; set `vm_disk_encryption: false` for those hosts (`host_vars/<server>.yml` or their inventory entry) to keep them running as before. See [security.md](security.md#secure-boot-and-disk-encryption) for what it protects and what it doesn't. |
| `vm_disk_passphrase` | `""` | The LUKS passphrase and recovery key, normally `"{{ vault_disk_passphrase }}"`: 12 to 512 printable ASCII characters, no braces. Required with `vm_disk_encryption`; hidden from all output. |
| `vm_onboot` | `true` | Start the VM when the node boots. |
| `vm_install_timeout` | `3600` | Seconds to wait for the installer to power off. |
| `vm_install_poll_interval` | `20` | Seconds between checks of the VM's power state during the install. |
| `net_mode` | `static` | How `net0` gets its IPv4 address: `static` or `dhcp` ([networks](#networks)). |
| `ansible_host` | (required for `static`) | The static IPv4 address the installer configures. With `dhcp`, leave it out to have the address read from the guest agent, or set it to the address reserved for the server on the DHCP server. |
| `net_prefix`, `net_gateway` | `24`, `""` | Prefix length and gateway of a static `net0`. Exactly one card has the default route: `net_gateway`, a DHCP `net0`, or one card in `vm_extra_nics`. |
| `net_dns`, `net_search` | `[]`, `[]` | DNS servers (IPv4 or IPv6 addresses) and search domains (with DHCP, in addition to the ones DHCP gives). |
| `net6_mode` | `none` | IPv6 on `net0`: `none` (only the link-local address; the router's announcements are ignored), `auto` (an address and a default route from the router's announcements) or `static` (`net6_address`). See [IPv6](#ipv6). |
| `net6_address` | `""` | `net0`'s IPv6 address with `net6_mode: static`, without the prefix length (like `2001:db8::10`). Empty otherwise. |
| `net6_prefix`, `net6_gateway` | `64`, `""` | Prefix length (1-128) and IPv6 gateway of a static IPv6 address (a link-local gateway like `fe80::1` works). Without a gateway, no IPv6 default route. |
| `net_mac` | `""` | MAC address of `net0`, for example for a DHCP reservation. Empty uses one derived from the host name and VM ID. |
| `vm_nic_model` | `virtio` | Model of every card that doesn't set its own: `virtio`, `e1000`, `e1000e`, `vmxnet3` or `rtl8139`. |
| `vm_extra_nics` | `[]` | More network cards, `net1` and up ([networks](#networks)). |
| `net_dhcp_timeout` | `300` | Seconds to wait for the guest agent to report the address DHCP gave `net0`. |
| `admin_realname` | `Administrator` | The admin account's full name. |
| `autoinstall_locale`, `autoinstall_keyboard_layout` | `en_US.UTF-8`, `us` | Locale and keyboard. |
| `autoinstall_source_id` | `ubuntu-server` | `ubuntu-server` or `ubuntu-server-minimal`. |
| `autoinstall_storage_layout` | `lvm` | `lvm`, `direct`, `zfs` or `lvm-split` ([disk layouts](#disk-layouts)). New VMs only. |
| `autoinstall_lvm_volumes` | `{root: 10, var: 6, var_log: 3, var_log_audit: 1, tmp: 2, home: 2, swap: 2}` | With `lvm-split`: the volumes and their sizes in whole GB ([disk layouts](#disk-layouts)). |
| `autoinstall_tmp_noexec` | `true` | With `lvm-split` and a `tmp` volume: mount /tmp `noexec`. `false` for software that unpacks programs to /tmp and runs them there. `true` or `false`, or one of `yes`, `no`, `on`, `off`, `1`, `0` (any case); anything else is refused before the VM is created. |
| `autoinstall_updates` | `security` | Updates applied during the install: `security` or `all`. |
| `autoinstall_packages` | `[qemu-guest-agent]` | Extra packages installed by the installer (`qemu-guest-agent` is always added with `net_mode: dhcp`). |
| `provision_manage_known_hosts` | `true` | Replace the control node's `known_hosts` entry for the new VM's IP with its fresh host key. |
| `provision_known_hosts_file` | `~/.ssh/known_hosts` | The control node's `known_hosts` file that gets that entry. |

**Baseline: system and users** (`common`)

| Variable | Default | Meaning |
| --- | --- | --- |
| `admin_shell` | `/bin/bash` | The admin account's shell. |
| `admin_sudo_nopasswd` | `false` | Passwordless sudo for the admin account. False removes the installer's passwordless sudo on the first baseline run; later runs need `ansible_become_password` (the example inventory and the web UI set it to the admin password). On Ubuntu 26.04 the playbooks become root with the classic sudo, `/usr/bin/sudo.ws`, since Ansible can't answer sudo-rs's password prompt; set `ansible_become_exe` to override. |
| `classic_sudo_needs_password` | `not admin_sudo_nopasswd` | Whether becoming root needs a password on the host. If it does and the host has sudo-rs but not the classic sudo, the playbook stops before changing anything. The baseline leaves it unset; the updates playbook sets it to whether `ansible_become_password` is set. |
| `ssh_keys_exclusive` | `true` | Remove authorized keys that aren't on GitHub or in `admin_extra_ssh_keys`. |
| `manage_hostname` | `true` | Set the hostname and `/etc/hosts` entry. Turn off where the platform owns the hostname. |
| `server_hostname`, `server_domain` | short inventory name, `""` | The hostname, and an optional domain for `/etc/hosts`. |
| `timezone` | `Etc/UTC` | The timezone. |
| `time_sync_servers`, `time_sync_pools` | `[]`, `[]` | NTP servers and pools (host names or IP addresses, checked against `common_time_server_pattern`) that replace the OS's own time sources. Both empty leaves the OS's time sync untouched. They go to chrony where it's installed (Ubuntu 26.04, the RHEL family: `/etc/chrony/sources.d/usas.sources`, with the OS's `pool`/`server`/`peer` lines turned off by a `#usas-time-sync#` mark), otherwise to systemd-timesyncd (`/etc/systemd/timesyncd.conf.d/50-usas.conf`, pools as servers), which is installed if missing. The run stops if `ntp`, `ntpsec` or `openntpd` is installed. Emptying both lists removes the role's files and brings the OS's sources back. |
| `pkg_upgrade` | `dist` | The upgrade the baseline runs: `dist`, `safe`, `full` or `"no"`. Its name before 0.7.0, `apt_upgrade`, is still read until 1.0. |
| `reboot_if_required` | `false` | Reboot when upgrades ask for it: on Ubuntu when `/var/run/reboot-required` exists, on Debian when `/boot` has a newer kernel than the one running, on the RHEL family when `dnf needs-restarting -r` says so (the same check as the updates playbook's, `roles/updates/tasks/reboot_required/`). Otherwise the run reports it. |
| `common_packages` | the distribution's (`roles/common/vars/`) | Packages installed on every server. Ubuntu and Debian: `ca-certificates`, `curl`, `htop`, `unattended-upgrades`, `vim`; the RHEL family: `ca-certificates`, `dnf-automatic`, `dnf-plugins-core`, `vim-enhanced` (`curl-minimal` already provides `curl`). |
| `unattended_upgrades_origins` | the distribution's (`roles/common/vars/`) | What unattended-upgrades installs, as `Allowed-Origins` entries. Ubuntu: the release and security pockets and ESM security; Debian: point releases and Debian-Security (no ESM). On the RHEL family, dnf-automatic installs updates instead: security updates on Rocky Linux and AlmaLinux, every update on CentOS Stream (which publishes no security errata); `unattended_upgrades_mail`, `unattended_upgrades_auto_reboot` and `unattended_upgrades_reboot_time` apply to it too. |
| `unattended_upgrades_auto_reboot`, `unattended_upgrades_reboot_time` | `false`, `"04:00"` | Automatic reboots after unattended upgrades. |
| `unattended_upgrades_remove_unused` | `true` | Remove unused dependencies. |

**Baseline: firewall** (`firewall`)

| Variable | Default | Meaning |
| --- | --- | --- |
| `firewall_default_incoming` | `deny` | The default policy for incoming connections: `deny` drops them, `reject` refuses them, `allow` accepts them (on firewalld: the zone's target `DROP`, `%%REJECT%%` or `ACCEPT`). |
| `ufw_default_outgoing` | `allow` | UFW's default policy for outgoing connections. |
| `firewall_logging` | `low` | How much the firewall logs (UFW's log level). |
| `firewall_ssh_limit` | `true` | Rate-limit new SSH connections instead of a plain allow: UFW's `limit` (6 in 30 seconds per source), or on firewalld a rich-rule limit of `firewall_ssh_limit_rate` for all sources together (Fail2Ban still limits each source). |
| `firewall_ssh_limit_rate` | `30/m` | firewalld only: that limit, as rich rules write it. |
| `firewall_ssh_sources` | `[any]` | Where SSH is allowed from: `any`, or IPv4 or IPv6 addresses and networks (`10.0.0.0/24`, `2001:db8::/64`). |
| `firewall_allow` | `[]` | Extra rules: `{port, proto (default tcp), from (default any, or an IPv4 or IPv6 address or network), comment}`. |
| `firewall_docker_enabled` | `false` | Make Docker-published ports obey the firewall (Ubuntu and Debian; below). |
| `firewall_docker_sources` | `[]` | IPv4 or IPv6 addresses or networks (CIDR) that may reach every published port. |
| `firewall_docker_allow` | `[]` | Published ports open to everyone or one network: `{port, proto (tcp, udp or any; default tcp), from (default any)}`. `port` is the port on the server (8080 in `-p 8080:80`), or a range like `9000:9010`. |

Each source is checked before the firewall changes: `any`, or an IPv4 or IPv6 address or network
(`firewall_source_pattern`). On firewalld an IPv6 source becomes a rich rule with `family="ipv6"`. On UFW the
baseline turns on UFW's IPv6 rules (`IPV6=yes` in `/etc/default/ufw`, then `ufw reload`) before it adds the SSH
rule, so IPv6 is filtered like IPv4; with `IPV6=no` UFW drops every IPv6 packet, so turning it on opens SSH
(with `any`) and each rule without `from` over IPv6 too. A kernel with IPv6 turned off (no `/proc/sys/net/ipv6`)
is left as it is, and there an IPv6 source in `firewall_ssh_sources` or a rule's `from` is refused with a plain
message before UFW is touched.

The `firewall_*` names are new in 0.7.0. Their names before, `ufw_default_incoming`, `ufw_logging`,
`ufw_ssh_limit`, `ufw_ssh_sources` and `ufw_allow`, are still read until 1.0: a `firewall_*` setting takes the
old name's value unless it's set itself, and each run says which old names the inventory still uses.

Docker forwards a published port (`docker run -p`, `ports:` in Compose) to its container through its own
`DOCKER-USER` chain, before UFW's rules, so the port is open to everyone whatever UFW says.
`firewall_docker_enabled` fills that chain from UFW's `/etc/ufw/after.rules` and `after6.rules`, between the
markers `# BEGIN`/`# END USAS: Docker-published ports`: new connections Docker forwards to a published port are
dropped (and logged with the prefix `[USAS DOCKER BLOCK]` unless `firewall_logging` is `off`) unless they come
from `firewall_docker_sources` or match `firewall_docker_allow`. Replies, connections the containers make, and
containers on the host network (which UFW's own rules already cover) aren't affected. Each file is checked with
`iptables-restore --test` before it is saved, and UFW is reloaded. On a server without Docker (`docker.service`
or the snap's `snap.docker.dockerd.service`) the run says so and writes nothing: run the baseline again after
installing Docker. Turned off again, the rules are removed and the chain emptied. Values are checked against
`\Z`-anchored patterns (`roles/firewall/vars/main.yml`). Not available on the RHEL family (firewalld): there the
run stops with a message. Docker's experimental nftables firewall backend has no `DOCKER-USER` chain, so the
rules don't apply to it.

**Baseline: SSH** (`ssh_hardening`)

| Variable | Default | Meaning |
| --- | --- | --- |
| `ssh_permit_root_login` | `"no"` | `PermitRootLogin`. |
| `ssh_password_authentication` | `false` | `PasswordAuthentication` (and `AuthenticationMethods publickey` when off). |
| `ssh_max_auth_tries`, `ssh_login_grace_time` | `4`, `30` | Authentication limits (CIS: at most 4 tries). |
| `ssh_client_alive_interval`, `ssh_client_alive_count_max` | `300`, `2` | Dropping unresponsive sessions. |
| `ssh_x11_forwarding`, `ssh_allow_agent_forwarding`, `ssh_allow_tcp_forwarding` | `false`, `false`, `true` | Forwarding. |
| `ssh_allow_users` | `[]` | `AllowUsers`, if set (must include `admin_user`). |
| `ssh_known_hosts_file` | `~/.ssh/known_hosts` | The control node's `known_hosts` file that gets a `[host]:port` entry when `ssh_port` changes. |

**Baseline: Fail2Ban** (`fail2ban`)

| Variable | Default | Meaning |
| --- | --- | --- |
| `fail2ban_enabled` | `true` | Install and configure Fail2Ban. `false` leaves it out of the baseline (not installed, or left as it is); on the RHEL family it comes from EPEL, so this also keeps EPEL off (unless the mail relay needs it). |
| `baseline_allow_unsupported` | `false` | Run the baseline on a release that isn't in the OS catalog. By default the baseline stops before changing anything on such a server; with `true` it runs, with a warning, on any Debian, Ubuntu or RHEL-family release. Other OS families are always refused. The web UI's VMs page sets it for a VM whose override you confirmed. |
| `fail2ban_bantime`, `fail2ban_findtime`, `fail2ban_maxretry` | `1h`, `10m`, `5` | Ban length, window and failures. |
| `fail2ban_bantime_increment`, `fail2ban_bantime_maxtime` | `true`, `1w` | Longer bans for repeat offenders, up to a maximum. |
| `fail2ban_ignoreip` | `[]` | Never banned (besides localhost). |
| `fail2ban_banaction` | `""` | Ban action; empty keeps the distribution's default: nftables or iptables on Ubuntu and Debian, firewalld's rich rules on the RHEL family (`fail2ban-firewalld`). |
| `fail2ban_sshd_mode` | `normal` | The `sshd` filter mode: `normal`, `ddos`, `extra` or `aggressive`. |

**Baseline: extra hardening** (`hardening`; each part off by default, see [security.md](security.md#optional-hardening-and-notifications))

| Variable | Default | Meaning |
| --- | --- | --- |
| `hardening_sysctl_enabled` | `false` | Write `hardening_sysctl` and `hardening_sysctl_extra` to `/etc/sysctl.d/90-usas-hardening.conf` and apply them. |
| `hardening_sysctl` | kernel and network settings (see `roles/hardening/defaults/main.yml`) | The vetted set, as a mapping of sysctl names to values. |
| `hardening_sysctl_extra` | `{}` | Merged over `hardening_sysctl`; a key set to `null` is left out. |
| `hardening_auditd_enabled` | `false` | Install auditd with rules in `/etc/audit/rules.d/60-usas-hardening.rules`. |
| `hardening_auditd_immutable` | `false` | Lock the audit rules until the next reboot (`-e 2`). |
| `hardening_apparmor_enabled` | `false` | Keep AppArmor installed, enabled and running; report profiles in complain mode. |

**Baseline: notifications** (`common`, `fail2ban`; all off by default)

| Variable | Default | Meaning |
| --- | --- | --- |
| `unattended_upgrades_mail` | `""` | Mail unattended-upgrades' report here (needs a mail transfer agent). |
| `unattended_upgrades_mail_report` | `on-change` | `always`, `only-on-error` or `on-change`. |
| `mail_relay_enabled` | `false` | Install `msmtp-mta` as the server's `sendmail`, relaying through `mail_relay_host`. Refuses to replace another mail server. |
| `mail_relay_host`, `mail_relay_port`, `mail_relay_tls` | `""`, `587`, `starttls` | The smarthost, its port and `starttls`, `tls` (implicit, usually port 465) or `"off"`. |
| `mail_relay_from` | `""` | The sender address of everything the server mails. |
| `mail_relay_user`, `mail_relay_password` | `""` | Sign in to the relay; the password from the Vault (`"{{ vault_mail_relay_password }}"`). |
| `fail2ban_destemail`, `fail2ban_sender` | `""` | Mail every ban, with a whois report, to this address (Fail2Ban's `action_mw`); optional sender. |
| `fail2ban_webhook_url` | `""` | POST a message for every ban to this http(s) URL, normally from the Vault (`"{{ vault_fail2ban_webhook_url }}"`). |
| `fail2ban_webhook_format` | `text` | `text` (the message is the body, for ntfy) or `json` (`title`, `text`, `message` and `content`, for Slack, Mattermost, Gotify and Discord). |

**Updates** (`updates`, used by `playbooks/updates.yml` only; [updates.md](updates.md))

| Variable | Default | Meaning |
| --- | --- | --- |
| `updates_enabled` | `true` | `false` skips the server in every run. |
| `updates_scope` | `all` | `all` or `security` (only updates from a `-security` suite or ESM, or that a security advisory fixes on Rocky Linux and AlmaLinux; every update on CentOS Stream, which publishes no errata). |
| `updates_apt_upgrade` | `safe` | Ubuntu and Debian: `safe` (upgrade and new dependencies, never removes) or `dist` (may remove; refused with `security`, excludes or `updates_kernel: false`). dnf upgrades the chosen packages either way. |
| `updates_exclude_packages` | `[]` | Package-name globs left alone in this run; never written to the server. |
| `updates_kernel`, `updates_kernel_packages` | `true`, the family's kernel globs | `false` adds the kernel packages to the excludes. |
| `updates_reboot` | `never` | `never` (report "reboot pending") or `if_required`. |
| `updates_reboot_window`, `updates_window` | `{}` (any time) | `{days: [sun], start: "02:00", duration: "3h", timezone: "Europe/Berlin"}`: when a reboot, or the update, may happen. |
| `updates_ignore_window` | `false` | Update and reboot outside the windows. |
| `updates_reboot_timeout`, `updates_post_reboot_delay` | `900`, `0` | Seconds to wait for a rebooted server, and after it answers. |
| `updates_boot_time_command` | `""` | The command whose output changes at each boot (default: the kernel's boot ID). |
| `updates_pcr7_packages` | `shim-signed`, the signed GRUB, `secureboot-db` (the RHEL family: `shim`, `grub2-efi-*`) | Updates that hold the reboot on a VM whose disk unlocks with the TPM. |
| `updates_restart_services` | `host` | `host` (the server's own needrestart setting), `list` or `auto`. needrestart's, on Ubuntu and Debian; the RHEL family only lists the services (`dnf needs-restarting -s`). |
| `updates_refresh_max_age` | `3600` | Seconds the package lists may be old before they are refreshed. |
| `updates_lock_wait` | `600` | Seconds to wait for a busy package manager before the server is `busy`. |
| `updates_task_timeout` | `3600` | Seconds an upgrade may take (it runs in the background on the server). |
| `updates_health_services`, `updates_health_ignore_services` | `[]` | Services that must run after the update, and globs of services whose stopping isn't a problem. |
| `updates_health_urls` | `[]` | `[{url, status}]`, called from the control node with the certificate checked. |
| `updates_health_timeout` | `300` | Seconds to wait for the server to finish starting. |
| `updates_snapshot` | `false` | Take a Proxmox snapshot of each VM's disks before its update, on the node it runs on now (needs `VM.Snapshot`). |
| `updates_snapshot_required` | `true` | Skip a VM that can't have one (no VM ID, locked, disks without snapshots) and fail one whose snapshot Proxmox refused or couldn't take; `false` updates them without. |
| `updates_snapshot_keep`, `updates_snapshot_max_age` | `1`, `7` | How many of this playbook's snapshots a VM keeps after a healthy update (0 to 10), and their age in days (1 to 365) after which the next run deletes them. Only snapshots with the `usas_upd_` name and the playbook's description are deleted. |
| `updates_snapshot_timeout` | `600` | Seconds Proxmox may take to take or delete a snapshot. |
| `updates_snapshot_storage_warn` | `85` | Warn in the report when a storage that holds the VM's disks is more than this percent used. |
| `updates_allow_unsupported` | `false` | Try a release outside `updates_supported_releases`, within a known family. |
| `updates_allow_shared_become_password` | `false` | Allow the Vault admin password as the sudo password of a server in `other_servers`. |
| `updates_max_fail_percentage` | `0` | Share of started servers that may fail before no further one starts. |
| `updates_serial` | `25%` | The most servers in a wave: a number (1 to 9999) or a percentage of the servers being updated. Read from the first server: set it for all. |
| `updates_group_max_parallel`, `updates_node_max_parallel` | `1`, `2` | The most servers of one update group in a wave, and the most that may reboot (`updates_reboot: if_required`) on one Proxmox node (0 to 99, 0 for no limit). Read from the first server: set them for all. |
| `updates_group` | `""` | The server's update groups: a name or a list (`^[a-z0-9][a-z0-9_.-]{0,62}\Z`, compared in lower case), with the Proxmox tags `usas-group-<name>` of a VM on the cluster. Groups only order the waves. |
| `updates_k8s_drain` | `true` | For a member of a Kubernetes cluster (in a `k8s_<cluster>_servers` or `_agents` group): cordon and drain its node before a reboot (a server that holds the VIP also hands it to another server first), uncordon it once it's back ([updates.md](updates.md#kubernetes-members)). `false` reboots it without either. |
| `updates_k8s_drain_timeout`, `updates_k8s_ready_timeout` | `300`, `300` | Seconds a drain may take (a drain that doesn't finish uncordons the node and fails the server, unrebooted), and seconds to wait for the node to be Ready again after its reboot. |
| `updates_k8s_node_name` | the inventory name | The node's name in Kubernetes. |
| `updates_k8s_wait_longhorn`, `updates_k8s_longhorn_timeout` | `false`, `1800` | After uncordoning a member, wait until every attached Longhorn volume is `healthy` again before the next wave; fail the server after that many seconds. |
| `updates_notify` | `on-change` | When to notify: `on-change`, `always` or `only-on-error`. |
| `updates_notify_mail` | `unattended_upgrades_mail` | Mail the run's summary here, through `mail_relay_host` (with `mail_relay_port`, `mail_relay_tls`, `mail_relay_from`, `mail_relay_user`, `mail_relay_password`) from the control node, with the relay's certificate checked. |
| `updates_webhook_url`, `updates_webhook_format` | `""`, `text` | POST the summary to this http(s) URL (normally from the Vault), as `text` or `json`, as for Fail2Ban. |
| `updates_report_dir` | `reports/updates` in the checkout | Where `<run id>.json` and `<run id>.txt` are written on the control node (`0600`, in a `0700` folder). |

### Networks

Every VM has a first network card, `net0`, and up to 31 more from `vm_extra_nics`. Each card gets a fixed
MAC address (`net_mac` or a card's `mac`, otherwise one derived from the host name, the VM ID and the card
number under Proxmox's prefix `BC:24:11`, so a VM created again keeps it), and the installed system matches
each card by that MAC address rather than by interface name. In the installed system's netplan
configuration, `net0` is `primary` and the others are named like their Proxmox cards (`net1`, `net2`, ...).

`net0` is static (`ansible_host`, `net_prefix`, `net_gateway`, `net_dns`, `net_search`) or, with
`net_mode: dhcp`, configured by DHCP. DHCP identifies the card by its MAC address (`dhcp-identifier: mac`), so
an address reserved for that MAC address on the DHCP server is the one both the installer and the installed
system get. Unless `ansible_host` is set, provisioning waits for the installed system's guest agent (the
`qemu-guest-agent` package, enabled on the VM) to report the address of the card with `net0`'s MAC address,
up to `net_dhcp_timeout` seconds, prints it, and uses it as `ansible_host` for the rest of the run. The
baseline playbook does the same when it runs on its own. The API token needs `VM.GuestAgent.Audit` on
Proxmox VE 9 or `VM.Monitor` on Proxmox VE 8 for that ([installing.md](installing.md#2-create-the-proxmox-api-token));
provisioning checks it before it creates such a VM, because a VM whose address can't be read after the install
never has its host key trusted and must be deleted and created again.
Only an IPv4 address that matches `provision_ipv4_pattern` and isn't link-local is used: the guest reports it,
so it is treated as untrusted. The new VM's host key is trusted for that address right after the install;
if DHCP later gives the server another address, SSH refuses it until its key is in `known_hosts` for the new
address, so reserving the address is the easier way.

Each item of `vm_extra_nics` is a mapping with these keys:

| Key | Default | Meaning |
| --- | --- | --- |
| `mode` | `static` | `static`, `dhcp`, or `none` (the card is attached and up, without an IPv4 address, even where its network has a DHCP server; IPv6 only link-local). |
| `bridge` | `pve_bridge` | The Proxmox bridge (letters, digits, `.`, `_` or `-`, at most 15). |
| `vlan` | none | VLAN tag, 1-4094. |
| `model` | `vm_nic_model` | The card's model. |
| `mac` | derived | The card's MAC address (unicast). |
| `mtu` | the bridge's | MTU, 576-9216, set on the Proxmox card and in the guest; `virtio` cards only. |
| `address`, `prefix` | (required for `static`) | The card's IPv4 address and prefix length, 1-32. |
| `gateway` | none | A default route through this card (`static` only). Then set `net_gateway: ""` for the host. |

A `dhcp` card in `vm_extra_nics` takes neither the default route nor DNS servers from DHCP, and extra cards
are `optional`, so booting doesn't wait for them. There must be exactly one IPv4 default route: a check stops
provisioning otherwise. The extra cards have no IPv6 address but the link-local one ([IPv6](#ipv6)). A card that
should get its address from DHCP needs `mode: dhcp`; with `none` it gets none, on every supported system (on the
RHEL family from a cloud image, the first boot turns its IPv4 off, below).

#### IPv6

`net0` can have an IPv6 address as well as its IPv4 one. Ansible, the guest agent's address and the host keys
stay IPv4 (`ansible_host`). `net6_mode` chooses:

- `none` (the default): only the link-local address. The card ignores the router's announcements, so a network
  that announces a prefix gives the server neither an address nor a route.
- `auto`: an address from the router's announcements (SLAAC) and the default route they announce. DHCPv6 isn't
  set up, and with announcements that set neither flag (plain SLAAC) the server never starts it. But on every
  supported system the network service starts DHCPv6 when the announcements set the managed flag (it then asks
  for an address too) or the other-configuration flag (DNS and similar settings only), and nothing the project
  writes can stop it:
  - Ubuntu 22.04, 24.04 and 26.04 and Debian 12 and 13 (netplan, then systemd-networkd): networkd's
    `DHCPv6Client=` defaults to on, and netplan (0.106 to 1.2) has no setting for it; `dhcp6: false` doesn't
    cover what the announcements trigger.
  - The RHEL family, releases 9 and 10 (NetworkManager 1.54 and 1.58): its `auto` method follows the flags, and
    it has no setting that leaves DHCPv6 out.

  On a network whose router sets either flag and where the VMs mustn't use DHCPv6, use `static`.
- `static`: `net6_address` with `net6_prefix`, and with `net6_gateway` a default route (`::/0`) through it. The
  router's announcements are ignored.

Provisioning refuses an unknown mode, an address without `static` or `static` without one, a malformed address,
gateway or DNS server, and a prefix outside 1-128. The address, the gateway and the DNS servers may not be the
unspecified address (`::`), the loopback (`::1`) or a multicast address (`ff00::/8`), however they are written; a
link-local gateway (`fe80::1`, without a `%interface` zone) is fine. The web UI refuses the same values. The extra cards always ignore the router's announcements and
take no IPv6 keys. The check for exactly one default route counts IPv4's only; IPv6's is `net6_gateway`'s or the
router's.

How the installed system is told, per family (checked on the real images by `tests/cloud-image-boot.sh`):

- Ubuntu's installer and cloud-init on Ubuntu's and Debian's cloud images write netplan, which keeps
  `accept-ra` as given: `true` for `auto`, `false` otherwise; DHCPv6 (`dhcp6`) is off on every card.
- On the RHEL family cloud-init writes NetworkManager's settings (ifcfg files on release 9, keyfiles on 10),
  which have no `accept-ra`. There `auto` is written as `dhcp6: true`, which cloud-init turns into
  NetworkManager's `auto` method (the announcements, and DHCPv6 only if they ask for it), and `static` as the
  address. A card with no IPv6 address in the configuration would still take the announcements, so the first
  boot's user-data sets every card without IPv6 (`none`, and every extra card) to NetworkManager's
  `link-local` method with `nmcli`. The same command turns IPv4 off (`ipv4.method disabled`) on every extra
  card with `mode: none`: where cloud-init writes keyfiles (AlmaLinux 10), a card with neither DHCP nor an
  address gets no IPv4 settings, which NetworkManager takes as DHCP. It finds each card's saved settings by
  the card's MAC address, connected or not, and if it can't find or change them it fails, so cloud-init records
  an error for that first boot (in `/var/lib/cloud/data/result.json`, `/var/log/cloud-init.log` and
  `/var/log/cloud-init-output.log`, which names the card, and on the VM's console during that boot).
  Provisioning reads `result.json` once the VM is up and stops with a message that lists the errors and points
  to those logs. A rerun skips the VM, as it exists: fix it by hand, or delete it in Proxmox and run again. The
  settings apply from the next boot, the first one after the setup.

The firewall's rules aren't bound to an interface: SSH and every `firewall_allow` rule are open on every card,
VLANs included. To allow SSH from one network only, set `firewall_ssh_sources`, and use `from` in `firewall_allow`.

### Disk layouts

`autoinstall_storage_layout` picks how the Ubuntu installer lays out the system disk (a cloud image comes with
its own layout, and the setting doesn't apply to it):

- `lvm` (the default): the installer's own LVM layout. The EFI system partition, /boot, and one volume group
  `ubuntu-vg` with a single volume for / that takes all of it (`sizing-policy: all`).
- `direct`: partitions, no LVM.
- `zfs`: the installer's ZFS layout.
- `lvm-split`: the EFI system partition (1 GB) and /boot (2 GB, ext4, not encrypted), then the volume group
  `ubuntu-vg` on the rest of the disk (on LUKS2 with `vm_disk_encryption`), with one ext4 volume for each folder
  in `autoinstall_lvm_volumes`:

  | Key | Folder | Mount options | Default size (GB) |
  | --- | --- | --- | --- |
  | `root` | / (required, at least 5 GB) | `defaults` | 10 |
  | `var` | /var | `nodev,nosuid` | 6 |
  | `var_log` | /var/log | `nodev,nosuid,noexec` | 3 |
  | `var_log_audit` | /var/log/audit | `nodev,nosuid,noexec` | 1 |
  | `tmp` | /tmp | `nodev,nosuid,noexec` (no `noexec` with `autoinstall_tmp_noexec: false`) | 2 |
  | `home` | /home | `nodev,nosuid` | 2 |
  | `swap` | a swap volume | | 2 |

  Each size is a whole number of GB, at least 1. A folder left out of the mapping lives on the nearest folder
  above it that has a volume, / at the latest: with `{root: 10, var: 6}`, /var/log and /var/log/audit take /var's
  6 GB, and /tmp and /home take /'s. Without `swap` the server has no swap at all (the installer's swap file is
  turned off too): `{root: 20}` alone is a 20 GB root and nothing else. The folders keep the owners and permissions Ubuntu gives them (/tmp `1777`,
  /var/log/audit `0700`, both `root`). The volumes may add up to at most `vm_disk_gb` minus 4 (the boot
  partitions, the partition table and the LVM and LUKS headers); what they leave stays free in the volume group.
  Provisioning refuses, before anything is created, a mapping with an unknown key, without `root`, with a size
  that isn't a whole number of GB of at least 1, or that doesn't fit the disk (the message gives the sum).
  The default needs 30 GB, so it fits the default 32 GB disk, leaving 3 GB free in the volume group. Give /var
  more for Docker or Kubernetes, whose images and volumes live there.

  To grow a volume later, from the free space in the group, on the running server: check what is free with
  `sudo vgs ubuntu-vg` (`VFree`; about 3 GB with the defaults on a 32 GB disk), then add at most that, for
  example `sudo lvextend --resizefs -L +1G ubuntu-vg/var` (ext4 grows while mounted). To grow the group itself,
  make the VM's disk bigger in Proxmox, then grow the last partition and its physical volume:
  `sudo growpart /dev/sda 3` and `sudo pvresize /dev/sda3` (with `vm_disk_encryption`, `sudo cryptsetup resize
  dm_crypt-0` in between, and `pvresize /dev/mapper/dm_crypt-0`). Shrinking an ext4 volume needs it unmounted and
  isn't covered here.

### Disks and placement

Each item of `vm_extra_disks` is a mapping with these keys (up to 29 disks):

| Key | Default | Meaning |
| --- | --- | --- |
| `size_gb` | (required) | Size in GB, 1-65536. |
| `storage` | `pve_storage` | The Proxmox storage for the disk (it must allow disk images on the VM's node). |
| `label` | (required) | The file system's label, and the disk's serial `usas-<label>`: lowercase letters, digits, `-` and `_`, at most 12, starting with a letter or digit. Each disk's differs. |
| `mount` | (required) | Where it's mounted: an absolute path of plain names, not a system folder (`/`, `/etc`, `/usr`, `/var`, `/var/lib`, `/home`, ...). Each disk's differs. |
| `fs` | `ext4` | `ext4` or `xfs`. |

`provision-vms.yml` adds the disks, empty, after the install has powered the VM off, in the same API call that
removes the installer's CD-ROMs, so the installer never sees them and can't put the system on one. They are
added to new VMs only: for an existing VM, add the disk in Proxmox with the serial `usas-<label>` (or leave it
out of `vm_extra_disks`). The baseline (`data_disks` role, tag `data_disks`) finds each disk by its serial
(the `SERIAL` column of `lsblk`; Proxmox names `/dev/disk/by-id`'s links after the drive, not the serial), formats it only while `blkid` finds nothing on it,
and mounts it by label with `nofail`, so a missing disk doesn't stop the server from booting. A disk that holds
anything else (another file system or label, or a partition table) is left as it is and the run stops, naming
what it found. A disk that isn't attached stops the run too.

Servers that share a `vm_spread_group` (for example a Kubernetes cluster's servers, so one node going down
takes only one of them) must have their VMs on different nodes. `provision-vms.yml` checks this before
anything is created, for every server in the inventory with that group, including those `--limit` leaves out.
An existing VM counts on the node it runs on now, which may not be its `pve_node` after a migration. It's a
check, not a Proxmox HA rule: the token has no privilege to make one. To keep the VMs apart when HA moves them
too, add an HA node affinity rule (Proxmox VE 9) or HA group (Proxmox VE 8) for them by hand.

The web UI's Servers page has a field for each (**Extra disks**, **Spread group**), checked against the same
formats. A value it can't show (a template, say) set by hand in `hosts.yml` is kept as written until one is
entered there, and so is any value set by hand that the page leaves as shown, in the form it was written in
(plain, so Ansible fills in a template, or `!unsafe`); see
[Values set by hand](web-ui.md#values-set-by-hand). `host_vars/<server>.yml` next to the inventory still works, and applies over `hosts.yml`: the UI
never writes that folder, and the page notes a field whose variable is set there. The `k8s_*` groups are the
UI's own (Defaults, Kubernetes clusters), and it keeps what was set in them by hand.

### Kubernetes nodes

[kubernetes.md](kubernetes.md) walks through a cluster from the inventory to a running cluster, upgrades and
troubleshooting; this section and the next are the reference.

A server in a `k8s_<cluster>_servers` or `k8s_<cluster>_agents` group is a member of that cluster, and the
baseline's `kubernetes_node` role (tag `kubernetes`) prepares it for k3s. It doesn't install k3s. Servers in no
such group are left alone.

| Variable | Default | Meaning |
| --- | --- | --- |
| `k8s_node_ip` | `""` | The member's address on the cluster's network: an IPv4 address. Empty takes `ansible_host`, which must then be an IPv4 address too, so a server on DHCP needs this set. Every member's differs. |
| `k8s_api_sources` | `[]` | Who else may reach the Kubernetes API (6443/tcp) on the cluster's servers, besides its members: IPv4 addresses or networks (CIDR), or `any`, which means any IPv4 address (the API never opens over IPv6). Add the control node to run `kubectl` from it. |
| `k8s_flannel_backend` | `vxlan` | How pod traffic crosses between nodes: `vxlan` (8472/udp) or `wireguard-native` (51820/udp, encrypted). Set it for the whole cluster. |
| `k8s_longhorn_prereqs` | `false` | Longhorn's node prerequisites: the iSCSI initiator (`open-iscsi`, or `iscsi-initiator-utils` on the RHEL family) with `iscsid` running, the NFS client, the `iscsi_tcp` module, and `multipathd` (where it's installed) told to leave `sd*` disks alone. Turned off again, the module and `multipathd` files go; the packages stay. |

What the role does on each member:

- **Firewall:** each rule allows one port from one member's address, never a whole network: flannel's port
  (udp) and the kubelet's 10250/tcp from every other member; on a server also 6443/tcp from every other member
  and `k8s_api_sources`, and etcd's 2379:2380/tcp from the other servers. The one network the rules allow is k3s'
  own pod network (`10.42.0.0/16`): the kubelet's 10250/tcp on every member and, on a server, 6443/tcp, since
  pods reach the API through its service and metrics-server the kubelets with their own addresses. On UFW each rule
  carries the comment
  `usas-k8s <cluster>`; on firewalld they are rich rules in the default zone. A rule from an earlier run that the
  cluster no longer needs (a member that left or moved, the other flannel backend) is removed. firewalld's rich
  rules carry no comment, so there the role removes any rich rule on a k3s port (8472/udp, 51820/udp, 10250/tcp,
  6443/tcp, 2379-2380/tcp) that it doesn't need, except those `firewall_allow` adds; that includes IPv6 rich
  rules. k3s stays IPv4: the cluster's own rules are from its members' IPv4 addresses whatever their
  `net6_mode`, `any` in `k8s_api_sources` is written as `0.0.0.0/0` (an IPv4-only rule: UFW adds no IPv6 copy, and
  firewalld gets a `family="ipv4"` rule), and an IPv6 source on a k3s port comes only from `firewall_allow`. A rule
  from `any` that an earlier run added (on UFW with an IPv6 copy, on firewalld without a family) is replaced: the
  IPv4 rule goes in first, then the old rule's IPv6 part is removed. On firewalld, k3s' pod and
  service networks (`10.42.0.0/16`, `10.43.0.0/16`) are also sources of the `trusted` zone, as k3s documents:
  firewalld rejects forwarded traffic between interfaces in no zone, which is how pod traffic crosses between
  nodes, whatever the rich rules say. Pod traffic between nodes,
  and traffic to LoadBalancer addresses, is forwarded rather than delivered to the node, so it needs no rule of its
  own on UFW: its forward chains log it as blocked before flannel's own rules accept it.
- **Kernel:** the `br_netfilter` and `overlay` modules, loaded now and at boot
  (`/etc/modules-load.d/usas-kubernetes.conf`); `net.ipv4.ip_forward` and `net.bridge.bridge-nf-call-iptables`
  and `-ip6tables` set to 1 (`/etc/sysctl.d/91-usas-kubernetes.conf`). The run stops if `hardening_sysctl` or
  `hardening_sysctl_extra` sets one of them otherwise.
- **Swap** off now, and its `/etc/fstab` lines commented out.
- **Time:** the run stops unless a time service (chrony or systemd-timesyncd) runs, since etcd needs the
  servers' clocks in step.
- **The RHEL family:** k3s' SELinux policy (`k3s-selinux`, with `container-selinux`) from Rancher's stable
  repository. Rancher's signing key is checked against its pinned fingerprint before rpm trusts it, and dnf
  checks every package against it (`gpgcheck=1`); Rancher doesn't sign the repository's metadata, so
  `repo_gpgcheck` stays off. Rancher has no stable build for release 10 yet, so a member on AlmaLinux, Rocky
  Linux or CentOS Stream 10 is refused before anything changes.

A server that leaves every `k8s_*` group keeps what the role set up; remove its rules by hand
(`ufw status numbered`, `firewall-cmd --list-rich-rules`).

### Kubernetes clusters

`make kubernetes` (`playbooks/kubernetes.yml`) installs k3s on the members of every `k8s_<cluster>_servers` and
`k8s_<cluster>_agents` group, once the baseline has prepared them. It's a playbook of its own, not part of
`make site`. Set the cluster's variables for all its members, in the `group_vars` of a parent group of both
(`k8s_<cluster>`), and its two join tokens in the Vault.

| Variable | Default | Meaning |
| --- | --- | --- |
| `k8s_version` | `""` | The k3s release: one of the k3s catalog's (`roles/k3s/vars/catalog.yml`), required. |
| `k8s_api_vip` | `""` | The API's address on the LAN, an IPv4 address no other host has. kube-vip holds it on one server at a time (by ARP) and moves it when that server stops; the other members join through it, and it's in the API's certificate. Empty: no kube-vip, and every member joins through the first server's address. |
| `k8s_api_vip_interface` | `""` | The interface kube-vip puts the VIP on: in the cluster's group_vars for every server, in a server's `host_vars` for that server alone. Empty: each server's own interface for its default route, so servers whose cards have different names (`ens18` on Ubuntu's cloud image, `eth0` on AlmaLinux's and Rocky Linux's) need nothing set. A server without the interface it would use is refused before anything changes. |
| `k8s_lb_pool` | `""` | The addresses LoadBalancer services get from kube-vip's cloud provider: a range (`192.0.2.20-192.0.2.29`) or a network (`192.0.2.32/28`). Needs `k8s_api_vip` and `servicelb` in `k8s_disable`. |
| `k8s_tls_san` | `[]` | More DNS names or IPv4 addresses the API's certificate is valid for. |
| `k8s_disable` | `[servicelb]` | k3s' packaged components to leave out: any of `servicelb`, `traefik`, `local-storage`, `metrics-server`. |
| `k8s_server_taint` | `true` | Keep ordinary workloads off the servers (`CriticalAddonsOnly=true:NoExecute`); k3s' own add-ons still run there. |
| `k8s_secrets_encryption` | `true` | Encrypt Secrets in etcd. Changing it on a running cluster takes `k3s secrets-encrypt`, not just this setting. |
| `k8s_fetch_readonly_kubeconfig` | `false` | Write a kubeconfig of a read-only account to `k8s_readonly_kubeconfig` on the control node (0600). |
| `k8s_readonly_kubeconfig` | `<inventory dir>/kube/<cluster>-readonly.yaml` | Where. |
| `k8s_ready_timeout` | `300` | Seconds to wait for a node to be Ready after k3s starts. |
| `k8s_drain_timeout` | `300` | Seconds a node's drain may take during an upgrade (`--tags upgrade`). |

`k8s_node_ip` and `k8s_flannel_backend` ([Kubernetes nodes](#kubernetes-nodes)) apply here too: each member's
`node-ip` is its `k8s_node_ip` (or `ansible_host`), and the node's name in Kubernetes is its inventory name.

What the playbook does:

- **Checks first, on every member:** one cluster group each, every server of the cluster in the run (agents can be
  added with `--limit`), the settings and both tokens, the baseline's Kubernetes settings in place, and the k3s
  release a member already runs. Any failure stops the run before a member changes.
- **Installs** the binary to `/usr/local/bin/k3s` only if it matches the catalog's SHA-256 (the download is checked
  before it replaces anything), its systemd unit (`k3s`, or `k3s-agent` on an agent), and
  `/etc/rancher/k3s/config.yaml` (0600, root; the task logs nothing). A server gets both tokens; an agent only the
  agent token, so it can't join as a server.
- **Starts** the cluster on its first server (`cluster-init`; the first server that already has the cluster's data,
  if one has), waits until it's Ready and, with `k8s_api_vip`, until the API answers on the VIP. Then it joins the
  other servers **one at a time**: before a server joins, it must reach etcd's 2379 and 2380 and the API's 6443 on
  each server already in, and each of those its 2380; if one can't, the run stops naming both hosts and the port.
  Then the agents. Each waits until it's Ready.
- **kube-vip** (with `k8s_api_vip`) and its **cloud provider** (with `k8s_lb_pool`) are manifests in
  `/var/lib/rancher/k3s/server/manifests/` on every server, with their images by digest; k3s applies them. kube-vip
  is one DaemonSet per server (`kube-system/kube-vip-ds-<server>`), each pinned to its server and with that
  server's interface, all sharing one lease (`kube-system/plndr-cp-lock`). With `k8s_lb_pool`, kube-vip also
  announces the addresses the cloud provider hands out.
  A cluster built with 0.8.0 has a single DaemonSet instead, `kube-system/kube-vip-ds`, with one interface name for
  every server, from the same manifest: k3s deletes it as it applies the new one, so the VIP is unanswered for a
  few seconds until one of the per-server kube-vips (which share its lease) takes it.
- **Finally** it checks that every member is a Ready node and that kube-vip is ready on every server, then removes
  `kube-system/kube-vip-ds` if it's still there, and, with `k8s_fetch_readonly_kubeconfig`, writes the
  read-only kubeconfig: a ServiceAccount (`kube-system/usas-readonly`) bound to the `view` ClusterRole, plus reading
  nodes. Deleting its Secret (`usas-readonly-token`) revokes the token; the next run makes a new one.

The admin kubeconfig stays on the servers (`/etc/rancher/k3s/k3s.yaml`, 0600): use `sudo k3s kubectl` there. A
run without tags refuses a member that runs another release than `k8s_version`: moving a cluster to another
release is an upgrade (below). Turning kube-vip, the cloud provider or the read-only account off removes their
manifests, so k3s stops applying them, but what they made stays until you delete it (`sudo k3s kubectl delete
...`).

#### Upgrades

`make kubernetes-upgrade` (`playbooks/kubernetes.yml --tags upgrade`) moves each cluster to its `k8s_version`, one
node at a time. Set the new release in the cluster's `group_vars` and run it; `--tags upgrade` runs on its own
(with other tags the install would replace every member's binary at once).

- **Checks first, on every member,** as for an install, and then that it already runs k3s and that
  `k8s_version` is the same release, a newer patch or k3s build of its minor release, or the next minor
  (`v1.36.6+k3s1` → `v1.37.2+k3s1`). Going back to an older release, or skipping a minor, is refused before
  anything changes: go through the catalog's releases of each minor in turn.
- **The lock:** the run creates the ConfigMap `kube-system/usas-upgrade-lock` (its release and start time); the
  API refuses a second one, so a second run of the same cluster stops before it changes anything, naming the
  release and time of the one that holds it. The lock is removed when every node is upgraded. A run that
  fails leaves it: look at the cluster (`sudo k3s kubectl get nodes` on a server; a node may still be
  cordoned), then delete it (`sudo k3s kubectl --namespace=kube-system delete configmap usas-upgrade-lock`)
  and run the upgrade again, which leaves the members already on the release alone. Every member must be a
  Ready node before the run takes the lock.
- **Servers, one at a time, then the agents, one at a time.** For each member not on the release yet: cordon and
  drain its node (`k3s kubectl drain --ignore-daemonsets --delete-emptydir-data --timeout=<k8s_drain_timeout>s`)
  from another server (a cluster's only server drains itself). A server that holds the VIP (kube-vip's lease
  `kube-system/plndr-cp-lock`) first stops its kube-vip, so that another server takes the address, and the run
  waits until the API answers there, with k3s' certificate: restarting k3s alone would leave kube-vip running
  and the address on an API that's down (fleet updates hand it over the same way before a server's reboot,
  [updates.md](updates.md#kubernetes-members)). Then the new binary (only if it matches the catalog's SHA-256;
  relabelled for SELinux), a restart, and a wait until the node is Ready on the new release and, on a server,
  its etcd is healthy (`/readyz/etcd`) and the API answers on the VIP again. Then it's uncordoned.
- A pod that can't be evicted in time (a PodDisruptionBudget that doesn't allow it, a pod no controller manages)
  stops the upgrade with its node cordoned and the lock held.

#### Handing a cluster over to Argo CD (optional)

With `k8s_bootstrap_argocd: true`, the last step of `make kubernetes` (not of an upgrade) hands the cluster over to GitOps: on the
cluster's first server it installs [Argo CD](https://argo-cd.readthedocs.io/) and one **root Application** that
syncs every Application in a folder of a Git repository (an "app of apps", like
[homelab-kube](https://github.com/HoneyBearTech/homelab-kube)'s `bootstrap/root.yaml`). That's where USAS stops: it
never syncs, holds or deletes apps, and once Argo CD and the root Application are there, a later run leaves both as
they are. Argo CD then manages itself from Git (homelab-kube's `apps/argocd.yaml` adopts the release) and upgrades
are pull requests in that repository.

| Variable | Default | Meaning |
| --- | --- | --- |
| `k8s_bootstrap_argocd` | `false` | Install Argo CD and the root Application once the cluster is Ready. |
| `k8s_bootstrap_repo_url` | `""` | The Git repository: an `https://` URL (a DNS name or an IPv4 address, an optional port and a path), with no user name or password, query or fragment. Required when on. |
| `k8s_bootstrap_path` | `apps` | The folder in the repository with the Applications (`.` for its top; no `..`). |
| `k8s_bootstrap_revision` | `main` | The branch, tag or commit the root Application follows. |
| `k8s_bootstrap_repo_ca` | `""` | PEM certificates of the CA that signed the Git server's certificate, if it isn't a public CA: Argo CD trusts them for that server only. |
| `k8s_bootstrap_timeout` | `600` | Seconds Helm waits for Argo CD's pods. |

What it does, after every node is Ready:

- **Checks first, on every member, before anything changes:** the settings above (each against a pattern), and
  that Argo CD's pods have a node to run on: an agent, or `k8s_server_taint: false`.
- **Helm** ([pinned](dependencies.md) in the k3s catalog, `roles/k3s/vars/catalog.yml`) to `/usr/local/bin/helm`
  on the first server only, from an archive that must match the catalog's SHA-256; and **Argo CD's chart**
  (`argo-cd`, from Argo's chart repository), likewise checked. Both are kept in `/usr/local/lib/usas-argocd/`.
- **Installs Argo CD** with Helm as the release `argocd` in the namespace `argocd`, with the values
  homelab-kube's `apps/argocd.yaml` adopts it with: the UI's service a `LoadBalancer` (a `ClusterIP` one without
  `k8s_lb_pool`), Dex off, RBAC scopes `[email]` and no default policy. `k8s_bootstrap_repo_ca` adds the Git
  server's CA (`configs.tls.certificates`); an Argo CD Application that manages Argo CD itself must carry the same
  value, or its first sync removes it. Only if there's no Argo CD yet, or USAS' install of it didn't finish; Argo
  CD installed some other way (its Application type is there without that release) is left alone.
- **Creates the root Application** `argocd/root` (automated sync, pruning and self-heal) if it isn't there. If it
  is and follows another repository, folder or revision, the run says so and leaves it: change it in Git, or with
  `sudo k3s kubectl -n argocd edit application root`.
- It never reads, prints or deletes Argo CD's initial admin password. Read it on the first server, log in as
  `admin`, change it, then delete the Secret:

  ```sh
  sudo k3s kubectl -n argocd get secret argocd-initial-admin-secret -o jsonpath='{.data.password}' | base64 -d; echo
  sudo k3s kubectl -n argocd get service argocd-server     # EXTERNAL-IP is Argo CD's address
  sudo k3s kubectl -n argocd delete secret argocd-initial-admin-secret
  ```

A private repository needs read access for Argo CD: add it under **Settings → Repositories** in Argo CD (a
read-only deploy key) once it runs; the root Application syncs as soon as it can read it. Check mode skips this
step (Helm, the chart and the cluster's objects aren't there to compare with). Removing Argo CD is the GitOps
repository's business; homelab-kube's `docs/installing.md` ("Uninstalling") shows how.

**In the web UI**, the Defaults page's **Kubernetes clusters** section edits each cluster's variables above (with
the [Argo CD handoff](#handing-a-cluster-over-to-argo-cd-optional), and
`k8s_api_sources`, `k8s_flannel_backend` and `k8s_longhorn_prereqs` from the [node profile](#kubernetes-nodes))
as the `vars` of the group `k8s_<cluster>`, a child of `servers`, and sets its two join tokens. The Servers
page's **Kubernetes cluster** and **Kubernetes role** columns (server, agent or none) put a server into
`k8s_<cluster>_servers` or `k8s_<cluster>_agents`. What the UI has no field for is kept as it was when it saves:
other variables of `k8s_<cluster>` (and values it can't show, such as a template), the member groups' own
`vars`, their hosts' variables, other child groups, and members that aren't on the Servers page; a cluster
group written under `all` instead of `servers` stays there. The Run page runs `kubernetes.yml` for one cluster
([the web UI](#the-web-ui)).

### Vault variables

| Variable | Used by | Meaning |
| --- | --- | --- |
| `vault_admin_password` | `admin_password` (and `ansible_become_password` if passwordless sudo is off) | The admin account's password. |
| `vault_pve_api_token_id` | `pve_api_token_id` | The token's name, without `user@realm!`. |
| `vault_pve_api_token_secret` | `pve_api_token_secret` | The token's secret. |
| `vault_mail_relay_password` (optional) | `mail_relay_password` | The mail relay's password. |
| `vault_fail2ban_webhook_url` (optional) | `fail2ban_webhook_url` | The ban webhook's URL, which usually holds a token. |
| `vault_disk_passphrase` (optional) | `vm_disk_passphrase` | The disk encryption passphrase, also the recovery key at the console. |
| `vault_k8s_token_<cluster>`, `vault_k8s_agent_token_<cluster>` (for each Kubernetes cluster; a `-` in its name is `_` here) | `playbooks/kubernetes.yml` | The cluster's join tokens, for its servers and for its agents: two different values, each made with `openssl rand -hex 32` (32 to 128 letters and digits), or by the web UI's "Make a token and show it once" (Python's `secrets.token_hex(32)`). The playbook never makes them. |
| `vault_become_password_<group>` (optional, any name you choose) | `ansible_become_password` of a group in `other_servers` | That group's own sudo password, for the updates playbook. |

### Commands

| Command | Playbook | Hosts | Effect |
| --- | --- | --- | --- |
| `make prepare-node` | `playbooks/prepare-node.yml` | `proxmox_nodes` | Optional, once, as root: create `pve_ssh_user` (no password, no sudo, its `authorized_keys`), install `xorriso`, `gpgv` and `acl`, hand it the work directory, add an ACL entry for it on each ISO storage's folder, and record those folders in `/etc/ubuntu-server-auto-setup/iso-dirs.json`. |
| `make build-installer` | `playbooks/build-installer.yml` | `servers` and `proxmox_nodes` (to plan, through the API), then `pve_iso_build` | Download, verify and remaster the Ubuntu ISO on the nodes the servers use: once per shared ISO storage, on each node for a node-local one (with no server in the run, on each node in it). Changes only the nodes' ISO storage and `xorriso`. |
| `make provision` | `playbooks/provision-vms.yml` | `servers` | Create and install each VM whose `pve_vmid` doesn't exist. Erases the new VM's disk only. |
| `make baseline` | `playbooks/baseline.yml` | `servers` | Apply the baseline. Changes users, SSH, the firewall, Fail2Ban, packages and update settings, and the optional hardening and notifications you turn on. |
| `make keys` | `playbooks/baseline.yml --tags ssh_keys` | `servers` | Sync the admin account's authorized keys only. |
| `make site` | `playbooks/site.yml` | all | The three playbooks in order. |
| `make updates-check` | `playbooks/updates.yml --check` | `servers`, `ubuntu_servers` and `other_servers` | Report the pending updates, held, phased and excluded packages, the automatic-update setup and pending reboots of each server, to the screen and `updates_report_dir`. Changes no server (it refreshes the package lists). |
| `make updates` | `playbooks/updates.yml` | `servers`, `ubuntu_servers` and `other_servers` | Install the updates and, with `updates_reboot: if_required`, reboot the servers that need it, then check their health; a wave at a time ([waves](updates.md#waves)). Never changes a server's configuration. Fails if a server failed or couldn't be reached. |
| `make kubernetes` | `playbooks/kubernetes.yml` | the `k8s_<cluster>_servers` and `_agents` groups | Install k3s on each cluster's members and start it: the first server, the others one at a time, then the agents ([Kubernetes clusters](#kubernetes-clusters)). Changes the binary, its unit, its configuration and kube-vip's manifests; refuses a member on another k3s release. With `k8s_bootstrap_argocd`, installs Helm, Argo CD and the root Application on the first server, once ([Handing a cluster over to Argo CD](#handing-a-cluster-over-to-argo-cd-optional)). |
| `make kubernetes-upgrade` | `playbooks/kubernetes.yml --tags upgrade` | as `make kubernetes` | Move each cluster to its `k8s_version`, forward one minor release at a time, under a lock in the cluster: the servers one at a time, then the agents, each drained, the VIP handed to another server first, uncordoned once Ready ([upgrades](#upgrades)). Changes the binary and restarts k3s, one member at a time. |
| `make test-updates` | none | none | The updates playbook's integration tests (`OS=debian-12` or `OS=ubuntu-24.04` picks the release). |
| `make catalog` | none (`tools/update_os_catalog.py`) | none | For maintainers: pin the newest build of every supported release in the OS catalog, checking the vendors' signatures (needs `gpgv`). Writes `roles/os_catalog/vars/catalog.yml` only. |
| `make catalog-check` | none (`tools/update_os_catalog.py --check`) | none | Check every image the catalog pins against the vendors again (signature, checksum, still downloadable) and list newer builds. Exit code 1 if a pin fails. |
| `make k3s-catalog` | none (`tools/update_k3s_catalog.py`) | none | For maintainers: add the newest patch release of k3s' two newest minor lines to the k3s catalog, with the checksums k3s publishes, pin the newest kube-vip and cloud provider images by digest, and the newest Helm by the checksums in its signed files (checked with `gpgv` against the keys in `tools/k3s-catalog-keys/`). Keeps the k3s releases and the Argo CD chart already pinned; `CHART=<version>` or `CHART=newest` pins another chart, by the checksum in its signed provenance file. Writes `roles/k3s/vars/catalog.yml` only. |
| `make k3s-catalog-check` | none (`tools/update_k3s_catalog.py --check`) | none | Check every pin in the k3s catalog against upstream again (checksum, signature where upstream signs, still downloadable, digest) and list newer releases. Exit code 1 if a pin fails. |
| `make deps`, `make lint`, `make syntax`, `make catalog-test` | none | none | Development and setup (see [CONTRIBUTING.md](../CONTRIBUTING.md)). |

`LIMIT=` becomes `--limit` (for `build-installer`, a node builds only if it is in the limit too), `ARGS=` is passed to `ansible-playbook` unchanged,
and `INVENTORY=` selects the inventory file. The baseline's roles are tagged `common`, `firewall`, `ssh`,
`fail2ban` and `hardening`, so `ARGS="--tags firewall"` runs one of them. Exit codes are `ansible-playbook`'s: 0 on success,
non-zero on any failed or unreachable host (for `updates`, busy, skipped and unsupported servers don't count). `--check --diff` is supported by the baseline and by `updates.yml` (where `--check` is the report-only mode) (provisioning
needs to really create the VM, so it isn't meaningful there).

### The cluster inventory

`plugins/inventory/usas_pve.py`, enabled in `ansible.cfg`, reads a file whose name ends in `usas_pve.yml`. It
never follows a redirect from Proxmox, which would take the API token along: a redirect answer (301, 302, 303, 307
or 308) to any of its calls stops it, with a message to check `api_host` or `pve_api_host` and the port, even if
only that one call was redirected: when Ansible tries the cluster file again, the plugin refuses it without calling
Proxmox. Its options, all optional except `plugin`:

| Option | Default | Meaning |
| --- | --- | --- |
| `plugin` | (required) | `usas_pve`. |
| `api_host`, `api_port`, `api_user`, `api_token_id`, `api_token_secret`, `validate_certs` | the inventory's `pve_api_host`, `pve_api_port` (8006), `pve_api_user` (`ansible@pve`), `pve_api_token_id`, `pve_api_token_secret`, `pve_validate_certs` (true), with its group_vars and Vault | The Proxmox API connection. The secret can also come from `USAS_PVE_TOKEN_SECRET`. `api_host` and `pve_api_host` take a host name, with or without dots (`pve`, `pve.example.com`: each part 1 to 63 letters, digits or hyphens, not starting or ending with a hyphen, 253 characters at most, no dot at the start or end), an IPv4 address, or an IPv6 address in square brackets without a zone (`[fd00::1]`), quoted in YAML (`pve_api_host: "[fd00::1]"`), which otherwise reads it as a list. A value whose last part is all digits, or whose parts are all numbers (decimal, or hex written with `0x`), must be an IPv4 address. Anything else (a port, a path, a user name, spaces) stops the inventory before it calls Proxmox. `validate_certs` (left out, empty or `null`: the inventory's) and `pve_validate_certs` are read as the playbooks' modules read them: `true`, `yes`, `on`, `1`, `y`, `t` check the certificate and `false`, `no`, `off`, `0`, `n`, `f` don't, in any case, spaces around the word ignored (the numbers 1, 0, 1.0 and 0.0 too). Anything else stops the inventory before it calls Proxmox, as does a `pve_validate_certs` that is set but `null` or empty. |
| `ca_file` | the system's CAs | A CA bundle for the API's certificate. |
| `timeout` | `10` | Seconds per API call. Guest agents get at most 5 seconds each, 4 at a time, 15 seconds in all. |
| `cluster` | the name `/cluster/status` reports, or `pve` | The cluster's name in host key aliases (`^[a-z0-9][a-z0-9-]{0,31}\Z`). |
| `agent` | `true` | Ask running VMs' guest agents for their addresses and OS (`VM.GuestAgent.Audit`). |
| `nodes`, `tags_any`, `tags_all`, `pools`, `name_patterns`, `exclude` | `[]` | Filters, all of which a VM must pass: node names, tags (any or all), pools, shell globs of the Proxmox or inventory name, and VM IDs or names to leave out. |
| `exclude_addresses` | `[]` | Addresses a guest agent may report that are never a VM's own: IPv4 addresses, ranges `a-b` or networks. Every `/32` address, and the `k8s_api_vip` and `k8s_lb_pool` of the static inventory's `k8s_*` groups, are left out without being listed here: kube-vip puts them on whichever member holds them. |

It sets these host variables: `usas_pve_vmid`, `usas_pve_name`, `usas_pve_node` (the node the VM runs on now),
`usas_pve_tags`, `usas_pve_pool`, `usas_pve_hastate`, `usas_pve_status`, `usas_os_hint` (the guest's own
claim); for VMs outside the static inventory also `usas_pve_alias`, `ansible_ssh_extra_args`
(`-o HostKeyAlias=<alias>`), `ansible_control_path` and, unless the inventory gives one, `ansible_host`; and for
skipped VMs `usas_pve_skip_status` and `usas_pve_skip_reason`. Values from the cluster and its guests are never
templated. An inventory source that can't be parsed stops every playbook (`any_unparsed_is_failed`).
`make updates-check` and `make updates` add `inventory/pve.usas_pve.yml` when it exists (`CLUSTER_INVENTORY=`
names another file).

### The updates report

`updates.yml` writes `<run id>.json` (and a text summary, `<run id>.txt`) to `updates_report_dir` on the
control node, mode `0600`. The run ID is the start time and four random hex digits (`20261026T020000Z-3fa9`).
The JSON object has `run` (`id`, `mode`: `check` or `apply`, `started`, `finished`, in UTC), `summary` (a count
per status) and `hosts`, one object per server with: `host`, `status` (`updated`, `nothing`, `pending`,
`busy`, `skipped`, `unsupported`, `unreachable` or `failed`), `reason`, `os` (`facts`, `hint`, `warning`),
`installed_by_usas`, `scope`, `apt_upgrade`, `window`, `pending` (each `name`, `current`, `candidate`,
`suites`, `security`, `new`), `security_count`, `planned`, `upgraded` (each `name`, `from`, `to`), `held`,
`excluded`, `deferred`, `removals`, `reboot` (`expected`, `required`, `packages`, `done`, `held`, `why`),
`restart_services`, `auto_updates`, `health` (`status`, `problems`), `snapshot` (`status`: `off`, `taken`,
`removed` (taken, then deleted by `updates_snapshot_keep: 0`) or `none`; `name`, `node`, `reason` when there is
none, `warning`, `deleted`: the names of this playbook's older snapshots it deleted), `wave` (`number` from 1,
or 0 when the server wasn't planned; `of`, the number of waves; `groups`, its update groups; `ha`, whether
Proxmox HA manages the VM), `k8s` (`cluster` and `role`, `server` or `agent`, both empty for a server in no
Kubernetes cluster; `drain`, whether `updates_k8s_drain` is on; `drained` and `uncordoned`, whether this run
drained the node before its reboot and uncordoned it after; `from`, the server it was drained from; `longhorn`,
`healthy` once Longhorn's volumes were), `pve` (`vmid`, `node`, `name`, `alias`), `started` and `finished`.
Names and text in it come from the servers, after the checks described in [updates.md](updates.md#the-report);
new keys may be added in a minor release, and existing ones keep their meaning.

### The OS catalog

`roles/os_catalog/vars/catalog.yml` lists every release the project supports, each image pinned like a lock
file. `tools/update_os_catalog.py` writes it (don't edit it by hand) and reads it back; the roles load it as the
variable `os_catalog`. Each entry has:

| Field | Example | Meaning |
| --- | --- | --- |
| `id` | `ubuntu-26.04`, `debian-13`, `centos-stream-10`, `rocky-10`, `alma-10` | The release's name in the project. |
| `family` | `ubuntu`, `debian`, `rhel` | Which baseline tasks apply. |
| `name`, `version`, `codename` | `Debian`, `"13"`, `trixie` | For people (the codename is empty on the RHEL family). |
| `eol` | `"2030-06-30"` | When the vendor's support ends: standard support for Ubuntu, LTS for Debian, the end of life for the RHEL family. |
| `methods` | `autoinstall`, `cloud_image` | How it can be installed; `autoinstall` (the Ubuntu installer ISO) is Ubuntu only. |

Each method has `url` (HTTPS, on the vendor's host), `checksum` (`sha256:<hex>`, or `sha512:<hex>` where the
vendor publishes only SHA-512, as Debian does for cloud images), `file` (the name it is stored under on the
Proxmox node; cloud images end in `.qcow2`, as Proxmox's Import content requires), `build` (the point release or
the vendor's build serial) and `signed` (`true` when the vendor signs the checksum file the checksum came from and
the script checked that signature; `false` for CentOS Stream and Debian's cloud images, which are HTTPS only).
The 10 releases of the RHEL family need an x86-64-v3 CPU (AVX2, as on Intel Haswell or AMD Excavator and
later), except AlmaLinux 10: the catalog pins AlmaLinux's x86-64-v2 build of it, which also runs on older CPUs.
`build-installer.yml` downloads each image a server needs onto its node (the installer ISO into the ISO
storage, a cloud image into the same storage's Import folder), checked against that checksum.

### The web UI

The image `honeybeartech/ubuntu-server-auto-setup` on Docker Hub, mirrored to `ghcr.io/honeybeartech/ubuntu-server-auto-setup` (tags `X.Y.Z`, `X.Y` and `latest`, for
`linux/amd64` and `linux/arm64`) runs the web UI on port 8080 as UID 10001, with its data in the volume
mounted at `/data`. Publish the port on `127.0.0.1` only.

- **Pages**: overview, Proxmox, SSH key, defaults (with the [Kubernetes clusters](#kubernetes-clusters)),
  servers, hardening, VMs (the cluster's VMs, and check
  runs of the baseline or the updates playbook against the ones selected), updates (each server's newest
  updates result, the schedules, the `updates_*` settings), run, history, account. Each form
  field sets one of the [inventory variables](#inventory-variables) (or a [Vault variable](#vault-variables))
  and names it; defaults, help and accepted formats come from the roles. The HTTP paths are listed in
  [web-ui.md](web-ui.md#http-endpoints): page URLs, and the JSON API under `/api/` that the UI's own app
  uses. That API isn't a stable interface for other programs (use the inventory and `ansible-playbook`),
  except [the status API](#the-status-api).
- **Look**: a dark theme by default, light or the system's choice from the theme switch (kept in the
  `usas_theme` cookie).
- **Runs**: `build-installer`, `provision`, `baseline`, `site`, `keys`, `updates-check` and `updates`, with
  check mode, differences and a limit, the same as the [commands](#commands). From the VMs page: `baseline` in check mode (`--check
  --diff`) on up to 25 selected VMs, with `--tags` from a fixed list (`ssh_keys`, `common`, `firewall`,
  `ssh`, `fail2ban`, `hardening`) and a second inventory the UI writes (`runs/<id>.inventory.yml`). Exit
  status, logs and each host's result (`runs/<id>.hosts.json`, from `callback_plugins/usas_summary.py`) are
  kept in the run history. A check run that passed can be run for real once, within 30 minutes, with the
  same inventory, tags and pinned keys and no settings saved since. The VMs page also runs `updates.yml` the
  same way (`--check` first), with an extra-variables file (`runs/<id>.vars.yml`, every value `!unsafe`) of
  only `updates_scope` (`all` or `security`), `updates_reboot` (`never` or `if_required`), `updates_snapshot`
  and `updates_ignore_window` (`true` or `false`), and the hosts' `usas_pve_vmid`, `usas_pve_node`,
  `usas_pve_name`, `usas_pve_alias`, `usas_pve_tags` and `usas_pve_hastate` in its inventory, as the cluster
  inventory sets them. Every updates run from the UI sets `updates_report_dir` to `/data/updates/reports`,
  and `runs/<id>.hosts.json` then also holds each server's result (`updates`: status, packages, reboot,
  snapshot, wave). One run at a time, also across processes (a lock on `runs/.lock`). **Schedules** run the
  updates playbook in weekly windows from the container's own scheduler (`USAS_SCHEDULER`, on by default), or
  from the host with `docker exec <container> python -m usas_web updates --schedule <id>` (exit status 0 when
  the run, and an install schedule's update, succeeded; 1 otherwise; 2 for an unknown schedule).
  **Kubernetes**: from the Run page only, `kubernetes.yml` for one cluster (`--limit=k8s_<cluster>`) with
  `--tags install` or `--tags upgrade`, always in check mode first (`--check --diff`); a check that passed can
  be run for real once, within 30 minutes, with no settings saved since and the cluster's version and members
  unchanged, after a confirmation (for an upgrade, the version typed again). Every step is in the audit log.
  The UI never shows or offers a kubeconfig, never runs `kubectl` itself and never writes to a cluster other
  than through these runs.
- **Settings**: the environment variables `USAS_DATA_DIR`, `USAS_VAULT_PASSWORD_FILE`, `USAS_ALLOWED_HOSTS`,
  `USAS_SECURE_COOKIES`, `USAS_TRUSTED_PROXIES`, `USAS_SESSION_HOURS`, `USAS_PUBLIC_URL` (the address
  passkeys belong to), `USAS_PORT` and `USAS_SCHEDULER` (`on` or `off`, the updates schedules)
  ([web-ui.md](web-ui.md#settings)).
- **Sign-in**: the password, or passkeys (WebAuthn) added on the account page, with "Require a passkey" to
  turn the password off ([web-ui.md](web-ui.md#passkeys)).
- **Files in `/data`**: `inventory/hosts.yml` and `inventory/group_vars/all/vault.yml` are an ordinary
  inventory and Vault (the CLI can use them with `--vault-password-file /data/.vault-pass`); the UI also
  keeps `ssh/`, `pve-ca.pem`, `ca-bundle.pem`, `auth.json`, `passkeys.json`, `status-token.json`, `webui.json`,
  `audit.jsonl` (one JSON object per line: `time`, `event`, `session`, `client`, then the event's fields;
  rotated to `audit.jsonl.1` to `.3` at 5 MB), `schedules.json` (the updates schedules, `0600`),
  `updates/state.json` (each server's newest updates result), `updates/reports/` and `runs/` there
  ([web-ui.md](web-ui.md#what-is-stored-where)). The Kubernetes clusters are groups of `hosts.yml` and their
  join tokens are in the Vault ([Kubernetes clusters](#kubernetes-clusters)). Variables only the UI uses start with `webui_`
  (`webui_firewall_allow`, `webui_firewall_allow_host`, `webui_authorize_ui_key`; before 0.7.0 `webui_ufw_allow`
  and `webui_ufw_allow_host`, which the UI still reads).
- **Health**: `GET /healthz` answers `ok` without a sign-in; the image's `HEALTHCHECK` uses it.

### The status API

`GET /api/status` gives dashboards a short, read-only summary. It is off (404) until a token is made on
the account page, and takes the token only as `Authorization: Bearer usas_st_<43 characters>`. It is the
one stable interface of the web UI for other programs: `schema` goes up when a key changes meaning or goes
away; new keys can appear in any release, so ignore keys you don't know.

```json
{
  "schema": 1,
  "version": "0.9.0",
  "setup": {"done": 5, "total": 5},
  "running": {"playbook": "site", "check": false, "started": 1792750000},
  "last_run": {"playbook": "baseline", "check": false, "started": 1792740000, "status": "succeeded",
               "finished": 1792740600},
  "servers": {"total": 5, "pending": 1},
  "vms": {"running": 9, "total": 12},
  "fetched": 1792750030
}
```

| Key | Meaning |
| --- | --- |
| `schema` | The answer's version, `1`. |
| `version` | The USAS version (`dev` for images built from a checkout). |
| `setup` | The overview page's set-up steps: how many are done, of how many. |
| `running` | The run going now, or `null`: `playbook` (`build-installer`, `provision`, `baseline`, `site` or `keys`), `check` (check mode), `started` (Unix time). |
| `last_run` | The newest finished run, or `null`: the same keys plus `status` (`succeeded`, `failed`, `stopped` or `interrupted`) and `finished`. |
| `servers` | `total`: the servers in the inventory; `pending`: those whose VM ID isn't on the cluster yet (a provisioning run would create them), or `null` when the cluster can't be asked. |
| `vms` | The cluster's QEMU VMs (templates left out): `running` and `total`, or `null` until the Proxmox page has the API host and token, or when the cluster can't be listed. Counted at most once a minute. |
| `fetched` | When the answer was made (Unix time). |

It never holds host, node, cluster or VM names, addresses, VM IDs, run limits or logs, or any secret.
Other answers: `401` with `WWW-Authenticate: Bearer` (no, a malformed, a wrong, a replaced or a revoked
token), `404` (off), `429` with `Retry-After` (too many wrong tokens from that address, or more than 60 calls
a minute), `405` (any method but `GET`); each with `{"error": "..."}`. The host check and the HTTPS rule of
the pages apply. Cookies, sessions and CSRF tokens play no part in it.

## Interfaces the project uses

| System | From | Protocol and authentication | What for |
| --- | --- | --- | --- |
| Proxmox VE API (`https://<pve_api_host>:8006/api2/json`) | control node | HTTPS, API token (`PVEAPIToken=` header), certificate verified | List the cluster's nodes and each node's ISO storages (`/nodes`, `/nodes/<node>/storage`), list VMs, create, configure, start and watch them on their nodes; for a new server with `net_mode: dhcp`, check first that the token may ask its guest agent (`/access/permissions`); for servers with `net_mode: dhcp`, read `net0`'s MAC address from the VM's configuration and ask the guest agent's `network-get-interfaces` for its address (`VM.GuestAgent.Audit` on Proxmox VE 9, `VM.Monitor` on 8). A read whose connection drops (pveproxy restarting a worker) is retried up to 3 times, 5 seconds apart; any answer, an error included, is final. A VM creation whose connection drops is retried the same way, and the run carries on only with a VM of that ID that has the host's name and the description "Installed by ubuntu-server-auto-setup". A redirect is never followed: the calls the playbooks make themselves count it as a failed answer, without retrying or waiting (the updates playbook's two storage-space reads only leave out their warning). A redirect to an address `uri` can't read comes back without an HTTP code: the waits for a task and for a VM to power off stop at it too, and the other retried reads take it for a dropped connection. |
| Proxmox VE API, from the updates playbook (with `updates_snapshot`, or the cluster inventory) | control node | HTTPS, the same API token, certificate verified (`pve_validate_certs`) | `GET /cluster/resources?type=vm` (the VM's node and lock now), `GET /nodes/<node>/qemu/<vmid>/feature?feature=snapshot`, `GET .../config` (which storages hold its disks) and `GET /nodes/<node>/storage/<id>/status` (how full they are), with `VM.Audit` and `Datastore.Audit`; `GET`, `POST` (`snapname`, `description`, `vmstate=0`) and `DELETE .../qemu/<vmid>/snapshot[/<name>]` with `VM.Snapshot`, each followed by its task's status (`/nodes/<node>/tasks/<upid>/status`). Never rollback. The cluster inventory (`usas_pve`) reads `/cluster/resources`, VM configs and guest agents, as the VMs page does. Redirects are refused, as for creating VMs. |
| Proxmox VE API, read-only (the web UI's VMs page) | the web UI | HTTPS, the same API token, certificate verified as for the playbooks; 10-second timeout, 5 seconds per guest-agent call | `GET /version`, `/cluster/resources?type=vm`, `/nodes/<node>/qemu/<vmid>/config`, and the guest agent's `network-get-interfaces`, `get-osinfo` and `get-host-name` (`VM.GuestAgent.Audit` on Proxmox VE 9); before an updates run with a snapshot, `/access/permissions?path=/vms/<vmid>` (the token's own privileges) and `/nodes/<node>/qemu/<vmid>/feature?feature=snapshot`. The answers are cached in memory only; nothing is written to `/data`. |
| Proxmox VE nodes (each node the servers use) | control node | SSH as `pve_ssh_user` (root by default), key, host key checked (strictly, in a check before anything is built or created) | Install `xorriso` and `gpgv` (root only), build ISOs and seed ISOs, delete seed files. As root once, `prepare-node.yml` sets up another user. |
| `releases.ubuntu.com` (or `ubuntu_iso_base_url`) | Proxmox node | HTTPS, no authentication; the ISO must have the checksum the OS catalog pins. Only for a point release the catalog doesn't pin: `SHA256SUMS` and `SHA256SUMS.gpg` are fetched with a 30-second timeout and up to 3 retries when the connection fails (any answer from the server, an error included, is final), and `SHA256SUMS` is checked against Ubuntu's signature | The Ubuntu ISO (and, for an unpinned point release, `SHA256SUMS` and `SHA256SUMS.gpg`). |
| Vendor image indexes (`releases.ubuntu.com`, `cloud-images.ubuntu.com`, `cloud.debian.org`, `cloud.centos.org`, `dl.rockylinux.org`, `repo.almalinux.org`) | the maintainer's machine (`make catalog`) and CI (the weekly OS catalog workflow); never a playbook run | HTTPS only, from those hosts only (an image's existence check may follow a redirect to a vendor mirror, HTTPS only); signed checksum files are checked with `gpgv` against the fingerprints pinned in `tools/update_os_catalog.py` | Directory listings, checksum files and their signatures, to build and check the OS catalog. |
| GitHub's API, k3s', Helm's and Argo's chart releases (`api.github.com`, `github.com`, its asset hosts), `get.helm.sh` and GHCR (`ghcr.io`) | the maintainer's machine (`make k3s-catalog`) and CI (the weekly OS catalog workflow); never a playbook run | HTTPS only, from those hosts only; GHCR's anonymous pull token; in CI the workflow's read-only token, sent to GitHub's API only | Release lists, k3s' `sha256sum-<arch>.txt`, the images' digests, Helm's signed checksum files and the chart's signed provenance file, to build and check the k3s catalog. |
| k3s' releases (`github.com/k3s-io/k3s/releases`, redirecting to GitHub's asset host) | Kubernetes members | HTTPS, no authentication; the binary must have the SHA-256 the k3s catalog pins | The k3s binary. |
| `ghcr.io` and the registries k3s pulls its own images from (`docker.io/rancher/...`) | Kubernetes members (containerd) | HTTPS, no authentication; kube-vip's and the cloud provider's images by the digest the catalog pins, k3s' own images by the tags its release names | Container images. |
| `get.helm.sh` and Argo's chart releases (`github.com/argoproj/argo-helm/releases`) | a cluster's first server, with `k8s_bootstrap_argocd` | HTTPS, no authentication; Helm's archive and the chart must have the SHA-256 the k3s catalog pins | Helm and Argo CD's chart. |
| `quay.io`, `ghcr.io`, `ecr-public.aws.com` and the other registries Argo CD's chart names | Kubernetes members (containerd), with `k8s_bootstrap_argocd` | HTTPS, no authentication; images by the tags the pinned chart names | Argo CD's images. |
| The Git repository in `k8s_bootstrap_repo_url` | Argo CD, in the cluster | HTTPS; public CAs, or `k8s_bootstrap_repo_ca` for that server only; credentials only if the owner adds them in Argo CD | What the root Application syncs. Read by Argo CD, never by USAS. |
| `rpm.rancher.io` | Kubernetes members on the RHEL family | HTTPS; packages signed by Rancher's key, pinned by fingerprint (`gpgcheck=1`), metadata unsigned | `k3s-selinux`. |
| Kubernetes members | control node | SSH as `admin_user`, key; sudo. The tokens go only into each member's `config.yaml` | Install, start and upgrade k3s; `k3s kubectl` on the servers, as root, to wait for nodes, read the read-only account's token, take and release the upgrade lock, and cordon, drain and uncordon nodes; `k3s crictl` on a server to stop its kube-vip before its upgrade. The updates playbook too, for its drains: `k3s kubectl` on a server of the cluster (`cordon`, `drain`, `uncordon`, reading the node, kube-vip's lease and, with `updates_k8s_wait_longhorn`, Longhorn's volumes), `k3s crictl` on a server that holds the VIP to stop its kube-vip before its reboot, and HTTPS to the API on the VIP from another server; what it reads is parsed by patterns and cut, like every report value. |
| `github.com/<github_user>.keys` | control node | HTTPS, no authentication | The public SSH keys to authorize. |
| Servers | control node | SSH as `admin_user`, key; sudo | The baseline. |
| VMs picked on the VMs page that aren't servers in the inventory | the web UI | SSH as the user chosen for each VM, with the UI's key; passwordless sudo; host keys pinned per cluster and VM ID (`HostKeyAlias=usas-<cluster>-<vmid>`, `StrictHostKeyChecking=yes`), after the user compared the scanned fingerprints with the VM's console | The baseline or the updates playbook, in check mode first; for real only after that check passed and the user confirmed it. `ssh-keyscan` on the address and port the user chose, to show the fingerprints. |
| Ubuntu and Debian archives | servers, Proxmox nodes | APT over HTTP(S) with Ubuntu's/Debian's signed repository metadata | Packages and updates. |
| PyPI, Ansible Galaxy | control node (`make deps`), image build | HTTPS; the image installs hash-pinned packages | Ansible, the Python packages and the collections. |
| Docker Hub (`docker.io`), or its mirror GitHub Container Registry (`ghcr.io`) | Docker on the operator's machine | HTTPS; the image is signed (cosign) in both | The container image. |
| Docker Hub API | the release workflow | HTTPS, an access token held in the `release` environment (version tags only) | Pushing the image and its description. |
| The browser | the operator | HTTP on `127.0.0.1` (or HTTPS through a proxy), the password or a passkey (WebAuthn), session cookie | The web UI. |
