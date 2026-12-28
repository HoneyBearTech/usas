# Changelog

All notable changes to ubuntu-server-auto-setup are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/). Before 1.0.0, a minor version may include changes that need
steps when upgrading (for example a renamed variable); those are listed under "Upgrading" and in
[docs/upgrading.md](docs/upgrading.md).

## [Unreleased]

### Added

- **IPv6 on a VM's first card** (`net6_mode`): `none` (the default: only the link-local address, the router's
  announcements ignored), `auto` (an address and default route from the router's announcements) or `static`
  (`net6_address`, with `net6_prefix`, 64 by default, and an optional `net6_gateway`), for the installer and
  for cloud images, rendered for each family's network service and checked on the real images by
  `tests/cloud-image-boot.sh`. `net_dns` takes IPv6 addresses too. The extra cards stay IPv4 and ignore the
  router's announcements; Ansible keeps connecting over IPv4, and k3s stays IPv4. With `auto`, every supported
  system still starts DHCPv6 when the router's announcements set the managed or other-configuration flag
  (systemd-networkd on Ubuntu and Debian, NetworkManager on the RHEL family; neither can be told not to through
  the settings the project writes). Bad values are refused before anything is created, among them `::`, `::1`
  and multicast addresses as the address, gateway or a DNS server. The web UI has the server's IPv6 mode and address on the Servers page, and the IPv6
  prefix length, gateway and default mode on the Defaults page.
- **IPv6 firewall sources:** `firewall_ssh_sources` and each `firewall_allow` rule's `from` take IPv6 addresses
  and networks, on UFW and on firewalld (as `family="ipv6"` rich rules), and so do the web UI's firewall fields.
  Every source is checked before the firewall changes. On UFW, an IPv6 source on a server whose kernel has IPv6
  turned off is refused with a plain message.
- **A disk layout with separate volumes** (`autoinstall_storage_layout: lvm-split`, the Ubuntu installer only,
  new VMs only): the EFI system partition and an unencrypted /boot, then one LVM volume group (on LUKS2 with
  `vm_disk_encryption`) with its own volume for /, /var, /var/log, /var/log/audit, /tmp, /home and swap, sized
  in whole GB by `autoinstall_lvm_volumes` (by default 10, 6, 3, 1, 2, 2 and 2; a folder left out lives on the
  nearest folder above it that has a volume, no `swap` means no swap at all) and the rest of the group left free
  for growing a volume later
  (`lvextend --resizefs`, docs/interfaces.md). /tmp, /var/log and /var/log/audit are mounted
  `nodev,nosuid,noexec` and /var and /home `nodev,nosuid`, in the spirit of the CIS benchmarks' partitioning
  (no conformance claim; docs/security.md); `autoinstall_tmp_noexec: false` leaves /tmp without `noexec`.
  Sizes that don't fit `vm_disk_gb`, a missing `root`, unknown names, sizes that aren't whole numbers of at least 1
  and an `autoinstall_tmp_noexec` other than `true`, `false`, `yes`, `no`, `on`, `off`, `1` or `0` (a typo would
  otherwise turn `noexec` off) are refused before anything is created, and the layout's name is now checked for
  every layout. The web UI's Defaults page has the layout, the sizes (`root 10, var 6, ...`) and the /tmp switch,
  and the page checks the sizes' format as the role does (whether they fit the disk is the playbooks' check, before
  the VM is created).
  `tests/secure-boot-install.sh` installs the layout, encrypted and not, after the `lvm` install and checks the
  volumes on the running system. The data disks' `mount` can't be /var/log/audit any more.

### Security

- **safe-anything scans the repository on every change** (`.github/workflows/safe-anything.yml`): secrets,
  weaknesses in the code, workflows and configuration, and known-vulnerable dependencies in the lock files, on
  every pull request, every push to `main` and weekly. A finding of high severity or above fails the check; every
  finding goes to code scanning. The scanner runs with a read-only token, and a separate job uploads its results. Its first scan's six
  findings were false positives (placeholders in `inventory/vault.example.yml`, a format pattern, Vault variable
  names, a safe YAML loader); each is silenced on its own line, for that rule only.
- **The Proxmox API token is no longer sent on a redirect.** The cluster inventory (`usas_pve`) and the playbooks'
  own API calls (`ansible.builtin.uri`) followed a redirect of a read with the token still in its header, to any
  host or port, or to plain HTTP. Proxmox doesn't redirect its API; a proxy in front of it, a wrong address or
  someone in the middle (with certificate checks off) could. Neither follows a redirect now.
- **Lint tools:** wcmatch, which ansible-lint uses, moves to 13.0, which fixes GHSA-5fhc-4v76-7q52 (slow matching
  of untrusted paths against patterns with several `**`). Development and CI only; nothing on a managed server
  uses it.

### Changed

- **A Proxmox address that answers with a redirect now stops the run** instead of being followed: the cluster
  inventory says so, also when only one call is redirected, and a playbook treats it as a failed answer, without
  waiting or retrying (the two storage-space reads before a snapshot only leave out their warning; as with any failed
  snapshot call, a redirected clean-up is a warning in the report, and with `updates_snapshot_required: false` the
  update goes on without the snapshot). A redirect to an address `uri` can't read has no HTTP code: the waits for a
  task and for a VM to power off stop at it too, and the other retried reads take it for a dropped connection. Set
  `pve_api_host` (or the cluster file's `api_host`) and the port to the address the API itself answers on.
- **Most of Renovate's updates merge by themselves:** patch, minor and digest updates of every source (Python and
  npm packages, GitHub Actions, Ansible collections, container images and the CI jobs' `python-version` and
  `node-version`) merge once every required check passes, with the exceptions named here. Patch and minor updates of
  the packages, Actions and collections keep a 3-day wait after a release; images (including the web UI image's
  bases) and the interpreter versions have none. The release workflow doesn't run on these pull requests, and the
  real-VM tests run only when one touches what they cover (and weekly). Majors, digest updates of a GitHub Action or
  of a tool image run in the workflows (its release tag moved to other content), updates Renovate can't classify and
  `atheris` still wait for the maintainer ([docs/dependencies.md](docs/dependencies.md#tracking-dependencies)).
- **CI:** a pull request that only updates base images of the test images (a Renovate digest update, for
  example) runs only the updates, baseline and Kubernetes jobs of the systems it changes, and the playbooks jobs
  when it changes the mock Proxmox node's, instead of every integration job; one that changes Ubuntu 26.04's, or
  anything else, still runs everything, and so do pushes to `main` (`tests/ci-changes.sh`, tested by
  `tests/ci-changes-test.sh` in the lint job).

### Fixed

- The README and the quick start now `cd usas` after cloning (the repository's new name), and the README no longer
  says the repository kept its first name. It also lists
  `vm_extra_disks`, the RHEL family's package manager, firewall and automatic updates in the baseline, every role,
  and the `make` targets it left out (`prepare-node`, the per-release test targets, `fuzz`, `webui-browser`,
  `webui-vms` and the catalog checks).
- The web UI's Proxmox page now says the playbooks refuse a blank (`null`) `pve_validate_certs`,
  a list or a mapping, instead of saying it can't tell.
- The cluster inventory (`usas_pve`) takes an API host with dots (`pve.example.com`) and an IPv6 address in square
  brackets (`[fd00::1]`, quoted in YAML), in its file's `api_host` or the inventory's `pve_api_host`; before, it
  refused both. A value it refuses stops it before it calls Proxmox, and the message now names the setting and the
  forms that work. A value of numbers only (`123`, `0x7f000001`), which it used to take as a host name, is now
  refused unless it is an IPv4 address, as is a `pve_api_host` that isn't text (`true`, `10`).
- **The web UI no longer rewrites values set by hand that you didn't change.** A save used to write back every
  field of the page: a switch written as text (`"false"`, `off`, `0`, a template) became whatever its tick box
  showed, a template in an untouched field was written `!unsafe` (so Ansible stopped filling it in), and a
  value the field couldn't show could be changed or refused. Now a save writes only what you changed on the
  page (on the Proxmox, Defaults, Hardening, Updates and Servers pages, the Kubernetes clusters, and the
  "Also authorize this UI's SSH key" switch), and keeps every other value as written: plain stays plain,
  `!unsafe` stays `!unsafe`, and anything typed or built by the UI is still written `!unsafe`. Such a switch
  shows as a choice of **As written** (with how the playbooks read it), **On** or **Off**; a drop-down offers
  the value as written; other fields show it with a note. The pages' checks read these values as the playbooks
  do where that is certain and leave templates to the playbooks. Extra network cards, firewall rules and the
  components a cluster leaves out set by hand as templates are kept too
  ([docs/web-ui.md](docs/web-ui.md#values-set-by-hand)). A value kept this way stays even at the role default,
  and a field an API client leaves out of a form is kept rather than cleared (the pages send a hidden
  `<name>__shown` beside each tick box). Variables of `all` or of a server that the UI has no field for are kept
  as written instead of dropped, so a template elsewhere that uses one (`encrypt_all`, say) keeps working; an
  old `ubuntu_point_release` is kept too. Firewall rules set by hand (`firewall_allow` or `ufw_allow`, `[]`
  included) are kept as written until they are changed on the Hardening page, without the servers' own rules
  added: a server's leftover rules no longer open ports. The UI's own key is added only where
  `webui_authorize_ui_key` is unset, `true` or a word the bool filter reads as on, and never to extra keys set
  as a template. The UI's own Proxmox calls refuse an API host or port set as a template instead of trying port
  8006 with the token, and verify the certificate unless `pve_validate_certs` is `false` itself.
  A save that changes nothing there now also keeps: the `servers` group's own variables and other children,
  the `proxmox_nodes` group's variables and each node's other variables, other groups and hosts of `all`; the
  SSH limit and sources under their names before 0.7.0 (so a server's own `ufw_ssh_limit` still wins); every
  firewall variable, so no save starts or drops the UI's template or turns a server's leftover rules on;
  references to the Vault set by hand; `admin_extra_ssh_keys` as stored (`null` too), the UI's key neither
  added nor removed; an address set to `null` or a number; a server's `net_gateway` set by hand; an empty
  ISO storage or address mode in a drop-down. A first setup at the default admin user writes `admin_user`,
  which the servers' `ansible_user` needs. A VMs page run adds a VM's own rules to those the inventory gives
  (rules set by hand, not the UI's leftovers). The UI's Proxmox calls refuse a port set empty or `null`. An API
  client that leaves out a saved token, or a cluster's components, keeps them. Extra keys set as a template are
  listed in the key previews and no longer block a run. The SSH limit and sources changed on the Hardening page
  apply to every server without its own, whichever name `all` set them under, and a server's own under the old
  name still wins. Editing the other extra keys no longer adds or removes the UI's key: only changing "Also
  authorize this UI's SSH key" (or making the key) does. A save that would turn on another server's leftover
  firewall rules, or hide its own set by hand, by starting the UI's template is refused and names the server.
  A firewall save that would set, change or move a variable for a server whose rules involve a template set by
  hand is refused too: the UI can't tell what that template reads.
  A changed SSH limit or sources is refused, naming the place, where a group also sets it (in `hosts.yml` or
  `group_vars/`, `all` too) or a file next to the inventory can't be read, rather than written where it wouldn't
  apply.
  Extra keys set as a template count as without the UI's key.
- **Disk encryption on Ubuntu 22.04 and 24.04 is now refused before a VM is created** (`vm_disk_encryption`),
  because it could never work there: their installers lack dracut and the `systemd-cryptenroll` options that set up
  the TPM unlock, so the install failed partway. Provisioning and the web UI (the Defaults and Servers pages) say it
  needs Ubuntu 26.04 or newer. On a server that sets it with an older `vm_os` or `ubuntu_release`, choose a newer
  release or turn encryption off. Provisioning also refuses an encrypted server whose old `ubuntu_point_release`
  is another release's (it picks the installer ISO): remove it, or set a point release of the server's release.
  It refuses one whose `ubuntu_iso_name` or `installer_iso_name` is overridden with another file name too.
  Turning `vm_disk_encryption` on for a group that already holds VMs on Ubuntu 22.04 or 24.04 makes their
  provisioning runs stop with this message, existing VMs included; `vm_disk_encryption: false` for those hosts
  (`host_vars/<server>.yml` or their inventory entry) keeps them running as before.
- **An extra card with `mode: none` got an IPv4 address by DHCP on AlmaLinux 10** (VMs from its cloud image):
  cloud-init writes NetworkManager's own settings files there, and a card with neither DHCP nor an address gets
  no IPv4 settings, which NetworkManager takes as DHCP. The first boot now turns IPv4 off on every extra card
  with `mode: none` on the RHEL family; the card stays up, without an address. The same first-boot command, which
  also sets the cards without IPv6 to link-local, now finds each card's settings by its MAC address even when
  the card isn't connected, and fails visibly instead of silently when it can't: cloud-init records an error
  for that boot, and **provisioning now stops with a message when cloud-init reports an error on a cloud image's
  first boot** (or left no report of it, `/var/lib/cloud/data/result.json`), naming the errors and the log that
  names the card (`/var/log/cloud-init-output.log`). The VM is left as it is, and a rerun skips it: fix it by
  hand, or delete it and run again. `tests/cloud-image-boot.sh` now boots every image with such a card, on a
  network with DHCP, and checks that the first boot leaves no cloud-init errors.
  New VMs only: a VM created before keeps the address until it is changed by hand. On it, find the card's
  connection (`nmcli -f NAME,DEVICE connection show`), then run
  `sudo nmcli connection modify "<connection>" ipv4.method disabled` and
  `sudo nmcli connection up "<connection>"` (or reboot the VM; the address it has stays until then). A card that
  is meant to get its address from DHCP needs `mode: dhcp`; with `none` it gets no address on new VMs.
- The Kubernetes node fuzz target failed on a made-up earlier firewall rule from an IPv6 source with a line break
  in its zone, which Python's `ipaddress` accepts. The target now skips made-up IPv6 sources with a zone or a line
  break, which neither UFW nor firewalld accepts.
- **The cluster inventory (`usas_pve`) reads the certificate setting as the playbooks do.** Only `false`, `no`,
  `0` and `off` in the inventory's `pve_validate_certs` turned the check off, so with `n`, `f`, `0.0` or a word with
  spaces around it the cluster inventory checked a certificate the playbooks didn't. And an unknown word in the
  cluster file's own `validate_certs` turned the check off without a word. Both now take the words the Proxmox
  modules take, and anything else stops the cluster inventory before it calls Proxmox. That includes a
  `pve_validate_certs` that is `null`, empty or an unknown word, which it used to read as "check": write `true`
  or `false` ([docs/interfaces.md](docs/interfaces.md#the-cluster-inventory)). And `validate_certs: ""` in the
  cluster file used to turn the check off; it now means "not set here", so the inventory's `pve_validate_certs`
  (`true` if that isn't set) applies. To keep running without the check, write `validate_certs: false`.

### Changed

- **UFW filters IPv6:** the baseline sets `IPV6=yes` in `/etc/default/ufw` (and reloads UFW) before it adds the
  SSH rule, unless the kernel has IPv6 turned off. A server that had `IPV6=no` dropped all IPv6 traffic; with
  `IPV6=yes` its SSH port (with `firewall_ssh_sources: [any]`) and its rules without `from` are open over IPv6
  too, if it has an IPv6 address. Narrow `firewall_ssh_sources` first if that isn't wanted. With
  `firewall_docker_enabled`, the IPv6 rules in UFW's `after6.rules` start to apply as well: new IPv6 connections
  to a port Docker publishes are dropped unless `firewall_docker_sources` or `firewall_docker_allow` lets them in.
- **New VMs ignore the router's IPv6 announcements by default:** every card's network configuration now says
  `accept-ra: false` unless `net6_mode` is `auto`. Before, the network service's default applied, so a VM on a
  network with an IPv6 router took an address and a default route from it. Set `net6_mode: auto` to keep that.
  VMs that exist aren't changed (provisioning skips them).
- **k3s' firewall rules are IPv4 only:** `any` in `k8s_api_sources` now means any IPv4 address (`0.0.0.0/0`)
  on UFW and firewalld. Before, it was a UFW rule from any and a firewalld rule without a family, so a member
  with an IPv6 address had the API (6443/tcp) open over IPv6. The next run adds the IPv4 rule, then removes the
  old rule's IPv6 part (the IPv4 side never closes).
- **kubernetes_node removes IPv6 rich rules on k3s' ports (RHEL family):** an ipv6 rich rule on a k3s port
  (8472/udp, 51820/udp, 10250/tcp, 6443/tcp, 2379-2380/tcp) that `firewall_allow` doesn't add is removed as stale,
  like an IPv4 one; one that `firewall_allow` adds stays.

## [0.9.0] - 2026-12-02

### Added

- **Web UI:** the SSH keys a run puts on the servers are shown before it runs. A Save on the Defaults page
  that changes the GitHub user, the Keys URL or the extra keys shows each key's type, `SHA256:` fingerprint and
  comment, titled by where they come from. The Run page shows them for `keys`, `baseline`, `site` and
  `provision`, warns when the GitHub account has no keys, when they differ from the keys the servers got at
  their last run from the web UI, and when servers never had keys from it, and then needs a tick in
  **These are my keys** before a real run (check runs don't). It names the servers that set their own key
  settings anywhere in the inventory (on their entry, in any group they are in, in `group_vars` or `host_vars`,
  next to the inventory or the playbooks),
  as `ansible-inventory` reads it, which the keys shown don't apply to, and warns when a `group_vars/all/` file
  gives every server key settings other than the Defaults page's; if that can't be checked, the page says so and
  a real run needs the tick. A typo that names
  another real GitHub account no longer replaces your keys unnoticed. The fingerprints each server got are kept in `/data/keys/servers.json`
  (no keys, no comments); the status API and the audit log get none of them.

### Security

- **Lint tools:** wcmatch, which ansible-lint uses, moves to 11.2, which fixes GHSA-53pm-wgxf-c6qf (slow matching
  of untrusted names against patterns with several `*`); bracex, which wcmatch 11.2 needs, moves to 3.2.3.
  Development and CI only; nothing on a managed server uses them.

### Fixed

- **Web UI:** **Preview the keys** shows what the playbook installs: it uses the Keys URL's default when the
  field is empty (it asked for the address "None"), shows the extra keys when GitHub has none, and works
  without a GitHub user when the extra keys are enough. The key download follows redirects only to `https://`
  addresses, at most 3, within 10 seconds in all (a server that sends slowly is cut off), and says plainly when
  GitHub answers "too many requests" (403 or 429) or can't be reached; real runs that install the keys can't
  start while they can't be downloaded, or when there are no keys at all, as the playbook would stop.
- **Web UI:** a Keys URL saved with the `{{ github_user }}` placeholder (a mirror such as
  `http://mirror.lan/{{ github_user }}.keys`) is filled in again during runs; it was passed to the roles as
  literal text, and the authorized-keys download failed. Any other template text in the field is still kept as
  data.
- **Updates:** servers are planned into waves in inventory order again. The plan used the order in which the
  servers finished their checks, which can change from run to run, so a Kubernetes agent could be updated in
  the wave before its server.
- **Baseline and updates, RHEL family:** package installs and upgrades no longer fail now and then with
  "DebuginfoInstall ... is a built-in class" once dnf-plugins-core is installed. Two of its plugins (copr and
  debuginfo-install) can fail to load in a way that breaks dnf's next transaction; the playbooks now leave
  them out of their own dnf runs. dnf on the command line is unchanged.
- **Web UI:** host and node names in the run results, the Run page's ISO table, Updates and the VM run page
  keep their case; the table heading style had turned them into capitals (`SRV-01`).
- **Web UI:** on the VMs page the table uses the width of the window, so the address and playbook columns are in
  view on a laptop screen instead of behind a sideways scroll.
- **Web UI:** a server error that comes back as plain text no longer shows as a bare "Internal Server Error": the
  message says it wasn't done and that the container's log (`docker logs usas`) has the cause.
- **Web UI:** on a phone, a table's title (such as "The last runs, newest first") spans the card instead of
  wrapping one word per line.
- **Web UI:** the passkey name field on the Account page looks like the other fields; it had the browser's own
  small grey box, which read as disabled.
- **Web UI:** on a phone, once VMs are selected on the VMs page, a bar at the bottom of the screen goes to the run
  panel, which comes after every VM in the list.

### Changed

- **Repository:** the repository is now `HoneyBearTech/usas` (#218). The old address still forwards to it, and
  the links in the docs point at the new name.
- **Ansible collections are pinned to exact versions** in `requirements.yml` (`community.proxmox` 2.1.0,
  `community.general` 12.6.8, `ansible.posix` 2.2.2, the ones CI tests with) instead of ranges, so every install gets
  the same tested versions. `make deps` replaces a collection whose version differs, Renovate proposes each new
  version as its own pull request, and the release notes' "Tested with" section fails if an installed collection
  differs from its pin.
- **CI:** the jobs restore the Ansible collections from a cache kept for a week (keyed on `requirements.yml`)
  instead of downloading them from Galaxy on every run, which took between 17 seconds and almost 2 minutes a job.
- **CI:** the playbooks integration tests (`tests/run.sh`) run in three parts on their own runners, installer and
  provisioning, the baseline, and the baseline's options, so the longest job takes about 20 minutes instead of
  45. A new job checks the three parts' task coverage together (still at least 80%). `make test` still runs
  everything; `make test PART=baseline` runs one part.
- **CI:** a new push to a pull request cancels the CI, CodeQL and fuzzing runs still going for its last push. A
  pull request that changes only the web UI, the docs, the fuzz targets or other files the integration suites
  never read skips the OS matrix (the required "Integration tests" check passes with the suites skipped); pushes
  to `main` still run everything. The fuzz targets run one per CPU, so the fuzzing job takes about 5 minutes
  instead of 20, and the weekly ten-minute run fits its time limit again.
- **Web UI:** once every setup step is done, the overview shows the recent runs first and folds the steps into a
  "Setup steps: all 5 done" line below them.
- **Web UI:** the VMs page's CPU and memory bars are grey, turning amber above 75 % and red above 90 %, instead
  of all orange whatever the value.
- **Web UI:** the VMs page keeps its filters and sort in the address (such as `/vms?q=web&sort=-cpu`), so a
  reload, the back button and a shared link keep them.
- **Web UI:** the sidebar's Overview link has no "Workspace" heading of its own.
- **Web UI:** the Proxmox page says what the "Import" badge on an ISO storage means.
- **Dependency updates:** Renovate (`renovate.json`) proposes them in place of Dependabot, moving the pins in
  `requirements-ci.txt` and `requirements-webui.txt` (never the hand-set floors in `requirements.txt`,
  `requirements-dev.txt` or the `.in` files), with the same
  groups and limits (Python below 3.15 and ansible-core below 2.21, Node.js long-term-support releases only,
  the test images by digest only) and also watches the Ansible collections and the tool images the checks run.
  Patch and minor updates of the Python and npm packages and the GitHub Actions merge by themselves after a
  3-day wait once every required check passes (security fixes skip the wait; the wait covers the updated
  package only: an automatic update may also move other pins its new version requires, sometimes to a new
  major, and every required check still gates it), and so do the CentOS Stream
  digests of the test image, with no wait; major updates and every other image update wait for the maintainer
  ([docs/dependencies.md](docs/dependencies.md#tracking-dependencies)). Dependabot's alerts stay on; its update
  pull requests and `.github/dependabot.yml` are gone.
- **Fleet updates, Kubernetes members:** before rebooting a server that holds its cluster's API address
  (`k8s_api_vip`), the updates playbook hands the address to another server and waits until the API answers
  there, as `make kubernetes-upgrade` does, instead of leaving the API unanswered for a few seconds during the
  reboot. A handover that fails uncordons the node and fails the server without a reboot
  ([docs/updates.md](docs/updates.md#kubernetes-members)).
- **OS catalog:** the cloud images pinned are now Ubuntu 22.04 (20261109), 24.04 (20261017) and 26.04
  (20261108), Debian 12 (20261117-2665) and 13 (20261123-2671), CentOS Stream 9 and 10 (20261124.0), Rocky Linux
  9 (9.9-20261112.0) and 10 (10.3-20261112.0) and AlmaLinux 9 (9.9-20261116) and 10 (10.3-20261116.0). Ubuntu,
  Rocky Linux and AlmaLinux sign their checksums, and the signatures are checked. Debian and CentOS Stream
  publish no signatures for these images (the catalog marks them `signed: false`), so their checksums are
  unsigned and come over HTTPS only. Rocky Linux and AlmaLinux move to point releases 9.9 and 10.3.
- **k3s catalog:** adds k3s v1.36.6+k3s1 and v1.37.2+k3s1, moves kube-vip to v1.3.2, Helm to v4.3.2 and Argo
  CD's chart to 10.17.1 (Argo CD v3.6.1); `make k3s-catalog` now keeps the pinned chart unless `CHART=<version>`
  or `CHART=newest` asks for another.

## [0.8.1] - 2026-11-02

### Added

- New VMs are also tagged in Proxmox with the node they're created on (`pve_node`, in lower case), so after a
  migration their tags still say which node they belong on. `pve_tag_node: false` leaves it off; existing VMs
  keep their tags ([docs/interfaces.md](docs/interfaces.md)).

### Fixed

- **Web UI, Servers page:** a save dropped each server's `vm_spread_group` and `vm_extra_disks`, which the page
  had no fields for (seen on all five members of a test cluster). It now has an **Extra disks** and a **Spread
  group** field per server, checked against the `data_disks` and `proxmox_vm` roles' formats. A value either
  field can't show is kept as written, and the page notes a field whose variable `host_vars/<server>` sets, which
  applies over the page's. Keeping them in `host_vars/` is now optional.
- **Kubernetes clusters:** a cluster's servers may be of different OS families. kube-vip ran as one DaemonSet
  with one interface name for every server (`k8s_api_vip_interface`), and the cloud images name the card
  differently (`ens18` on Ubuntu, `eth0` on AlmaLinux and Rocky Linux), so `make kubernetes` refused a mixed set of
  servers. Each server now has a kube-vip DaemonSet of its own, with its own interface: `k8s_api_vip_interface` if
  set (in a server's `host_vars`, for that server alone), else the server's interface for its default route. A
  cluster built with 0.8.0 moves over on its next `make kubernetes`: k3s replaces the old DaemonSet with the new
  ones as it applies the new manifest, and the VIP is unanswered for a few seconds while a new kube-vip takes it
  (one missed probe, under 5 s, on a real three-server cluster).
- **Provisioning:** VMs are created one at a time. Proxmox copies a cloud image into a new VM's disk under the
  storage's cluster-wide lock, and with five cloud-image VMs on one shared storage at once, one failed waiting for
  it (`cfs-lock 'storage-<name>' error: got lock request timeout`); `proxmox_kvm` then waited out its 900 s
  timeout and reported only the task's first log line. A rerun creates the missing VM.

## [0.8.0] - 2026-11-02

Kubernetes clusters: servers in a `k8s_<cluster>_servers` or `_agents` group become a k3s cluster. The baseline
prepares them (k3s' ports open between the members only, kernel settings, swap off, Longhorn's prerequisites and
k3s' SELinux policy), and a new playbook installs k3s from a binary pinned by its checksum, joins the servers one
at a time behind an API address kube-vip moves between them, and gives LoadBalancer services addresses from a
pool. Upgrades go one node at a time, each drained, under a lock in the cluster; fleet updates drain a member
before its reboot and never reboot two of a cluster's servers together. An optional last step hands the cluster
to Argo CD and a Git repository, once. The web UI edits clusters with write-only join tokens and runs the
playbook check first. The join tokens stay in the Vault and the admin kubeconfig on the servers. Without a
`k8s_*` group, nothing changes. A new guide, [docs/kubernetes.md](docs/kubernetes.md), goes from an empty
inventory to a running cluster.

### Added

- **k3s clusters** ([docs/interfaces.md](docs/interfaces.md#kubernetes-clusters)): `make kubernetes`
  (`playbooks/kubernetes.yml`, new `k3s` role) installs k3s on the members of each `k8s_<cluster>_servers` and
  `k8s_<cluster>_agents` group once the baseline has prepared them. It checks every member before any changes,
  starts the first server, joins the other servers one at a time (each first checking etcd's and the API's ports
  with those already in, so a firewall in the way stops the run with the hosts named), then the agents, and waits
  until every node is Ready. The binary is installed only if it matches the SHA-256 in the new k3s catalog
  (`roles/k3s/vars/catalog.yml`: v1.36.5+k3s1 and v1.37.1+k3s1), with its own systemd unit and no install script.
  With `k8s_api_vip`, kube-vip holds the API's address and the others join through it; with `k8s_lb_pool`,
  LoadBalancer services get addresses from kube-vip's cloud provider; both images by digest. The join tokens come
  from the Vault (`vault_k8s_token_<cluster>`, `vault_k8s_agent_token_<cluster>`), never from the playbook, and an
  agent holds only its own. Secrets in etcd are encrypted and the servers tainted by default. The admin
  kubeconfig stays on the servers; a read-only one can be fetched (`k8s_fetch_readonly_kubeconfig`). A member
  on another release is refused, unless the run is an upgrade (below). **New outbound dependencies** for Kubernetes members:
  k3s' releases on GitHub, `ghcr.io` (kube-vip) and the registries k3s pulls its own images from.
- **k3s upgrades** ([docs/interfaces.md](docs/interfaces.md#upgrades)): `make kubernetes-upgrade`
  (`playbooks/kubernetes.yml --tags upgrade`) moves each cluster to its `k8s_version`, forward only and at most one
  minor release at a time (an older release, or a skipped minor, is refused before anything changes). It takes a
  lock in the cluster (`kube-system/usas-upgrade-lock`), so a second run stops instead of racing, then upgrades
  the servers one at a time and then the agents: each node cordoned and drained from another server
  (`k8s_drain_timeout`), a server holding the VIP first handing it to another server (its kube-vip stopped until
  the address has moved and the API answers there), the binary replaced only if it matches the catalog, k3s
  restarted, and the node uncordoned once it's Ready on the new release (and a server's etcd healthy). A run
  that stopped can be run again; members already upgraded are left alone.
- **Drain-aware fleet updates** ([docs/updates.md](docs/updates.md#kubernetes-members)): a member of a
  `k8s_<cluster>_servers` or `_agents` group is cordoned and drained before a reboot and uncordoned once it's back
  and healthy (`updates_k8s_drain`, on by default; `updates_k8s_drain_timeout`, `updates_k8s_ready_timeout`,
  `updates_k8s_node_name`); a drain that fails is undone and the server isn't rebooted. With
  `updates_k8s_wait_longhorn`, the next wave waits until every attached Longhorn volume is healthy again. The
  wave planner never puts two servers of a cluster, or a server and its agents, in one wave. The report gains
  `k8s` per server.
- `make k3s-catalog` and `make k3s-catalog-check` (`tools/update_k3s_catalog.py`) refresh and check the k3s
  catalog against GitHub and GHCR; the weekly "OS catalog" workflow reports it in the same issue.
- **An optional handoff to Argo CD** ([docs/interfaces.md](docs/interfaces.md#handing-a-cluster-over-to-argo-cd-optional)):
  with `k8s_bootstrap_argocd: true`, `make kubernetes` installs Helm v4.3.1 and Argo CD's chart 10.11.6 (Argo CD
  v3.5.6) on the cluster's first server, each only if it matches the k3s catalog's SHA-256, with the values
  homelab-kube's `apps/argocd.yaml` adopts, then creates one root Application that syncs a folder of a Git
  repository (`k8s_bootstrap_repo_url`, HTTPS only, `k8s_bootstrap_path`, `k8s_bootstrap_revision`, and
  `k8s_bootstrap_repo_ca` for a Git server with its own CA). It does this once: a later run leaves Argo CD and the
  root Application to Git. Argo CD's initial admin password is never read or printed; the docs say how to read it.
  The catalog tool takes Helm's and the chart's hashes only from their upstream signatures (new keys in
  `tools/k3s-catalog-keys/`). Off by default. **New outbound dependencies** with it on: `get.helm.sh`, Argo's chart
  releases on GitHub, and the registries Argo CD's images come from (`quay.io`, `ecr-public.aws.com`).
- **Kubernetes clusters in the web UI**: the Defaults page has a **Kubernetes clusters** section (name, k3s
  version from the catalog, API address, LoadBalancer pool, API sources, taint, pod network, Longhorn's
  prerequisites, packaged components and more), written as the `k8s_<cluster>` group's vars, with write-only
  join tokens that are typed in or made by the server and shown once. The Servers page has a cluster and a role
  (server, agent or none) per server. The Run page runs `kubernetes.yml` for a cluster with the `install` or
  `upgrade` tag, a check first, then for real once after a confirmation (an upgrade's names the version), each
  step in the audit log. The VMs page shows each member's cluster and role, filters by cluster and warns when an
  update wouldn't drain a member; the Updates page has the drain and Longhorn settings, and a cluster the Argo CD
  handoff. Groups and variables set by hand in the inventory are kept when the UI saves. The UI never shows a
  kubeconfig or talks to a cluster itself.

- **[docs/kubernetes.md](docs/kubernetes.md)**: building a k3s cluster from an empty inventory (the groups, the
  join tokens, provisioning, the baseline, `make kubernetes`), kube-vip and the pool, upgrades, drain-aware
  updates, the Argo CD handoff, the web UI, how a cluster built by hand joins fleet updates only, and
  troubleshooting (the etcd port check, UFW's SSH rate limit, a reinstalled node). The README, the roadmap and
  the docs index link it; the README and the roadmap say what USAS won't do with a cluster.

### Security

- The assurance case covers Kubernetes: new actors (a cluster member that may be hostile, a host on the
  cluster's network, whoever can merge to the branch Argo CD follows), trust boundaries B28 to B33 (k3s' and
  kube-vip's downloads, the tokens and configuration written to the members, traffic between members, the API
  and the read-only kubeconfig, what a cluster reports back, Helm, the chart and the Git repository), Rancher's
  repository in B21, and the principle that a cluster changes one server at a time with etcd's quorum checked
  before the next. `docs/security.md` says what it doesn't protect (the Vault, a member's root and the GitOps
  branch each control the cluster; forged addresses on the LAN; unsigned upstream releases; rotating a running
  cluster's secrets); `docs/dependencies.md` covers the k3s catalog, the images k3s and Argo CD pull by tag, the
  upstreams' licenses and how their vulnerabilities are handled.

### Fixed

- A Kubernetes cluster's API address (VIP), its LoadBalancer addresses and any other `/32` address a guest agent
  reports are no longer taken as a VM's address, on the VMs page and in the `usas_pve` inventory plugin (new
  option `exclude_addresses`): kube-vip puts them on whichever member holds them.
- **Kubernetes node profile:** pods reach the API (through its service) and metrics-server reaches the kubelets with
  their own pod-network addresses, which the firewall rules didn't allow. They now allow k3s' pod network
  (`10.42.0.0/16`) to the kubelet's 10250/tcp on every member and to 6443/tcp on servers, on UFW and firewalld. On
  firewalld (the RHEL family) pod traffic between nodes was rejected, so a service whose pod ran on another node,
  a LoadBalancer address included, never answered: the pod and service networks are now in the `trusted` zone
  there, as k3s documents. A server without `/etc/fstab` no longer fails the swap step.
- **Host keys:** provisioning several VMs at once could lose a new VM's host key from the control node's
  `known_hosts`, so that VM's run stopped with "No ED25519 host key is known" (seen with five new VMs). Each
  write replaced the whole file while another was writing it; they now take turns, as do the baseline's entries
  for a new SSH port.
- **Extra disks:** the baseline couldn't find a `vm_extra_disks` disk on a Proxmox VM ("has no disk with the
  serial usas-<label>"), so it stopped there. It looked for a `/dev/disk/by-id` link named after the serial, but
  Proxmox names those links after the drive (`drive-scsi1`), and only some systems add one for the serial. Each
  disk is now found by the serial `lsblk` reports.
- **Web UI, Kubernetes clusters:** in an inventory whose servers are still in `ubuntu_servers` (the name before
  0.7.0), a cluster group added there by hand didn't show on the Defaults or Servers page, and the next save
  dropped it from `hosts.yml`. It's now read there too, and saved under `servers` with the servers.
- **Kubernetes docs:** the guide and `k8s_api_vip_interface` now say that a cluster's servers need one interface
  name for the VIP, which means one OS family on the cloud images (`ens18` on Ubuntu, `eth0` on AlmaLinux and
  Rocky Linux). A mixed set was refused by `make kubernetes`'s checks, as it should be, but nothing said so up
  front.
- **Kubernetes docs:** the guide's cluster example sets `vm_spread_group` and `vm_extra_disks` in `hosts.yml`,
  where a save from the web UI's Servers page drops them (it has no fields for them). The guide now says to put
  them in `host_vars/<server>.yml` with the web UI, as interfaces.md did, and what a save keeps; interfaces.md no
  longer says the `k8s_*` groups need an inventory of your own.
- **Kubernetes, check mode:** a check run on a cluster not built yet (`make kubernetes --check`, which the guide
  runs first, and the web UI's check before every real run) failed on the first server with "Could not find the
  requested service k3s", so the web UI never offered the install. Check mode no longer asks systemd to start a
  unit that it would only write.
- **Web UI, VMs page and update plans:** whether a Kubernetes member is drained before a reboot was worked out
  once per cluster, from whichever group set `updates_k8s_drain` first. `updates_k8s_drain: false` on one
  member's entry was missed, so the page showed it as drained and an update plan didn't warn, while the update
  rebooted it without a drain; set on the agents' group, it marked the servers too. It's now each member's own
  value, read as Ansible reads it.

## [0.7.0] - 2026-11-01

Servers other than Ubuntu: new VMs install Ubuntu 22.04, 24.04 and 26.04 LTS, Debian 12 and 13, and CentOS
Stream, Rocky Linux and AlmaLinux 9 and 10 from the vendor's cloud image, set up by cloud-init in about a
minute, and the baseline hardens all of them (UFW on Ubuntu and Debian, firewalld and SELinux on the RHEL
family). An OS catalog pins every image by URL and checksum, checked against the vendors' signatures, and every
image is booted and hardened in a real VM each week. A new updates playbook, with its own web UI page, schedules
and VMs-page runs, keeps servers patched in cluster-aware waves with optional snapshots and notifications. VMs
can get extra disks, spread groups and Kubernetes tags; servers can follow your own time sources; and
Docker-published ports can obey the firewall. Some variables lose "Ubuntu" or "UFW" from their names: the old
names are still read until 1.0, and every run lists the ones an inventory still uses.

### Upgrading

- **New names, old ones still read until 1.0** ([docs/upgrading.md](docs/upgrading.md#to-070-new-names)): the
  group `ubuntu_servers` is now `servers`; `ufw_allow`, `ufw_ssh_sources`, `ufw_ssh_limit`,
  `ufw_default_incoming` and `ufw_logging` are now `firewall_*`; `apt_upgrade` is now `pkg_upgrade`; and
  `ubuntu_release` is now `vm_os` (`ubuntu-<release>`). Nothing has to change now: each run lists the old names
  the inventory still uses. A new name set in the inventory wins over the old one.
- The web UI reads an inventory written by an older version and saves it with the new names (`servers`,
  `firewall_*`, `webui_firewall_*`) the next time any page is saved. Its "Ubuntu point release" field is gone:
  the OS catalog pins the point release, and a value saved there before is dropped on that save.
- The role `ubuntu_release` is now `os_catalog`. Only playbooks of your own that list `ubuntu_release` as a
  role or include it (`include_role: name: ubuntu_release`) need the new name; the inventory variables keep
  theirs.
- `ubuntu_point_release` now defaults to empty, meaning the point release the OS catalog pins (26.04.1 in
  this release). An inventory that sets it explicitly keeps working: the catalog's point release is checked
  against the catalog's checksum, any other against Ubuntu's signed `SHA256SUMS`, as before. Clear it (or
  leave the web UI's field empty) to follow the catalog from release to release.
- A mirror in `ubuntu_iso_base_url` no longer needs to publish `SHA256SUMS.gpg` for the point release the
  catalog pins: the pinned checksum decides.
- **The baseline stops on a release it doesn't support**, before changing anything. It supports the OS
  catalog's releases: Ubuntu 22.04, 24.04 and 26.04, Debian 12 and 13, CentOS Stream, Rocky Linux and
  AlmaLinux 9 and 10. To run it on another Debian, Ubuntu or RHEL-family release anyway, set
  `baseline_allow_unsupported: true` for that server; each run then warns about it. A release past the end of
  its standard support still runs, with a warning.

### Added

- **Every cloud image is booted and hardened in a real VM, weekly** ([testing.md](docs/testing.md#real-cloud-images-in-a-vm)):
  `tests/cloud-image-boot.sh` downloads the image the OS catalog pins, checks its checksum, boots it in QEMU with
  KVM and OVMF with Secure Boot on the proxmox_vm role's own cloud-init seed, then runs the baseline on it twice,
  checks it, and moves SSH to port 2222, with SELinux enforcing on the RHEL family. The new "Cloud images"
  workflow runs it for every release, weekly, by hand, and on pull requests that change the catalog, the seed
  templates or the test.

- **Kubernetes node profile** ([docs/interfaces.md](docs/interfaces.md#kubernetes-nodes)): the baseline's new
  `kubernetes_node` role prepares every server in a `k8s_<cluster>_servers` or `k8s_<cluster>_agents` group for
  k3s, and leaves other servers alone. k3s' ports open only to the other members' own addresses (flannel and the
  kubelet from every member; on servers also the API from the members and `k8s_api_sources`, and etcd from the
  other servers), with rules for members that left removed; the `br_netfilter` and `overlay` modules,
  forwarding and bridged traffic through iptables; swap off; a running time service required; Longhorn's
  prerequisites with `k8s_longhorn_prereqs`; and on the RHEL family k3s' SELinux policy from Rancher's
  repository, its key pinned by fingerprint (release 9 only: Rancher has no stable build for 10 yet). It
  doesn't install k3s. **New outbound dependency** on the RHEL family: `rpm.rancher.io`, for Kubernetes nodes
  only.
- **Extra disks, spread groups and Kubernetes tags for VMs** ([docs/interfaces.md](docs/interfaces.md#disks-and-placement)):
  - `vm_extra_disks` adds empty disks (`scsi1` and up, each with the serial `usas-<label>`) to a new VM after its
    install, and the baseline's new `data_disks` role formats each one while it's blank (`ext4` or `xfs`) and mounts
    it by label with `nofail`. A disk that holds anything is left as it is, and the run stops.
  - Servers that share a `vm_spread_group` must have their VMs on different nodes: `provision-vms.yml` checks it
    before creating anything, for every server in the inventory, where existing VMs run now.
  - A server in a `k8s_<cluster>_servers` or `k8s_<cluster>_agents` group gets the Proxmox tag
    `usas-k8s-<cluster>-server` or `-agent` on its new VM. The first step towards Kubernetes clusters; installing
    k3s comes later.
- **Time sources (NTP)**, off by default ([docs/interfaces.md](docs/interfaces.md),
  [docs/security.md](docs/security.md#optional-hardening-and-notifications)): `time_sync_servers` and
  `time_sync_pools` replace the OS's own time sources in the time service the server runs, chrony (Ubuntu
  26.04, the RHEL family) or systemd-timesyncd (Ubuntu 22.04 and 24.04, Debian), installed if missing. Both
  empty (the default) leaves the OS's time sync untouched; emptying them again brings its sources back. Also on
  the web UI's Defaults page. **New outbound dependency** when set: the servers' clocks follow your NTP servers
  over plain NTP (assurance case B25).
- **Docker-published ports can obey the firewall** (`firewall_docker_enabled`, off by default; Ubuntu and
  Debian): rules in Docker's `DOCKER-USER` chain, kept in UFW's `after.rules` and `after6.rules`, drop new
  connections to published container ports unless their source is in `firewall_docker_sources` or the port is
  in `firewall_docker_allow`. Skipped with a message on servers without Docker; refused on the RHEL family. On
  the web UI's Hardening page too. A firewall change: trust boundary B27 in the
  [assurance case](docs/assurance-case.md) ([interfaces](docs/interfaces.md), [security](docs/security.md)).
- **The updates playbook can cover every VM on the cluster** ([docs/updates.md](docs/updates.md#every-vm-on-the-cluster)):
  copy `inventory/pve.usas_pve.example.yml` to `inventory/pve.usas_pve.yml`, and `make updates-check` and
  `make updates` add the cluster's VMs, through a new inventory plugin (`usas_pve`) that reads the inventory's
  own API settings. Your servers keep their names and settings (matched by `pve_vmid`); other VMs are
  `vm-<vmid>` in `usas_pve_vms`, reached with their host key pinned as `usas-<cluster>-<vmid>`
  ([docs/host-keys.md](docs/host-keys.md#4-vms-you-didnt-create-the-updates-playbooks-cluster-inventory)).
  Containers, templates, stopped or locked VMs, Windows and VMs tagged `usas-no-updates` are reported, never
  contacted. Filters by node, tag, pool and name, and an exclude list. **New attack surface:** VM names, tags
  and guest-agent answers from the cluster now shape the updates run's inventory; names and groups are fixed,
  values are never templated, and an address from a guest is used only with its pinned key (assurance case
  B20).
- **Snapshots before updates** (`updates_snapshot: true`, off by default;
  [docs/updates.md](docs/updates.md#snapshots)): each VM gets a Proxmox snapshot of its disks just before its
  update, on the node it runs on now. VMs whose disks can't have one, locked VMs and servers without a VM ID
  are skipped (or, with `updates_snapshot_required: false`, updated without). Old snapshots are cleaned up
  (`updates_snapshot_keep: 1`, `updates_snapshot_max_age: 7` days), only ever the playbook's own: the
  `usas_upd_` name and its description marker. An unhealthy VM keeps its snapshot; the report warns about a
  storage over 85 % used; [docs/updates.md](docs/updates.md#rolling-back) is the rollback runbook. Needs
  `VM.Snapshot` on the token's role, never `VM.Snapshot.Rollback`
  ([docs/installing.md](docs/installing.md#2-create-the-proxmox-api-token)). **New attack surface:** the
  control node now writes to the Proxmox API (creates and deletes snapshots), argued in the assurance case
  (B23).
- **The Updates page and updates on a schedule** ([docs/web-ui.md](docs/web-ui.md#walking-through-it)):
  `/updates` shows each server's newest updates result, the schedules and the updates playbook's settings
  for every server. A passing updates check run's page offers **Schedule this plan**, with the password again:
  the check, or the check and then the update (only if the check passed with no failed or unreachable server
  and no package removals), on chosen weekdays, from a start time for 30 to 720 minutes, in a time zone. The
  container's own scheduler runs them (`USAS_SCHEDULER`, on by default); `docker exec usas python -m usas_web
  updates --schedule <id>` runs one from host cron or a systemd timer instead. Every step is in the audit log.
- **Updates from the VMs page** ([docs/web-ui.md](docs/web-ui.md#walking-through-it)): choose **Updates**
  for the selected VMs, then what to install (every update or security only), whether they may reboot, a
  Proxmox snapshot (offered only when the API token has `VM.Snapshot` and the disks can have one) and whether
  to ignore the update windows. A check run lists what each VM would install; its page shows each server's
  packages, reboot, snapshot and wave, and offers the real run for 30 minutes with a confirmation that names
  the VMs that may reboot. The audit log records the playbook, the choices and what each server ended as. The
  Run page offers `updates-check` and `updates` for the inventory's servers.
- **The updates playbook on Debian 12 and 13** ([docs/updates.md](docs/updates.md)): security updates from
  Debian-Security, and a waiting reboot found by comparing the newest kernel in `/boot` with the running one.
  The supported releases and their end-of-support dates now follow the OS catalog (Ubuntu's dates move to the
  catalog's). The updates integration tests run on Debian 12 and 13 too.
- **The updates playbook on CentOS Stream, Rocky Linux and AlmaLinux 9 and 10** ([docs/updates.md](docs/updates.md)):
  dnf lists the pending updates, a dry run shows what installing them would do (dependencies and new kernels
  included), and dnf installs them with its signature checks. Security updates are those a security advisory
  fixes (`dnf updateinfo`); CentOS Stream publishes no errata, so `updates_scope: security` installs every
  update there, and the report says so. A waiting reboot comes from `dnf needs-restarting -r`, or, without
  dnf-plugins-core, from the kernels in `/boot`. The report lists the packages locked with dnf versionlock and
  what dnf-automatic does, and a busy rpm lock makes the server `busy`. Package names and excludes may now
  have upper case and `_` (`NetworkManager`). The updates integration tests run on all six, against signed dnf
  repositories with a security advisory.
- The baseline's reboot check on the RHEL family no longer reports a reboot as needed on a server without
  dnf-plugins-core (where `dnf needs-restarting` doesn't exist): it compares the kernels in `/boot` instead.
- **Waves that know about the cluster** ([docs/updates.md](docs/updates.md#waves)): the updates playbook plans
  the batches it updates servers in. A wave holds at most `updates_serial` servers (25 %), one server of each
  update group (`updates_group_max_parallel: 1`; groups from `updates_group` and the Proxmox tags
  `usas-group-<name>`), and two that may reboot on each Proxmox node (`updates_node_max_parallel: 2`). A check
  run plans the waves too; the report gives each server's wave, groups and whether Proxmox HA manages it.
  `updates_serial` can now be set in the inventory as well as with `-e`.

- **The OS catalog** (`roles/os_catalog/vars/catalog.yml`): every image the project installs, pinned by URL
  and checksum like a lock file, for Ubuntu 22.04, 24.04 and 26.04 LTS, Debian 12 and 13, CentOS Stream 9 and
  10, Rocky Linux 9 and 10, and AlmaLinux 9 and 10. This release installs only the Ubuntu installer ISOs from
  it; the cloud images are for the coming releases' other operating systems. `tools/update_os_catalog.py`
  (`make catalog`) builds it from the vendors' indexes and checks their signatures with `gpgv` against pinned
  fingerprints; CentOS Stream and Debian's cloud images, which aren't signed, are marked `signed: false`.
  `make catalog-check` checks every pin again. ([interfaces.md](docs/interfaces.md#the-os-catalog),
  [testing.md](docs/testing.md#the-os-catalog))
- A weekly "OS catalog" workflow checks every pinned image against the vendors (signature, checksum, still
  downloadable), and opens an issue when one fails or a newer build is out. It also runs on pull requests
  that change the catalog.
- **A playbook that keeps servers updated** (`playbooks/updates.yml`, `make updates-check`, `make updates`;
  [docs/updates.md](docs/updates.md)), for Ubuntu 22.04, 24.04 and 26.04: the servers this project
  installed and others you add to the new group `other_servers`. It never configures a server. A check run
  reports, for each server, the pending updates (security ones marked), held, phased and excluded packages,
  what its automatic updates already do, and whether it waits for a reboot. An apply installs `all` or
  `security` updates (`safe` by default, which never removes a package; `dist` opt-in), a batch at a time.
  It waits for a busy package manager and then skips the server as `busy`. It reboots only with
  `updates_reboot: if_required`, inside `updates_reboot_window`, and holds the reboot on an encrypted VM
  after a Secure Boot update. It then checks the server's health (services, system state, units that
  failed, optional URLs) and stops starting servers after a failure. Maintenance windows (`updates_window`) and an opt-out
  (`updates_enabled: false`) are per server or group, and every run writes a JSON and a text report on
  the control node.
  **New attack surface:** the control node now connects with sudo to servers this project didn't install,
  and reads what they report about their packages. Such a server is never sent the Vault admin password
  as its sudo password (unless `updates_allow_shared_become_password`), host keys are checked strictly,
  and reported data is checked, stripped and capped before it reaches the report
  ([docs/security.md](docs/security.md), assurance case boundaries B18 and B19).
- **Notifications from the updates playbook** ([docs/updates.md](docs/updates.md#notifications)): once per
  run, the control node mails the summary through the servers' relay settings (`mail_relay_*`) to
  `updates_notify_mail` (default `unattended_upgrades_mail`) and/or posts it to `updates_webhook_url`
  (`text` or `json`, as for Fail2Ban), `on-change` by default, or `always` or `only-on-error`. The relay's
  certificate is checked (a small module of the role, since Ansible's mail module doesn't check it).
  A notification that can't be sent fails the run after the report is written.
- VMs page: select running Ubuntu VMs (up to 25) and run the baseline against them in check mode, with a
  preset (SSH keys only, SSH hardening and Fail2Ban, the full baseline, or chosen parts) and each VM's
  address, SSH port, login user and extra firewall rules. Each VM's host key is pinned by cluster and VM ID
  after you compare the fingerprints, the plan is reviewed with what it would change on a server already in
  use, and the run's page shows each host's result. **New attack surface:** the web UI now connects over SSH
  to VMs it didn't create. A VM that isn't a server in the inventory is named `vm-<vmid>`, gets none of the
  Vault's secrets (no admin, sudo or relay password, no webhook URL) and keeps passwordless sudo; credentials
  follow the inventory's `pve_vmid`, never a VM's tags or description.
- VMs page: real runs. A check run that passed offers, on its page, the same plan for real: the same VMs,
  settings, parts and pinned host keys, within 30 minutes, once, after you tick a confirmation. There is no
  override: a failed or older check, settings saved since, or a host key pinned again since means running the
  check again. An audit log (`/data/audit.jsonl`, rotated at 5 MB, three kept) records pinned and forgotten
  host keys, check and real runs with their VMs, addresses and fingerprints, refusals, confirmed OS overrides
  and each run's outcome, with the session and client address; History offers it as a download.

- **`vm_os`, a server's operating system**, from the OS catalog (default `ubuntu-26.04`), for all servers or
  per server, with `vm_install_method` (`autoinstall`, the Ubuntu installer) and `vm_os_image_url`,
  `vm_os_image_sha256` and `vm_os_family` for an image the catalog doesn't have. Servers can now run different
  Ubuntu LTS releases (22.04, 24.04, 26.04) on one cluster: `build-installer.yml` builds each release's
  installer on the nodes whose servers need it. Every server's OS settings are checked before anything is
  created or downloaded; a release past its end of support installs with a warning.

- **The web UI installs from cloud images too** ([web-ui.md](docs/web-ui.md#walking-through-it)): an **Install method**
  on the Defaults page and an Install method column on the Servers page (Ubuntu installer or Cloud image), and
  every release in the OS catalog in the OS dropdowns. The pages refuse what the playbooks would refuse before
  creating a VM: the Ubuntu installer for another system, a cloud image with disk encryption on, a cloud image
  when the last connection test listed the ISO storage without Import content (the Proxmox page now marks the
  storages that allow it), and Rocky Linux 10 or CentOS Stream 10 on a node whose CPU lacks x86-64-v3: the SSH
  page's **Test the SSH login** now reads each node's CPU and shows it. The Run page's plan lists the cloud
  images `build-installer` downloads.

- **Installs from the vendors' cloud images** (`vm_install_method: cloud_image`), for every release in the OS
  catalog: Ubuntu, Debian, CentOS Stream, Rocky Linux and AlmaLinux. `build-installer.yml` downloads each image
  a server needs into its ISO storage's Import content (once for a storage the cluster shares), checked against
  the checksum the catalog pins. `provision-vms.yml` copies it into the new VM's disk (`import-from`), grows it
  to `vm_disk_gb`, and boots it once with a cloud-init seed (the admin user, keys, passwordless sudo in
  `/etc/sudoers.d/90-ansible-<user>`, the network matched by MAC address); the VM powers off, the seed is
  detached and deleted, and the VM starts from its disk, about a minute after it was created. The same
  hardware as before (OVMF with Secure Boot, q35, VirtIO). The storage must allow Import content (Proxmox VE
  8.2 or later); the API token needs no new privilege. Rocky Linux 10 and CentOS Stream 10 need an x86-64-v3
  CPU and are refused, before the VM is created, on a node whose CPU lacks AVX2 or with a CPU type that
  doesn't offer it. ([interfaces.md](docs/interfaces.md#inventory-variables), [installing.md](docs/installing.md))

- **The web UI chooses the OS**: a Default OS on the Defaults page and an OS column on the Servers page, each
  a dropdown of the catalog's supported releases (`Ubuntu 24.04 (noble) · until 2029-05-31`); the Run page
  shows each Ubuntu release's installer ISO and which node builds it.
- **The baseline runs on Debian 12 and 13**: unattended-upgrades gets Debian's own origins (point releases and Debian-Security, no
  ESM), and a waiting reboot is found by comparing the newest kernel in `/boot` with the one running, since
  Debian writes no `/var/run/reboot-required`. The baseline and the updates playbook now share that check
  (`roles/updates/tasks/reboot_required/`). The baseline is now tested on Ubuntu 22.04 and 24.04 too: a new CI
  job runs it on each of those releases and on Debian 12 and 13 (`make test-baseline`).

- **The baseline runs on CentOS Stream, Rocky Linux and AlmaLinux 9 and 10**, with each family's own tools:
  - dnf upgrades, and dnf-automatic for automatic updates: security updates on Rocky Linux and AlmaLinux,
    every update on CentOS Stream, which publishes no security errata;
  - firewalld instead of UFW, driven by the same `firewall_*` settings (SSH and the extra rules as rich rules;
    `firewall_ssh_limit_rate`, 30 a minute, limits new SSH connections from all sources together);
  - SELinux stays enforcing: a custom SSH port is labelled `ssh_port_t` before sshd moves;
  - the admin user in `wheel`, sshd as `sshd.service`, no 127.0.1.1 line in `/etc/hosts`;
  - Fail2Ban from EPEL, with `fail2ban-firewalld` (EPEL's key checked; `fail2ban_enabled: false` leaves both
    out); the mail relay's msmtp from EPEL too;
  - a waiting reboot found with `dnf needs-restarting`, the check the updates playbook will use on this family.

  The CI baseline matrix runs every one of them.

### Changed

- `vm_disk_encryption` needs `vm_install_method: autoinstall` (Ubuntu's installer encrypts the disk; a cloud
  image comes unencrypted), and says so before anything is created.
- `prepare-node.yml` also lets the node user write to each storage's Import folder, where Proxmox has made one
  (run it again after allowing Import content on a storage).
- The OS catalog pins AlmaLinux 10's x86-64-v2 cloud image instead of the x86-64 (v3) one, so AlmaLinux 10 runs on
  CPUs without AVX2 too (Intel Ivy Bridge and earlier). CentOS Stream 10 and Rocky Linux 10 publish only x86-64-v3
  builds. `make catalog` keeps choosing the v2 build.
- The VMs page's **Playbooks** column follows the OS catalog: Ubuntu 22.04, 24.04 and 26.04, Debian 12 and 13,
  CentOS Stream, Rocky Linux and AlmaLinux 9 and 10 are *Supported* (as the guest reports them), another release of
  those systems needs **Run the baseline on it anyway**, and other systems can't be selected. Before, only Ubuntu
  24.04 and 26.04 counted.
- An inventory source that can't be read now stops a run instead of being skipped with a warning
  (`any_unparsed_is_failed` in `ansible.cfg`), so an unreachable cluster can't silently shrink an updates run.

- **The Ubuntu ISO is checked against the checksum the OS catalog pins**, which was taken from Ubuntu's
  signed `SHA256SUMS` when the catalog was built, instead of fetching and verifying `SHA256SUMS` on every
  run. A point release the catalog doesn't pin is still checked against the signed `SHA256SUMS` at run time.
  A failed download now says whether the file is gone or isn't the signed ISO, and what to do.
- The weekly real-ISO job remasters the ISO the catalog pins (it used to take the newest from
  `SHA256SUMS`), and checks Ubuntu's real signature as for an unpinned point release.
- Groundwork for a playbook that keeps existing servers updated, with no change in behaviour: the SSH-port
  probe the baseline runs first is now a shared task file (`playbooks/tasks/ssh_port.yml`); the classic-sudo
  check reads a new variable, `classic_sudo_needs_password`, which follows `admin_sudo_nopasswd` unless set;
  and the VMs page's parsing moved to `plugins/module_utils/usas_vms.py`, so the playbooks' own plugins can
  share it (the container image now carries `plugins/`).
- The assurance case's trust boundaries are numbered once each again: the mail relay and webhook boundary,
  which shared B12 with the guest agents, is now B17.
- The integration tests' required check, "Integration tests", now passes when both suites pass: the
  playbooks' (`tests/run.sh`) and the updates playbook's on each Ubuntu release (`tests/updates.sh`).
  `tests/coverage.py` counts the per-family task files too, and each suite measures its own roles.

### Security

- **New trust: the vendors' cloud image hosts** (trust boundary B24 in the
  [assurance case](docs/assurance-case.md)): the nodes download the images over HTTPS, and each must have the
  checksum the reviewed OS catalog pins (or `vm_os_image_sha256`). A cloud image's seed disables cloud-init for
  later boots, so a boot without the seed can't start over with new host keys or the image's default user, and
  the baseline now also deletes cloud-init's `cloud-config.txt` and `obj.pkl` (which hold the password hash)
  wherever cloud-init reports itself disabled.

- The baseline also deletes cloud-init's root-only copies of the user-data it booted with
  (`/var/lib/cloud/instances/*/user-data.txt*`), which hold the admin password's hash, as it already did
  for the Ubuntu installer's copy ([security.md](docs/security.md)).

- **New trust on RHEL-family servers: EPEL**, for Fail2Ban (and msmtp for the mail relay): enabled only when
  needed, from the distribution's signed `epel-release`, with its packages checked against EPEL's key (trust
  boundary B21 in the [assurance case](docs/assurance-case.md); [security.md](docs/security.md)).
- pyasn1 0.6.5 (from 0.6.4) in the CI and web UI requirements, for GHSA-2qm8-x737-gmw5,
  GHSA-9m75-vc3g-4x39, GHSA-fm9c-5rcf-2q5p and GHSA-mm57-4v3p-rchx.
- The ISO's integrity no longer depends on fetching Ubuntu's checksum file during a run: the checksum is
  reviewed in the repository, and a mirror can't change it. The vendors' signing keys and the hosts the
  catalog trusts are listed in [docs/security.md](docs/security.md), with a new trust boundary (B16) in the
  [assurance case](docs/assurance-case.md).
- The assurance case adds trust boundary B22 for the web UI's SSH runs on VMs picked on the VMs page, the
  malicious guest as an SSH target, and rows for CWE-522, CWE-345/923, CWE-918 and CWE-778.
  `docs/security.md` lists what those runs guarantee and what they don't; `docs/host-keys.md` shows how a
  VM's key is pinned by cluster and VM ID.

### Fixed

- The VMs page's plan said "Every package is upgraded (apt_upgrade: dist)", the setting's name before 0.7.0; it
  now names `pkg_upgrade`. Found by the v0.7.0 release checklist.
- The updates playbook run with the container image's own Ansible (`docker exec usas ansible-playbook ...`, as
  docs/web-ui.md shows) stopped at "Make the report folder": its report went to the project's folder, which is
  read-only in the image. In the image it now goes to the data volume's `updates/reports`, as the web UI's runs'.
  Found by the v0.7.0 release checklist.
- The cluster inventory for the updates playbook (`inventory/pve.usas_pve.yml`) stopped with
  "'vault_pve_api_token_id' is undefined" when the API token was in the Vault next to the inventory
  (`group_vars/all/vault.yml`), as the web UI and `inventory/vault.example.yml` keep it: with ansible-core's
  default, `group_vars` aren't read while an inventory is parsed. It now reads them as the playbooks do. Found by
  the v0.7.0 release checklist.
- The cluster inventory stopped with "missing: user" on an inventory the web UI wrote, and snapshots before
  updates (`updates_snapshot`) were refused with an incomplete API token: the web UI leaves `pve_api_user` out
  while it is the default, `ansible@pve`, and neither had that default. Both now do, as creating VMs does. Found
  by the v0.7.0 release checklist.
- The updates playbook left out every update on Rocky Linux, AlmaLinux and CentOS Stream whose version has an
  `_`, which is almost all of them (`2026e-1.el10_2.alma.1`): it took the version for malformed, so the server was
  reported "nothing" and nothing was installed. It also never showed the installed version on those servers (dnf
  lists installed packages in `@System`, which it skipped too). Found by the v0.7.0 release checklist.
- Every new VM was tagged `ubuntu` in Proxmox, whatever its OS. `pve_tags` now defaults to the VM's distribution
  (`vm_os` without its release: `debian`, `rocky`, `alma` and so on) and `ansible`; VMs made before keep their tags.
  Found by the v0.7.0 release checklist.
- A Rocky Linux, AlmaLinux or CentOS Stream VM installed from its cloud image came up on DHCP instead of its
  static address, so provisioning timed out waiting for SSH: their cloud-init (24.4) can't read a default route
  written as `to: default` and skipped the whole network configuration. The cloud image's seed now writes it as
  `0.0.0.0/0`, which every release's cloud-init reads. The weekly cloud-image test missed it because QEMU's DHCP
  leased the very address it set statically; it now uses another one, reachable only if network-config was
  applied. Found by the v0.7.0 release checklist.
- An extra disk whose file system label held a character such as `\x1d` could be taken for the disk's own file
  system with an empty label, and mounted: the baseline split blkid's output at every character Python counts as a
  line break. It now splits at newlines only, so such a disk is left alone as "other". Found by the fuzz targets.
- The VMs page asked to "confirm it is Ubuntu, Debian, CentOS Stream, Rocky Linux and AlmaLinux" for a VM whose
  guest agent didn't report its OS; it now says "or". Found by the v0.7.0 release checklist.
- The SSH page's **Test the SSH login** never showed a node's CPU, so the Servers page couldn't refuse Rocky
  Linux 10 or CentOS Stream 10 on a node without x86-64-v3 (the playbooks still did): ssh passed the CPU check's
  `grep` pattern to the node's shell unquoted, and the shell refused its parentheses. The UI now quotes every
  command it runs on a node over SSH. Found by the v0.7.0 release checklist.
- A Debian 12 VM installed from its cloud image never finished its first boot: Debian 12's cloud kernel has no SATA
  driver, and the seed was an IDE CD-ROM, which q35 puts on its SATA controller, so cloud-init never saw it. The
  seed is now a SCSI CD-ROM (`scsi30`), and `vm_extra_disks` takes up to 29 disks (`scsi1` to `scsi29`). Found by
  the new weekly cloud-image test.
- On a server installed from a cloud image, the baseline's first run lost sudo after removing passwordless sudo:
  the admin user joined its sudo group in the same SSH session, which kept its old groups. The baseline now logs in
  again after the admin user's groups change. Found by the new weekly cloud-image test.
- The updates playbook's health checks after a reboot could find SSH gone again for a moment (sshd or a port
  forward still starting) and report the server as no longer answering. They now wait until a whole login works
  again, for up to `updates_health_timeout`.
- `prepare-node.yml` stopped with "object of type 'dict' has no attribute 'pw_name'" when the work directory's
  owner had no user name, as after changing `pve_ssh_user`'s UID (`usermod -u`) to match a file server's user. It
  now refuses that directory with its reason and the owner's UID, and says how to hand it over.
- The updates tests sometimes saw the update phased at 0 % as one to install: apt ignores phasing without a
  machine ID, which a test container that has only just booted may not have yet. The test image now gives apt a
  fixed one (`APT::Machine-ID`).
- The VM inventory fuzz target failed on a VM tag that would load as another type (`1`, `true`, an empty tag):
  the web UI writes such a tag as a plain quoted string, not `!unsafe`, on purpose, as it does every such value.
  The target now expects that, and still checks that every other tag is written `!unsafe`.

### Documentation

- The fleet updates are argued through in the assurance case
  ([docs/assurance-case.md](docs/assurance-case.md)): a web UI session held without the password is a threat
  actor of its own, and new rows cover missing authorization for runs nobody watches (CWE-862) and the audit
  log's updates and schedule entries (CWE-778). [docs/interfaces.md](docs/interfaces.md) lists `USAS_SCHEDULER`,
  `schedules.json`, `updates/state.json` and the updates reports in `/data`, and the README says what the
  updates playbook does.
- The README, the Docker Hub page, the architecture and the roadmap describe the project as it is in 0.7.0:
  USAS, Unattended Server Auto-Setup (the repository keeps its name), installing and hardening Ubuntu, Debian
  and RHEL-family servers, with a supported-versions badge row.
- The banner, the web UI's sidebar and its footer spell USAS out as Unattended Server Auto-Setup; the README's
  overview diagram starts from a cloud image or the Ubuntu installer ISO and ends with a firewall and automatic
  updates; and the web UI screenshots are new, with the VMs page in the menu.
- The README's opening, its `vm_os` row and its supported-versions table, and the Docker Hub page, say that every
  release installs from its vendor's cloud image, and Ubuntu also from its installer ISO.

- How to let the node user write to a Synology NFS share whose permissions are DSM ACLs: a DSM user with read and
  write on the ISO folder, the same UID for the node user on every node, and the ISOs earlier root builds left
  handed over to it ([installing.md](docs/installing.md#6-optional-a-node-user-other-than-root)).
- The screen-reader walk-through is dropped from the accessibility docs and the pre-release checklist: it was
  never run, and isn't planned. The automated keyboard, focus and axe-core checks stay;
  [accessibility.md](docs/accessibility.md#known-gaps) says what they don't cover.

## [0.6.0] - 2026-10-25

An opt-in, read-only status API lets a dashboard such as Heimdall show whether a run is going, how the last
one ended and how many of the cluster's VMs run, with a token of its own and no names, addresses or secrets.
Disk encryption for new VMs can now be set on the web UI's Defaults page. The rest are fixes for what the
v0.5.0 checks on real Proxmox VE turned up: runs carry on when a connection to the Proxmox API drops, wait
longer for SSH and sudo after a reboot, and an encrypted VM's console prompt takes three passphrases. An
all-digit admin password set in the web UI no longer stops every run.

### Upgrading

- No step is needed. The status API stays off until a token is made on the Account page; it needs no new
  Proxmox privilege, opens no port, and a dashboard reaches it only through the HTTPS name the UI already
  serves ([docs/web-ui.md](docs/web-ui.md#dashboards-heimdall)).
- If your admin password (or another Vault value) is all digits, nothing to do: the web UI writes its
  Vault again when 0.6.0 starts, and logs "Rewrote the Vault". With your own Vault and the CLI, quote such a
  value (`vault_admin_password: '123456'`).
- Optional, for VMs installed with 0.5.0 and disk encryption: their crypttab line keeps the old default,
  so one wrong passphrase at the console still leaves the boot waiting until a reset. The two commands in
  [docs/security.md](docs/security.md#secure-boot-and-disk-encryption) ("Recovery") give them three tries.

### Added

- **Disk encryption on the web UI's Defaults page** (`vm_disk_encryption`, off by default, which until now
  had to be set in the inventory). Its passphrase goes to the Vault (`vault_disk_passphrase`), is never
  sent back to the browser and is masked in run logs. The page refuses to save encryption without Secure
  Boot keys, the `lvm` layout and a passphrase the role accepts. It applies to VMs created after it is saved.

- **A status API for dashboards such as Heimdall** (`GET /api/status`, off by default): a short, read-only
  summary (whether a run is going and which playbook, how the last one ended, the cluster's running and total
  VMs, the servers still to install, the version and the set-up progress) with no names, addresses or
  secrets. It takes a token of its own as `Authorization: Bearer`, made on the Account page with the
  current password, shown once and kept only as an HMAC; it can be replaced or revoked there, wrong tokens
  are slowed down and calls are limited to 60 a minute. This adds attack surface: see
  [docs/security.md](docs/security.md) and [docs/web-ui.md](docs/web-ui.md#dashboards-heimdall).

### Fixed

- An all-digit admin password set in the web UI stopped every provisioning and baseline run with "object of
  type '_AnsibleTaggedInt' has no len()": the UI wrote it as `!unsafe '123456'`, which Ansible 2.19 and later
  load as a number (as they do `'0123'`, octal 83, and `'true'`). The UI now writes such values as plain quoted
  strings, which can't hold a template anyway, and writes an existing Vault again when it starts; inventory
  values are written the new way at the next save. The roles also read `admin_password` as text, for a Vault
  written by hand with an unquoted number.
- What the web UI logged while it started, such as "Rewrote the Vault", never reached `docker logs`: the
  log handler was set up after the app. It is now set up first.
- The web UI test "streams a running run's log" sometimes failed in CI: it looked for the log's event
  stream before React had opened it. It now waits for the stream, as does the log view's follow test.
- A dropped connection to the Proxmox API (pveproxy restarting a worker) stopped a run. In the v0.5.0
  checks, it failed one of three VMs created at once, though Proxmox had created it, and failed a read with
  an SSL EOF. Provisioning and `build-installer` now retry the read-only API calls when the connection drops
  (any answer from Proxmox is final). They also retry creating a VM; after a dropped connection they carry on
  only with a VM that has the server's name and the role's description, and otherwise stop and say why.
- A wrong passphrase at an encrypted VM's console prompt made the unlock give up at once, and the boot
  waited until a reset: Ubuntu 26.04's systemd-cryptsetup counts the TPM's attempt and a search for a key
  file against crypttab's default of 3 tries. New encrypted VMs get `tries=5` in their crypttab line, which
  leaves three passphrases. For a VM installed with 0.5.0, docs/security.md ("Recovery") gives the two
  commands that add it.
- Runs right after a server rebooted or restarted SSH sometimes stopped with "Timeout waiting for privilege
  escalation prompt". `ansible.cfg` (the image uses the same file) now waits 30 seconds for a connection and
  for sudo's prompt instead of Ansible's 10.
- When the "Installer ISO" workflow's remaster of the real ISO failed, its log showed only the play recap.
  `tests/real-iso.sh` now shows each failed task with its error (or the log's last 200 lines), and the job
  keeps every play's full log as a `real-iso-logs` artifact for 7 days.
- Ansible Galaxy downloads failed now and then in CI and stopped the job. CI and the Dockerfile now install
  the collections through `scripts/retry.sh`, which tries up to four times with a growing wait. The versions
  `requirements.yml` allows are unchanged.

## [0.5.0] - 2026-10-23

New VMs boot with Secure Boot by default, and can have their root disk encrypted with LUKS2 that their
virtual TPM unlocks at boot (off by default). New VMs can take their address from DHCP, read back through
the QEMU guest agent, and get more network cards and VLANs, each with a fixed MAC address. One inventory can
place VMs on several nodes of a Proxmox cluster, and the installer ISO is built once per shared storage or
on each node for local storage. The ISO builds can run as a node user other than root, set up once by the
new `prepare-node.yml`. The web UI adds passkey sign-in, a node per server and a network-card editor on the
Servers page.

### Upgrading

- **New VMs now boot with Secure Boot** (`vm_secure_boot` defaults to `true`): their EFI disk gets
  Microsoft's keys pre-enrolled (`pre-enrolled-keys=1`), so they run only Ubuntu's signed boot chain and the
  kernel loads only signed modules. Existing VMs are untouched: provisioning skips every VM that exists.
  To keep the old behaviour for new VMs (an EFI disk without keys, for example for an unsigned kernel or
  out-of-tree DKMS modules), set `vm_secure_boot: false` in the inventory, for the group or the host. In the
  web UI it is "Secure Boot keys" under the advanced options.
- **`make build-installer` now uses the Proxmox API** (read-only: the cluster's nodes and each node's ISO
  storages), so it needs `pve_api_host` and the token like provisioning does. It builds on the nodes the
  servers use rather than on every host in `proxmox_nodes`: a node no server uses gets no ISO unless the run
  has no server in it. Single-node inventories work unchanged. `make build-installer` now passes `LIMIT=`.
- **Add `VM.GuestAgent.Audit` to the API token's role** on Proxmox VE 9 if you use DHCP (`net_mode: dhcp`)
  or the web UI's VMs page: both ask the VMs' guest agents for their addresses. Without it, a run with a
  DHCP server stops and names the privilege, and the VMs page shows only the addresses from the inventory or
  cloud-init. Servers with static addresses don't need it. `pveum role modify UbuntuAutoSetup --privs VM.GuestAgent.Audit --append 1` adds it; Proxmox VE 8 has
  no such privilege and needs `VM.Monitor` instead, with the risks
  [docs/installing.md](docs/installing.md#2-create-the-proxmox-api-token) describes.
- **`net_interface_match` is no longer used**: the installer finds the first network card by its MAC
  address. Remove it from your inventory; it has no effect. New VMs get a MAC address derived from their host
  name and VM ID instead of a random one, so a DHCP reservation for a VM you create again keeps working; set
  `net_mac` to choose it yourself. Existing VMs are untouched.

### Added

- **Optional disk encryption with TPM2 unlocking** (`vm_disk_encryption`, off by default): the installer
  puts the root file system on LUKS2 (the `lvm` layout with a passphrase), the VM gets a virtual TPM 2.0
  (`tpmstate0`, on `pve_tpmstate_storage`, the VM storage by default). At the end of the install
  `systemd-cryptenroll` adds a TPM2 key slot, with `tpm2-device=auto` in crypttab and the initramfs rebuilt,
  so the VM boots unattended from its first boot; right after that boot, provisioning binds the slot to
  PCR 7 (the Secure Boot state) as the installed system measures it. The passphrase comes from the Vault
  (`vm_disk_passphrase: "{{ vault_disk_passphrase }}"`), stays enrolled as the recovery key, is written only
  to the short-lived seed and the installer's RAM, and is hidden from all output; the installer's copy of its
  configuration is deleted at the VM's first boot. It needs Secure Boot and the `lvm` layout (the run stops
  otherwise). It protects a copy of the VM's disk taken without its TPM state, not a compromised Proxmox
  host or a backup that includes the TPM state:
  [docs/security.md](docs/security.md#secure-boot-and-disk-encryption) explains the threat model, why PCR 7,
  and how to recover at the console.
- CI installs from the real remastered ISO in a VM with Secure Boot and a TPM 2.0 (QEMU, OVMF with
  Microsoft's keys, swtpm, set up as Proxmox does), with an encrypted disk, and checks Secure Boot, LUKS2
  with a TPM2 key slot bound to PCR 7, unattended boots and reboots, that no file on the disk holds the
  passphrase, and the recovery path (`tests/secure-boot-install.sh`, in the "Installer ISO" job).
- A "Secure Boot and disk encryption" section in the pre-release checklist for the real-Proxmox checks
  (`mokutil --sb-state`, `cryptsetup status`, an unattended reboot, the recovery passphrase).
- A passkey check in the pre-release checklist's web UI section, with a real authenticator.
- **Several Proxmox nodes per inventory.** A server can set its own `pve_node` (and `pve_ssh_host`); the
  group's value stays the default. One API endpoint, any member of the cluster, serves every node; nodes of
  another cluster need another inventory.
  - Before anything is built or created, every server's node is checked against the cluster's nodes, and its
    ISO storage against that node's storages, with one error naming every wrong host (node names are
    case-sensitive). Every node needed must answer over SSH with a host key already in `known_hosts`
    (checked with `StrictHostKeyChecking=yes`); one error names each node that doesn't, and why.
  - `build-installer` works out where the installer ISO is needed: once for a storage the cluster shares
    (NFS, CIFS, CephFS), built by one node that uses it, and on every node that uses a node-local storage.
    A node that already has the current ISO is skipped, and with `--limit` a node outside the limit is
    reported as skipped. Each VM's seed ISO goes to its own node.
  - Web UI: a node dropdown per server (the cluster's nodes from the connection test, the Proxmox page's node
    as the default); the SSH key page lists every node in use with its own address, host-key scan, trust and
    login test; the Run page shows which node builds the ISO for each node.
  - Tests: the mock Proxmox API answers for two nodes with per-node storage and routes VMs by node; the
    integration tests run a second node container that shares only the NFS storage's folder with the first,
    and check per-node builds for local storage, one build for shared storage, a refused node list, the
    host-key check and second runs that change nothing. A new fuzz target checks the ISO plan and the node
    checks.
- **A Proxmox node user other than root (optional).** `playbooks/prepare-node.yml` (`make prepare-node`),
  run once as root, creates `pve_ssh_user` (for example `usas-build`) on each node: no password, no groups,
  no sudo, only the keys in `proxmox_node_user_ssh_keys`, its own work directory, and write access to the ISO
  folders of `proxmox_node_user_iso_storages` through an ACL entry each. Since `pvesm` runs for root only, it
  records those folders in `/etc/ubuntu-server-auto-setup/iso-dirs.json`. With `pve_ssh_user` set, the ISO
  builds and the seed files need no root: the roles check that they log in as that user, that the work
  directory is its own and the ISO folder writable, and that `xorriso` and `gpgv` are installed. The default
  stays `root`, so nothing changes until you opt in ([docs/installing.md](docs/installing.md#6-optional-a-node-user-other-than-root)).
- The web UI's **Node SSH user** (Proxmox page, More settings) sets that user for the inventory, the SSH
  page's `authorized_keys` command and **Test the SSH login**.
- The example inventory logs in to the nodes as `"{{ pve_ssh_user }}"` instead of `root`; an inventory
  that sets `ansible_user: root` keeps working as before.
- **DHCP** for new VMs: `net_mode: dhcp` (per host or for a group; the default stays `static`). The installer
  configures the first network card with DHCP, and once the installed system boots, provisioning asks its
  QEMU guest agent for the address and uses it as `ansible_host` for the rest of the run, printing it; the
  baseline playbook does the same when run on its own. It waits up to `net_dhcp_timeout` seconds (300) and
  says what to check if no address comes. The API token needs `VM.GuestAgent.Audit` on Proxmox VE 9 or
  `VM.Monitor` on Proxmox VE 8 for this; with an address reserved on the DHCP server for `net_mac` and set
  as `ansible_host`, the agent isn't asked at all.
- **More network cards and VLANs**: `vm_extra_nics` adds `net1` and up, each with its bridge, VLAN tag,
  model, MAC address, MTU and a static address, DHCP or no address; `pve_vlan` already tags `net0`. Each
  card gets a fixed MAC address (`net_mac`, a card's `mac`, or one derived from the host name and VM ID, so a
  VM created again keeps it) and the installed system matches cards by MAC address, not by interface name.
  Exactly one card may have the default route; every network value is checked before anything is created.
  The firewall's rules apply to every card (docs/interfaces.md, Networks).
- The web UI's **Servers** page edits both: an **Address** column (`static` or `dhcp`; with `dhcp` the IP
  address may stay empty), a **MAC address** column, and **Extra network cards** written like
  `vmbr1 vlan 20 10.20.0.5/24 mtu 9000, vmbr1 vlan 30 dhcp`, checked against the provisioning role's formats
  and its one-default-route rule. The Defaults page's gateway is needed only for servers with a static
  address, and the overview counts it as set when every server has its default route.
- **Passkeys** in the web UI. Once signed in with the password, add passkeys on the account page (a name
  and the current password), see when each was added and last used, and remove them; the sign-in page
  offers **Sign in with a passkey** next to the password. **Require a passkey** turns password sign-in off;
  deleting `passkeys.json` from the data volume turns it on again. Passkeys work at `http://localhost`
  on any port, or over HTTPS under the host name set in the new `USAS_PUBLIC_URL`; elsewhere the page
  explains why it doesn't offer them. WebAuthn through py_webauthn (`webauthn` 3.0.1, hash-pinned in the
  image): user verification required, single-use challenges tied to the session that expire after
  5 minutes, origin and RP ID checks, signature counters, and the same throttling as the password
  ([docs/web-ui.md](docs/web-ui.md#passkeys), [docs/security.md](docs/security.md)).
- The container log records every sign-in and failed sign-in, with the client's address, and passkeys
  being added, removed or required.

### Changed

- `vm_secure_boot` defaults to `true` (see Upgrading).
- The mock Proxmox API stores `efidisk0` and `tpmstate0` the way Proxmox does and refuses what Proxmox
  would; the integration tests check the installer configuration the VM actually got.
- The installer matches the first network card by its MAC address instead of the interface name pattern
  `net_interface_match`, which is no longer used. New VMs get a MAC address derived from their host name and
  VM ID instead of a random one; existing VMs are untouched.
- `pve_bridge` and `pve_vlan` are now checked (a bridge name, a VLAN tag 1-4094) before a VM is created.

### Fixed

- `make build-installer` retries fetching `SHA256SUMS` and its signature when the connection fails (a TLS
  handshake timing out at releases.ubuntu.com stopped the run), with a 30-second timeout instead of 10.
- The release-file, provenance and tag examples in docs/verifying-releases.md use v0.4.0, like the
  container image examples.
- Provisioning checks that the API token may ask a new DHCP server's guest agent (`VM.GuestAgent.Audit` on
  Proxmox VE 9, `VM.Monitor` on 8) before it creates the VM. Without it, the VM was installed, the run stopped
  when it asked for the address, and later runs couldn't reach the VM because its new host key was never
  trusted. A new DHCP server whose address can't be read (no lease) now says how to recover: delete the VM
  and run again, or pin its key ([docs/host-keys.md](docs/host-keys.md#when-a-key-or-certificate-changes)).
- `prepare-node.yml` writes a test file as the node user in each ISO folder and stops, naming the folder and
  the user's UID, if it can't: an NFS export that doesn't let that UID write (Synology's defaults, for example)
  accepted the ACL entry, so the run reported success and the build failed later. That build now says the
  folder can't be reached by the node user instead of a bare "Permission denied". docs/installing.md says
  what the export needs, and that root stays the way for a share that won't let the user in.
- A new VM with `net_mode: dhcp` could fail right after its install with "that VM is stopped: start it and run
  again": the address lookup took the VM's status from the cluster's list, which Proxmox refreshes every few
  seconds and still said "stopped" just after the start. It now asks the VM's node, and waits up to 30
  seconds for a VM that is starting.
- The pre-release checklist's recovery-passphrase check passes `--disable-external-tokens` to `cryptsetup`:
  without it, cryptsetup unlocked with the TPM token and accepted any passphrase.
- CI's Secure Boot test answers the recovery passphrase prompt reliably: it waits for the whole prompt and
  answers the console's cursor queries (systemd 259 asks them on a serial console), falls back to typing on
  the screen, and its passphrase check passes `--disable-external-tokens` to `cryptsetup`, without which the
  TPM token unlocked the disk and any passphrase was accepted; it also checks that a wrong one is refused.

### Security

- The development requirements set a lower bound of 26.10.1 on black (installed through ansible-lint), which fixes
  GHSA-cg8m-r9f2-5wm2. Only the lint tooling is affected; the playbooks, the image and the web UI don't use black.

## [0.4.0] - 2026-10-21

The first baseline run on Ubuntu 26.04 completes again (sudo-rs), and provisioning no longer detaches the
installer before a slow-starting VM is running; Ubuntu's GPG signature on `SHA256SUMS` is verified before
the ISO checksum is trusted; extra SSH keys, the web UI's own included, are installed again, each once;
`--check --diff` works on a fresh server. New: optional extra hardening and update and ban notifications
(all off by default), a read-only VMs page in the web UI, browser and screen-reader checks of the web UI,
and a pre-release checklist on real Proxmox VE.

### Upgrading

- **From 0.3.0, on Ubuntu 26.04: run the baseline again.** A first baseline run there stopped right after it
  removed passwordless sudo, so SSH hardening, the firewall and Fail2Ban were never applied; the next run
  applies them. Key logins and `sudo` with the admin password worked all along. Your own playbooks that
  become root on 26.04 with a password need `ansible_become_exe: /usr/bin/sudo.ws` as well.
- **A mirror in `ubuntu_iso_base_url` must publish `SHA256SUMS.gpg`** next to `SHA256SUMS`, signed by
  Ubuntu's CD image key: `make build-installer` now stops before the download if the signature is missing
  or wrong. releases.ubuntu.com and old-releases.ubuntu.com publish it. The Proxmox node gets `gpgv` if it
  doesn't have it.

### Added

- A **VMs** page in the web UI (first under Playbooks): a read-only list of every VM and container on the
  cluster with its node, status, CPU and memory use, the address the playbooks would use and where it came
  from (the QEMU guest agent, the Servers page or cloud-init), and whether the playbooks support it
  (Ubuntu 26.04 and 24.04; other Ubuntu releases, an unknown OS, other systems, templates and containers
  are labelled with the reason). It refreshes every 30 seconds while visible. The browser tests check it by
  keyboard and with axe-core at phone width in both themes. Selecting VMs and running
  the baseline against them comes in a later release. **New attack surface**: what guest agents report
  reaches the UI; it is treated as untrusted (see docs/security.md and the assurance case's boundary B12).
  The guest agents need the read-only `VM.GuestAgent.Audit` privilege on Proxmox VE 9; on an existing role,
  add it with `pveum role modify UbuntuAutoSetup --privs VM.GuestAgent.Audit --append 1`. On Proxmox VE 8
  the page works without the agents ([docs/installing.md](docs/installing.md#2-create-the-proxmox-api-token)).

- A pre-release checklist on real Proxmox VE (`docs/release-checklist.md`): what the maintainer checks on
  a real cluster before tagging a release, beyond what CI covers (the ISO in shared storage, a real install
  and power-off, idempotent reruns, key-only SSH, the firewall, Fail2Ban, sudo, the web UI and the
  published image's signatures), and what to record in the release pull request. The test policy and
  docs/testing.md link to it.
- The release notes list the exact ansible-core and collection versions (`community.proxmox`,
  `community.general`, `ansible.posix`) the release's checks ran with, made by `scripts/tested-versions.sh`
  in the release workflow's checks job.
- [docs/host-keys.md](docs/host-keys.md): how to pin the Proxmox node's SSH host key and the API's TLS
  certificate instead of trusting them on first use: comparing fingerprints with the node's console,
  `StrictHostKeyChecking=yes`, clustered nodes, the cluster CA with `pve_validate_certs: true`, and giving
  the web UI's container a `known_hosts` entry.
- Browser tests of the web UI in CI (Playwright, Chromium; `tests/webui-browser.sh`, `make webui-browser`),
  in the "Web UI tests" check: the whole setup and a provisioning run by keyboard only, against the server
  and the mock Proxmox API; Tab order, a visible and uncovered focus outline and no keyboard trap on every
  page; where focus goes after each action; the run's status in a polite live region while the output
  streams without moving focus; and axe-core's WCAG 2.1 A and AA rules with real layout, so with contrast,
  on every page in the dark, light and system themes. See [docs/testing.md](docs/testing.md#the-browser-tests).
- A screen-reader walk-through with VoiceOver and NVDA in the pre-release checklist. It was never run and has
  since been dropped: screen-reader testing is listed under the
  [known gaps](docs/accessibility.md#known-gaps), with the structure screen readers rely on checked by the
  automated tests.

- Optional extra hardening in a new `hardening` role, each part off by default with its own switch:
  `hardening_sysctl_enabled` (kernel and network settings in `/etc/sysctl.d/90-usas-hardening.conf`,
  applied and checked live on every run (keys the kernel lacks are reported, not applied), overridable with `hardening_sysctl` and `hardening_sysctl_extra`;
  IP forwarding and router advertisements left alone for Docker and Proxmox guests),
  `hardening_auditd_enabled` (auditd with rules for identity files, sudoers, the sshd configuration, time
  changes, kernel modules and the audit configuration and logs; `hardening_auditd_immutable` locks them
  until a reboot) and `hardening_apparmor_enabled` (AppArmor kept installed, enabled and running, with
  complain-mode profiles reported, never forced). The role is tagged `hardening`.
- Optional notifications: `unattended_upgrades_mail` (with `unattended_upgrades_mail_report`) for
  unattended-upgrades' report; `fail2ban_destemail` and `fail2ban_sender` to mail every ban (`action_mw`);
  `fail2ban_webhook_url` and `fail2ban_webhook_format` to post every ban to an ntfy, Gotify, Slack, Discord
  or Mattermost webhook; and `mail_relay_enabled` to install `msmtp-mta` as a send-only `sendmail` through
  your smarthost (`mail_relay_host`, `mail_relay_port`, `mail_relay_tls`, `mail_relay_from`,
  `mail_relay_user`, and `mail_relay_password` from the Vault). The relay password and webhook URL are
  stored on the server in root-only `0600` files, and every value is checked against `\Z`-anchored
  allowlist patterns. With the defaults, a rerun changes nothing on existing servers.
- The web UI's Hardening page has the new switches and notification settings, in groups of their own. The
  relay password and webhook URL are kept in the Vault, and a saved optional secret can now be removed
  ("Remove the saved value").
- Tests: an integration scenario that turns every option on (`tests/hardening-vars.yml`,
  `tests/verify-hardening.yml`, including a real ban reaching a webhook listener), injection cases, and the
  fuzz target `fuzz_baseline_extras.py`; `fuzz_configs.py` now covers the Fail2Ban notifications.

### Fixed

- A key both published on GitHub and listed in `admin_extra_ssh_keys` (for example a personal key uploaded
  as the web UI's key) was installed twice by the installer, and every baseline run then reported
  "Install the authorized keys" as changed. Each key is now installed once, by its type and key material,
  keeping the extra key's comment.
- The first baseline run stopped on Ubuntu 26.04 (since 0.3.0) right after it removed passwordless sudo:
  26.04's `sudo` is sudo-rs, which wraps the password prompt Ansible waits for, so the next task timed out
  "waiting for privilege escalation prompt" before SSH, the firewall and Fail2Ban were set up. The baseline
  now becomes root with the classic sudo (`/usr/bin/sudo.ws`) where it is installed, unless
  `ansible_become_exe` is set; where only sudo-rs is installed, it stops before changing anything and says
  what to set. The test server image now uses sudo-rs as its `sudo`, like Ubuntu Server 26.04.
- Provisioning could leave a new VM booting from an empty disk (since 0.1.0). Proxmox answers a start
  request before the VM is running, and when the start took a moment the first status check still read
  "stopped": the run took the install as finished and detached the installer and seed ISOs before the VM
  had even started. It now waits for Proxmox's start task to finish, and stops if the start failed, before
  it waits for the installer to power the VM off.
- Keys in `admin_extra_ssh_keys`, including the web UI's own key, were left out of `authorized_keys` and the
  installer's configuration whenever `github_user` was set (since 0.2.0), and the baseline's exclusive key
  sync removed them. They are installed again.
- `--check --diff` works on a server the baseline hasn't run on yet. It stopped at the first package or
  service the run would install: the package lists are now refreshed in check mode too, and the UFW rules,
  Fail2Ban and other services that the run would install are skipped in check mode until they exist. A check
  run with a new `ssh_port` no longer tries to reconnect on a port sshd isn't using yet, and one with an
  `admin_user` that doesn't exist yet no longer fails on its `authorized_keys`.
- Web UI: on narrow screens, Escape now closes the open menu and puts focus back on the **Menu** button,
  and moving focus out of the menu closes it, so it no longer covers the part of the page that has focus.

- [docs/installing.md](docs/installing.md) now says to set `REQUESTS_CA_BUNDLE` on Linux as well: in a
  virtual environment the Proxmox modules don't read the system's trust store.

### Security

- The installer role verifies Ubuntu's GPG signature on `SHA256SUMS` before it trusts the ISO checksum in
  it: `gpgv` (installed on the Proxmox node if missing) checks `SHA256SUMS.gpg` against the Ubuntu CD image
  signing key that now ships with the role (`roles/installer_iso/files/ubuntu-cdimage-keyring.gpg`), pinned
  by its full fingerprint `843938DF228D22F7B3742BC0D94AA3F0EFE21092` (`installer_signing_fingerprint`) and
  never fetched from a keyserver. The checksum is read from the verified file. A missing or bad signature,
  or one by any other key, stops the run before the ISO is downloaded. A mirror set in
  `ubuntu_iso_base_url` must now publish `SHA256SUMS.gpg`. The integration tests sign their stand-in
  `SHA256SUMS` with a key made at image build time and check that tampered, unsigned and wrongly signed
  files are refused; the weekly real-ISO job checks Ubuntu's real signature with the shipped key.

## [0.3.0] - 2026-10-21

The web UI becomes USAS, a React app with a dark theme; passwordless sudo is removed after the first baseline
run; the UI's files are versioned by content and release, with a favicon; the README and the Docker Hub page
are branded; Dependabot groups the app's updates.

### Upgrading

- **Passwordless sudo is now removed by default.** `admin_sudo_nopasswd` defaults to `false`: the next
  baseline run removes the admin user's passwordless `sudo` (the installer grants it only so the first run
  can work unattended), and later runs use `ansible_become_password`. Keep that set to the admin password,
  as the example inventory and the web UI do, or set `admin_sudo_nopasswd: true` to keep the old behaviour.
  The baseline refuses to remove passwordless `sudo` if no password is set, so nobody is locked out of it.
- **The web UI needs JavaScript now.** Its page addresses, its port (8080) and its `/data` volume are the
  same, so upgrade as before (`start.ps1 -Update`, or `docker pull` and recreate the container with the same
  volume): the password, settings, inventory, Vault, SSH key and run history carry over. Anything that
  posted to the old pages' forms directly must post to `/api/<page>` with the CSRF token in an
  `X-CSRF-Token` header ([docs/web-ui.md](docs/web-ui.md#http-endpoints)).
- **Running the web UI from a checkout needs Node.js 24**: `make ui` builds the app first (`make app`). The
  container image needs nothing new.

### Added

- The web UI has an icon (a small shield with a server), at `/static/favicon.svg` and `/favicon.ico`.
- A new look for the web UI, under the name **USAS**: a sidebar with the pages in the order you need them
  (a top bar with a menu on phones, down to 375 pixels wide), the overview's steps as cards marked done or
  to do, status badges on runs, errors next to their fields and in a summary that links to them, and a run
  log with Ansible's status lines coloured, line numbers, a header that stays in view, and switches to
  follow the output and wrap long lines. It opens in a **dark theme**; a theme switch offers light and the
  system's choice, remembered for the browser (in the `usas_theme` cookie) and applied before the page is
  drawn. The fonts are Atkinson Hyperlegible Next and Mono (SIL Open Font License 1.1), served from the
  image, so the UI needs no internet access. The icon is redrawn as the USAS mark.
- The README opens with the USAS banner (dark and light versions), an overview diagram, screenshots of the
  web UI in both themes and a table of supported versions. Docker Hub gets its own shorter page,
  `docs/dockerhub.md`, with absolute image links it can show (the README's HTML images and its length don't
  suit Docker Hub); `tests/check_dockerhub.py` checks it in CI, and the release workflow publishes it with
  the next release.
- The web UI's app has its own tests in CI (part of the required "Web UI tests" check): every page with
  axe-core's WCAG 2.1 AA rules and structural accessibility checks, the WCAG contrast of every colour pair
  in both themes, and what each page shows and posts. CodeQL now also analyses its TypeScript.

### Changed

- The web UI is now a React app (TypeScript, built with Vite into static files in the image's build
  stage) on top of a JSON API in the same FastAPI server. The page addresses, the form field names, the
  checks of every value and the downloads and log stream stay the same; the forms post to `/api/<page>` and
  carry the CSRF token in an `X-CSRF-Token` header ([docs/web-ui.md](docs/web-ui.md#http-endpoints)). The
  UI now needs JavaScript. The app's npm packages are locked with integrity hashes, installed without
  install scripts and watched by Dependabot, OSV and dependency review; the runtime image holds only the
  built files (no Node or npm). The Content Security Policy allows the app's own fonts (`font-src 'self'`)
  and still nothing inline.
- Dependabot keeps the app's npm packages current: development tools come as one grouped pull request,
  `react` and `react-dom` (with their type packages) always move together, and the image's Node.js build
  stage follows long-term-support releases only.

### Fixed

- The control node needs Python 3.12 or later, as ansible-core 2.20 does; the README and the docs said 3.11.
  The README no longer says the ISOs always go to `/var/lib/vz/template/iso` (the folder is asked from
  Proxmox since 0.2.3).
- The web UI's stylesheet and script are versioned with a hash of their contents, so browsers no longer keep
  stale files after an upgrade (the URLs said `?v=0.2.0.dev0` in every release). The page footer shows the
  image's release version, which the release workflow sets from the tag.

## [0.2.3] - 2026-10-21

Fixes from the first run on a real Proxmox VE cluster: node names, API timeouts and shared ISO storage.

### Added

- The web UI's connection test lists every node in the cluster with its status (and the cluster's name),
  and the Proxmox node becomes a dropdown of those nodes. A node name that isn't in the cluster is refused,
  with a hint when only the capitalisation differs.
- Provisioning checks `pve_node` against the cluster's nodes before anything is created, and names the real
  nodes when it doesn't match (node names are case-sensitive), instead of failing later inside the API call
  that creates the VM.

### Fixed

- Creating a VM no longer fails with "Read timed out (read timeout=5)" while Proxmox allocates its disks:
  the Proxmox API calls now wait up to `pve_api_timeout` seconds (default 60; the Proxmox modules' own
  default is 5). This needs community.proxmox 1.6.0 or later (`requirements.yml`).
- An ISO storage other than `local` (such as an NFS share for the cluster) works: the ISOs used to be
  written to `local`'s folder while the VM's CD-ROMs pointed at the chosen storage. The storage's folder is
  now asked from Proxmox (`pvesm path`), after checking that the storage exists, is active and allows ISO
  images; `pve_iso_dir` defaults to empty for that and remains an override. The web UI's connection test
  lists the storages that allow ISO images as a dropdown.

## [0.2.2] - 2026-10-21

Publishes the changes listed under 0.2.1, with the image fix below.

### Security

- The container image no longer contains pip. Nothing installs packages at run time, and pip's vendored
  libraries in the Python 3.14 base image (certifi, msgpack, setuptools, urllib3) carried fixable advisories,
  including GHSA-6q48-6c7w-9gw2 (critical); the release's Trivy gate stopped 0.2.1 on them. The web UI's own
  copies of those libraries were already fixed versions.
- Pull requests now run the release's Trivy scan on the image too (in the Image smoke test check), so a
  vulnerable base image is caught before a release is cut.

## [0.2.1] - 2026-10-21

**Not published:** the release run stopped at the image vulnerability scan before pushing anything, and
the tag can't be moved, so these changes ship in 0.2.2. The container image moves to Python 3.14, and
dependency lower bounds skip more vulnerable versions.

### Security

- Lower bounds raised past versions with known vulnerabilities: `python-multipart>=0.0.31` (the web UI's
  form parser; GHSA-wp53-j4wj-2cfg, GHSA-mj87-hwqh-73pj, GHSA-pp6c-gr5w-3c5g, GHSA-5rvq-cxj2-64vf,
  GHSA-6jv3-5f52-599m, GHSA-vffw-93wf-4j4q, GHSA-v9pg-7xvm-68hf) and `pytest>=9.0.3` (CVE-2025-71176). The
  image and CI already used fixed versions (0.0.32 and 9.1.1).
- CI now also checks every lower bound in the requirements files against OSV (`tests/check_floors.py`, in
  the Vulnerability scan (OSV) check), not only the versions they resolve to.

### Changed

- The container image runs Python 3.14 (was 3.12), the newest Python that ansible-core 2.20 supports.
  Dependabot no longer proposes Python 3.15 or later for the image until ansible-core supports it.

### Fixed

- A failure to update the Docker Hub page no longer stops a release: the v0.2.0 run pushed and signed the
  image, then stopped before creating the GitHub Release because the Docker Hub token lacked Delete scope.

## [0.2.0] - 2026-10-20

The container image with a web UI, published to Docker Hub, plus fuzzing and stricter input validation.

### Upgrading

- **ansible-core 2.20.7 or later is now required** (was 2.19 or 2.20). Older versions are affected by
  CVE-2026-11332, an argument injection in `ansible-galaxy role install`. Run `make deps` (or
  `pip install -r requirements.txt`) to upgrade.

### Security

- `requirements.txt` requires certifi 2026.10.19 or later, which removes the emSign root certificates
  whose intermediate CA keys were compromised (GHSA-6q48-6c7w-9gw2, critical). CI, the release and the
  image already used that version.
- The minimum versions in `requirements.txt` now exclude releases with known vulnerabilities:
  ansible-core 2.20.7 (CVE-2026-11332), requests 2.34.2 (CVE-2024-47081, CVE-2026-25645) and idna 3.15
  (PYSEC-2026-215). CI already used fixed versions; this protects `make deps` installs into an environment
  that has older copies. CI now scans the requirement files with osv-scanner on every change.
- Values that reach a configuration file or a shell command are now validated against allowlist patterns
  before anything changes: the admin user name and host names (used in the installer's root shell
  commands and the sudoers file name), IPv4 addresses, `ssh_allow_users`, `ssh_permit_root_login`,
  `fail2ban_ignoreip`, and the Fail2Ban times and mode. Before, a line break in some of these could add
  directives to the sshd or Fail2Ban configuration, and a shell metacharacter in `admin_user` could run in
  the installer. Inventory values come from the operator, so this is defence in depth.
- The installer configuration is built as data and written with `to_nice_yaml`; characters outside
  Unicode's basic plane (such as an emoji in `admin_realname`) used to be mangled by JSON-encoding.
- `ubuntu_iso_name` is checked before use: it becomes a path on the Proxmox node, so slashes, spaces and
  line breaks are refused.
- An entry of `admin_extra_ssh_keys` that contains a line break is split into separate lines instead of
  being written as one entry.

### Added

- The image is published to Docker Hub as `honeybeartech/ubuntu-server-auto-setup` (the default in the
  README, `docker-compose.yml` and `start.ps1`) and mirrored to GHCR, signed and with provenance in both.
  The release workflow's Docker Hub token is held in a `release` environment that only version tags can
  use, and the README is synced to the Docker Hub page. README badges show the Docker Hub version, image
  size and pulls.
- A container image, `honeybeartech/ubuntu-server-auto-setup` on Docker Hub, mirrored to `ghcr.io/honeybeartech/ubuntu-server-auto-setup` (linux/amd64 and linux/arm64), with
  ansible-core, the collections, the playbooks and roles, and a **web UI**, so the project runs anywhere
  Docker does, including Windows with Docker Desktop: `docker run -d -p 127.0.0.1:8080:8080 -v
  usas-data:/data honeybeartech/ubuntu-server-auto-setup`, `docker-compose.yml`, or `start.ps1` on
  Windows. See [docs/web-ui.md](docs/web-ui.md).
- The web UI walks through the Proxmox API (with a connection test and the cluster's CA certificate), the
  UI's SSH key and the Proxmox node's host key (scanned, compared, then trusted), the defaults (with a
  preview of the GitHub keys), a servers table and the hardening options, and runs `build-installer`,
  `provision`, `baseline`, `site` and the key sync, with check mode, differences and a limit, a live log and
  a run history. Its fields, defaults and validation come from the roles' `defaults/main.yml` and
  `vars/main.yml`. It writes an ordinary inventory and an Ansible Vault file to the `/data` volume.
- The web UI needs a sign-in (one password, argon2id, set on first start with a setup code from the
  container's log), and has CSRF protection, `Origin` and host-name checks, a strict Content Security
  Policy, and secure session cookies over HTTPS. See [docs/security.md](docs/security.md) and the updated
  [assurance case](docs/assurance-case.md).
- Releases publish the image, scanned with Trivy and smoke-tested first, signed with cosign, with an SBOM
  and SLSA provenance; `images.txt` with its digest is in `SHA256SUMS`
  ([docs/verifying-releases.md](docs/verifying-releases.md)).
- CI: the web UI's unit tests (at least 80% statement coverage), a smoke test of the image against the mock
  Proxmox API with a real playbook run, ruff for the Python code and hadolint for the Dockerfile.
  `make webui-test`, `make image`, `make smoke` and `make ui`.
- [docs/accessibility.md](docs/accessibility.md): how the web UI is built and checked for WCAG 2.1 AA.
- Fuzzing with Atheris (`make fuzz`, `.github/workflows/fuzz.yml`) of the user-data, authorized keys,
  ISO checksum, and sshd and Fail2Ban templates, on every pull request and weekly. See
  [docs/testing.md](docs/testing.md#fuzzing).

### Changed

- Dependabot's Docker base-image updates are no longer approved automatically; they wait for the
  maintainer, like major updates.
- Dependabot's patch and minor updates are approved and merged automatically once every required check
  passes (`.github/workflows/dependabot-auto-merge.yml`); `main` now requires one approval and up-to-date
  branches.
- `tests/mock_pve.py` takes `--bind` so the smoke test can run it in a container.
- Dependabot also updates the `Dockerfile`'s base image.

## [0.1.0] - 2026-10-20

The first release of the Ansible version: the project is rewritten from an interactive bash script into
Ansible playbooks.

### Upgrading

- The bash script `setup.sh` (and `setupLibrary.sh`) for Ubuntu 14.04 to 20.04 has been **replaced** and is
  no longer maintained. It is still in the git history: the last commit that has it is
  [`f2e802d`](https://github.com/HoneyBearTech/usas/tree/f2e802d). Servers set up with
  it can be brought under the new baseline with `playbooks/baseline.yml` once they run Ubuntu 24.04 or
  26.04.

### Added

- `playbooks/build-installer.yml`: downloads the Ubuntu Server 26.04.1 ISO on the Proxmox node(s), verifies
  it against Ubuntu's `SHA256SUMS`, and remasters a copy that boots straight into a hands-off install.
- `playbooks/provision-vms.yml`: creates each missing VM through the Proxmox API (UEFI, q35, VirtIO SCSI)
  with a per-host seed ISO (static IP, admin user, SHA-512 password hash from Ansible Vault, GitHub SSH
  keys, password SSH off, `qemu-guest-agent`), waits for the install, removes the seed ISO and waits for
  SSH. Existing VMs are skipped.
- `playbooks/baseline.yml` for any Ubuntu 24.04 or 26.04 server: full upgrade, hostname and timezone, the
  admin user with `authorized_keys` kept in sync with GitHub, SSH hardening (no root login, no passwords,
  optional port change), UFW, Fail2Ban, unattended security upgrades and `qemu-guest-agent`.
- `playbooks/site.yml` to run all three, a `Makefile` (`deps`, `lint`, `syntax`, `site`,
  `build-installer`, `provision`, `baseline`, `keys`), and example inventory and Vault files.
- Documentation in `docs/`: quick start, installing (with the Proxmox API token's privileges), upgrading,
  architecture, security requirements, assurance case, interfaces, dependencies, roadmap and verifying
  releases; `SECURITY.md`, `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `GOVERNANCE.md` and `SUPPORT.md`.
- CI on GitHub Actions: yamllint, ansible-lint, a playbook syntax check and gitleaks on every change;
  CodeQL, OpenSSF Scorecard, dependency review and a DCO sign-off check; Dependabot for the Python packages
  and the Actions; a release workflow that publishes a source archive with SHA256 checksums, an SPDX SBOM,
  a cosign keyless signature and SLSA build provenance.
- Integration tests (`make test`, required on every pull request): every playbook runs against containers
  and a mock Proxmox API, the results are checked (including refused logins, key sync, a port change and
  the cleanup of a failed install), every playbook must change nothing on a second run, and at least 80%
  of role tasks must run. A weekly job remasters the real Ubuntu ISO and compares its boot records.
  See [docs/testing.md](docs/testing.md).
- CI installs an exact, hash-pinned set of Python packages (`requirements-ci.txt`).
- Variables `github_keys_url`, `vm_install_poll_interval`, `provision_known_hosts_file` and
  `ssh_known_hosts_file`; provisioning also works when the new VM is reached on an SSH port other than 22.

### Removed

- `setup.sh`, `setupLibrary.sh`, the bash test-library submodule (`.gitmodules`), and the CircleCI and old
  GitHub Actions configurations that tested them.

[Unreleased]: https://github.com/HoneyBearTech/usas/compare/v0.9.0...HEAD
[0.9.0]: https://github.com/HoneyBearTech/usas/compare/v0.8.1...v0.9.0
[0.8.1]: https://github.com/HoneyBearTech/usas/releases/tag/v0.8.1
[0.8.0]: https://github.com/HoneyBearTech/usas/releases/tag/v0.8.0
[0.7.0]: https://github.com/HoneyBearTech/usas/releases/tag/v0.7.0
[0.6.0]: https://github.com/HoneyBearTech/usas/releases/tag/v0.6.0
[0.5.0]: https://github.com/HoneyBearTech/usas/releases/tag/v0.5.0
[0.4.0]: https://github.com/HoneyBearTech/usas/releases/tag/v0.4.0
[0.3.0]: https://github.com/HoneyBearTech/usas/releases/tag/v0.3.0
[0.2.3]: https://github.com/HoneyBearTech/usas/releases/tag/v0.2.3
[0.2.2]: https://github.com/HoneyBearTech/usas/releases/tag/v0.2.2
[0.2.1]: https://github.com/HoneyBearTech/usas/releases/tag/v0.2.1
[0.2.0]: https://github.com/HoneyBearTech/usas/releases/tag/v0.2.0
[0.1.0]: https://github.com/HoneyBearTech/usas/releases/tag/v0.1.0
