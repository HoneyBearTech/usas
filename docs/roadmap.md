# Roadmap

This is where ubuntu-server-auto-setup intends to go over roughly the next year (from October 2026), and
what it deliberately won't do. It is a statement of intent, not a promise: plans change, and this page is
updated when they do. Decisions about scope are made as described in [GOVERNANCE.md](../GOVERNANCE.md);
ideas and requests are welcome in [GitHub Issues](https://github.com/HoneyBearTech/usas/issues).

## Where it stands

The project has just been rewritten from an interactive bash script for Ubuntu 14.04 to 20.04 (still in the
git history, see the README) into Ansible playbooks: a hands-off Ubuntu Server 26.04 install on Proxmox VE
VMs, GitHub SSH keys, and a baseline (SSH hardening, UFW, Fail2Ban, unattended upgrades) that also works on
existing Ubuntu 24.04 and 26.04 servers. **v0.1.0** (October 2026) is the first release of the Ansible
version, signed and with an SBOM and build provenance, and every playbook is covered by integration tests
that run on each pull request. Since then, the releases up to **v0.9.0** have added a container image with a
web UI, Secure Boot and optional disk encryption for new VMs, DHCP and more network cards, several Proxmox
nodes per inventory, passkey sign-in, a read-only status API for dashboards, Debian, CentOS Stream, Rocky
Linux and AlmaLinux installed from their cloud images, an updates playbook for the whole fleet, k3s clusters
built, upgraded and kept updated from the inventory, and the SSH keys shown before they're installed
([CHANGELOG](../CHANGELOG.md)).

## Over the following year

**Testing**
- Done: integration tests that run every playbook against containers and a mock Proxmox API on every pull
  request, with idempotence checks and an 80% task coverage floor, plus a weekly run against the real
  Ubuntu ISO ([testing.md](testing.md)).
- Done (0.7.0): the baseline tests run on every release the baseline supports, from Ubuntu 22.04 to
  AlmaLinux 10, on each pull request ([testing.md](testing.md)).
- Done: a documented end-to-end test on real Proxmox VE before every release
  ([release-checklist.md](release-checklist.md)).
- Done: the Kubernetes integration test no longer fails at random: Argo CD's redis comes from Docker Hub in the
  test, past the chart registry's download limit, and the pod check waits for k3s' own add-on updates to finish
  ([testing.md](testing.md)).
- Done: the real-image boot test no longer fails at random on its first login: it waits until Ansible can log in,
  shares one SSH connection for its own checks, and prints the SSH server's log when it had to retry
  ([testing.md](testing.md#real-cloud-images-in-a-vm)).

**Provisioning**
- Done: Ubuntu's GPG signature on `SHA256SUMS` is verified, with its CD image signing key pinned by
  fingerprint, before the ISO's checksum is trusted.
- Done: an OS catalog that pins every supported image by URL and checksum, built from the vendors' indexes
  with their signatures checked against pinned keys, and checked weekly
  ([interfaces.md](interfaces.md#the-os-catalog)).
- Done (0.7.0): the hardened baseline on more operating systems: Ubuntu 22.04, 24.04 and 26.04 LTS, Debian 12
  and 13, CentOS Stream 9 and 10, Rocky Linux 9 and 10, and AlmaLinux 9 and 10 (UFW on Ubuntu and Debian,
  firewalld on the RHEL family); any other release is refused unless you allow it.
- Done (0.7.0): installing all of those from the vendors' cloud images (`vm_install_method: cloud_image`),
  set up by cloud-init in about a minute. Ubuntu keeps its installer ISO as a choice.
- Done: DHCP (the address read from the guest agent) and more network cards with VLANs
  ([interfaces.md](interfaces.md#networks)).
- Done: Secure Boot by default for new VMs, and optional LUKS2 disk encryption unlocked by the VM's
  virtual TPM ([security.md](security.md#secure-boot-and-disk-encryption)), which the web UI's Defaults
  page can also turn on.
- Done: optional IPv6 on a VM's first network card (`net6_mode`: `none`, `auto` or `static`), IPv6 sources in
  the firewall, and UFW filtering IPv6 ([interfaces.md](interfaces.md#ipv6)). Still open: IPv6 on extra network
  cards; IPv6-only VMs; k3s with IPv6.
- Done: the `lvm-split` disk layout for VMs built with the Ubuntu installer: separate volumes for `/var`, `/var/log`,
  `/var/log/audit`, `/tmp` and `/home` with locked-down mount options, sizes in whole GB, the rest of the volume
  group left free, with or without disk encryption ([interfaces.md](interfaces.md#disk-layouts)). Still open: other
  layouts (`/var/tmp`, cloud-image VMs).
- Done: disk encryption on Ubuntu 22.04 and 24.04 is refused before a VM is created, in the playbooks and the web
  UI: it can't work there (no dracut in their server installs, and `systemd-cryptenroll` too old)
  ([security.md](security.md#secure-boot-and-disk-encryption)).
- TPM-unlocked disk encryption on Ubuntu 24.04 (with clevis, or dracut from universe, and a first-boot step that
  works with systemd 255), if wanted; needs real 24.04 installs to test, which CI doesn't run.
- Done: the web UI keeps every value you didn't change as written (text switches, templates, `!unsafe` text,
  variables it has no field for, hand-written firewall rules), and refuses a change whose effect it can't be sure
  of ([web-ui.md](web-ui.md)).
- Web UI, values set by hand (left over from the fix above; nearly all older than it, all about hand-built
  inventories):
  - Variable precedence: the writer puts `servers.hosts` before `servers.children`, so a host defined in both
    can read a different value after a save; groups declared beside `all`, direct `hosts` of a `k8s_<cluster>`
    group and nested `children` of its member groups are dropped; merging the pre-0.7.0 `ubuntu_servers` group
    into `servers` applies `servers`' vars to its hosts.
  - A VMs-page run's rules can differ from what a `group_vars/` file gives the stored inventory.
  - `ansible_ssh_common_args` set by hand (a ProxyJump, say) is replaced by the UI's; keeping it needs the two
    option strings merged so the UI's host-key options stay.
  - A Vault reference set by hand to a variable in the UI's own Vault file loses that variable on a save (the
    Vault is rewritten from the UI's list); hand-set `admin_password` or API token references are rewritten.
  - The UI's own calls keep using its saved token after the inventory's token references are pointed elsewhere;
    an API host written with a trailing slash puts the port in the path.
  - Required-secret checks: a browser save is refused when `admin_password` comes from another variables file; an
    API first setup that leaves out both token fields isn't.
  - Templated SSH keys: the run's confirmation hashes the template text, not the keys it gives, and keys that
    came from a template aren't recorded for the removal warning. A templated `k8s_version` is confirmed by its
    text too.
  - The drain preview doesn't read `updates_k8s_drain` from the `servers` group's vars.
  - A quoted VM ID (`'0101'`) is read as 101 by the UI but as text by the inventory plugin's matcher.
  - A stored node or ISO storage missing from the cached list blocks an unrelated Proxmox save; a stored value the
    playbooks would refuse (an empty `pve_api_host`, an invalid `net6_address`) blocks a save of its page; a list
    holding a template can't be added to; a partial Servers POST can drop a row it names only by its original.
  - The fail-closed checks don't model Ansible's precedence: any group setting the SSH names refuses a change, and
    the firewall check compares only the host's vars, the `servers` group and `all`. An unreadable `host_vars/`
    folder can still fail the Servers page's notes.
  - Groups made by hand keep a server's old name after it is renamed or removed.
  - Left open by the last review of this change: the firewall check misses a change a server inherits from a
    `servers` group template when the server has no firewall variables of its own; the SSH check misses groups
    declared beside `all` (dropped by the save, see above) and a hand-written `firewall_ssh_sources` template that
    reads some other variable; a vars file Python's YAML reader can't load (an impossible date) makes any save
    fail; changing the common rules renames a server's `webui_ufw_allow_host` to `webui_firewall_allow_host` (it
    reads the same rules); the Defaults key note offers a tick that can't add the key while the keys are a
    template; and changing (rather than clearing) a server's dormant rules doesn't let the Hardening save go
    through, though the note says it does.
- Done: the cluster inventory (`usas_pve`) reads the certificate setting as the Proxmox modules do, and stops on a
  value they would refuse ([interfaces.md](interfaces.md#the-cluster-inventory)). Still open: the web UI's Proxmox
  page says a `null` `pve_validate_certs` uses "the module's own default", but the modules refuse it.
- Done: the cluster inventory takes an API host with dots (`pve.example.com`) and an IPv6 address in square brackets,
  and still refuses anything that could change where the API token is sent
  ([interfaces.md](interfaces.md#the-cluster-inventory)).
- The cluster inventory's calls to Proxmox follow a redirect with the API token still attached, even to another
  host (Python's `urllib` keeps the `Authorization` header). Proxmox itself never redirects its API, but a proxy in
  front of it could. Refuse redirects there (the web UI's own calls use `requests`, which drops the header when the
  host changes).
- Done: an extra network card with `mode: none` gets no IPv4 address on AlmaLinux 10 either, and provisioning stops
  when cloud-init reports an error on a cloud image's first boot ([interfaces.md](interfaces.md#networks)).
- Done: extra data disks, formatted and mounted by label while blank, and spread groups that keep a set of
  VMs on different nodes ([interfaces.md](interfaces.md#disks-and-placement)).
- Done (0.8.0): Kubernetes (k3s) clusters on Proxmox: the VMs' disks, placement and tags first (done), then a node profile
  (done: [interfaces.md](interfaces.md#kubernetes-nodes)), the k3s install with its API address (done:
  [interfaces.md](interfaces.md#kubernetes-clusters)), an optional handoff to Argo CD (done:
  [interfaces.md](interfaces.md#handing-a-cluster-over-to-argo-cd-optional)), upgrades and drain-aware fleet updates (done:
  [interfaces.md](interfaces.md#upgrades), [updates.md](updates.md#kubernetes-members)) and web UI fields (done:
  clusters on the Defaults page, members on the Servers page, check-first runs on the Run page). The guide from
  an empty inventory to a running cluster is [kubernetes.md](kubernetes.md).
- Done: the ISO build and the seed files can run as a user without root's privileges on the Proxmox node
  (`playbooks/prepare-node.yml`, [installing.md](installing.md#6-optional-a-node-user-other-than-root)).

**Baseline**
- Done: optional extra hardening, each off by default and documented: kernel and network `sysctl`
  settings, auditd and an AppArmor check ([security.md](security.md#optional-hardening-and-notifications)).
  Limiting `sudo` to a password after provisioning is the default since 0.3.0.
- Done: notifications from unattended-upgrades (mail) and Fail2Ban (mail or a webhook), with an optional
  msmtp relay.
- Done (0.7.0): time synchronisation settings (chrony or `systemd-timesyncd` servers), off by default.

**The web UI and the container image**
- Done: a container image (amd64 and arm64, signed, with an SBOM and provenance) with a web UI that lays
  out the options, writes the inventory and the Vault, and runs the playbooks with a live log, so the
  project runs on Windows with Docker Desktop ([web-ui.md](web-ui.md)).
- Done: passkeys (WebAuthn) as another way to sign in, or the only one with "Require a passkey", on
  `http://localhost` or under the host name in `USAS_PUBLIC_URL` ([web-ui.md](web-ui.md#passkeys)).
- Done: an opt-in, read-only status API for dashboards such as Heimdall, with a token of its own and no
  names, addresses or secrets in its answer ([web-ui.md](web-ui.md#dashboards-heimdall)).
- Done: several Proxmox nodes per inventory: a node per server, picked from the cluster in the web UI,
  with the installer ISO built once per shared storage and on each node for node-local storage.
- Done: a new look (the USAS name and mark, a dark theme by default with light and system themes, the
  Atkinson Hyperlegible fonts), with axe-core and a contrast check of every colour pair in CI.
- Done: an automated keyboard and axe-core check of every page in a real browser in CI (Playwright,
  Chromium).
- Done: the SSH keys shown before they're installed: each key's type, `SHA256:` fingerprint and comment when
  the GitHub user, keys URL or extra keys are saved, and on the Run page before a run that writes
  `authorized_keys`, with a warning when the account has no keys, when the keys differ from what each server got
  at its last run, or when a server has never had keys from the web UI. With a warning, a real run needs
  **These are my keys**, checked again by the server ([web-ui.md](web-ui.md)). Which servers set their own key
  settings comes from `ansible-inventory` itself, so hand-written layouts (`group_vars`, split or shared groups,
  the playbooks' own vars folders, linked folders) are caught too.

**Supply chain**
- Done: CI and the image install hash-pinned sets of Python packages (`requirements-ci.txt`,
  `requirements-webui.txt`).
- Done: a tested list of collection versions. `requirements.yml` pins each Ansible collection to the exact version
  CI tests, a test keeps it that way, and Renovate proposes each new version as its own pull request
  ([dependencies.md](dependencies.md)).
- Done: Renovate's patch, minor and digest updates merge by themselves once every required check passes;
  majors, and a re-pushed release tag of an Action or a CI tool image, wait for the maintainer
  ([dependencies.md](dependencies.md)).
- Done: a pull request that only replaces base images of the test images runs just the changed systems'
  integration jobs ([testing.md](testing.md)). If a supported system is added or removed, update
  `tests/ci-changes.sh` too (its test fails until then).
- Find out why the Kubernetes upgrade test sometimes finds no server that stops kube-vip until another holds the
  API's address (seen once on #241, unrelated to its change), and fix it if it comes back.
- Checking the collections' downloads against recorded checksums, which `ansible-galaxy` can't do itself.

**Security and project health**
- Keep the [OpenSSF Best Practices](https://www.bestpractices.dev/projects/15740) Passing and Silver
  criteria and the OpenSSF Baseline levels 1 and 2 met, and keep the OpenSSF Scorecard score up.
- Signed releases with checksums, an SBOM and SLSA provenance from v0.1.0 on.
- Test every new point release of the supported systems and every Proxmox VE release, and follow Ansible's
  supported versions.

## What ubuntu-server-auto-setup will not do

- **Touch existing VMs' disks.** Provisioning creates VMs that don't exist; it will never reinstall,
  resize or rebuild an existing one. Rebuilding is a deliberate manual step (delete the VM, then run it).
- **Support other hypervisors or clouds.** It is built for Proxmox VE. The baseline works on any server
  running a supported release, but installing elsewhere (VMware, Hyper-V, public clouds) is out of scope.
  (Cloud images are used, as disk images on Proxmox VE.)
- **Support non-LTS or end-of-life releases**, or distributions beyond Ubuntu, Debian and the RHEL family
  above. The OS catalog lists exactly what is supported.
- **Manage applications.** It produces a hardened, up-to-date base server. Web servers, databases,
  containers and their configuration belong in your own playbooks on top.
- **Run workloads on a Kubernetes cluster.** It builds k3s clusters and keeps their nodes updated, but never
  deploys workloads or holds manifests, Helm values or GitOps state: that's a GitOps repository's job (Argo CD's,
  after the optional handoff), or yours.
- **Install other Kubernetes distributions** than k3s, until a real need shows up.
- **Expose anything to the internet.** Not the Kubernetes API, not Argo CD, not the web UI: the API answers the
  cluster's members and the addresses in `k8s_api_sources`.
- **Configure Proxmox HA rules.** It checks that a spread group's VMs (a cluster's servers) are on different
  nodes, and leaves HA rules to you: the API token has no privilege for them.
- **Be a compliance benchmark.** It won't claim CIS or STIG conformance; optional hardening stays opt-in
  and documented.
- **Hold your secrets elsewhere.** Secrets stay in an Ansible Vault you own: on your control node, or in
  the web UI's data volume on your own machine. The project won't add a hosted service, a secret store of
  its own, or user accounts.
- **Become a multi-user automation platform.** The web UI is a local tool for one administrator; for teams,
  use an Ansible UI built for that.
- **Bring back the bash script.** The old `setup.sh` stays in the history only.
