# The web UI and the container image

The container image `honeybeartech/ubuntu-server-auto-setup` on Docker Hub (mirrored to `ghcr.io/honeybeartech/ubuntu-server-auto-setup`) holds everything the playbooks need
(ansible-core, the collections, the playbooks and roles) plus a web UI, **USAS**, that lays out the options
as forms and runs the playbooks for you. It is the easiest way to use the project on Windows, and works the
same on Linux and macOS: you need only Docker.

The UI writes an ordinary Ansible inventory and an Ansible Vault file, the same ones the command line uses,
and runs `ansible-playbook` with them. Everything the playbooks do, and every warning in the
[README](../README.md), applies unchanged: **provisioning creates VMs and the installer wipes their disks;
the baseline changes SSH and firewall settings and can lock you out.**

## Starting it

The UI holds a Proxmox API token and a root SSH key, so it listens on `127.0.0.1` only. Read
[exposing it](#exposing-it-beyond-localhost) before you change that.

The image is published with each release from the first one that includes the web UI. Before that, or to
run your own changes, build it from a checkout: `docker compose up -d --build`, or
`docker build -t honeybeartech/ubuntu-server-auto-setup .` before the commands below.

**Windows** (Docker Desktop with the WSL 2 backend): download [`start.ps1`](../start.ps1) and run it in
PowerShell:

```powershell
powershell -ExecutionPolicy Bypass -File .\start.ps1
```

It starts Docker Desktop if needed, pulls the image, creates the container `usas` with its data in the
Docker volume `usas-data`, waits until it is healthy, puts the first-run setup code on the clipboard and
opens <http://localhost:8080>. Later runs just start it again. `-Update` pulls the latest image and
recreates the container (the data stays in the volume), `-Verify` checks the image's signature with
cosign first, `-Stop` stops it, and `-Port 8081` uses another port.

**Docker** (any system):

```sh
docker run -d --name usas --restart unless-stopped -p 127.0.0.1:8080:8080 -v usas-data:/data \
  honeybeartech/ubuntu-server-auto-setup
docker logs usas    # shows the setup code on the first start
```

**Docker Compose**: [`docker-compose.yml`](../docker-compose.yml) runs the same image with a read-only root
file system, no Linux capabilities and `no-new-privileges`: `docker compose up -d`, then
`docker compose logs usas` for the setup code. `docker compose up -d --build` builds the image from a
checkout instead.

Then open <http://localhost:8080>.

### The first sign-in

The first time, the UI asks for the **setup code** from the container's log and a **password** of at least
12 characters. The code proves that whoever sets the password also started the container: without it,
anyone (or any web page, through DNS rebinding) who reached the port first could choose the password. A new
code is printed every time the container starts until a password is set.

Forgot the password? Delete the password file and restart; the next start prints a new setup code. Your
settings, the Vault and the SSH key stay as they are:

```sh
docker exec usas rm /data/auth.json && docker restart usas && docker logs usas
```

Sessions end after 2 hours without activity, after 12 hours in any case, when you sign out, and when the
container restarts.

### Passkeys

Once signed in with the password, you can add **passkeys** on the account page (**Account** in the
sidebar): a passkey signs you in with your device's screen lock, a password manager or a security key
instead of the password. Name it (such as the laptop or password manager it is in), enter the current
password, and confirm on the device. The page lists your passkeys with when each was added and last used,
and removes them; removing one also signs out the sessions that signed in with it. On the sign-in page,
**Sign in with a passkey** sits next to the password form.

The password keeps working unless you turn on **Require a passkey** on the account page, which needs at
least one passkey. Then the sign-in page offers only passkeys, the password is refused without being
checked, and sessions that signed in with the password are signed out. Changing the password still works.

Every passkey must verify you (a PIN, a fingerprint or a face, not just a touch), and the UI keeps only each
passkey's public key, in `passkeys.json` in the data volume.

**Lost every passkey?** Delete the passkeys file; the password works again at once, no restart needed. Your
settings, the Vault and the SSH key stay as they are:

```sh
docker exec usas rm /data/passkeys.json
```

If you have forgotten the password too, also delete `auth.json` and restart, as above.

**Where passkeys work.** Browsers offer passkeys only on a secure page, and a passkey belongs to one host
name:

- On the same machine, open the UI at `http://localhost:<port>` (as `start.ps1` and the commands above
  do). That works without any setting, on any port. At `http://127.0.0.1:<port>` the page explains that
  passkeys belong to `localhost` and doesn't offer them: they aren't valid for an IP address.
- From another machine, the UI needs HTTPS under a host name, and that name in `USAS_PUBLIC_URL`, such as
  `USAS_PUBLIC_URL=https://usas.example.lan` (with the port if it isn't 443). Passkeys are then made for
  `usas.example.lan` and accepted only from exactly that address; the name is added to the allowed host
  names. Passkeys made for `localhost` don't work there, and the other way round, so add new ones after
  you set it. The host name comes from this setting, never from the request.

On a plain-HTTP page other than localhost the passkey buttons are hidden and the page says why. To get
HTTPS, use one of the setups in [exposing it](#exposing-it-beyond-localhost): a reverse proxy with a
certificate from your own CA or a public one (Caddy, nginx, Traefik), or an SSH tunnel, which keeps the
address `http://localhost:<port>` and so needs no `USAS_PUBLIC_URL` at all.

## The interface

![The run page in the dark theme: a provisioning run that succeeded, with its options and the coloured Ansible log](images/webui-run-dark.png)

The UI opens in a **dark theme**. The theme switch at the bottom of the sidebar (on a phone: under **Menu**)
offers **Dark**, **Light** and **System**, which follows the light or dark setting of your browser or
operating system. The choice is kept for that browser in a cookie (`usas_theme`) and applied before the
page is drawn, so pages don't flash in the other theme.

The sidebar lists the pages in the order you need them and marks the set-up pages done or still to do.
Below 960 pixels wide it folds into a top bar with a **Menu** button; the UI works down to a 375-pixel
phone screen. Movement is kept to a minimum (a pulsing dot on a running run), and none at all when the
system asks for reduced motion.

![The Proxmox page in the light theme: the node name is a dropdown of the cluster's nodes, beside the last connection test](images/webui-proxmox-light.png)

The UI is an app in the browser and needs JavaScript; without it, each page says so. Every value it sends
is checked again on the server, which is the only place that decides what is saved.

## Walking through it

The overview lists the steps and whether each is done.

1. **Proxmox**: the API host and port, the token's user, name and secret, and whether to verify the API's
   TLS certificate (keep it on). **Test the connection** calls the API with what you typed, without
   saving the form, and lists the cluster's nodes with their status (and the cluster's name, if the token
   may read it). From then on the node the VMs are created on (the default node; a server can name another
   on the Servers page) is a dropdown of those nodes, such as `hephaestus (online)`; node names are
   case-sensitive, and a name that isn't in the cluster is refused.
   The **ISO storage** (under More settings) becomes a dropdown of the storages that allow ISO images
   in the same way, if the token may list storages; the playbooks find its folder on the node themselves.
   Those that allow Import content too, which cloud images need, are marked `Import`, such as
   `synology-nfs (nfs, shared, Import)`. While a server installs from a cloud image, the page refuses an ISO
   storage that the last test listed without Import content, and says where to allow it (Datacenter →
   Storage → the storage → Edit → Content: Import).
   Test again to refresh the lists (they are kept in `webui.json`). Then the storage, the bridge and an
   optional VLAN tag. The token needs the privileges in
   [installing.md](installing.md#2-create-the-proxmox-api-token).

   Proxmox nodes use certificates from the cluster's own CA. Paste `/etc/pve/pve-root-ca.pem` from the
   node into **Cluster CA certificate**, or fetch it over SSH once the next step is done (as root only:
   another node user can't read `/etc/pve`). The UI then
   trusts that CA (with the usual public ones) for the connection test and every playbook run, so
   verification can stay on.
2. **SSH key**: the UI's own key pair. **Create a key** makes an Ed25519 key in the data volume; or upload
   one (OpenSSH or PEM; a key with a passphrase must be in PEM format, or have the passphrase removed). Add
   the public key to the authorized keys of the user the UI logs in to the nodes as, `/root/.ssh/authorized_keys`
   by default, on each Proxmox node (the page shows the command). To use a user without root's privileges
   instead, set up each node with `playbooks/prepare-node.yml` from a checkout, giving it this public key
   ([installing.md](installing.md#6-optional-a-node-user-other-than-root)), and set **Node SSH user** under
   More settings on the Proxmox page. The page then lists every node in use, the default node first, with the
   servers on it: for each, enter its SSH address, **scan** its host key, compare the fingerprints with what
   that node shows
   (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` in the node's shell), and **trust** them. Only then
   will the UI and the playbooks connect, and only to those keys; the overview's step is done when every
   node in use has an address and a trusted key. **Test the SSH login** checks the whole path, and reads the
   node's CPU model and flags (`/proc/cpuinfo`): the node then shows its CPU, and whether it is x86-64-v3
   (AVX2, BMI2, FMA, MOVBE). Rocky Linux 10 and CentOS Stream 10 need that; on a node without it the Servers
   and Defaults pages refuse them for the servers there and suggest AlmaLinux 10, which runs on older CPUs. The
   playbooks check the node again before they create a VM. A node no server uses any more keeps its address
   until you **remove** it.
3. **Defaults**: the GitHub user whose keys are installed, extra public keys, whether to authorize the UI's own
   key on the servers (on by default: the baseline logs in with it). A Save that changes the GitHub user, the
   Keys URL, the extra keys or whether the UI's own key is authorized shows the keys the servers will get, each with its type, `SHA256:` fingerprint and
   comment, in a table titled by where they come from (the GitHub account, the Keys URL, the web UI's own key,
   the extra keys); **Preview the keys** shows them before saving, or again. They are exactly what the
   playbook installs: the keys file (only lines that look like keys, as the role filters them), the UI's key
   when it is authorized and the extra keys, each once by its type and key material. Without a GitHub user
   nothing is downloaded and the extra keys are used; a Keys URL may be `http://` for a mirror on your own
   network. If the keys can't be downloaded (GitHub answers "too many requests" with 403 or 429, the network is
   down, a redirect leads to an address that isn't `https://`) the page says why, and the Save still counts.
   Also on this page: the admin user and password, the time zone,
   the **time servers** (NTP; empty leaves the OS's own, with the pools under More settings), the
   **Default OS** (`vm_os`: a dropdown of the releases the project's OS catalog supports, such as
   `Ubuntu 24.04 (noble) · until 2029-05-31`; a release drops out of it when its support ends), the
   **Install method** (`vm_install_method`: **Ubuntu installer (autoinstall)**, the default, which takes only
   Ubuntu, or **Cloud image**, the vendor's image for any release, imported as the VM's disk), the
   gateway (needed for servers with a static address), prefix length, DNS servers and search domains, the
   installer's disk layout (the Ubuntu installer's; cloud images come with their own: `lvm`, `direct`,
   `zfs`, or `lvm-split` with separate volumes for /var, /var/log, /var/log/audit, /tmp, /home and swap), the
   **Volume sizes (lvm-split)** in whole GB, typed like `root 10, var 6, var_log 3, var_log_audit 1, tmp 2,
   home 2, swap 2` (`root` is required; a folder left out lives in the nearest folder above it that has a
   volume, / at the latest; empty takes the role's defaults), and **No programs run from /tmp (lvm-split)** (on
   by default; see [interfaces.md](interfaces.md#disk-layouts)). The page checks the sizes' format as the role
   does (known folders, whole GB, `root` given and at least 5 GB); whether they fit a server's disk is checked by
   the playbooks, which refuse sizes that don't before the VM is created. Then **disk encryption**
   (`vm_disk_encryption`, off by default) with its
   passphrase. Encryption needs **Secure Boot keys** (under Installation, More settings) and the `lvm` or
   `lvm-split` layout, the Ubuntu installer as every server's install method (a cloud image comes unencrypted),
   and Ubuntu 26.04 or newer as every server's OS; the page refuses to save it without them or without a
   passphrase. An older **Default OS** is refused with encryption even before any server is listed. The passphrase goes to the
   Vault as `vault_disk_passphrase`, is never shown again (keep a copy: it is the recovery key at the VM's
   console), and applies to VMs created after it is saved; see
   [security.md](security.md#secure-boot-and-disk-encryption).
4. **Servers**: one row per VM: its name (also the VM's name in Proxmox), its address, VM ID, and
   optionally its node, **OS**, **Install method**, cores, memory, disk and extra firewall rules for that server (`443/tcp`,
   `53/udp`, `5432/tcp from 10.0.0.0/24`, separated by commas). The node is a dropdown of the cluster's nodes
   after a connection test; **Default** uses the node on the Proxmox page. The OS is a dropdown of the same
   releases as the Defaults page's; **Default** uses the Default OS: Ubuntu 22.04, 24.04 and 26.04 LTS, Debian
   12 and 13, CentOS Stream, Rocky Linux and AlmaLinux 9 and 10. The install method works the same way. Ubuntu
   installs with either; every other system only from its **Cloud image**, and the page says so when a row
   (or the Defaults page, for the rows that use its choices) asks for the Ubuntu installer. The page also
   refuses, before anything runs, what the playbooks would refuse before creating the VM: a cloud image with
   disk encryption on, an Ubuntu release older than 26.04 with disk encryption on, a cloud image when the ISO storage doesn't allow Import content, and Rocky Linux 10 or
   CentOS Stream 10 on a node whose CPU the SSH page found without x86-64-v3. Empty sizes use the role defaults. A
   server can't be named like a node: both are hosts of the same inventory. **Address** is
   `static` (the IP address the installer configures) or `dhcp`: leave the IP address empty and the
   playbooks read the address from the VM's guest agent after the install (the token needs
   `VM.GuestAgent.Audit`, see [installing.md](installing.md#2-create-the-proxmox-api-token)), and the
   **VMs** page shows it; or enter the address you reserved on the DHCP server for the row's **MAC address**.
   **Extra network cards** become `net1`, `net2` and so on, separated by commas, each written as the bridge,
   then `vlan` and a tag, then `dhcp`, `none` or an address/prefix (optionally `via` a gateway, which then
   replaces the Defaults page's gateway for that server), then optionally `mtu`, `model` and `mac`:
   `vmbr1 vlan 20 10.20.0.5/24 mtu 9000, vmbr1 vlan 30 dhcp`. Each value is checked against the
   provisioning role's own formats, and so is the rule that exactly one card has the default route
   ([interfaces.md](interfaces.md#networks)). **Extra disks** become `scsi1`, `scsi2` and so on (at most 29),
   separated by commas, each written as the size in GB, a label (lowercase letters, digits, `-` and `_`, at
   most 12) and where it's mounted, then optionally `xfs` (else `ext4`) and `on` a storage (else the VM disk
   storage): `100 longhorn /var/lib/longhorn, 50 pgdata /srv/pg xfs on fast-ssd`. They are checked against the
   `data_disks` role's formats (no system folder such as `/var/lib` as the mount, each label and mount its
   own) and added to new VMs only. Servers with the same **Spread group** (letters, digits, `.`, `_` and `-`,
   such as `k8s-lab-servers`) get their VMs on different nodes
   ([interfaces.md](interfaces.md#disks-and-placement)). A spread group, extra disks or extra network cards
   set by hand in `hosts.yml` as something the field can't show (a template, say) are kept as they were, and
   the field says so, until you enter a value there; every other column keeps a value set by hand while you
   leave it as shown ([Values set by hand](#values-set-by-hand)). A value in
   `inventory/host_vars/<server>.yml` applies over the page's, and the field says that too: the UI never
   writes that folder.
5. **Hardening**: the SSH port, the users allowed to log in over SSH, root login, passwordless sudo, the
   firewall's SSH sources and rules for every server, whether Docker-published ports obey the firewall (and
   which sources and ports may reach them), and the Fail2Ban settings. Below them, off until you
   turn them on: the extra hardening (sysctl, auditd, AppArmor), where update reports and ban notices go
   (mail addresses, a webhook), and a mail relay. The relay password and the webhook URL are kept in the
   Vault; tick **Remove the saved value** to delete one.
6. **VMs**: every VM and container on the cluster: its node, status (an icon and a word), CPU and
   memory use (as bars with the numbers beside them), the address the playbooks would use and where it
   came from, and whether the playbooks support it. The address comes from the VM's QEMU guest agent if it
   runs (IPv4 only, loopback, link-local and container interfaces left out, an address in the servers'
   subnet first), otherwise from the Servers page (a row with the same VM ID), otherwise from the VM's
   cloud-init `ipconfig0`. **Playbooks** says *Supported* for the [OS catalog](interfaces.md#the-os-catalog)'s releases
   (Ubuntu, Debian and the RHEL family; the list follows the catalog), *Untested release* for another release
   of one of those systems, *Confirm the OS* when no agent reported it, and *Not supported* for other
   systems, Windows, templates and containers, with the reason. The OS is what the guest itself reports,
   so it is advice, not proof. Sort by any column (the headings are buttons) and filter by name, VMID,
   address, OS or tag, node, status or support. The list refreshes every 30 seconds while the page is
   visible, without reordering the rows; **Refresh** asks at once. The guest agents need
   `VM.GuestAgent.Audit` on Proxmox VE 9 ([installing.md](installing.md#2-create-the-proxmox-api-token));
   on Proxmox VE 8 the page works without them.

   **Running the baseline on VMs.** Tick running VMs (or **Select all VMs shown**; up to 25 per run;
   a row that can't be ticked says why). Below the table, choose what to run: **SSH keys only**, **SSH
   hardening and Fail2Ban**, the **Full baseline** (the default), or **Custom** parts. For each VM:
   - A VM whose VM ID is on the Servers page runs as that server, with its address, user and sudo password,
     as from the Run page.
   - Any other VM runs as `vm-<vmid>` with the **Address** you pick (one its guest agent or cloud-init
     reports, or another), an **SSH port** (empty: the Hardening page's port, then 22), a **Login user**
     that accepts the UI's key and has passwordless sudo, **Extra firewall rules** for what it serves, and
     whether to **Set its host name** (off by default). It gets none of the Vault's secrets: no admin
     password (so sudo stays passwordless for that user), no relay password, no webhook URL.
   - A release outside the OS catalog, or a VM outside the inventory whose guest didn't report its OS, needs
     **Run the baseline on it anyway** ticked (recorded in the audit log).
   - **Host key**: **Scan the host key**, compare the fingerprints with the VM's console (`for f in
     /etc/ssh/ssh_host_*_key.pub; do ssh-keygen -lf "$f"; done`), tick the box and **Pin these keys**. The
     keys are pinned to the cluster and VM ID, not the address, so a guest that reports another VM's
     address only gets a refused connection. A server the project installed starts from the key recorded
     when it was installed. **Test the login** tries the user and key.

   **Review the plan** checks it all on the server and lists the hosts and what the run would change on a
   server already in use (the firewall's default deny, SSH keys removed, every package upgraded, SSH
   settings, renamed hosts). **Run the check** starts the baseline with `--check --diff`: nothing on the VMs
   changes, and the run's page shows each host's result above the log.

   **Running it for real.** When the check run passed, its page offers **Run it for real**: the same plan
   (VMs, settings, parts, pinned host keys) without check mode, for 30 minutes after the check finished and
   once. Tick **I have read what would change** and choose **Run the baseline for real**. A failed or older
   check, settings saved in the meantime, or a host key pinned again means running the check again; there is
   no way around it. The **audit log** records pinned, adopted and forgotten host keys, every check and real
   run with its VMs, addresses and fingerprints, refused real runs, confirmed OS overrides and each run's
   outcome, with the session (a hash of its ID) and the client's address: **History → Download the audit
   log**.

   **Installing updates on VMs.** Choose **Updates** instead of a part of the baseline: the selected VMs get
   [the updates playbook](updates.md) instead. Each VM's address, port, login user and host key are chosen as
   above (the firewall rules, host name and OS override are the baseline's only: the updates playbook skips a
   release it doesn't support by itself). Under **Updates** choose:
   - **What to install**: **Every update** (the default; kernels too, nothing removed) or **Security updates
     only**;
   - **Reboots**: **Never** (the default; a server that needs one says "reboot pending") or **When an update
     asks for it**, inside each server's reboot window, a wave at a time, with its health checked after;
   - **Take a Proxmox snapshot of each VM before its update**: ticked when the API token's role has
     `VM.Snapshot` on every selected VM and Proxmox says their disks can have one; otherwise it can't be
     ticked, and the page says why ([updates.md](updates.md#snapshots));
   - **Ignore each server's update window**, for a run by hand outside it (recorded in the audit log).

   The other settings (excluded packages, the windows, health checks, waves, notifications) come from the
   inventory, as on the command line. **Review the plan** lists what the run would do, including the VMs that
   may reboot. **Run the check** runs `playbooks/updates.yml --check`, which installs nothing: its page shows
   each server's result above the log (its status, the packages it would install with their versions and
   whether each is a security update, the held, deferred and excluded ones, the reboot, the snapshot and its
   wave). **Run it for real** works as for the baseline, for 30 minutes and once, and its confirmation names
   the VMs that may reboot; **Install the updates for real** starts it. The audit log records the playbook and
   these choices with each run, and what each server ended as.

   **Updates on a schedule.** A passing updates check run's page also offers **Schedule this plan**: the same
   VMs and choices in a weekly window. Give it a **Name**, choose **List the pending updates** (check only) or
   **Install the updates** (each time a new check first, then the update only if the check passed and no server
   failed, couldn't be reached or would lose packages), the **Days**, the **Start time**, how long the
   **Window** stays open (30 to 720 minutes) and the **Time zone**, and enter your **Current password**: a
   schedule runs without anyone there. Each server's own update window (`updates_window`) still applies.
7. **Updates**: each server's newest result from the web UI's updates runs (its status, how many packages
   were pending or upgraded, security updates, the reboot, and a link to the run), the **Schedules** (their
   window, the next run, the last outcome and run; **Delete**), and the updates playbook's **Settings** for
   every server (what to install, how apt upgrades, kernels, packages to leave alone, reboots, services,
   snapshots, waves, notifications), from the role's defaults like the Hardening page.

   The scheduler looks every 30 seconds. A window's run starts once. While another run is going it waits; if
   the window closes first, the run is skipped. A window that passed while the container was stopped is
   skipped too. Every run, skip and refusal is in the audit log and in the schedule's last outcome. Each run
   builds the plan again from the cluster's listing and the host keys pinned then, so a VM whose key isn't
   pinned any more, or that is gone, refuses the whole run. Mail and webhook notifications come from the
   updates playbook's own settings (`updates_notify`). To run schedules from the host instead (cron or a
   systemd timer), set `USAS_SCHEDULER=off` and run:

   ```bash
   docker exec usas python -m usas_web updates --schedule <id>
   ```

   It runs the schedule now, with the same code and the same lock (never next to another run), waits for it
   (and an install schedule's update) and exits 0 when it succeeded. The **ID** is on the Updates page.
8. **Run**: choose `build-installer`, `provision`, `baseline`, `site`, `keys` (the baseline's key sync
   only), `updates-check` (the updates playbook's check: what each server would install) or `updates`
   (install them, with the inventory's settings), optionally check mode (`--check`), differences (`--diff`) and a limit (servers, nodes or groups,
   separated by commas). The page shows where `build-installer` puts the installer ISOs and cloud images:
   each node the servers use, its ISO storage, the installer ISO of each Ubuntu release its servers install
   with the Ubuntu installer, the cloud image of each release they install from one (marked `(cloud image)`,
   downloaded into the storage's Import folder), and which node builds or downloads it (one node for a storage the cluster shares, each node for its own storage), worked out by the
   playbooks' own code. With a limit, a node builds only if it
   is in the limit too.

   **The SSH keys a run installs.** `keys`, `baseline` and `site` write the admin user's `authorized_keys` on
   the servers, and `provision` puts the same keys on the VMs it creates. With one of them chosen, the page
   shows those keys (type, fingerprint, comment) and warns when the GitHub account has no keys (only the extra
   keys or the UI's own would be left), when they differ from the keys the servers got at their last run from
   the web UI (with the fingerprints added and removed, and which servers), and when some servers never had
   keys from the web UI (the first time, every server). It also names the servers that set their own SSH key
   settings (`github_user`, `github_keys_url`, `admin_extra_ssh_keys`, `ssh_keys_exclusive`, `authorize_ui_key`
   or `webui_authorize_ui_key`) anywhere but the Defaults page: on the server's entry in the inventory, in a
   group it is in (each Kubernetes cluster included), in `group_vars/<group>` or in `host_vars/<server>`, next
   to the inventory or next to the playbooks (`playbooks/group_vars/`, `playbooks/host_vars/`, which outrank
   the inventory's; the project ships none). Linked files and folders count, as Ansible follows them, and so does moving a link to another folder. The playbook uses
   theirs, so the keys shown don't apply to them, and the web UI never remembers what they get. The web UI asks
   `ansible-inventory` which servers these are, so it reads the inventory exactly as a run does: a setting that
   ends up the same as all's (because it repeats it, or because `group_vars/all` overrides it) doesn't count.
   A file in `group_vars/all/` outranks the Defaults page for every server: if it sets one of these variables to
   something other than the Defaults page's, the page warns that the inventory's own settings for every server
   differ from the Defaults page's, naming the variables; the keys shown then apply to no server, a real run
   needs the tick, and nothing is remembered for it; `playbooks/group_vars/all` counts the same way. (Ansible
   doesn't read a `group_vars/all.yml` file beside the `group_vars/all/` folder, which holds the Vault.) The
   answer is reused until a file it depends on changes (in the inventory folder, the playbooks' `group_vars/`
   and `host_vars/`, or the Vault password file), and asked again when a run starts. If `ansible-inventory`
   fails, takes longer than 30 seconds or answers more than 32 MB, or one of those files can't be read, or the
   folders hold more than 20,000 files and folders, the
   page says it couldn't check which servers set their own, a real run needs the tick, nothing is remembered
   for that run, and **Try again** asks again. The tick covers which servers the keys apply to as well: if that
   changes between showing the page and starting the run, the run is refused and the page shows the new
   warnings. With a
   warning, a real run needs a tick in **These are my keys**: the server downloads the keys again when the run
   starts and refuses it, showing the new keys, if they aren't the ones you ticked for, or if a setting was
   saved while it downloaded them. Check runs never need the tick. If the keys can't be downloaded while a
   GitHub user is set, a real run of these four can't start (the playbook would stop at the same download):
   the page says why and offers **Try again**, which downloads them again (a reload may show the same failure
   for 10 seconds, so it doesn't ask a server that refuses again and again); check runs and the other runs
   still start. With no keys at all (no GitHub user, no extra keys and the UI's key not authorized) and no
   server that sets its own, a real run of these four can't start either, as the playbook would stop at its
   check that there are keys: the page says so and where to add them. When some servers set their own, the
   run can start after the tick: the page says that the servers without their own settings would get no keys,
   and the playbook stops for them at that check.
   After a successful real run, each server it reached without a failure is remembered with the keys it got
   (only their fingerprints); a server left out by the limit keeps what it had. VMs page runs that install the
   keys (the full baseline, or with `common` or `ssh_keys`) count too. The comparison is with what the web UI
   saw when each server's last run started, not with the servers themselves: a key changed by hand on a server,
   or a run from the command line, isn't seen.

   The run's output streams live, with Ansible's status lines coloured (`ok`,
   `changed`, `skipping`, `fatal`, the play recap's counts) and numbered. **Follow the output** keeps the
   newest line in view; scrolling up pauses it. **Wrap long lines** wraps instead of scrolling sideways.
   **Stop the run** interrupts it like Ctrl-C. A
   provisioning run stopped between creating the seed ISO and deleting it can leave the seed ISO on the
   node ([installing.md](installing.md#troubleshooting)). **History** keeps the last 200 runs with their
   logs.

Only one run happens at a time. Each form field is a role variable: the field names it, and its default,
help text and the format it accepts come from the role itself (see [how the forms are built](#how-the-forms-are-built)).

## Dashboards (Heimdall)

A dashboard such as [Heimdall](https://heimdall.site/) can show on the UI's tile whether a run is going (and
which playbook), how the last one ended, how many of the cluster's VMs run, and how many servers in the
inventory are still to install. It asks `GET /api/status` with a token of its own, from the dashboard's
server. The API is **off until you make a token**, and the token only reads that summary: it holds no
names, addresses or secrets ([the answer](interfaces.md#the-status-api)), and it can't change anything,
start a run or sign in.

To turn it on:

1. On the **Account** page, under **Status for dashboards**, enter the current password and choose
   **Create a token**. The token (`usas_st_` and 43 more characters) is shown once, with a **Copy the token**
   button. Copy it now: the UI keeps only an HMAC of it.
2. Make the UI reachable from the dashboard's server over HTTPS, under a host name in `USAS_ALLOWED_HOSTS`,
   as in [exposing it beyond localhost](#exposing-it-beyond-localhost) (the reverse proxy you open the UI
   through already does). The UI refuses other names over plain HTTP, so a token is never sent in clear
   text. The dashboard's container must trust the proxy's certificate: use one from a public CA, or add your
   CA to that container's trust store. Don't turn on Heimdall's "skip TLS verification" for this: anyone
   between the two could then read the token.
3. In Heimdall, add an application and pick **USAS** from the list (once the app is published there).
   Enter the UI's address (such as `https://usas.example.lan/`) as the URL, paste the token as the API
   token, choose **Test**, then save. Heimdall then asks every 30 seconds, and every 5 seconds while a run is
   going, for each open dashboard tab.

To check the token by hand:

```sh
curl -fsS -H "Authorization: Bearer usas_st_..." https://usas.example.lan/api/status
```

The Account page shows how the token starts, when it was made and when and from which address it was last
used. **Replace the token** (with the password) makes a new one and stops the old one at once; **Revoke the
token** turns the API off. Revoke it when you stop using the dashboard, and replace it if you think someone
else read it: Heimdall keeps it in plain text in its database and shows it in the tile's settings, so anyone
who can edit the dashboard or read its data volume can read it.

How the UI treats the token:

- It is read only from the `Authorization: Bearer` header, never from the address (query strings end up in
  logs), is compared in constant time, and makes no session and no cookie.
- Calls with a wrong token are slowed down per client address: 5 are free, then each one doubles the wait,
  up to 15 minutes (answered with `429` and `Retry-After`). This is apart from the sign-in, so a dashboard
  with an old token can't lock you out. A right token may make 60 calls a minute.
- The cluster is asked for the VM counts at most once a minute, whatever the number of dashboards, and a
  cluster that doesn't answer is reported as unknown (`null`) for a minute too.
- The log says when the token is made, replaced or revoked, every refused call and why (never the token),
  and that it was used, once an hour per address.
- Changing the Vault password (`ansible-vault rekey` with a new `USAS_VAULT_PASSWORD_FILE`) invalidates the
  token, because its HMAC is keyed from it: make a new one.

## What is stored where

Everything is in the `/data` volume, readable only by the container's user (mode `0600` files in `0700`
directories):

| Path | What |
| --- | --- |
| `inventory/hosts.yml` | The inventory: every setting you saved, the servers, the Proxmox nodes with an SSH address. |
| `inventory/group_vars/all/vault.yml` | The admin password and the API token (and the mail relay password, webhook URL and disk passphrase, if set), encrypted with Ansible Vault (AES-256). |
| `.vault-pass` | The Vault password: 32 random bytes made on the first start (see below). |
| `ssh/id_ed25519`, `ssh/id_ed25519.pub` | The UI's SSH key pair. |
| `ssh/known_hosts` | The trusted host keys: each Proxmox node's, each new VM's (added by provisioning), and the keys pinned on the VMs page, named `usas-<cluster>-<vmid>`. |
| `pve-ca.pem`, `ca-bundle.pem` | The cluster CA you saved, and that CA together with the public ones. |
| `auth.json` | The UI password's argon2id hash. |
| `passkeys.json` | The passkeys' public keys, IDs, names and signature counters, and whether a passkey is required. |
| `status-token.json` | The status token's HMAC (never the token), its first 4 characters, when it was made and last used, and from which address. There is none until you make a token. |
| `webui.json` | The cluster's name, nodes and ISO storages (and which allow Import content) from the last connection test, for the node dropdowns and the ISO plan, and each node's CPU model and missing x86-64-v3 flags from the SSH page's last login test. |
| `audit.jsonl` | The audit log of the VMs page: one JSON object per line. At 5 MB it is renamed `audit.jsonl.1` (and `.1` to `.2`, `.2` to `.3`; the oldest is dropped). |
| `runs/` | The run history: one `.json` and one `.log` per run; for a VMs page run also its inventory (`.inventory.yml`, no secrets), the allowlisted variables it ran with (`.vars.yml`) and each host's result (`.hosts.json`). `.lock` is held while a run goes. |
| `updates/reports/` | The updates playbook's reports from the web UI's runs (`<run id>.json` and `.txt`, [updates.md](updates.md#the-report)). |
| `schedules.json` | The updates schedules: each one's window, VMs, choices, who made it (a hash of the session) and from which check run, and its last outcome. |
| `updates/state.json` | Each server's newest result from the web UI's updates runs (the run, whether it was a check, when it finished, and the result as the run's page shows it). |
| `keys/servers.json` | Each server's SSH keys at its last successful run from the web UI that installed them: their `SHA256:` fingerprints only (no keys, no comments), the GitHub user, the Keys URL (without a user name, password, query or fragment), the run and when. The Run page compares the keys it shows with them. |

**The Vault password is in the same volume by default**, so the encryption protects `vault.yml` when it is
copied on its own (into a backup, a ticket or a repository), not against someone who has the whole volume.
To keep it out of the volume, give the container the password as a file, for example a Docker secret, and
point `USAS_VAULT_PASSWORD_FILE` at it. Set it before the first start, or re-encrypt the Vault when you
switch (`ansible-vault rekey`).

The inventory is a normal Ansible inventory. Values you type are written with Ansible's `!unsafe` tag, so
Ansible never treats them as templates. Values that look like a number, `true` or `null` are written as plain
quoted strings instead, since Ansible would otherwise load an `!unsafe` one as a number (an all-digit password
as an int). To run something the UI doesn't offer, use the image's own
Ansible:

```sh
docker exec -it usas ansible-playbook -i /data/inventory/hosts.yml \
  --vault-password-file /data/.vault-pass playbooks/baseline.yml --tags firewall --limit web-01
```

The UI rewrites `hosts.yml` when you save a page. Hand edits survive it: a variable of `all` or of a server
that the UI has no field for (`encrypt_all`, say, that a template in another setting uses, or an old name such
as `ubuntu_point_release` that the playbooks still read) is written back exactly as it was, and so is a value
the UI has a field for until you change it on its page (below). So are the groups: the `servers` group's own
variables (its `ansible_user` and `ansible_become_password` too, if you changed them) and its children other
than the clusters, the `proxmox_nodes` group's variables and each node's other variables (its address and user
while unchanged, `null` included), any other group or host of `all`. The references to the Vault
(`admin_password: "{{ vault_admin_password }}"` and the like) set by hand as another reference, or the UI's own
while a file next to the inventory holds the value, stay until that secret is changed on its page. What the UI
writes itself is the exception: its own key and known_hosts paths, and the servers and nodes it lists.

#### Values set by hand

A value set by hand in `hosts.yml` for a field the UI has is kept exactly as written until you change it on
its page: a save writes back only what you changed there. "Unchanged" means the field still holds what the
page showed for the value stored when you save (a line break or Windows line ending the browser adds doesn't
count). The Proxmox, Defaults, Hardening, Updates and Servers pages, the Kubernetes clusters and the
"Also authorize this UI's SSH key" switch all work this way; a server row is matched to its stored server by
the name it was loaded with, so renaming one keeps the rest of its row (and its variables set in a cluster's
member group). A value is kept even if the playbooks would refuse it: they still check it at the next run. It
is kept even if it is the role default (`firewall_ssh_limit: true`, `vm_extra_nics: []`): written out, it may
be there to override a value set elsewhere. Only a value you change to the default on its page is left out, so
a new release's default applies.

A field left out of a form entirely, as an API client may send it, is kept too, not cleared. For a tick box the
pages send a hidden `<name>__shown` field beside it: with that field and without the box, the box was unticked
(off); without either, the switch wasn't sent and stays as it was.

Kept means kept in the form it was written in, too. A plain string is written back plain, so Ansible still
fills in a template in it (`{{ my_vm_os }}`), and text tagged `!unsafe` stays `!unsafe`. Anything you type, and
anything the UI builds from what you typed, is written with `!unsafe`, as before: a value only stays a template
if it was read from the file as one and left alone.

Each page shows such a value as it is and says so under the field:

- A **switch** written as something other than `true` or `false` (`"false"`, `off`, `0`, `yes`, a template)
  becomes a choice of three: **As written: `off` (the playbooks read it as off)**, **On** and **Off**. The
  first keeps it; On or Off writes a real `true` or `false`. How the playbooks read it depends on the setting:
  most use Ansible's `bool` filter (only `true`, `yes`, `on` and `1`, in any case, are on), the Proxmox modules
  read `pve_validate_certs` as a module's switch (`y`, `t` and spaces around the word count too), and some
  settings are refused unless they are one of a few words (the note then says "the playbooks refuse this
  value"); for a template it says "depends on the template". The UI's own switch, "Also authorize this UI's SSH
  key", is on when it isn't set at all (its default) or set to `true` or a word the bool filter reads as on;
  anything else set by hand (`null`, `""`, `0.0`, `f`, ` true` with a space, a template) counts as off, so the
  UI's key is never added where the inventory doesn't clearly ask for it. Nor is it added to extra keys set by
  hand as a template. Whether the UI's key is in `admin_extra_ssh_keys` changes only when you change this switch
  from what the page showed, or make or upload the UI's key on the SSH page: editing the other keys, or any
  other save, never adds or removes it. Changed, the switch is written as you set it and the key follows it. A
  save that changes neither the extra keys nor this switch leaves `admin_extra_ssh_keys` exactly as stored, and
  extra keys set to `null` stay `null`. The playbooks install every key in `admin_extra_ssh_keys` (they don't
  read the switch), so the key preview, the Run page and the VMs page's lockout check count the UI's key exactly
  when it is there. Where the stored keys and the switch disagree (the switch on, but the keys lack the UI's
  key), the tick box shows what the keys hold, with a note: ticking it and saving adds the key. Extra keys set
  as a template count as without the UI's key: replacing them with keys on the page doesn't add it unless you
  tick the box too. Extra keys set as a template, whole or some of them, are listed as written in the key
  previews and the Run page: the playbooks install what they give, which the UI can't show, and a
  run that installs keys asks for the "These are my keys" tick instead of refusing to start. This choice
  exists so a save never turns a switch written as text into a real `true` or `false` you didn't choose: a tick
  box can only show on or off, and a save used to write whatever it showed, even for a template.
- A **drop-down** offers the value as its first choice, **As written: …** (an empty value too, rather than the
  first choice); a set of tick boxes offers it as a ticked **As written** box, which keeps it while it alone is
  ticked (untick it and tick the components you want to replace it). Like a switch, a set of tick boxes comes
  with a hidden `<name>__shown`: an API client that leaves both out keeps the setting.
- **Any other field** shows the value as written, with a note when it is a template or something the field
  wouldn't take as typed.

The pages' own checks read such values the way the playbooks do where that is certain (encryption set to
`yes` is on, Secure Boot set to `"no"` is off), and leave a template to the playbooks' own checks rather than
refusing the page: a number setting or an OS set as a template, a template among the allowed SSH users, extra
network cards set by hand (which may carry the default route), a server's own `net_gateway`, an OS or install
method the catalog doesn't have (kept while unchanged; the playbooks refuse it before creating a VM). Text set
by hand as the users allowed to log in over SSH gets a warning: the SSH hardening role would read it letter by
letter and lock every user out. For its own previews, the UI uses the role default for a number it can't read
(the SSH port, say). Its own Proxmox calls (the connection test, the VMs page, the status) don't guess: with the
API host or port set as a template, empty, `null`, or a port it can't read, it doesn't call the API at all and
says why, so the token goes nowhere else; only a port that isn't set at all is 8006. They verify the certificate unless
`pve_validate_certs` is `false` itself, as the Proxmox page writes it; text set by hand, `"false"` too, keeps
the check on.

**Firewall rules set by hand.** The UI writes the rules for every server as `webui_firewall_allow` and each
server's own as `webui_firewall_allow_host`, joined by its template `firewall_allow: "{{ webui_firewall_allow
+ (webui_firewall_allow_host | default([])) }}"`. A `firewall_allow` (or `ufw_allow`) set by hand as anything
else, a list, a template, even `[]` or a copy of that template tagged `!unsafe`, is kept exactly as written,
and the UI doesn't add the servers' own rules to it: a server's rules left over from before don't open ports
the inventory doesn't open. The Servers page says so beside each server's rules. Once you change the rules for
every server on the Hardening page, they are the UI's again, written with its template. While a server has rules
of its own that nothing reads, that change is refused (it would turn them on): clear them on the Servers page and
save first, or change them there, which makes them that server's rules once the Hardening page's are saved.

A save that changes no rules (on the Hardening page for every server, on the Servers page for one) leaves every
firewall variable as it was, so the playbooks read the same rules on every server: the UI's template (under either
name), its variables, rules set by hand, a server's rules left over without the template, which nothing reads. A
server's own rules changed on the Servers page go under the name the rules for every server read them by; where
`all` sets no rules at all, that save starts the UI's template, with none for every server (as the Hardening page
shows). Rules for every server changed on the Hardening page apply to every server that read those of `all`
before. Neither save may change what the firewall opens on another server, whose rules you didn't change: if
starting the UI's template would turn on that server's rules left over (which nothing read), or hide its own
`firewall_allow` or `ufw_allow` set by hand, the save is refused and names the server, what it reads now and what
it would read. Clear or change that server's rules on the Servers page (in the same save there; before saving the
Hardening page): a server whose rules you changed gets the rules shown. Where a server's rules involve a template
set by hand (its own `firewall_allow`, say, or rules for every server set as a template), or a value that isn't a
list of rules, the UI can't tell what the template reads: a save that sets, changes or moves any firewall variable
for that server (under either name) is refused the same way, and the UI never moves one from one name to another
for it. A VMs page run that gives a VM its own rules adds them to the rules for every server the inventory gives
it, as the preview shows them.

### Backing up and moving

Back up the volume while the container is stopped:

```sh
docker stop usas
docker run --rm -v usas-data:/data -v "$PWD:/backup" alpine tar czf /backup/usas-data.tgz -C /data .
docker start usas
```

The archive holds the SSH key and, unless you moved it out, the Vault password: keep it as safe as the
Proxmox node's root password (or, with a node user other than root, as everything that user and the admin
users on the servers can do).

### Upgrading

`start.ps1 -Update`, or `docker pull` and recreate the container with the same volume. Read the
[changelog](../CHANGELOG.md) first; variable changes between versions are listed under "Upgrading".

From 0.7.0 the UI writes the servers' group as `servers` and the firewall settings as `firewall_*`
(`webui_firewall_allow`, `webui_firewall_allow_host`). It reads an inventory written by an older version
(`ubuntu_servers`, `ufw_*`, `webui_ufw_*`). The group is written back as `servers` the next time you save any
page; the variables keep their old names until you change them. The firewall rules move to the new names when you
change the rules for every server on the Hardening page. The SSH limit and sources changed on the Hardening page
apply to every server that doesn't set its own, and a server's own (under either name) still applies to it: where
`all` sets `firewall_ssh_limit` (or `firewall_ssh_sources`), the value is written there (even at the default,
where the old name is set too); else under `ufw_ssh_limit` and `ufw_ssh_sources` where `all` or a server (in
`hosts.yml` or `host_vars/`) sets the old name (the role reads the new names from the old ones, so a server's own
`ufw_ssh_limit` still overrides them); else under the new name. Before writing a changed value, the UI looks for
both names wherever else Ansible reads them: `all.hosts` and every group and host in `hosts.yml`, and
`group_vars/` and `host_vars/` next to it (files named `.yml`, `.yaml`, `.json` or without an extension, and
folders of them at any depth). A server's own value there is kept applying as above. The change is refused, with
the place named, where a group sets either name (`group_vars/all/ssh.yml` too, which applies over `hosts.yml`),
where a server's own value under the old name would be hidden by `all`'s new name (a template there too), or where
a file or folder there can't be read (an encrypted file, say): change it there, then save here. The **Ubuntu point
release** field is gone: the OS catalog pins the point release. A value saved before is kept as written, like any
variable the UI has no field for, and the playbooks still read it: remove `ubuntu_point_release` from `hosts.yml`
to follow the catalog.

## Settings

The container reads these environment variables; the defaults suit the documented `docker run` command.

| Variable | Default | Meaning |
| --- | --- | --- |
| `USAS_DATA_DIR` | `/data` | Where everything is stored. |
| `USAS_VAULT_PASSWORD_FILE` | `/data/.vault-pass` | The Vault password file. If you set it, the file must exist. |
| `USAS_ALLOWED_HOSTS` | `localhost,127.0.0.1,[::1]` | The host names the UI answers to (the `Host` header); anything else gets an error. This stops DNS rebinding. |
| `USAS_SECURE_COOKIES` | `auto` | `auto` marks the session cookie `Secure` (and names it `__Host-usas_session`) when the request came over HTTPS; `true` always does. |
| `USAS_TRUSTED_PROXIES` | (none) | Addresses of a reverse proxy whose `X-Forwarded-Proto` and `X-Forwarded-For` headers are trusted. |
| `USAS_SESSION_HOURS` | `12` | The longest a session lasts. |
| `USAS_PUBLIC_URL` | (none: `http://localhost` on any port) | The address the UI is opened at, `https://host[:port]`: passkeys belong to its host name and are accepted only from it ([passkeys](#passkeys)). It must use a host name and HTTPS (unless it is `localhost`); the name is added to `USAS_ALLOWED_HOSTS`. |
| `USAS_PORT` | `8080` | The port inside the container. |
| `USAS_SCHEDULER` | `on` | `off` stops the updates schedules' thread; schedules then run only from the command line (`python -m usas_web updates --schedule <id>`). Nothing runs until a schedule exists. |
| `USAS_VERSION` | the image's version | The version in the page footer. Release images set it from their tag; images you build yourself say `dev`. |

## Security

The UI can create VMs, wipe their disks and change SSH and firewall settings on every server in the
inventory, and the data volume holds the SSH key that logs in to the Proxmox node (as root, unless a node user
was set up with `prepare-node.yml`) and the Proxmox API token. Treat access to it like root access to the
Proxmox node.

What it does to protect them:

- **Sign-in required** for everything except the health check and the status API for dashboards (which
  takes its own token, see [dashboards](#dashboards-heimdall)). One password, stored as an argon2id hash
  (`auth.json`); failed attempts are slowed down (after 5, each failure doubles the wait, up to 15
  minutes). The first password needs the setup code from the log.
- **Passkeys** (optional, WebAuthn with py_webauthn): added only by a signed-in session that enters the
  password again; each challenge is random, tied to the session, used once and valid for 5 minutes; a
  response counts only from the UI's own origin and for its host name (`USAS_PUBLIC_URL`, or `localhost`),
  with user verification, and with a signature counter that goes up when the authenticator keeps one.
  Failed passkey sign-ins count towards the same slow-down as wrong passwords. With **Require a passkey**,
  the password doesn't sign in at all.
- **The log** records every sign-in and failed sign-in with the client's address (and the passkey's
  name, or why a passkey was refused), passkeys being added, removed or required, and the status token
  being made, replaced, revoked, refused or used (once an hour per address):
  `docker logs usas`.
- **Sessions** are random 256-bit IDs kept in memory, in an `HttpOnly`, `SameSite=Strict` cookie (also
  `Secure` over HTTPS). Signing in issues a new ID; changing the password signs out every other session,
  removing a passkey the other sessions that used it, and requiring a passkey those that used the password.
- **CSRF**: every post carries the session's token in an `X-CSRF-Token` header (a page on another site
  can't set that header without the server's permission, which it never gives), and requests whose
  `Origin` or `Sec-Fetch-Site` header says they came from another site are refused. The API answers no
  cross-origin requests.
- **Strict headers**: a Content Security Policy that allows only the UI's own scripts, styles and fonts and
  nothing inline, no framing (`frame-ancestors 'none'`, `X-Frame-Options`), `nosniff`, no caching of pages
  or API answers, no referrer to other sites. The app's files are built into the image (no CDN), so the UI
  works on a network without internet access.
- **Host check**: only the names in `USAS_ALLOWED_HOSTS` are served, and names other than `localhost`
  only over HTTPS.
- **Secrets aren't shown again** once saved (the page says only that a value is saved), aren't written to
  the inventory in plain text, and are replaced by `********` in run logs should a task ever print one.
- **Input validation**: every field is checked against the same allowlist patterns the roles check (from
  `roles/*/vars/main.yml`), plus formats of its own for values the roles take as they are (the API host,
  the token name, firewall rules); the `--limit` must name hosts or groups in the inventory.
- **No shell**: `ansible-playbook`, `ssh` and `ssh-keyscan` run with argument lists.
- **VMs it didn't create**: a run from the VMs page reaches only VMs whose host keys were pinned after a
  fingerprint comparison, by cluster and VM ID; credentials follow the Servers page's VM IDs, never a VM's
  tags or description, so a VM outside it gets none of the Vault's secrets. Every value of the run's
  inventory is checked against the roles' formats and written `!unsafe`. A real run needs a passing check of
  the same plan from the last 30 minutes and a confirmation, and every step is in the audit log. An updates
  run passes only four allowlisted variables (`updates_scope`, `updates_reboot`, `updates_snapshot`,
  `updates_ignore_window`), each one of its fixed values and written `!unsafe`; a VM's Proxmox tags and HA
  state only order the waves.
- **Kubernetes join tokens are write-only**: typed into a password field or made by the server
  (`secrets.token_hex(32)`) and shown once, they go into the Vault and never come back to the browser; the page
  empties a typed token as soon as the form is sent, and the audit log records only which token was set. Replacing
  a saved token takes a tick (a running cluster needs k3s' own token rotation first). The UI never shows or offers
  a kubeconfig and doesn't talk to a cluster: `kubernetes.yml` runs only after a passing check of the same
  cluster, version and members, and an upgrade's confirmation is its version typed again. A cluster's API address
  and LoadBalancer pool are never taken as a VM's address (also not any `/32` address a guest reports). The
  pages for a cluster, in order, are in [kubernetes.md](kubernetes.md#8-in-the-web-ui).
- **What servers report about their updates is untrusted** too: the run's page keeps only package names that
  look like one, at most 5,000 per list, and shortened text, and shows it as text.
- **What guests report is untrusted.** The VMs page shows what each VM's guest agent says (its addresses,
  OS and host name), which whoever controls the VM can make up. The UI keeps IPv4 addresses that aren't
  special-use, at most 16 per VM, removes control and text-direction characters from the rest and shortens
  it, shows every address with its source, and shows it all as text. The agents are asked through the
  Proxmox API with a read-only privilege, at most 4 at a time with 5 seconds each and 15 seconds for a
  whole refresh; the answers are cached for every session (the VM list for 10 seconds, configs for 5
  minutes, addresses for a minute, the OS for 10 minutes, an agent that isn't running for 2 minutes), so
  a slow or silent guest can't hold the page or the run logs up.
- **The container** runs as an unprivileged user (UID 10001), and with Compose also with a read-only root
  file system, no capabilities and `no-new-privileges`.

What it doesn't protect against: anyone with access to the Docker host or the data volume (they have the
key, the Vault and, by default, its password); someone who knows the UI password (while passkeys aren't
required) or holds an unlocked device with one of its passkeys; a browser extension or
malware in the browser you use it from; and everything the playbooks themselves don't protect against
([security.md](security.md#what-it-does-not-protect-against)).

### Exposing it beyond localhost

Don't publish the port on a network unless you have to. Anyone who can reach it can try to sign in, and
the UI has no accounts and, unless you require a passkey, a password that can be guessed (slowly). If you
need to reach it from another machine, prefer an SSH tunnel (`ssh -L 8080:127.0.0.1:8080 docker-host`) or
a VPN to the Docker host. Through the tunnel the address stays `http://localhost:8080`, so passkeys work
as they do on the Docker host.

If you do publish it, put it behind a reverse proxy that serves HTTPS, then:

- add the proxy's host name to `USAS_ALLOWED_HOSTS` (the UI refuses other names over plain HTTP);
- set `USAS_TRUSTED_PROXIES` to the proxy's address, so the UI sees the original scheme and client address;
- set `USAS_PUBLIC_URL` to the address you open, such as `https://usas.example.lan`, to use passkeys there
  (then [require a passkey](#passkeys), so the password alone can't sign in from the network);
- publish the container's port only to the proxy, not on `0.0.0.0`;
- consider the proxy's own authentication (client certificates or single sign-on) as a second factor.

## How the forms are built

Each field names a role variable. When the UI starts, it reads the variable's default and the comment
above it from `roles/<role>/defaults/main.yml`, and the allowlist pattern or list of allowed values from
`roles/<role>/vars/main.yml`, the same ones the role's `assert` tasks use. A field for a variable or pattern
that no role defines stops the UI at startup, and the unit tests fail if a role gains a pattern that no
field uses, so the forms can't drift from the playbooks. A value equal to the role's default isn't written
to the inventory, so a new release's default applies to it.

## HTTP endpoints

The UI is a React app (`webui/frontend`) served by FastAPI (`webui/usas_web`). Every page URL answers with
the same small HTML page, after the same sign-in checks; the app then asks `/api/<page>` for the page's data
and posts its forms there, with the same field names the forms always had. The API is the UI's own, not one
for other programs (use the inventory and `ansible-playbook` for that), so there is no OpenAPI document;
the one exception is `/api/status` for dashboards, specified in [interfaces.md](interfaces.md#the-status-api).
For reference:

| Path | Methods | What |
| --- | --- | --- |
| `/healthz` | GET | `ok`; the container's health check. No sign-in. |
| `/`, `/proxmox`, `/ssh`, `/defaults`, `/servers`, `/hardening`, `/vms`, `/updates`, `/run`, `/runs`, `/runs/<id>`, `/account`, `/setup`, `/login` | GET | The pages (HTML). Without a sign-in they redirect to `/login?next=…` (or `/setup` on the first run). |
| `/api/session` | GET | Whether a password is set and the session signed in, its CSRF token, the version, the theme, and whether passkeys are registered or required. |
| `/api/setup`, `/api/login`, `/api/logout`, `/api/account` | POST | First-run password, sign-in, sign-out, password change. |
| `/api/account` | GET | The passkeys (name, when added and last used, never the key), whether one is required, and their host name; whether a status token exists, how it starts, and when and from where it was last used (never the token). |
| `/api/passkeys/register-options`, `/api/passkeys/register` | POST | Add a passkey: the options for `navigator.credentials.create()` (needs the name and the current password), then the browser's answer. |
| `/api/passkeys/login-options`, `/api/passkeys/login` | POST | Sign in with a passkey: the options for `navigator.credentials.get()`, then the browser's answer. |
| `/api/passkeys/remove`, `/api/passkeys/require` | POST | Remove a passkey; turn "Require a passkey" on or off. |
| `/api/theme` | POST | Remember the theme (`dark`, `light` or `system`) for this browser. |
| `/api/status` | GET | The summary for dashboards ([interfaces.md](interfaces.md#the-status-api)). No sign-in and no session: it needs the status token as `Authorization: Bearer`, and answers 404 until one exists. |
| `/api/status-token/create`, `/api/status-token/revoke` | POST | Make (or replace) the status token, which needs the current password and is answered once with the token; revoke it. |
| `/api/overview`, `/api/proxmox`, `/api/ssh`, `/api/defaults`, `/api/clusters`, `/api/servers`, `/api/hardening`, `/api/run`, `/api/runs`, `/api/runs/<id>` | GET | A page's data: the fields (label, help, default, variable), the saved values (never a secret), the steps, the runs. `/api/run` also has the SSH keys a key-writing run installs (`keys`: each key's type, fingerprint, comment and source, the warnings, whether a real run needs the tick, whether it is blocked, and the `digest` to send with it; `?keys=fresh` downloads them again), and which runs write them (`writes_keys`). |
| `/api/vms` | GET | The cluster's VMs and containers with their status, use, address and its source, whether the playbooks support them and whether they can be selected, and their pinned host keys. Answers 409 until the Proxmox page has the API host and token, and 502 if the cluster can't be listed. |
| `/api/vms/hostkey` | POST | A VM's host keys: `scan` (address and port), `trust` (the scanned keys, with `confirm`), `forget`, or `test` the login. |
| `/api/vms/plan` | POST | Check the selected VMs (`vmid`, up to 25) and their settings (`vm-<vmid>-address`, `-port`, `-user`, `-ufw`, `-hostname`, `-override`) with a `preset` (and `tags` for custom; `updates` with `updates-scope`, `updates-reboot`, `updates-snapshot` and `updates-window` for the updates playbook), and answer the plan to review with a plan ID that lasts 10 minutes, or the errors per field. |
| `/api/updates` | GET, POST | The Updates page: each server's newest result, the schedules with their next and last runs, and the updates settings; POST saves the settings. |
| `/api/updates/schedules` | POST | `action=create` makes a schedule from a passing updates check run (`run_id`, `name`, `kind`, `day-<mon..sun>`, `start`, `minutes`, `timezone`) after the current password (`schedule_current`); `action=delete` removes one (`id`). |
| `/api/vms/snapshots` | POST | Whether each selected VM (`vmid`) can have a snapshot before its updates: the token's `VM.Snapshot` on it and Proxmox's check of its disks, with the reason when it can't. |
| `/api/vms/run` | POST | Run a reviewed plan (`plan_id`) in check mode (`mode=check`). |
| `/api/vms/apply` | POST | Run a VMs page check run's plan for real (`run_id`, `confirm`): only if that check passed in the last 30 minutes, wasn't run for real yet, no settings were saved since and the pinned keys and the updates choices are the same. |
| `/api/clusters` | POST | Save the Kubernetes clusters (`cluster_count`, `clusters-<n>-<field>`, `clusters-<n>-original` for the name it was loaded with) and the join tokens typed in (`clusters-<n>-k8s_token`, `-k8s_agent_token`; replacing a saved one needs `-k8s_token__replace`). A token is never sent back. |
| `/api/clusters/token` | POST | Make a join token (`cluster`, `token`: `k8s_token` or `k8s_agent_token`; `replace` over a saved one), save it in the Vault and answer it this once (`Cache-Control: no-store`). |
| `/api/kubernetes/run` | POST | Run `kubernetes.yml` for a cluster (`cluster`) with `action` `install` or `upgrade`, in check mode. |
| `/api/kubernetes/apply` | POST | Run a Kubernetes check run for real (`run_id`, `confirm`, and for an upgrade `confirm_version`, the version typed again): only if that check passed in the last 30 minutes, wasn't run for real yet, and no settings were saved since. |
| `/audit.jsonl` | GET | The audit log as a download (signed in). |
| `/api/runs/<id>/hosts` | GET | Each host's result so far (the summary callback's), for the run's page; for the updates playbook also each server's result (`updates`). |
| `/api/proxmox`, `/api/ssh`, `/api/defaults`, `/api/servers`, `/api/hardening` | POST | Save (or test, preview, scan…) with the form's `action`; errors come back by field name with status 422. `/api/defaults` answers a preview, and a Save that changed the GitHub user, the Keys URL or the extra keys, with the keys (`keys`, or why they couldn't be downloaded in `keys.error`). |
| `/api/run` | POST | Start a run (not `kubernetes`, which starts with `/api/kubernetes/run`). A real `keys`, `baseline`, `site` or `provision` run with a warning about its keys needs `keys_confirm` and the `keys_digest` of the keys shown; it answers 409 with the keys it downloaded when they don't match, when they can't be downloaded or there are none, or when a setting was saved while it downloaded them. |
| `/api/runs/<id>/stop` | POST | Interrupt the run. |
| `/ssh/id_ed25519.pub` | GET | The UI's public key, as a download. |
| `/runs/<id>/log` | GET | The run's log as text. |
| `/runs/<id>/stream` | GET | The run's output as server-sent events, resuming from `Last-Event-ID`. |
| `/static/app/*` | GET | The app's script, stylesheet and fonts; their names carry a hash of their contents. No sign-in. |
| `/static/favicon.svg`, `/favicon.ico` | GET | The icon (SVG), linked with a hash of its contents (`?v=`). No sign-in. |

Every POST needs the session's CSRF token in the `X-CSRF-Token` header; forms are sent as
`multipart/form-data`. An API call without a sign-in answers 401 with where to sign in (`/api/status`
answers 401 with `WWW-Authenticate: Bearer` instead).

## Limitations

- One Proxmox cluster per inventory (the VMs can go on any of its nodes; the API can be any node of the
  cluster), one ISO storage for every server, IPv4 only, as the playbooks.
- One user, no accounts. Passkeys replace the password rather than adding a second step to it; they work
  on `http://localhost` or under the host name in `USAS_PUBLIC_URL`, not at an IP address.
- One run at a time, and sessions don't survive a restart of the container.
- The VMs page runs the baseline or the updates playbook, on up to 25 VMs at a time, and for real only after
  a passing check. Updates from the VMs page take four choices; the rest of the updates settings come from
  the inventory. Schedules are weekly windows, at most 20, made from a passing check; their notifications are the
  playbook's own.
  The audit log names a session, not a person (there is one password and no accounts).
- It needs JavaScript (any current browser).
- English only.

## Troubleshooting

- **"This host name isn't allowed"**: open it as `http://localhost:8080`, or add the name you use to
  `USAS_ALLOWED_HOSTS` (and serve it over HTTPS).
- **"Cross-site request refused" or "The form expired"**: reload the page and send the form again. Browser
  extensions that strip the `Origin` header cause the first.
- **No "Sign in with a passkey" button, or "Passkeys need a secure page"**: open the UI at
  `http://localhost:<port>`, or over HTTPS at the address in `USAS_PUBLIC_URL` ([passkeys](#passkeys)).
- **"The passkey was used on another site" or "couldn't be verified"**: the log says why
  (`docker logs usas`). Usually the address you opened isn't exactly `USAS_PUBLIC_URL` (the scheme, the
  host name and the port must all match), or the passkey was made for another host name.
- **Locked out with "Require a passkey" on**: delete `passkeys.json` ([passkeys](#passkeys)).
- **Heimdall's Test says "Please make sure your URL is correct"**: the status API answers 404 while there is
  no token; make one on the Account page. **"Invalid credentials"**: the token is wrong, was replaced or
  revoked, or the Vault password changed; paste a new one. **"Connection refused" or a TLS error**: the
  dashboard's container can't reach the UI's host name over HTTPS, or doesn't trust its certificate
  ([dashboards](#dashboards-heimdall)). The log says why each call was refused (`docker logs usas`).
- **The page says "The web UI's app isn't built"**: you are running the UI from a checkout without
  building the app. Run `make app` (or `npm ci` and `npm run build` in `webui/frontend`); `make ui` does it
  for you. The container image always has it.
- **The connection test says the certificate couldn't be verified**: add the cluster CA on the Proxmox page.
  If the API host is an IP address, the node's certificate must list that address; otherwise use the
  node's name.
- **SSH to the node fails with "Host key verification failed"**: the node's host key changed (reinstall,
  or a different machine at that address). Check it on the node, forget the old key and trust the new one.
- **Windows: "running scripts is disabled on this system"**: use
  `powershell -ExecutionPolicy Bypass -File .\start.ps1`, or `Unblock-File .\start.ps1` once.
- **Windows: port 8080 is in use**: `.\start.ps1 -Port 8081` (on a new container; with an existing one, add
  `-Update`).
