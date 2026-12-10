# Security requirements

This page says what you can and cannot expect from ubuntu-server-auto-setup in terms of security. The
reasoning behind it (threat model, trust boundaries, design principles and how common weaknesses are
countered) is in the [assurance case](assurance-case.md). To report a vulnerability, see
[SECURITY.md](../SECURITY.md).

## Intended use

The playbooks are meant to be run by an administrator, from a control node they trust, against Proxmox VE
nodes and servers they own, on a private network. The control node holds the inventory, the Vault
and the SSH keys that reach every server and the Proxmox nodes (as root, unless you set up a [node user of
its own](#the-proxmox-node-user-optional)), so it is as sensitive as those systems. With the container
image, the control node is the container: its web UI is meant for one administrator on the same machine
(`127.0.0.1`), and its data volume holds the same secrets. The rest of this page assumes that use, with the
defaults and the advice in the README's "Running it securely" section and in [web-ui.md](web-ui.md#security).

## What the project is designed to guarantee

**Secrets**

- The admin password and the Proxmox API token are read from an Ansible Vault file that is gitignored, and
  never written to the repository. Tasks that handle the token or the password hash hide their arguments
  and results from the output (`no_log`).
- The admin password leaves the control node only as a salted SHA-512 crypt hash. On the Proxmox node the
  hash exists only in the per-host seed files (directory `0700`, files `0600`, owned by the user the
  playbooks log in as: root, or the node user) for the duration of provisioning; the seed ISO and its
  directory are deleted once the installer (or a cloud image's first boot) has finished. On a server installed
  from a cloud image, cloud-init's root-only copies of the hash under `/var/lib/cloud` are deleted by the
  baseline (it can't read them again: the seed disabled cloud-init for later boots).
- The API token is sent only to the Proxmox API, over HTTPS with certificate verification on by default
  (`pve_validate_certs: true`). The playbooks' own API calls (`ansible.builtin.uri`, `follow_redirects: none`)
  and the cluster inventory never follow a redirect, which would take the token to wherever it points: another
  host or port, or plain HTTP. The Proxmox module the playbooks use and the web UI do follow one, but drop the
  token when it changes the host, the port or `https` to `http`.
- The disk encryption passphrase (`vault_disk_passphrase`, only with `vm_disk_encryption`) is written only
  into the same per-host seed files as the password hash, which are deleted after the install. It is
  checked against its pattern into a plain true/false, so no task's output can hold it, and the task that
  renders the seed stays hidden even with `pve_hide_secrets: false`. The installer reads it into its own
  RAM; the copy Ubuntu's installer keeps of its configuration on the new, encrypted disk is deleted as soon
  as the VM first boots.

**Downloads**

- **The OS catalog** (`roles/os_catalog/vars/catalog.yml`) pins every image the project installs by URL and
  checksum, like a lock file, and is reviewed like code: it changes only through a pull request. The
  maintainer builds it with `tools/update_os_catalog.py`, which reads the vendors' indexes over HTTPS from
  their own hosts only and, where a vendor signs its checksum file, checks that signature with `gpgv` against
  a key whose full fingerprint is pinned in the script (the keys are in `tools/os-catalog-keys/`, never fetched
  at run time):

  | Images | Signed checksum file | Key (fingerprint) |
  | --- | --- | --- |
  | Ubuntu installer ISOs | `SHA256SUMS` + `SHA256SUMS.gpg` | Ubuntu CD Image Automatic Signing Key (2012), `8439 38DF 228D 22F7 B374 2BC0 D94A A3F0 EFE2 1092` |
  | Ubuntu cloud images | `SHA256SUMS` + `SHA256SUMS.gpg` | UEC Image Automatic Signing Key, `D2EB 4462 6FDD C30B 513D 5BB7 1A5D 6C4C 7DB8 7C81` |
  | Rocky Linux 9 / 10 | per image `.CHECKSUM` + `.CHECKSUM.asc` | `21CB 256A E16F C54C 6E65 2949 702D 426D 350D 275D` / `FC22 6859 C086 0BF0 DDB9 5B08 5B10 6C73 6FED FC85` |
  | AlmaLinux 9 / 10 | `CHECKSUM` + `CHECKSUM.asc` | `BF18 AC28 7617 8908 D6E7 1267 D36C B86C B86B 3716` / `EE6D B7B9 8F5B F5ED D9DA 0DE5 DEE5 C11C C2A1 E572` |
  | CentOS Stream 9 / 10, Debian 12 / 13 cloud images | none published: the checksum is taken over HTTPS only, and the entry says `signed: false` | none |

  The Rocky and Alma fingerprints are the ones the vendors list at rockylinux.org/keys and
  almalinux.org/security; the Ubuntu ones are Ubuntu's published CD image and cloud image signing keys. CI
  runs the same check on every pull request that changes the catalog, and weekly, when it also opens an issue
  if a pinned image is gone or a newer build is out. A run on your nodes checks only the pinned checksum, so a
  mirror can't swap the image, and nothing in a run depends on a key or an index fetched that day.
- The Ubuntu ISO is downloaded over HTTPS and must have the checksum the catalog pins; a copy already in the
  ISO storage is kept only if it has it. A mismatch stops the run before the ISO is used. For a point release
  the catalog doesn't pin (`ubuntu_point_release`), the run checks instead: `gpgv` verifies Ubuntu's signature
  on `SHA256SUMS` (`SHA256SUMS.gpg`) against the Ubuntu CD image signing key that ships with the role
  (`roles/installer_iso/files/ubuntu-cdimage-keyring.gpg`), pinned by its full fingerprint
  (`installer_signing_fingerprint`), before the ISO's checksum is taken from it. A missing or bad signature,
  a signature by any other key, or a checksum mismatch stops the run. To inspect the shipped keys:
  `gpg --show-keys roles/installer_iso/files/ubuntu-cdimage-keyring.gpg tools/os-catalog-keys/*.asc`.
- A cloud image (`vm_install_method: cloud_image`) is downloaded by the node over HTTPS into its storage's
  Import folder and must have the checksum the catalog pins (or `vm_os_image_sha256`, for an image the catalog
  doesn't have); a copy already there is kept only if it has it, and a mismatch stops the run before any VM
  is created from it. Proxmox only copies it into the new VM's disk; the API token can't download anything.
- SSH public keys come from `https://github.com/<github_user>.keys` over HTTPS. Only lines that look like
  public keys are used, and they reach the installer configuration as data written with `to_nice_yaml`, so they can't add other
  configuration or commands. A mistyped GitHub user that names someone else's account would install their keys
  instead of yours: the web UI shows the keys' fingerprints before a run that installs them, and asks for a
  tick when they are new or changed (below).

**Provisioning**

- An existing VM is never modified, reinstalled or wiped: provisioning skips every `pve_vmid` that already
  exists anywhere in the cluster. Only the disk of the VM being created is erased.
- The installer (or cloud-init, on a cloud image's first boot) reads its configuration from a local CD-ROM
  image; nothing is served on the network, and the new server doesn't fetch its configuration from anywhere.
  A cloud image's seed disables cloud-init for every later boot, so a boot without the seed can't make it
  start over (new host keys, the image's default user).
- The installed server has password authentication over SSH off and only your keys authorized from its
  first boot.
- New VMs boot with UEFI Secure Boot on (`vm_secure_boot: true`, the default): their EFI disk has
  Microsoft's keys pre-enrolled, so the firmware runs only the distribution's signed shim, GRUB and kernel
  (Ubuntu's, or the cloud image's vendor's), and the kernel (in lockdown) loads only signed modules. The remastered installer ISO keeps Ubuntu's signed EFI boot
  image unchanged (only `grub.cfg`, a configuration file GRUB doesn't verify, is replaced), and CI installs
  from it under Secure Boot.
- The Proxmox API token needs only the privileges listed in [installing.md](installing.md#2-create-the-proxmox-api-token)
  (no `Sys.*`, no user or permission management, no `VM.Console`), on a dedicated user with privilege
  separation.
- For a server with `net_mode: dhcp` and no `ansible_host`, the address Ansible connects to is the one the
  VM's guest agent reports for the card with `net0`'s MAC address. It is used only if it is a plain IPv4
  address (not link-local), and SSH host key checking still applies: a fresh VM's key is trusted once, right
  after its install, and later runs need the key already in `known_hosts`. To leave the guest out of it,
  reserve the address on the DHCP server and set it as `ansible_host`.
- Every network value (bridges, VLAN tags, MAC addresses, MTUs, addresses, prefixes, gateways and the keys
  of `vm_extra_nics`) is checked against `\Z`-anchored patterns before a VM is created, so none can add an
  option to a Proxmox network card or a key to the installer's network configuration (fuzzed in
  `tests/fuzz/fuzz_user_data.py`).
- The extra disks' values (`vm_extra_disks`: size, storage, label, mount) are checked the same way before a
  VM is created and again before the baseline formats a disk, so none can add an option to a Proxmox disk
  (fuzzed in `tests/fuzz/fuzz_data_disks.py`). The baseline formats only a disk on which `blkid -p` finds
  nothing, found by the serial it was created with, never by its kernel name; a disk that holds anything is left
  as it is, and one is the disk's own only when blkid reports exactly its file system type and label (blkid's
  output is read one field per newline, so no character in a label can make up another field). Adding the disks needs no new privilege (`VM.Config.Disk` and `Datastore.AllocateSpace` are already
  in the role), and `vm_spread_group` is checked from the VM list the token already reads.
- The `lvm-split` layout's volumes (`autoinstall_lvm_volumes`) are checked before a VM is created: only the
  known volume names, each size a whole number of GB matched by a `\Z`-anchored pattern, and the sum against
  `vm_disk_gb`. The installer's storage description is built from the role's own table of folders and mount
  options, never from the inventory's text, so no value can add a storage action, a mount option or a folder
  (fuzzed in `tests/fuzz/fuzz_user_data.py`). The data disks' `mount` can't be /var/log/audit either.
- A Kubernetes node's firewall rules (`kubernetes_node`) open k3s' ports to each other member's own address, never
  to the LAN's network: a neighbour inside the cluster's subnet that isn't a member can't reach etcd, the kubelet or
  the pod network. The only network allowed is k3s' own pod network (`10.42.0.0/16`), to the kubelet's port and, on
  servers, the API's, which pods need (both still require the cluster's credentials); etcd stays closed to pods on
  UFW. On firewalld (the RHEL family) the pod and service networks are in the `trusted` zone, as k3s documents,
  because firewalld would otherwise reject the pods' forwarded traffic: there a pod can reach any port on its node,
  etcd's included, which still requires etcd's client certificates. etcd's ports are open to the other servers
  only, and the API (6443/tcp) to the members and `k8s_api_sources`. Every address is checked against an IPv4 pattern before a rule is written, so none can add
  an option to a UFW or firewalld rule (fuzzed in `tests/fuzz/fuzz_kubernetes_node.py`), and rules for members
  that left are removed. On the RHEL family, `k3s-selinux` comes from Rancher's repository with every package
  checked against Rancher's key, pinned by fingerprint; the repository's metadata isn't signed by Rancher, so
  `repo_gpgcheck` is off for it (the packages are still checked).
- k3s (`playbooks/kubernetes.yml`) is installed from a binary that must match the SHA-256 the k3s catalog pins;
  the download is checked before it replaces anything, and nothing is piped to a shell. kube-vip and its cloud
  provider are pulled by the digest the catalog pins. k3s signs neither its binaries nor its checksum files and
  kube-vip signs no image, so these pins come over HTTPS from GitHub and GHCR, are reviewed in the pull request
  that changes them, and are checked against upstream again every week (`tools/update_k3s_catalog.py`). k3s'
  own system images are pulled by the tags its release names.
- A cluster's join tokens live only in the Vault and in each member's `/etc/rancher/k3s/config.yaml` (0600,
  root); the tasks that read or write them log nothing and show no diff, and the tests check that no run's output
  contains them. Servers and agents have different tokens, and an agent holds only its own, so a compromised agent
  can't join as a server. The tokens are made by the owner (`openssl rand -hex 32`), never by the playbook.
  Secrets in etcd are encrypted by default (`k8s_secrets_encryption`).
- The admin kubeconfig never leaves the servers (`/etc/rancher/k3s/k3s.yaml`, 0600). The optional kubeconfig on
  the control node (`k8s_fetch_readonly_kubeconfig`) belongs to a ServiceAccount that may only read (the `view`
  ClusterRole, which has no Secrets, and the nodes), and is written 0600. Every cluster value that reaches
  `config.yaml` or a manifest (names, addresses, the VIP, the pool, certificate names, the tokens) is checked
  against a `\Z`-anchored pattern first, and `config.yaml` is written as YAML by a filter, so none can add a key
  (fuzzed in `tests/fuzz/fuzz_k3s_config.py`). A server joins only after it reached etcd's and the API's ports on
  every server already in the cluster, and they its etcd peer port, one server at a time, so etcd keeps its
  quorum.
- Upgrades (`--tags upgrade`) only move forward, one minor release at a time, from a binary the catalog pins, and
  one node at a time under a lock in the cluster (the ConfigMap `kube-system/usas-upgrade-lock`, which the API
  lets only one run create), so two runs never restart nodes at once and etcd keeps its quorum; a server hands
  the API's address to another before it restarts. A node is drained before it restarts, and a drain that
  can't finish stops the run instead of forcing pods off. What a run reads back from the cluster (the lock's
  holder, kubectl's messages, Longhorn's volumes during fleet updates) is checked against patterns and cut
  before it reaches a message or the updates report.
- Fleet updates drain a member only through `k3s kubectl` on a server of its own cluster, as root over the same
  pinned SSH session as the update; no kubeconfig leaves the servers for it.
- In the web UI, the join tokens are write-only: typed into a password field (emptied as soon as the form is
  sent) or made by the server with `secrets.token_hex(32)` and shown once, then kept only in the Vault; they are
  never sent back, never in the audit log (which says only which token was set) and replaced by `********` in run
  logs. Replacing a saved token needs a tick. `kubernetes.yml` runs from the UI only after a passing check run of
  the same cluster, version and members in the last 30 minutes, with a confirmation (an upgrade's names its
  version, typed again), each step in the audit log. The UI never shows or offers the admin or the read-only
  kubeconfig, never runs `kubectl` or `exec`, and doesn't write to a cluster other than through those runs.
- kube-vip puts a cluster's API address and LoadBalancer addresses on whichever member holds them, so that VM's
  guest agent reports them as its own: the VMs page and the `usas_pve` inventory plugin never take a `/32`
  address, the inventory's `k8s_api_vip` or an address in its `k8s_lb_pool` as a VM's address, and the Servers
  page refuses them as a server's (a run could otherwise reach another member under a pinned host key's name, and
  be refused by the pin, or a server could be set up on the VIP).
- Who has the Vault, or root on any server, controls the cluster; the workloads and what they expose are yours.
- The optional Argo CD handoff (`k8s_bootstrap_argocd`) installs Helm and Argo CD's chart only if each matches the
  SHA-256 the k3s catalog pins. Both are signed upstream (Helm's checksum files by its maintainers' keys, the
  chart's provenance file by Argo's chart repository key): the catalog takes each hash only from a good signature
  by a key in `tools/k3s-catalog-keys/` (`gpgv`, fingerprints pinned in the tool), and the weekly check verifies
  them again. Argo CD's own images are pulled by the tags the pinned chart names. The repository URL, folder,
  revision and CA are checked against `\Z`-anchored patterns (an `https://` URL with no credentials, query or
  fragment), and the chart's values and the root Application are built as mappings by a filter, so none can add a
  key (fuzzed in `tests/fuzz/fuzz_argocd_bootstrap.py`). USAS never reads, prints or deletes
  `argocd-initial-admin-secret` (the tests check its password is in no log), never holds Git credentials, and
  never syncs or changes what Argo CD manages after the first run. Whoever can merge to the repository's
  followed branch deploys to the cluster, as cluster admin: protect it like the Vault.

<a id="the-proxmox-node-user-optional"></a>
**The Proxmox node user (optional)**

With `pve_ssh_user` set to a user that `playbooks/prepare-node.yml` created, the playbooks never log in to a
Proxmox node as root after that one setup run, and nothing they do there runs as root:

- The user has no password (`*`, so only its authorized keys log in), no groups (so no sudo, and no
  `www-data` access to `/etc/pve`), and no sudo rule. Its `authorized_keys` holds exactly
  `proxmox_node_user_ssh_keys`.
- It can write to its own work directory (`0700`) and to the ISO folder of each storage listed in
  `proxmox_node_user_iso_storages`, through one ACL entry per folder; it can't change the folders' owner or
  anything else of Proxmox's. Proxmox's `pvesm` refuses to run for it, so the folders are looked up once,
  as root, and recorded in a root-owned file it can read but not change.
- Every run checks that the user it logs in as is `pve_ssh_user`, that the work directory is that user's
  own folder (not a link, mode `0700`) and that it can write to the ISO folder, before it downloads
  anything. It doesn't install packages; it checks that `xorriso` and `gpgv` are there.

**Baseline** (on every server in `servers`, whether this project installed it or not)

- SSH: no root login, no password or keyboard-interactive authentication (public key only), at most 3
  authentication attempts, a 30-second login grace time, unresponsive sessions dropped, X11 and agent forwarding
  off, optionally `AllowUsers` and a non-standard port. The configuration is validated with `sshd -t`
  before it is installed.
- The admin user's `authorized_keys` matches the keys on GitHub (plus `admin_extra_ssh_keys`) after every
  baseline run or `make keys`; a key removed from GitHub is removed from the servers. An empty or failed
  response from GitHub never empties the file: the run stops instead.
- The firewall denies all incoming connections except SSH and the rules you list in `firewall_allow`: UFW on
  Ubuntu and Debian, with SSH rate-limited (more than 6 connections in 30 seconds from one address are
  refused); firewalld on the RHEL family, with firewalld's own open `ssh` service removed and SSH allowed by a
  rich rule whose rate limit (`firewall_ssh_limit_rate`, 30 a minute) counts all sources together, since
  firewalld can't count per source (Fail2Ban does). Both filter IPv6 as well as IPv4: the baseline turns on
  UFW's IPv6 rules (`IPV6=yes`), and an IPv6 source in `firewall_ssh_sources` or `firewall_allow` gets an IPv6
  rule. A server whose `/etc/default/ufw` had `IPV6=no` dropped all IPv6; once the baseline has run, its SSH
  port (with `any`) and its rules without `from` are open over IPv6 as well, if the server has an IPv6 address
  (`net6_mode`, or one its network gives it). The other way round: on a server you reach over IPv6 whose
  `firewall_ssh_sources` lists only IPv4 networks, new SSH connections over IPv6 are refused once the run is done
  (sessions already open survive, as both firewalls keep established connections). Add your IPv6 network to the
  list first, or connect over IPv4. k3s' ports never open over IPv6: `any` in `k8s_api_sources` is any IPv4
  address.
- A VM takes IPv6 only as `net6_mode` says: with the default `none` its cards ignore the router's announcements,
  so an IPv6 router on the network can't give it an address or a route that the firewall rules then expose.
  The extra cards ignore them always. With `auto`, a router whose announcements set the managed or
  other-configuration flag also gets the VM to ask a DHCPv6 server, on every supported system
  ([IPv6](interfaces.md#ipv6)).
- On the RHEL family SELinux stays enforcing: for a custom SSH port the baseline labels that port `ssh_port_t`
  (`semanage port`) before sshd moves, rather than relaxing SELinux. crypto-policies are left as they are.
- Ports Docker publishes bypass UFW: Docker forwards them to the container before UFW sees them. With
  `firewall_docker_enabled` (off by default, Ubuntu and Debian only), new connections to a published port are
  dropped in Docker's `DOCKER-USER` chain unless they come from `firewall_docker_sources` or match
  `firewall_docker_allow`; the rules live in UFW's `after.rules` and `after6.rules`, so every UFW reload and
  boot restores them. Off by default because turning it on closes every published port that isn't listed,
  which stops a running service until you allow it. Without Docker the run writes nothing and says so; on the
  RHEL family (firewalld) the run stops before changing the firewall.
- Fail2Ban bans addresses that fail SSH authentication 5 times in 10 minutes for an hour, longer for
  repeat offenders (up to a week), except those in `fail2ban_ignoreip`. On the RHEL family it comes from
  **EPEL** (with `fail2ban-firewalld`, which bans with firewalld's rich rules): the baseline installs
  `epel-release` from the distribution's own signed repositories, which brings EPEL's signing key, enables
  CRB, and stops unless EPEL's repository keeps `gpgcheck` on, so every EPEL package is checked against that
  key. `fail2ban_enabled: false` leaves Fail2Ban, and with it EPEL, out (the mail relay's msmtp also comes
  from EPEL).
- Security updates are installed automatically every day: by unattended-upgrades on Ubuntu from the security
  pockets (and Ubuntu Pro ESM security updates where enabled) and on Debian from Debian-Security and the
  point releases; by dnf-automatic on the RHEL family, security updates on Rocky Linux and AlmaLinux and every
  update on CentOS Stream, which publishes no security errata.
- The changes are made in an order that keeps the running SSH session working: the firewall allows the SSH
  port before it is enabled, and a new SSH port is opened and verified before port 22 is closed.

**The web UI** (the container image)

- Every page and action except the health check and the status API needs a sign-in. The password is stored only as an
  argon2id hash; the first one can only be set with a one-time code printed in the container's log; failed
  attempts are slowed down exponentially (up to 15 minutes between tries). Every sign-in and failed
  sign-in is logged with the client's address.
- **Passkeys** (optional) sign in instead of the password: WebAuthn through py_webauthn, added only by a
  signed-in session that enters the password again, and kept as public keys in a `0600` file. Each
  challenge belongs to one session, is used once and expires after 5 minutes; a response counts only from
  the UI's own origin and host name (`USAS_PUBLIC_URL`, or `localhost`; never taken from the request), with
  user verification, and with a signature counter that must go up if the authenticator keeps one. Failures
  count towards the same slow-down as wrong passwords. **Require a passkey** turns password sign-in off
  (the password isn't even checked) and signs out other sessions that used it; removing a passkey signs
  out the other sessions that used it. If the passkeys file can't be read, no passkey works and the
  password is refused, until the file is deleted ([web-ui.md](web-ui.md#passkeys)).
- Sessions are random, kept in memory, carried in an `HttpOnly`, `SameSite=Strict` cookie (`Secure` over
  HTTPS), renewed at sign-in and ended by sign-out, inactivity (2 hours), age (12 hours), a password
  change (for other sessions), removing the passkey or requiring a passkey (for the sessions that used it
  or the password), and a restart.
- Every post needs the session's CSRF token in an `X-CSRF-Token` header, and requests that say they come
  from another site (`Origin`, `Sec-Fetch-Site`) are refused; the API answers no cross-origin requests.
  Only the configured host names are served, against DNS rebinding, and names other than `localhost` only
  over HTTPS. Pages can't be framed and load only the UI's own script, stylesheet and fonts, nothing inline
  (Content Security Policy). The app in the browser only shows what the server answers: every value is
  checked on the server.
- The API token, the admin password and the other secrets (the mail relay password, the webhook URL and the
  disk passphrase) are stored only in the Ansible Vault file; once saved they are never sent back to the
  browser; run logs mask them. The Defaults page refuses disk encryption without Secure Boot, the `lvm` or
  `lvm-split` layout, a release that can encrypt (Ubuntu 26.04 or newer) and a passphrase that matches the role's
  pattern, as the role would, and `lvm-split` volume
  sizes in a format the role refuses (the playbooks refuse sizes that don't fit a server's disk before the VM is
  created). The SSH private key never leaves the data volume.
- Every value the UI writes into the inventory is validated against the roles' own allowlist patterns (or
  a stricter format of the UI's) and tagged `!unsafe`, so no value can become an Ansible template (text that
  would load as a number, boolean or null, which can't hold a template, is written as a plain quoted string, so
  it stays text); commands
  run with argument lists, never a shell; `--limit` takes only the inventory's own host and group names.
- The VMs page lists the cluster's VMs and asks their guest agents, through the Proxmox API,
  for addresses, the OS and the host name with the read-only `VM.GuestAgent.Audit` privilege (on Proxmox
  VE 8, the broader `VM.Monitor` stays optional). What a guest reports is treated as untrusted: only
  usable IPv4 addresses are kept, other strings are stripped of control characters and shortened, every
  address shows its source, nothing is shown as HTML, and no guest-reported value decides anything. Agent
  calls are few, short and bounded (4 at a time, 5 seconds each, 15 seconds per refresh, cached), so a
  slow or hostile guest can't stall the UI.
- **The admin user's SSH keys** are downloaded by the web UI, as the playbook downloads them, to show them on
  the Defaults and Run pages: from the Keys URL (GitHub's by default; `http://` works for a mirror on your own
  network), following redirects only to `https://` addresses and at most 3, at most 256 KiB, within 10 seconds,
  with no credentials. The 10 seconds are for the whole download: its connections are shut when they pass, so
  a server that sends one byte at a time can't hold the web UI (the TLS handshake comes before that, and is
  limited per read only). Nothing is downloaded without a GitHub user. A
  good download may be shown again for 60 seconds and a failed one for 10 (so reloading the page doesn't
  prolong a rate limit); the preview, **Try again** and the start of a run always download again. A
  real run with a warning (no keys on GitHub, keys different from the servers' last run, servers that never
  had keys from the web UI) starts only after **These are my keys** is ticked for the keys the server
  downloads again at that moment, and a setting saved while it downloads them refuses the run, so the keys
  checked are the keys the run installs. Which servers set their own key settings is asked of Ansible itself:
  `ansible-inventory` reads the saved inventory as a run does (with the Vault password file, never the password
  on its command line), `group_vars` and `host_vars` included, next to the inventory and next to the playbooks,
  through links as Ansible follows them, and a server whose key settings end up other than
  all's is named, needs the tick, and is never remembered. all's own, as Ansible reads them, are compared with
  the Defaults page's too: a file in `group_vars/all/` outranks them, and if it sets a key setting to something
  else, the page says so for every server (naming the variables, never their values), a real run needs the tick,
  and nothing is remembered for it. Its answer can hold the Vault's values decrypted: it is read in memory only, all that is kept is
  which key settings each server sets, and neither the answer nor what `ansible-inventory` prints about an error
  reaches a page, the audit log or the web UI's log. If it fails, takes longer than 30 seconds, answers
  something unreadable or more than 32 MB, a file it would read can't be read, or its folders hold more than
  20,000 entries (each real folder is read once, however many links lead to it), the page says it couldn't
  check, a real run needs the tick, and nothing is remembered for that run. Whatever it started is ended when it
  fails or times out. Files that aren't regular files (a FIFO, a socket, a device) are never opened, so they
  can't hold the check up. The tick covers which servers the keys apply to: a change to that after the page
  showed it refuses the run. The web UI keeps each server's fingerprints from its last successful run in
  `/data/keys/servers.json` (`0600`): no key material and no comments, and the Keys URL without a user name,
  password, query or fragment (which may hold a token), as the pages show it. The status API, the audit log and the
  web UI's log get no keys, fingerprints or comments; the audit log notes only that the keys were confirmed,
  for which run. A run's own log shows what the playbook prints, as before. The comparison is with what the web
  UI saw, not with the servers: a key added by hand on a server, or a run from the command line, isn't seen.
- **Runs on VMs picked on the VMs page** reach only VMs whose SSH host keys were pinned after the user
  compared the scanned fingerprints with the VM's console. Keys are pinned by cluster and VM ID
  (`usas-<cluster>-<vmid>` in `known_hosts`, used as `HostKeyAlias` with `StrictHostKeyChecking=yes`), not by
  address, so a guest that reports another VM's address gets a refused connection; each VM gets its own SSH
  control connection, so one opened for another VM at the same address is never reused. Credentials follow
  the Servers page's VM IDs, never a VM's tags or description: a VM that isn't a server there runs as
  `vm-<vmid>` in its own group (`usas_vms`), inherits none of the servers' group variables, and gets none of
  the Vault's secrets (no admin or sudo password, no relay password, no webhook URL): sudo stays passwordless
  for the user it logs in as. Every value of the run's inventory is checked against the roles' formats and
  written `!unsafe`; the plan is rebuilt from the server's own listing of the cluster, never from what the
  browser says about a VM. A run starts in check mode; the real run of the same plan (the same inventory,
  parts and pinned keys, no setting saved since) is possible only within 30 minutes of a passing check, once,
  after a confirmation. At most 25 VMs per run, one run at a time (also across processes). The audit log
  (`/data/audit.jsonl`) records pins, runs, refusals and outcomes with the session and client address.
- **Updates from the VMs page** follow the same rules: the same host-key pins, credentials and check-first
  gate, and a real run that must match the check's choices too. The browser picks only four of the updates
  playbook's variables (`updates_scope`, `updates_reboot`, `updates_snapshot`, `updates_ignore_window`), each
  checked against a fixed list of values and passed `!unsafe` in an extra-variables file; nothing else
  reaches `-e`. A VM's Proxmox tags and HA state, which anyone who may edit the VM can set, only order the
  waves. Ignoring the update windows is recorded in the audit log, and the real run's confirmation names the
  VMs that may reboot. The snapshot box asks the API which privileges the token has on each VM
  (`/access/permissions`, read-only) and whether its disks can have one, so a token without `VM.Snapshot`
  isn't discovered half-way through a run. What servers report about their packages is kept only as names
  that look like a package's, at most 5,000 per list, and shown as text.
- **Updates on a schedule** give the web UI authority to act with no one there. No new secret is stored (the
  Vault password was already readable by the container); the new risk is that someone who gets a session
  could leave a schedule behind. So making a schedule needs the current password again (rate-limited like the
  sign-in), it can only be made from a passing updates check run of the last 30 minutes with no setting saved
  since, it can only run the updates playbook with that check's VMs and the same allowlisted choices (never
  ignoring the update windows), and its creation, every run, skip, refusal and deletion are in the audit log
  with the session. Each run builds the plan again: a VM whose host key isn't pinned any more refuses the whole
  run, and an install runs only after a new check that passed with no failed or unreachable server and no
  package removals, while the window is open. `USAS_SCHEDULER=off` turns the thread off; the command line
  (`python -m usas_web updates --schedule <id>`) takes the same run lock.
- **The status API for dashboards** (`GET /api/status`, for Heimdall and the like) is off until a signed-in
  session that enters the password again makes its token. The token (32 random bytes after `usas_st_`) is
  shown once; the data volume keeps only an HMAC-SHA256 of it, keyed from the Vault password through scrypt. It is accepted
  only as `Authorization: Bearer`, compared in constant time, and opens only this route: it makes no
  session, can't post and can't start a run. Replacing it stops the old one at once; revoking it turns the
  API off; an unreadable token file accepts no token. Wrong tokens are slowed down per client address
  (5 free, then the wait doubles up to 15 minutes) in a bucket of their own, so a dashboard with an old token
  can't lock the sign-in out; right ones are limited to 60 calls a minute. The answer holds only counts, the
  playbook and result of the running or last run, the version and the setup progress: no host, node, cluster
  or VM names, no addresses or VM IDs, no run limits or logs, no secrets. The cluster is asked for the counts
  at most once a minute. Making, replacing and revoking the token and refused calls are logged; uses once an
  hour per address. The host check and the HTTPS rule apply to it as to the pages
  ([web-ui.md](web-ui.md#dashboards-heimdall)).
- The Proxmox node's host key is trusted only after the user has compared its fingerprint, and checked on
  every connection; certificate verification for the API stays on, with the cluster's CA added to the
  trust store instead.
- The container runs as an unprivileged user and writes only to `/data` (and `/tmp`); the documented
  command publishes the port on `127.0.0.1` only.

**The project itself**

- Releases are signed keylessly with Sigstore cosign, with SHA-256 checksums, an SPDX SBOM and SLSA build
  provenance, and version tags are signed by the maintainer ([verifying-releases.md](verifying-releases.md)).
  The container image is scanned for fixable high and critical vulnerabilities and smoke-tested before it
  is pushed, and is signed with cosign, with an SBOM and SLSA provenance attached.
- Every change is linted (yamllint, ansible-lint `production` profile), syntax-checked and scanned for
  secrets (gitleaks over the full history) before it can merge, and safe-anything scans the whole repository
  (secrets, code, workflows, configuration, dependencies) and fails on high or critical findings; workflows run with read-only tokens and
  pinned actions. The only CI secret, the Docker Hub token that publishes the image, is available only to
  release runs for a `v*` tag (the `release` environment).

**Updates** (`playbooks/updates.yml`, [updates.md](updates.md))

- The updates playbook never configures a server: it reads, installs the updates you chose, reboots only
  with `updates_reboot: if_required`, and checks health. It doesn't stop, mask or change automatic updates,
  write holds, or install anything that isn't an update of an installed package or its new dependency.
- It never turns off package signature checks: apt and dnf check every package against the server's own
  keys (`tests/updates.sh` fails if the role names an option that would turn that off). On the RHEL family
  the metadata refresh answers no question, so a repository whose key isn't imported yet fails the check
  instead of being trusted by the playbook; the install itself imports a key only as dnf always does, from
  the `gpgkey` that root configured for the repository. The packages left out (excludes, versionlock) are
  passed to dnf as excludes too, and a dry run first skips a server whose updates would pull one in.
- A server outside `servers` with a `pve_vmid` (in `other_servers`) never gets the Vault admin
  password as its sudo password unless `updates_allow_shared_become_password` says so for it, since root
  there could read it. Host keys are checked strictly on every connection, as for every playbook.
- With the cluster inventory, a VM outside your inventory is named `vm-<vmid>` (never after its Proxmox name
  or tags, so it can't pick up another host's variables) and reached only with its host key pinned under its
  VM ID (`usas-<cluster>-<vmid>`): a guest that reports another VM's address gets a refused connection, and
  a key that isn't pinned is reported, never trusted. Stopped, locked, opted-out and other VMs it mustn't
  update are reported without being contacted. Its API token is the inventory's own, read from the Vault in
  `group_vars` as the playbooks read it, so it needn't be copied into the plugin's file.
- What servers report (package names, versions, services) is checked against the role's patterns, stripped
  of control characters and capped at 5,000 entries per list before it reaches the report, which is
  readable only by the control node's user.
- Its notifications go from the control node to the mail relay with STARTTLS or TLS and the relay's
  certificate checked (not with Ansible's mail module, which doesn't check it), and to the webhook with
  its certificate checked; they carry a summary only, and the webhook's URL and the relay password stay out
  of the output.
- With `safe` (the default) apt never removes a package; an update that would need a package you excluded
  skips the server instead of upgrading that package. One failed server, or a failed health check, stops
  the servers not yet started.
- With `updates_snapshot`, the only snapshots it ever deletes are its own: named `usas_upd_<date>_<time>`
  **and** described "USAS updates run <run id>; ..." (both checked; fuzzed by `tests/fuzz/fuzz_update_plan.py`).
  It takes them without the VM's memory, never rolls back (the token needs no `VM.Snapshot.Rollback`), and
  keeps the snapshot of a VM whose health check failed. A VM that can't have the snapshot asked for isn't
  updated unless `updates_snapshot_required: false`.

## Optional hardening and notifications

These are off by default and each has its own switch, because each can get in the way of something a
server legitimately does, and a baseline that breaks a working server on its next run is worse than one that
does a little less. Turn on what fits your servers, then run in check mode first. Turning one off again
removes its files; settings already loaded in the kernel stay until the next reboot.

- **Kernel and network settings** (`hardening_sysctl_enabled`): `/etc/sysctl.d/90-usas-hardening.conf`
  hides kernel addresses and the kernel log from unprivileged users, turns off unprivileged BPF and
  hardens its JIT, limits `ptrace` to a process's descendants, protects hard links, symbolic links, FIFOs
  and regular files in shared directories, turns off core dumps of setuid programs, uses strict reverse-path
  filtering, refuses ICMP redirects and source-routed packets (and sends no redirects), and keeps TCP SYN
  cookies on. Live values are checked and corrected on every run; a key the kernel doesn't have (IPv6
  turned off at boot, or a container) stays in the file but is reported instead of applied. IP forwarding and IPv6 router
  advertisements are left alone, so Docker and a Proxmox guest's networking keep working. Off by default
  because strict reverse-path filtering drops traffic on hosts with asymmetric routing (several interfaces,
  VPN gateways such as a Tailscale subnet router), and because debugging and profiling tools (`perf`, `strace`
  on unrelated processes) stop working. Change single keys with `hardening_sysctl_extra` (a key set to
  `null` is left out), or replace `hardening_sysctl` entirely.
- **auditd** (`hardening_auditd_enabled`): the kernel records changes to users, groups and passwords, to
  sudoers, to the sshd configuration, to the clock and time zone, to the audit configuration and logs,
  and every kernel module loaded or removed (`ausearch -k identity`, `-k sudoers`, `-k sshd`,
  `-k time-change`, `-k modules`, `-k audit-config`, `-k audit-log`). Off by default because it costs disk
  space and some performance, and its logs are only useful if someone reads them or ships them elsewhere.
  `hardening_auditd_immutable` adds `-e 2`: nobody, root included, can change or stop auditing until the
  next reboot, so new rules from a later run wait for a reboot too. auditd can't run in a container (the
  rules are installed, the service isn't started).
- **AppArmor** (`hardening_apparmor_enabled`): installs AppArmor, keeps the service enabled and running so
  the profiles Ubuntu and your packages ship are loaded in the mode they ship with, fails if the kernel has
  AppArmor turned off, and reports profiles in complain mode. It never changes a profile's mode: some
  packages ship complain-mode profiles on purpose, and forcing them to enforce can break the service. Ubuntu
  has AppArmor on already; the switch makes sure it stays that way.
- **Notifications**: `unattended_upgrades_mail` mails unattended-upgrades' report (`MailReport`
  `on-change` by default); `fail2ban_destemail` mails every ban with a whois report (Fail2Ban's
  `action_mw`); `fail2ban_webhook_url` posts a message for every ban to an ntfy, Gotify, Slack, Discord or
  Mattermost URL (`fail2ban_webhook_format`: `text` or `json`). Mail needs a mail transfer agent on the
  server. `mail_relay_enabled` installs `msmtp-mta` as a send-only `sendmail` that hands every message to
  your smarthost (`mail_relay_host`, `mail_relay_port`, `mail_relay_tls`: `starttls`, `tls` or `off`), from
  `mail_relay_from`; it refuses to replace an existing mail server (Postfix, Exim and the like). Off by
  default because they need an outside service and send information about the server (its name, the
  addresses it bans, its package updates) to it.
- **Time sources** (`time_sync_servers`, `time_sync_pools`): the server sets its clock from your NTP
  servers instead of the OS's (Ubuntu's, Debian's or the RHEL vendor's pools), through the time service it
  already runs (chrony, or systemd-timesyncd). Off by default: the OS's own time sync is left as it is, and
  emptying both lists again brings it back. When on, the servers are a new outbound dependency (UDP port 123,
  which UFW's default outgoing policy allows), and whoever runs them, or can answer in their place on the
  network path, sets the clocks that TLS certificates, Kerberos, TOTP and log timestamps depend on: plain NTP
  isn't authenticated. On Ubuntu 26.04 this replaces Ubuntu's NTS-authenticated sources with plain NTP, so
  prefer servers on a network you control. Names and addresses are checked against a `\Z`-anchored allowlist
  pattern (no spaces or line breaks), so a value can't add a chrony directive or option, or a timesyncd
  setting.
- **Secrets for notifications**: the relay password (`vault_mail_relay_password`) and the webhook URL, which
  usually holds a token (`vault_fail2ban_webhook_url`), belong in the Vault like the other secrets. On the
  server they are in root-owned `0600` files (`/etc/msmtp-password`, read by msmtp's `passwordeval`, and
  `/etc/fail2ban/action.d/usas-webhook.conf`), so only root can send mail through the relay; the tasks that
  write or check them hide their values from the output. Addresses, the relay's host and user, and the URL are
  checked against `\Z`-anchored allowlist patterns (no spaces, quotes, line breaks, `%`, `<` or `>`), so a
  value can't add settings to apt, msmtp or Fail2Ban, or arguments to the webhook's `curl` command.
- **Separate volumes** (`autoinstall_storage_layout: lvm-split`, the Ubuntu installer only, new VMs only):
  /var, /var/log, /var/log/audit, /tmp, /home and swap each get their own LVM volume
  ([interfaces.md](interfaces.md#disk-layouts)), in the spirit of the partitioning the CIS benchmarks
  recommend ("CIS-style"). It is not a CIS conformance claim: the project isn't benchmarked against CIS, and
  the rest of a benchmark (its many other settings) isn't applied. What it does: a full /var/log,
  /var/log/audit, /tmp or /home no longer fills /, so logging, an upload or a user's files can't stop the
  system from writing what it needs; the audit log has its own space (with `hardening_auditd_enabled`); and
  `nodev,nosuid` on /var, /home and /tmp, and `noexec` on /tmp, /var/log and /var/log/audit, mean device
  files and setuid programs there aren't honoured, and programs can't be run straight from /tmp or the logs.
  `noexec` isn't a hard barrier: a script can still be run through its interpreter (`sh /tmp/x`), so it
  stops careless or automated misuse rather than a determined attacker. Some installers unpack programs to
  /tmp and run them from there, which `noexec` breaks: set `autoinstall_tmp_noexec: false` for those
  servers. Off by default because the volumes' sizes need choosing for the server's workload, and a volume
  that's too small fills up sooner than one shared root would; the free space left in the volume group is
  there to grow one (`lvextend --resizefs`).

## Secure Boot and disk encryption

**Secure Boot** is on for new VMs. Ubuntu 26.04.1's shim is signed with the Microsoft UEFI CA 2011, which
every Proxmox EFI disk with pre-enrolled keys trusts (UEFI firmware doesn't check certificate expiry, so
the CA's expiry in 2026 doesn't stop it booting). Shims signed only with Microsoft's 2023 CA will need the
2023 certificates in the EFI disk: `qm config <vmid>` shows `ms-cert=2023k` on the `efidisk0` line when
they are there, and recent Proxmox VE releases can add them to a VM that is shut down
(`qm enroll-efi-keys <vmid>` on 9.2 and later). Existing VMs are never changed by this project; turning
Secure Boot on for one is a Proxmox setting (a new EFI disk with pre-enrolled keys). Opt a new VM out with
`vm_secure_boot: false` if it must run an unsigned kernel or out-of-tree modules.

**Disk encryption** (`vm_disk_encryption: true`, off by default) installs the root file system on LUKS2:
the installer's `lvm` layout with a passphrase, or the `lvm-split` layout's own LUKS2 step with the
passphrase as its key, puts the volume group on an encrypted partition (`/boot` and the EFI system partition
stay unencrypted, as Ubuntu does). With `lvm-split`, every volume, swap included, is in that encrypted
group. The VM gets a virtual TPM 2.0 (Proxmox
`tpmstate0`).

*Which releases.* Ubuntu 26.04 or newer, from the Ubuntu installer; provisioning and the web UI refuse
`vm_disk_encryption` on an older release before a VM is created. Provisioning also refuses it when the old
`ubuntu_point_release` would take the installer ISO from another release, or when `ubuntu_iso_name` or
`installer_iso_name` is set to anything but that point release's usual file name. The TPM unlock needs dracut and its TPM2
modules, which the 22.04 and 24.04 server installers don't have (their initramfs-tools can't unlock a disk
with a key from the TPM), and `systemd-cryptenroll` options their systemd lacks: `--unlock-key-file` on 22.04
(systemd 249) and `--unlock-tpm2-device` on 24.04 (systemd 255). An install on either would fail partway.

Enrolling the TPM happens in two steps, both during provisioning:

1. At the end of the install, the TPM is reachable from the installer, which runs `systemd-cryptenroll
   --tpm2-device=auto --tpm2-pcrs=` in the new system: a TPM2 key slot not yet bound to any PCR. It also adds
   `tpm2-device=auto,tries=5` to `/etc/crypttab` and rebuilds the initramfs (dracut, with its TPM2 modules),
   so the first boot unlocks without anyone typing a passphrase. That can't wait for the baseline: until the TPM
   holds a key, nobody could answer the passphrase prompt.
2. As soon as the VM has booted from its disk, provisioning runs `systemd-cryptenroll --unlock-tpm2-device=auto
   --tpm2-device=auto --tpm2-pcrs=7 --wipe-slot=tpm2`: the TPM itself unlocks the disk for a new slot bound to
   PCR 7 as this boot measured it, and the unbound slot is wiped. Binding to PCR 7 in the installer doesn't
   work: the install changes Secure Boot variables (Ubuntu's forbidden-signatures (dbx) updates, shim's SBAT
   level), so the installed system's first boot measures a different PCR 7 than the installer did, and the
   VM would stop at the passphrase prompt. CI showed exactly that.

The window between the two steps lasts the first boot (a minute or two, with the VM's TPM state on your
Proxmox storage only). If provisioning stops in between, run step 2 by hand on the VM. The Vault passphrase
keeps its own key slot all along: it is the recovery key.

*Why PCR 7.* The TPM releases the disk key only while PCR 7 has the value it had at the first boot. PCR 7
records the Secure Boot state: whether it is on, the enrolled keys (PK, KEK, db, dbx) and the certificates
that verified the boot chain. It doesn't change when the kernel, the initramfs or GRUB's configuration is
updated, so routine updates and reboots stay unattended. It does change, and the VM then stops at the
passphrase prompt on its console, when Secure Boot is turned off, the EFI disk's keys change (for example
`qm enroll-efi-keys`, a forbidden-signatures (dbx) update from the OS, or a new EFI disk), or the VM boots
code signed by a different authority. Binding to more PCRs (the boot loader and kernel, 4 and 9) would also
catch a swapped kernel, but would ask for the passphrase after every kernel update.

*What it protects.* A copy of the VM's disk volume that doesn't come with the VM's TPM state: the disk
image copied out of shared storage (NFS, Ceph) or a storage export, a storage-level snapshot, replication
or backup of the disk volume alone, a decommissioned disk that held only the VM's disk. Without the TPM
state and the passphrase, the data is unreadable. Keep the TPM state elsewhere than the disks with
`pve_tpmstate_storage` (for example on the node's local storage while the disks are on shared storage) to
make that hold for the disks' storage as a whole.

*What it doesn't protect.*

- **A compromised Proxmox host, or root on it.** The vTPM is software (swtpm) running on the node; its
  state is a file the node can read. Root on the node can also read a running VM's memory, where the disk
  key is, change the VM's disks, and run commands in it through `qemu-guest-agent`.
- **Backups and copies that include the TPM state.** Proxmox backups (`vzdump`, Proxmox Backup Server)
  include `tpmstate0` and `efidisk0` along with the disk, so whoever restores one gets a VM that unlocks
  itself. Encrypt those backups (Proxmox Backup Server's client-side encryption) if they leave your
  control. The same goes for a stolen node disk that held both the VM's disk and its TPM state.
- **Someone who can start the VM from other media.** PCR 7 records which certificates verified the boot
  chain, not which program they verified: booting other media signed by the same authorities (an Ubuntu
  live ISO, for example) on the same VM gives the same PCR 7, and the TPM would release the key to it. Who
  can attach an ISO to the VM and start it (`VM.Config.CDROM` and `VM.PowerMgmt`, which the project's API
  token has) can therefore read the disk. Protect the token like a root credential.
- **The running VM.** Once unlocked, the disk is readable by anything that gets into the VM.

*Recovery.* When the TPM doesn't release the key, the VM waits at "Please enter passphrase for disk" on
its console (Proxmox's noVNC or xterm.js console). Type the Vault passphrase; the keyboard layout there is
`autoinstall_keyboard_layout`. It asks up to three times. After a third wrong passphrase,
systemd-cryptsetup gives up and the boot waits there for good: reset the VM (Proxmox's Reset, or `qm reset
<vmid>` on the node) for three more tries. (The crypttab line's `tries=5` makes it three: Ubuntu 26.04's
systemd 259 counts the TPM's attempt and a search for a key file as tries, so its default of 3 left one
passphrase. VMs installed with 0.5.0 have that default; see below to change it.) Once it is up, enroll the
TPM again for the new Secure Boot state (it asks for the passphrase):

```sh
sudo systemd-cryptenroll --wipe-slot=tpm2 --tpm2-device=auto --tpm2-pcrs=7 "$(sudo blkid -t TYPE=crypto_LUKS -o device)"
```

On a VM installed with 0.5.0, whose crypttab line has no `tries=`, add it and rebuild the initramfs:

```sh
sudo sed -i -E '/tpm2-device=auto/{/tries=/!s/tpm2-device=auto/tpm2-device=auto,tries=5/}' /etc/crypttab
sudo dracut --regenerate-all --force
```

To change the passphrase, run `sudo cryptsetup luksChangeKey "$(sudo blkid -t TYPE=crypto_LUKS -o device)"`
on each VM and update `vault_disk_passphrase` for the VMs you install later. CI installs an encrypted VM
under Secure Boot with a TPM, as Proxmox sets them up, and checks the unattended boots, that no file on the
disk holds the passphrase after provisioning, and this recovery path, with two wrong passphrases first
(see [testing.md](testing.md)).

## Pinning the Proxmox nodes' keys

The checks above stop a run when a Proxmox node's SSH host key or the API's certificate isn't the one the
control node trusts, but only after something has been trusted the first time. [host-keys.md](host-keys.md)
shows how to read the node's host key fingerprints and the API's certificate on the node's console, compare
them with what the control node sees, and pin them: `known_hosts` entries checked with
`StrictHostKeyChecking=yes` (for every node of a cluster), `pve_validate_certs: true` with the cluster's CA
in the trust store, and how to do the same in the web UI's data volume. VMs picked on the VMs page are
pinned by cluster and VM ID instead of address ([host-keys.md](host-keys.md#5-vms-you-didnt-create-the-vms-page)).

On the SSH page the web UI runs only fixed commands on a node: `true` for the login test, a `grep` of
`/proc/cpuinfo` for the CPU check and a `cat` of the cluster CA certificate. ssh hands the node's shell one
string, so the UI shell-quotes each word of them (`shlex.join`), and the node's shell can't split or expand any.

## What it does not protect against

- **A compromised control node.** It holds the Vault password (when you type it), the API token, your SSH
  private keys and the inventory. Anyone who controls it controls your servers. With the container image,
  that includes the Docker host and anyone who can read the data volume or run `docker exec`: the volume
  holds the SSH key and, unless you move it out with `USAS_VAULT_PASSWORD_FILE`, the Vault password.
- **The web UI's password, its passkeys, and the browser it is used from.** The UI has one user and no
  accounts; a passkey replaces the password rather than adding a second factor to it. Whoever knows the
  password (unless a passkey is required), or holds an unlocked device or password manager with one of its
  passkeys, or controls the browser or a browser extension while a session is open, can do everything the
  UI can, including adding a passkey of their own if they know the password. Published beyond `127.0.0.1`
  without "Require a passkey", the UI is exposed to password guessing (slowed down, not stopped) from
  wherever it can be reached; over plain HTTP its traffic, password included, could be read on the
  network, which is why it refuses other host names without HTTPS. The UI asks for no attestation, so it
  can't tell which kind of authenticator made a passkey: a passkey kept in a synced password manager is
  as safe as that account. Anyone who can `docker exec` into the container or write the data volume can
  delete `passkeys.json` and so turn the requirement off; that access is out of scope anyway (above).
- **Whoever holds the status token.** A dashboard needs the token in its own settings: Heimdall keeps it in
  plain text in its database and fills it into the tile's edit form, so anyone who can edit the dashboard's
  tiles or read its data can read it. With it they learn what the summary says (whether a run is going, how
  the last one ended, how many VMs run and how many servers wait to be installed, the version), nothing
  more, and they can't change anything. Over plain HTTP beyond `localhost` the token could be read on the
  network, which is why the UI refuses that. Revoke the token when a dashboard no longer needs it, and on any
  doubt replace it.
- **A compromised GitHub account.** Whoever controls `github_user` decides which keys can log in to your
  servers at the next provisioning, baseline run or `make keys`. Protect the account with two-factor
  authentication, or use `admin_extra_ssh_keys` and `ssh_keys_exclusive` to depend on it less.
- **What a guest says about itself.** A VM's guest agent reports whatever the VM's owner wants: another
  VM's address, Ubuntu when it isn't. The VMs page labels this data as reported by the guest and shows
  where each address came from; check them before you act on them.
- **What a server says about its packages.** The updates report shows what each server claims: a server
  whose root is hostile can report anything, or report nothing. Updating a server also means trusting its
  package sources (its mirrors and keys), which the playbook doesn't change.
- **Reboots and updates that go wrong.** An update can break an application in ways the health checks
  don't see, and a server may not come back from a reboot. Snapshots (`updates_snapshot`) aren't backups:
  they live on the VM's own storage, and one on thin storage grows with every write until it is deleted,
  which can fill the pool (the report warns above 85 %). Rolling back to one loses everything written since,
  the security updates included. On a VM whose disk unlocks with the TPM, a
  Secure Boot update means typing the passphrase at the console at the next boot; the playbook holds that
  reboot and says so.
- **A VM you run the baseline on from the VMs page, and its owner.** The baseline changes SSH, the firewall,
  packages and users on it; the review lists what would matter on a server in use, and the check run shows
  the details, but you decide. Root on such a VM sees everything a run sends it: the web UI's public key, the
  login user's sudo (passwordless, so nothing to capture), the firewall rules and the GitHub keys. No secret
  of the Vault goes to it, but the web UI's SSH key, which also reaches your other servers, is the one that
  logs in: a hostile VM can't use the key itself, only what its owner already has. Pinning protects against
  a guest that lies about its address only if you really compare the fingerprints with the VM's console.
  The audit log names a session (a hash of its ID) and an address, not a person: the UI has one password.
- **Proxmox administrators and root on the Proxmox nodes.** They can read the seed ISO while a VM is being
  installed (with the disk passphrase, if the VM is encrypted), read and change VM disks, read a VM's vTPM
  state and memory (so disk encryption doesn't keep them out), and run commands inside the VMs through
  `qemu-guest-agent`.
- **Snapshots of the ISO storage.** The seed ISO exists in the ISO storage only during the install, but a
  storage that takes snapshots or backups on its own (a NAS behind NFS, for example) can keep a copy, with
  the password hash and any disk passphrase. Exclude the ISO folder from them, or keep `pve_iso_storage`
  on storage that doesn't.
- **A stolen key of the node user.** A node user takes root on the node out of the SSH key's reach, but not
  the ISO storage: whoever has its key can replace the installer ISO that new VMs boot (on a storage shared
  by the cluster, for every node), read a seed ISO during an install (with any disk passphrase in it), and
  fill the storage. Guard that key like the API token, and keep the user's storages to the ones it needs.
- **Trust on first use of a new VM's host key.** The control node accepts the host key it scans when a new
  VM first boots. An attacker who can impersonate the VM's IP address on your network at that moment could
  get their key trusted. Provision on a network you control.
- **Leftovers of a killed run.** A failed provisioning run deletes the seed ISO in a `rescue` step. A run
  killed outright (Ctrl-C, control node lost) can still leave the seed ISO (with the password hash, readable
  only by root and the user the playbooks log in as)
  in the node's ISO storage until you delete it ([installing.md](installing.md#troubleshooting)).
- **The installer's own log.** Ubuntu's installer keeps a root-only copy of its configuration, including
  the password hash, in `/var/log/installer/autoinstall-user-data`, and cloud-init keeps the user-data it
  booted with in `/var/lib/cloud/instances/*/user-data.txt*` (also root-only). The baseline's `common` role
  deletes both; until the baseline has run, they are on the server. On an encrypted VM the installer's copy
  also holds the disk passphrase, so provisioning deletes it as soon as the VM first boots (it was only ever
  inside the encrypted volume).
- **Passwordless sudo during provisioning.** The installer gives the admin user passwordless `sudo` so the
  first baseline run can work unattended; the baseline then removes it (`admin_sudo_nopasswd: false`, the
  default), so an SSH key alone doesn't give root afterwards. Until that first baseline run finishes, anyone
  with one of the authorized keys has root. Setting `admin_sudo_nopasswd: true` keeps passwordless `sudo`.
- **Your inventory.** The project does what the inventory says. A wrong `pve_vmid`, `ssh_port`,
  `firewall_allow`, `firewall_ssh_sources` or `fail2ban_ignoreip` can create the wrong VM, open a port you didn't
  mean to, or lock you out.
- **Docker-published ports without `firewall_docker_enabled`.** Docker opens them to everyone, whatever UFW
  says. With the option on, only published ports (Docker's NAT) are filtered: a container reached directly on
  its own address (a routed network, `macvlan`) isn't, and Docker's experimental nftables backend has no
  `DOCKER-USER` chain. On the RHEL family the option isn't available yet; publish ports only on the addresses
  that should reach them (`-p 127.0.0.1:8080:80`).
- **Whoever has a Kubernetes cluster's Vault, a member's root, or its GitOps branch.** The join tokens are in
  the Vault: whoever has them can join a node of their own (with the servers' token, a server, and with it etcd).
  Root on any member reaches what runs on that node, and root on a server reaches the whole cluster: the admin
  kubeconfig, etcd's data and the key that encrypts Secrets in it (`/var/lib/rancher/k3s/server/`), which is
  why encryption at rest protects copies of etcd, not a server. With the Argo CD handoff, whoever can merge to the
  branch the root Application follows deploys to the cluster as its admin. The workloads, what they expose and
  their own Secrets are yours: USAS hardens the nodes, not what runs on them.
- **The cluster's traffic on the LAN.** The firewall allows k3s' ports from each member's address, but a host
  on the same network segment that forges a member's address, or answers ARP for the VIP or a pool address,
  isn't stopped by it. etcd, the kubelet and the API use TLS (kubectl checks the API's certificate, which k3s
  signs with the cluster's own CA); flannel's default VXLAN backend carries pod traffic between nodes
  unencrypted. Keep a cluster on a network segment of its own, or use `k8s_flannel_backend: wireguard-native`
  where the segment isn't trusted. `k8s_api_sources: [any]` opens the API to the whole network (any IPv4 address;
  never over IPv6): it still needs a client certificate or token, but keep the list short.
- **What k3s and kube-vip publish.** Neither signs its binaries, checksum files or images, so the catalog's pins
  are only as good as GitHub's and GHCR's HTTPS and the review of the pull request that changed them; k3s' own
  system images and Argo CD's are pulled by the tags their releases name, not by digest.
- **Changing a running cluster's secrets.** USAS doesn't rotate a cluster's join tokens or turn Secrets
  encryption on or off in a cluster that runs: both are k3s' own procedures (`k3s token rotate`,
  `k3s secrets-encrypt`), and a token changed only in the Vault no longer matches the cluster's.
  A member that leaves a cluster keeps its firewall rules and k3s until you remove them; objects kube-vip or
  Argo CD made stay in the cluster when their option is turned off.
- **The servers' applications and wider hardening.** The baseline covers access (SSH, firewall, brute
  force) and updates. It isn't a CIS or STIG benchmark, and it doesn't configure anything your applications
  need. Disk encryption, separate volumes (`lvm-split`), auditd, AppArmor reporting and kernel parameters are
  opt-in (above).
- **Between install and baseline.** A freshly installed server has key-only SSH but no firewall or
  Fail2Ban until the baseline has run; `make site` runs it straight away.
- **Upstream components.** Vulnerabilities in Ubuntu, Proxmox VE, OpenSSH, Ansible or its collections
  are fixed upstream; how the project tracks them is in [dependencies.md](dependencies.md).
- **The vendors' signing keys and mirrors themselves.** An image is trusted because its vendor's key signed
  its checksum (Ubuntu, Rocky Linux, AlmaLinux), or, for CentOS Stream and Debian's cloud images, which
  publish no signature, because the vendor's HTTPS site served that checksum when the catalog was built. If a
  vendor replaces its key, `make catalog` and the weekly check stop until a release ships the new key; if a
  key or a vendor's site were compromised when the catalog was built, the check would not catch it. The
  reviewed, pinned checksum means a compromise after that can't reach a run.
