# Decisions log

Why things in ubuntu-server-auto-setup are the way they are: each entry gives the decision, the reason, what was
considered and not done, and review findings that were declined, with why. Newest first. What shipped when is in the
[pass map](pass-map.md).

## 2026-12-28: Renovate's waiting updates in one pull request, with the wcmatch floor

Job `usas-dependency-stack`, [#281](https://github.com/HoneyBearTech/usas/pull/281).

**Decision:** take #274-#280 together on one branch with the security floor `wcmatch>=13.0`, and regenerate
`requirements-ci.txt` and `requirements-webui.txt` once, with `--upgrade-package wcmatch==13.0 --upgrade-package
annotated-doc==0.0.7`, instead of merging Renovate's pull requests one by one.

**Why:** every one of them failed the `Vulnerability scan (OSV)` check on the same advisory (GHSA-5fhc-4v76-7q52,
wcmatch 11.2, moderate), and #274 and #280 both rewrite `requirements-ci.txt`, so merging one would have left the
other to conflict. wcmatch is pinned to 13.0, the version #274 proposed; 13.0.2 came out on 2026-12-19 and is left
to Renovate.

**Not done:** the app image build, the smoke test and the integration tests here (they need Ansible Galaxy, which
answered 503 during the work); they run in CI on the pull request. The frontend's tests time out at random on a
heavily loaded machine (5-second limit), on `main` too; no test setting changed.

**Reviews:** QA passed (both lock files reproduced byte for byte; each file compared with its Renovate pull
request). Both security reviews CLEAR; the security scan found nothing. Code audit approved. Fixed in the
description: the base images keep their tags but move a patch release (Node 24.23.0 → 24.24.0, Python 3.14.10 →
3.14.11), which the plan had called "the same versions".

## 2026-12-07: the web UI says the playbooks refuse a blank certificate setting

Job `webui-null-validate-certs`, [#262](https://github.com/HoneyBearTech/usas/pull/262).

**Decision:** for `pve_validate_certs`, the web UI's reading of a value that isn't true/false, text or a number (a
blank value, a list, a mapping) is "the playbooks refuse this value" instead of "the web UI can't tell". Checked on
ansible-core 2.20.10: `check_type_bool` refuses `None`, lists and mappings, and the option's default is `true`, so a
blank value isn't skipped. A list or mapping is refused even when it holds a template, since whatever the template
gives, the result is still a list or a mapping.

**Not changed:** the web UI's own Proxmox calls (they check unless the value is `false` itself, #255) and its
checks, which act only on a value read as certainly on or off.

**Reviews:** the code audit found that a list or mapping holding a template still read as "depends on the template";
fixed on the branch. Both security reviews CLEAR. A small job: no separate research, test or plan-check steps.

## 2026-12-07: the Proxmox API token is never sent on a redirect

Job `pve-no-redirect`, [#261](https://github.com/HoneyBearTech/usas/pull/261).

**Decision:** refuse redirects everywhere the token is sent with a client that would carry it on. The cluster
inventory's calls go through an opener whose redirect handler raises on 301, 302, 303, 307 and 308 before reading the
target (`RefuseRedirects`, `RedirectError`); the error is not an `ApiError`, so the calls that otherwise carry on
without an answer (cluster name, VM details) stop too, and the message holds only the HTTP code. Every
`ansible.builtin.uri` step with the token gets `follow_redirects: none`, the writes too, so a later change can't
expose them.

**Why:** `urllib` and Ansible's `uri` (ansible-core 2.20, `module_utils/urls.py`) copy the `Authorization` header to
any redirect target. Proxmox doesn't redirect its API on port 8006, so a redirect means a proxy, a wrong address or
someone in the middle (with certificate checks off).

**Considered and not done:**
- Following redirects without the token (`unredirected_headers`): it can turn a redirect into a 200 or 401 from
  somewhere else; refusing is clearer.
- The web UI's calls and the Proxmox module (`proxmox_kvm`, through proxmoxer): both use `requests`, which drops the
  header when the host, the port or the scheme changes. Left as they are.
- Parsing the cluster file by one route only (dropping `usas_pve` from `enable_plugins`): would change
  `ansible.cfg` and what users enable. Instead the plugin remembers, for the process, a cluster file refused for a
  redirect and refuses it again without calling Proxmox, so the second parse Ansible makes can't hide it.

**Review findings declined, with why:**
- The plugin's memory of redirected cluster files lasts the whole process, so a second inventory load of the same
  file in one process is refused even if the address is fine by then. Each `ansible-playbook` and
  `ansible-inventory` run, and each web UI run, is its own process, so nothing in usas loads it twice; refusing for
  the rest of the run is the point.
- A redirect whose body is cut short leaves `uri` with no status at all, and the two long waits keep polling the
  configured address. Stopping on "no status" would also end an hour-long install wait on a one-off broken answer;
  the token still goes nowhere else. Likewise, a redirect to an address `uri` can't read (status -1) is taken for a
  dropped connection by the shorter retried reads (documented in the CHANGELOG).

**Plan check** caught: the existing tests caught requests at `urlopen`, which the new opener bypasses; redirects on
later calls would have been swallowed; the updates test needed two cases; task files in subfolders; and the two
waiting loops. All folded in before Gate A.

**Fix round (1):** the code audit found that one redirect could be hidden by Ansible's second parse, that the
offline check missed options under `args:` and bracket access, that the waits retried a redirect to a malformed
address and the read after a dropped create retried a redirect with a `lock` in its body, that a snapshot storage
check used a redirected answer, and that the install's failure message hid the HTTP code; QA asked for a clearer
DHCP-wait message. All fixed. The re-audit's two small check gaps (a spaced `.get ('headers')`, `module_defaults`
for `uri`) were fixed on the branch.

## 2026-12-05: the cluster inventory takes a Proxmox address with dots

Job `pve-plugin-api-host`, [#257](https://github.com/HoneyBearTech/usas/pull/257).

**Decision:** the cluster inventory plugin checks the API host with a rule of its own instead of the node-name rule:
a host name of dot-separated parts (each 1 to 63 letters, digits or hyphens, not starting or ending with a hyphen,
253 characters at most), an IPv4 address, or an IPv6 address in square brackets without a zone. Anything else stops
it before the API token is sent.

- **Why a strict rule rather than none:** the host goes into the URL the token is sent to, so a path, a port, a
  user name or a template it can't fill in must still be refused.
- **Numbers:** a value whose last part is all digits, or whose parts are all numbers (decimal, octal or `0x` hex),
  must be a normal IPv4 address. The system resolver reads `0x7f.0x1` or `0x7f000001` as `127.0.0.1`, so they
  would otherwise pass as names.
- **IPv6 zones refused:** Python's `ipaddress` takes almost any text after `%`, which would then go into the URL.
- **Not text:** a `pve_api_host` that isn't a string (`true`, `10`) is refused instead of being turned into the
  name `True`. The cluster file's `api_host` is declared `type: str`, so Ansible converts it first, as before.
- **Stricter than the web UI** for a few names that can't exist (an empty part, a hyphen next to a dot,
  `10.0.0.300`, malformed brackets): the message says what to write.
- **Tests** catch the request at `urlopen`, after the plugin built the URL, so they check the real address. A
  name with dots can't be shown working against the mock API (it answers only at `127.0.0.1`, and the test can't
  rely on a name lookup), so the integration test covers a refusal.
- **Not done here:** urllib follows a redirect with the token attached (pre-existing; roadmap). Whether the
  playbooks' Proxmox modules work with an IPv6 API address.
- **Reviews:** plan check (zone IDs, testing at `urlopen`, testing.md and the risk wording, all folded in); QA
  PASS; both security reviews CLEAR; code audit found the hex spellings (must-fix) and the `true` host
  (should-fix), fixed in one round; its re-check found `0x` alone wrongly read as a number, fixed with a test.
  Nothing declined.

## 2026-12-04: the cluster inventory reads the certificate setting as the playbooks do

Job `pve-plugin-validate-certs`, [#256](https://github.com/HoneyBearTech/usas/pull/256).

**Decision:** the cluster inventory plugin reads `pve_validate_certs` (main inventory) and `validate_certs` (its own
file) with the same check the Proxmox modules and `uri` apply to their `validate_certs` argument
(`check_type_bool` in ansible-core 2.20), and stops before any Proxmox call on a value they would refuse.

- **Main inventory:** not set means "check" (the roles' default). `null`, an empty value or an unknown word stops it:
  the modules refuse them too (a `None` argument is only skipped when the argument's default is `None`, and theirs
  is `true`).
- **Cluster file:** left out, empty or `null` means "not set here", as for its other options, so the main
  inventory's value applies. The option no longer has `type: bool`, because Ansible's option conversion reads any
  unknown word as false. An encrypted value is decrypted first, as Ansible does for a `str` option.
- **Messages** name the setting and the file and list the words that work, never the value (a template may have
  filled it in from the Vault).
- **Why this direction:** the plugin now skips the check only where the playbooks already skip it for the same
  inventory, so the token is never sent unchecked where it wasn't before. The cluster file's loose reading was the
  one place a typo turned the check off.
- **Not done here:** the web UI's own Proxmox calls still check unless the value is an unquoted `false` (decided
  in #255); its Proxmox page describes `null` as "the module's own default applies", which is wrong for these
  modules (roadmap).
- **Rejected findings:**
  - A main-inventory value the modules would refuse isn't checked when the cluster file sets its own valid
    `validate_certs`: the cluster file's value is the one the plugin uses, and the playbooks report the main
    inventory's value themselves.
  - "Every new test fails on the old code": 49 of the first 118 cases failed on it; the others are values the old
    code already read correctly, kept as regression checks. Every test function has failing cases.
- **Reviews:** plan check (corrected the plan's claim that the modules read `null` as "check"); QA PASS; both
  security reviews CLEAR; code audit found a refused inline `!vault` value in the cluster file and two test and
  changelog gaps, all fixed in one round and re-checked.

## 2026-12-04: the web UI keeps what you didn't change

Job `webui-text-switches`, [#255](https://github.com/HoneyBearTech/usas/pull/255).

**Decision:** a save writes back every value the user didn't change on the saved page exactly as it was read
(value, type, plain or `!unsafe`, presence), and only checks and rewrites what was changed. An earlier attempt
(reverted) showed each text switch the way `| bool` reads it; an unchanged save then turned disk encryption or
TLS checks off, so this one never re-derives an unchanged value.

- **"Unchanged" is decided on the server**, against the file at save time, per field: the submitted value equals
  what the page showed for the stored value. A switch stored as anything but `true`/`false` is a three-way choice
  with "As written"; "As written" sent for a value that has since become a real `true`/`false` is refused ("reload
  the page"). A field an API client leaves out is kept, not cleared; each tick box (and the Kubernetes components'
  box group) sends a hidden `<name>__shown`, so an unticked box can be told from one that wasn't sent.
- **Kept as written:** values equal to the role default, `!unsafe` text (its type in Ansible stays the same),
  variables the UI has no field for (a template elsewhere may read them), other groups and hosts, Vault references
  set by hand (until that secret is changed on its page), `admin_extra_ssh_keys` as a template or `null`, and a
  hand-written `firewall_allow`/`ufw_allow` until the rules are changed on the Hardening page.
- **Old names stay old:** `ufw_ssh_limit`/`ufw_ssh_sources` are not renamed by a save. A changed value goes under
  the name `all` already uses, or the old name when a server sets the old name, since the role's default reads
  `firewall_ssh_limit: "{{ ufw_ssh_limit }}"` and a new name in `all` would hide that server's own value.
- **The UI's own SSH key** is added to or removed from the keys only by its tick box (or making the key); editing
  other keys leaves it as stored. `webui_authorize_ui_key` counts as on when absent, or when it is `true`, a word
  the bool filter reads as true, or 1; anything else counts as off, so a stored value never grants the key access
  it didn't clearly ask for. The preview, the plan and the lockout check count the key only if it will be written.
- **The UI's own Proxmox calls** are refused (nothing sent) when the API host or port is set but is a template, empty
  or unreadable; only an absent port means 8006. Certificates are verified unless `pve_validate_certs` is a real
  `false`, as the UI writes it; hand-written text, even `"false"`, keeps verification on.
- **Fail closed where the UI can't be sure.** A change that would turn on a server's dormant firewall rules, or
  change what a server the user didn't touch reads, is refused with a message naming that server; so is a
  changed SSH limit or sources that a `group_vars/` file, another group or a template would override, or a file
  that can't be read. Modelling Ansible's variable precedence in the UI was rejected as too large and too easy to
  get wrong. There is no "keep these leftover rules" control: clear the rules, save, and enter them again.
- **Checks on hand-set values:** the pages' own checks read a value as the playbooks do where that is certain and
  leave templates and unreadable values to the playbooks; an unchanged value the catalog doesn't know (an OS or
  install method) no longer blocks a save, as the playbooks still refuse it.
- **Review rounds:** two fix rounds, then a third narrow one the maintainer approved for three problems the fixes
  had brought in (picking On could leave SSH rate limiting off; editing another key could add or remove the UI's
  key; changing one server's rules could turn on another server's leftover rules), with a fail-closed follow-up.
- **Not done here (on the roadmap):** the remaining points of the last code audits, all about hand-built
  inventories (most older than this change; a few came with the fail-closed checks and are listed separately); `ansible_ssh_common_args` set by hand is still replaced by
  the UI's (keeping it could drop the UI's host-key options; merging the two needs its own change); the
  `usas_pve` inventory plugin reading a text `pve_validate_certs`.
- **Rejected findings:**
  - Writing a changed SSH limit under the new name to "migrate" it: it would hide a server's own old-name value
    and widen access.
  - Removing the firewall combining template when the rules for every server are cleared: it would fall back to
    the role default or `ufw_allow`; it stays and gives no rules.
  - Reading a quoted VM ID like `'0145'` as the text "0145": the playbooks read `pve_vmid | int`, so the UI reads
    it as a number too, in the listing and the plan alike.

## 2026-12-04: disk encryption only on Ubuntu 26.04 and newer

Job `encryption-older-ubuntu`, [#253](https://github.com/HoneyBearTech/usas/pull/253).

**Decision:** refuse `vm_disk_encryption` on Ubuntu releases older than 26.04, before any VM is created, in the
role and the web UI. The maintainer asked whether encryption works on 22.04 and 24.04 and chose this over making
it work there.

- **Why it can't work there:** the install step writes a dracut configuration and runs `dracut`, which the 22.04
  and 24.04 server installs don't have (their startup images are built by initramfs-tools, which can't unlock with
  a key from the TPM); `systemd-cryptenroll` on systemd 249 (22.04) has no `--unlock-key-file`, and on 255 (24.04)
  no `--unlock-tpm2-device`, which the first-boot step uses. Settled from the ISO manifests and the systemd
  sources, without a real install: the install fails at the first of these.
- **Not done:** making 24.04 work (clevis or dracut from universe, plus a first-boot step for systemd 255). It adds
  an unlock path per release and needs 4-6 hour installs on this machine, as CI only installs 26.04. On the
  roadmap.
- **The check reads the OS catalog**, not a list of releases, so a newer release passes without an edit. It also
  checks the installer ISO's point release and file names, since the older `ubuntu_point_release`, or
  `ubuntu_iso_name` and `installer_iso_name` (role defaults an inventory can override), could point a 26.04 server
  at a 24.04 ISO. With encryption, those names can't be changed.
- **Existing VMs:** like the other encryption checks, this one runs before the playbook looks for an existing VM,
  so turning encryption on for a group with older VMs stops their runs; the docs give the per-host opt-out.
- **Rejected findings:**
  - Stopping every host's run when one host is refused: every preflight check in the role works per host; changing
    that is its own decision.
  - The web UI reading `vm_disk_encryption: "false"` (quoted) as on: the same for every switch, already on the
    roadmap.

## 2026-12-03: the lvm-split disk layout

Job `lvm-split-layout`, [#249](https://github.com/HoneyBearTech/usas/pull/249).

**Decision:** a new layout, `lvm-split`, written as the installer's full storage description, with separate volumes
for `/var`, `/var/log`, `/var/log/audit`, `/tmp`, `/home` and swap, sizes in whole GB, and the rest of the volume
group left free. The maintainer chose this from the roadmap's "more disk layouts" (separate volumes, and a root
size with the rest free, which `{root: N}` alone gives).

- **Why a full storage description:** the installer's named `lvm` layout can only be scaled as a whole; separate
  volumes need curtin's `storage: config:`, which replaces `layout:`. So `lvm`, `direct` and `zfs` are left as they
  were and render byte for byte as before.
- **Fixed mount options:** `nodev,nosuid,noexec` on `/tmp`, `/var/log` and `/var/log/audit`, `nodev,nosuid` on
  `/var` and `/home`, following the CIS benchmarks' layout without claiming to meet them. Only `/tmp`'s `noexec` can
  be switched off, as some installers run programs from it.
- **Root at least 5 GB** (the plan said at least 1): a smaller root can't hold the install.
- **4 GB reserved** for the EFI partition (1 GB), `/boot` (2 GB), the partition table and the LUKS and LVM headers,
  so the fit check is `sum + 4 <= vm_disk_gb`.
- **No swap file:** without a swap volume there is no swap at all.
- **An unknown layout name is now refused** for every VM; before, it went to the installer unchecked.
- **The `/tmp` switch is checked** to be a real true/false or a word the bool filter reads unambiguously; a typo
  like `ture` would otherwise drop `noexec` silently.
- **The web UI checks the sizes field, not the fit.** The plan had the web UI check each server's sizes against its
  disk. Three review rounds showed that needs Ansible's variable precedence (host_vars files and folders, group
  entries, host ranges, group membership changing in the same save) and kept finding valid saves refused or bad
  ones let through. The maintainer chose to drop it: the playbooks refuse a size that doesn't fit before any VM is
  created. A stored value the role would refuse is shown as JSON, so an unchanged save can't turn it into a valid
  one.
- **Not done here:**
  - Showing text switches the way the playbooks read them, for every switch. Tried in fix round 1 and reverted:
    it let an unrelated save turn off disk encryption (a template shown unticked) or TLS checks
    (`pve_validate_certs: "f"`). On the roadmap.
  - Encryption on Ubuntu 22.04/24.04 (`dracut` missing, `systemd-cryptenroll` too old). It affects the `lvm`
    layout too. On the roadmap; the checklist's 24.04 case is unencrypted.
  - Templates in Defaults-page fields written back as `!unsafe` text: this happens on `main` for every such field.
    On the roadmap.
- **Rejected findings:** none. Every review finding was fixed, removed with the fit check, or moved to the roadmap
  as above.

## 2026-12-03: the Kubernetes node fuzz target skips sources no firewall can hold

Job `fuzz-k8s-ipv6-zone`, [#252](https://github.com/HoneyBearTech/usas/pull/252).

**Decision:** the fuzz target skips a made-up earlier firewall rule whose IPv6 source has a zone (`%`) or a line
break, instead of changing the role. The "Fuzz targets" check had failed on such a source.

- **Why:** the made-up rule stands for one UFW or firewalld could hold, and neither accepts a zone or a line break;
  with a line break in it, the role's clean-up rightly doesn't read the line as a rule.
- **The role is safe:** the firewall role checks `firewall_allow` and the SSH sources against
  `firewall_source_pattern` (no zone, no line break); the web UI uses the same pattern; the Kubernetes role's own
  sources are IPv4 only; the clean-up reads `ufw show added`, `user6.rules` and firewalld's rules line by line and
  passes what it removes as arguments, not through a shell.

**Review findings acted on:** the first version skipped every source `firewall_source_pattern` rejects. The audit
showed that overstated the reason (a `--tags kubernetes` run skips the firewall role's check, and the clean-up reads
the server's own state, which the pattern doesn't constrain) and that it stopped testing spellings UFW does accept,
such as `::ffff:192.0.2.1`. The guard now skips only zones and line breaks, and the comment, plan and changelog say
why.

**Review findings declined:** none.

## 2026-12-03: test-image updates run only the changed systems' tests

Job `ci-image-tests`, [#251](https://github.com/HoneyBearTech/usas/pull/251).

**Decision:** a pull request that only replaces base images of the test images in place runs only the integration
jobs of the systems it changes; everything else runs everything, as before. The maintainer asked why Renovate's
test-image updates ran every check, and chose this when offered.

- **Why:** each such update changes one system's base image, yet ran about 30 jobs; with `main` requiring
  up-to-date branches, several open updates meant hours of queued runs on the free runners.
- **Only in-place replacements narrow:** every changed line of `tests/images/ubuntu-target/Dockerfile` must be a
  system's `FROM … AS <system>` line replaced line for line by the same system's (the mock Proxmox node's FROM lines
  likewise, same stage). Anything the script doesn't recognise runs everything.
- **Ubuntu 26.04 still runs everything:** the playbooks job, its own updates job and the Kubernetes test's git
  server all build on it; narrowing those further wasn't worth the complexity.
- **Fails closed:** if the changes can't be read, the changes job fails and so does the required check.
- **The workflow change** was made under a one-off exception the maintainer added to the team's rules for this job.
- **Safety net:** every push to `main` runs everything, so an image problem a narrowed run missed shows there.

**Review findings acted on:** the plan review asked for the summary check to stay strict per suite, for guards
against empty system lists, for the task-coverage job to follow the playbooks job, and for more test cases (including
a real git repository); two reviews found that a failed `git diff` made the script skip every suite and still pass;
the security review found that moving a system's FROM line (which splits another stage) still narrowed the run, so
only in-place, line-for-line replacements now count; QA found two more rows of `docs/testing.md` out of date.

**Review findings declined:**
- Running only the affected jobs for an Ubuntu 26.04 change: possible, but more rules for a rare update.
- A pull request could edit the script or workflow to skip its own tests: true before this change too; such a pull
  request is reviewed, Renovate's can't touch them, and `main` runs everything.

## 2026-12-03: Renovate's updates merge by themselves, except majors

Job `renovate-automerge`, [#250](https://github.com/HoneyBearTech/usas/pull/250).

**Decision:** every Renovate patch, minor and digest update merges by itself once every required check passes; major
updates wait for the maintainer. The maintainer asked for Renovate's pull requests to need no review and to merge by
themselves, and chose to keep the majors.

- **Why:** image digest updates (seven were open, all approved) went stale every time `main` moved, because `main`
  must be up to date before a merge, and each one needed the maintainer again. The branch rule already needs no
  approving review, so only `renovate.json` held them back.
- **One broad rule** (patch, minor, digest, pinning a digest) replaces the per-source list, so a new source can't be
  missed by accident; Renovate's last matching rule wins, so the holds after it still apply.
- **The 3-day wait only where the source gives a release date** (pip, npm, Actions, Galaxy). Images and the CI
  interpreter versions get none: Renovate holds an update whose age it must check but can't read, forever. A local
  lookup showed the Docker digests carry no date.
- **Two digest exceptions wait:** a digest-only update of an Action or of a CI tool image. Both are pinned to an
  exact release tag, so a new digest means the tag was re-pushed to other code, the pattern of past supply-chain
  attacks. The test and base images use moving tags (`26.04`, `3.14-slim`), whose digests change with every rebuild.
- **Accepted trade-offs** (documented in `docs/dependencies.md`): no person looks before an automatic update reaches
  `main`; the release workflow never runs on these pull requests, and the real-VM tests only when the change touches
  them (and weekly); images merge the day they're published; a CI `python-version` minor (below 3.15) merges if the
  checks pass; Ansible collection minors and patches merge without a changelog read; a lock-file update can bring
  along a transitive major, as before.
- **Not changed:** branch rules, workflows, CODEOWNERS (the maintainer is still asked to review; it isn't required).

**Review findings acted on:** the plan review found the 3-day wait would have held the CI `python-version` updates
forever, and asked for one broad rule and a wider check; the security reviews asked for the CI tool images' digest
updates to wait (as the Actions' do), for the assurance case's npm "two weeks old" and dependency claims to match,
and for CONTRIBUTING.md to mark CodeQL, dependency review and the image smoke test as required; the code audit found
the docs understated when the real-VM tests run and overstated when the playbook tests run.

**Review findings declined:**
- Hold back images, CI interpreter versions or Ansible collections, or add a wait for images: the maintainer chose
  that only majors wait, and a wait on a source with no release date would stop those updates entirely.
- `rebaseWhen: conflicted`, so waiting majors don't re-run CI on every change to `main`: unchanged behaviour, and
  `main` requires up-to-date branches anyway.
- A check that diffs the lock files for transitive majors: there was none under Dependabot either; documented.

## 2026-12-03: no IPv4 on an extra card with mode none on AlmaLinux 10

Job `alma10-extra-nic-ipv4`, [#240](https://github.com/HoneyBearTech/usas/pull/240).

**Decision:** on the RHEL family, the first-boot command that already set cards without IPv6 to link-local also sets
`ipv4.method disabled` on every extra card with `mode: none`. It takes two lists of MAC addresses (cards that lose
only IPv6, then the word `no-ipv4`, then cards that lose IPv4 too), so the script text stays the same for every VM.
**Why:** cloud-init's network-config has no way to say "no IPv4" to NetworkManager: on AlmaLinux 10 it writes a
keyfile with no IPv4 settings, which NetworkManager takes as DHCP. Rocky Linux 9's ifcfg files didn't have the
problem; the command applies to the whole family anyway, as the seed is the same for every release.

**Finding cards:** each card's saved settings are found by the MAC address in every NetworkManager profile, not by
the device's active connection, which is empty for a card that isn't connected yet. Every matching profile is
changed, so a second profile for the same card can't bring DHCP back.

**Failures are visible:** the command runs last in runcmd, so its exit status is cloud-init's, and provisioning
now reads cloud-init's report of a cloud image's first boot (`/var/lib/cloud/data/result.json`) and stops with a
message if it lists an error or is missing. Both security reviews raised that the error was otherwise only on the
VM while provisioning reported success. A rerun skips a VM that exists, so the message says to fix or delete it.

**Testing:** the real-image boot test gives every image a second card with `mode: none` on its own QEMU network
(which offers DHCP and router announcements) and checks it has no IPv4 address of any kind and only a link-local
IPv6 address; on the old templates it failed on AlmaLinux 10 (`10.0.3.15` by DHCP). The integration test's new
cloud-image VM is Rocky Linux 9, not AlmaLinux 10: an AlmaLinux 10 host in the inventory made an existing step that
relies on that image being absent fail.

**Rejected findings:** none. Notes accepted as known: the command isn't retried on a later boot (cloud-init is
disabled after the first one), and the settings take effect from the next boot, as for IPv6.

## 2026-12-02: optional IPv6 on VMs

Job `ipv6-vms`, [#239](https://github.com/HoneyBearTech/usas/pull/239).

**Decision:** a VM's first network card gets `net6_mode`: `none` (the default), `auto` or `static`. `none` really
means no IPv6 address: the card ignores the router's announcements (`accept-ra: false`), which changes what new VMs
do on a network that has IPv6 (they used to take an address by themselves). Extra cards, k3s and `ansible_host`
stay IPv4. **Why:** "IPv6 off" wasn't off before (`dhcp6: false` doesn't stop announcements), and keeping k3s and
the inventory on IPv4 keeps the change to one card and the firewall.

**Per OS family:** the netplan systems (Ubuntu, Debian) take `accept-ra` directly. The RHEL family's cloud-init
can't say "ignore announcements" to NetworkManager, so a first-boot `nmcli ... ipv6.method link-local` sets it for
each card without IPv6, finding cards by MAC address passed as arguments (the script text is the same for every
VM); without it, Rocky 9 and AlmaLinux 10 took an address anyway. `auto` is `dhcp6: true` there, which NetworkManager
turns into its `auto` method. Each mode was checked on the real images of Debian 13 and Rocky 9 (and by probe on
Ubuntu 24.04, Debian 12 and AlmaLinux 10).

**DHCPv6, a known difference from the plan:** the plan said `auto` uses no DHCPv6. No family can be told that: when
the router's announcements set the managed or other-configuration flag, systemd-networkd (under netplan, which has
no key for it) and NetworkManager ask a DHCPv6 server anyway. Nothing was invented around it; the docs say so per
family and recommend `static` where DHCPv6 must not be used. `ipv6.method=ignore` on the RHEL family was not used:
it changes more than DHCPv6 (no DNS from announcements, behaviour left to kernel settings).

**Firewall:** UFW gets `IPV6=yes`, so a server whose UFW had `IPV6=no` goes from "IPv6 not filtered at all" to
"IPv6 filtered with the same rules" - which also opens SSH (`any`) and rules without `from` over IPv6, if it has an
IPv6 address. Written in the CHANGELOG and security.md. Sources are checked against one strict pattern before any
rule is written; a kernel with IPv6 off and an IPv6 source listed is refused with a plain message.

**k3s stays off IPv6:** with UFW filtering IPv6, a cluster rule from `any` would have opened the k3s ports over IPv6
too; the cluster's own `any` now renders as `0.0.0.0/0` (UFW) or `family="ipv4"` (firewalld), and an existing
member's old rule loses its IPv6 copy on the next run without IPv4 closing. Owner `firewall_allow` rules are kept as
written; other IPv6 rich rules on k3s ports are removed as stale.

**Shared defaults checked even when unused:** `net6_prefix` and `net6_gateway` are checked on every run, like
`net_gateway`, though the plan allowed ignoring them when no server is `static`.

**Not done:** IPv6 on extra cards, IPv6-only VMs, a DHCPv6 mode, dual-stack k3s, disk layouts, anything under
`.github/`. Found and left for later: on AlmaLinux 10, an extra card with IPv4 `mode: none` still gets DHCPv4.

**Review findings declined:**
- Remove the QEMU network addresses (`fec0::`, `fe80::`) from docs/testing.md and the release checklist: they
  describe the test's own network, not examples to copy.
- Guard reading UFW's IPv6 rules file against it being missing: the UFW package ships it and the step only runs
  when UFW is installed.
- An owner `firewall_allow` rule from `any` on a k3s port can lose and regain its IPv6 copy between the k3s and
  firewall runs: nothing is opened, and it only happens when the owner opens a k3s port to everyone.

## 2026-12-02: prepare v0.9.0

Job `release-0-9-0`, [#238](https://github.com/HoneyBearTech/usas/pull/238).

**Decision:** the next release is 0.9.0, a minor version: the changes since 0.8.1 add features (the SSH keys shown
before they're installed, with a confirmation tick on real runs) and need no upgrade step. The CHANGELOG section is
dated 2026-12-02, the day it was prepared; if the tag is pushed on another day, the date is corrected first.

**Why the extra fixes:** releases from 0.9.0 on are signed under the repository's new name, so the attestation
commands in `docs/verifying-releases.md` must name `HoneyBearTech/usas` (the cosign checks already accept both
names). The CHANGELOG entry that said Debian's and CentOS Stream's checksums were signed was wrong (the catalog marks
them `signed: false`), and the rename itself had no entry.

**Tagging:** the checklist's new step tags the commit the real-Proxmox run tested by name, not whatever is checked
out, and checks the tag's signature against `.github/allowed_signers` before it is pushed. The release workflow
does not check the tag's signature itself, so this step is where it gets checked.

**Not done:** the tag, the publish and the real-Proxmox run (the maintainer's); Renovate's waiting updates (nothing
in the release policy needs them first); anything under `.github/`.

**Review findings declined:**
- List the web UI's small wording and styling changes from #233 (for example "1 VM" instead of "1 VM(s)"): too
  minor for the release notes; the neighbouring web UI entries cover them.
- Re-wrap a long line in the 0.9.0 CHANGELOG entries: it came from the Unreleased text, lint doesn't flag it, and
  older sections have the same.

## 2026-12-01: pin the Ansible collections to the versions CI tests

Job `tested-collection-versions`, [#237](https://github.com/HoneyBearTech/usas/pull/237).

**Decision:** `requirements.yml` gives each collection an exact version (the ones CI ran on main: `community.proxmox`
2.1.0, `community.general` 12.6.8, `ansible.posix` 2.2.2), and a new version only comes in through a Renovate pull
request that runs the full tests. **Why:** the ranges let every install take the newest release in range, and
`community.general` releases almost daily, so CI runs, the image and control nodes could each get a different,
untested version. Everything else the project installs was already exact.

- **Control nodes give up automatic collection fixes.** The reasoning for ranges (fixes without waiting
  for a release) still holds for the Python packages in `requirements.txt`, which keep their ranges; for the
  collections, a tested set was judged worth more. A collection security fix arrives as a Renovate pull request,
  since no vulnerability scanner covers Galaxy collections.
- **No checksums or signatures:** Galaxy publishes no signatures for these collections, and `ansible-galaxy` can't
  check a recorded checksum; a checking script wouldn't cover CI, which installs from files the job may not change.
  Left as a roadmap item.
- **No automatic merging** of collection updates: they wait for the maintainer, like the Docker image updates.
- **`make deps` uses `--upgrade`**, which replaces an installed collection whose version differs from the pin, older
  or newer, and skips matching ones without downloading them; tested against both.
- **Renovate:** `rangeStrategy` moves from `widen` to `pin`. A local lookup before and after showed it had skipped
  `community.proxmox` (the inline comment on its line hid the version); now all three are found and the only update
  offered is `community.general` 14.1.0, a major version.
- **Not changed:** the CI cache step (`.github/actions/ansible-collections/action.yml`) still includes the week in
  its key and its comment still talks about ranges; harmless, and outside what the job may change.
- **Review findings acted on:** the plan review asked for `make deps` to replace installed collections, for a test of
  the release-notes script on every pull request, for that script to read the file as YAML and check before
  printing, for the Python packages' range reasoning to stay, and for `docs/upgrading.md`. QA asked for one
  paragraph to be re-wrapped. **Rejected:** that the plan's "What Sean asked for" heading might not match other
  plans (it's the heading every plan in this repo uses).

## 2026-12-01: stop the real-image boot test failing at random on its first login

Job `cloud-boot-ssh-burst`, [#230](https://github.com/HoneyBearTech/usas/pull/230).

**Decision:** before the first baseline run, the boot test waits until Ansible itself can log in (up to 12 tries,
10 seconds apart, each failure printed), and that run reuses the connection the wait left open. The test's own SSH
checks share one connection per port. **Why:** "Boot and harden rocky-10" failed in 3 of about 30 runs, each time
on the first Ansible login, about a second after the test's own checks had logged in, and passed on a re-run.

- **Not the firewall:** the 2026-11-20 notes blamed the firewall's SSH limit, but the baseline hadn't set up a
  firewall yet at that point. The waits between the later runs, which are for the firewall, stay.
- **Likely cause, not proven:** the test makes many SSH connections from one address within seconds, and OpenSSH
  9.8 and later briefly refuse an address after failed or unfinished logins (`PerSourcePenalties`). The saved logs
  had no SSH server log to show it, so the test now reads the server's log on every run and prints it when a retry
  was needed.
- **Keep the image's settings:** turning `PerSourcePenalties` off in the VM, as the container tests do, or changing
  the firewall's SSH limit would stop the test checking the real image and baseline. Rejected, as was retrying the
  playbook runs themselves.
- **The log step was proven in CI:** a one-off commit forced the first try to fail, and every OS that got that far
  printed the SSH server's log (sshd on the RHEL family, ssh on Debian and Ubuntu). The commit was then reverted.
  In that run, the three Ubuntu jobs and rocky-10 failed on an Ubuntu package server outage, not on the login.
- **Review findings acted on:** the plan review asked for the log read to run as root without failing the test and
  over the same connection, for the wait to sit right before the first run, for the log step to be shown working,
  and for fewer logins before the first run. QA noticed the start-up check didn't list `ansible`. All done.
- **Not done:** AlmaLinux 10 failed once (2026-11-12) on a package mirror sending a broken file; a retry when dnf
  downloads would cover it, as its own job.

## 2026-11-30: refresh the version catalogs (#170)

Job `catalog-refresh-170`, [#226](https://github.com/HoneyBearTech/usas/pull/226) (k3s catalog) and
[#227](https://github.com/HoneyBearTech/usas/pull/227) (OS images).

**Decision:** take every newer pin the weekly check listed, except Argo CD's chart, which is pinned at 10.17.1, the
version the GitOps repository's Argo CD Application runs, instead of the newest 10.20.2. **Why:** docs/testing.md
already says the two must match, or the GitOps repository's first sync moves Argo CD back down.

- **The tool keeps the chart:** `make k3s-catalog` used to pin the newest chart on every run, so a later refresh
  would have undone the choice. It now keeps the pinned chart unless `CHART=<version>` or `CHART=newest` asks, with
  the same signature check and a download check; a malformed version is refused before anything is downloaded.
  The weekly check still lists the newer chart, so #170 reopens until the GitOps repository moves. Rejected: a
  hand-edited pin (no signature check, undone by the next run).
- **Two pull requests:** as on 2026-11-20, the OS images and the k3s catalog have different tests (image boots,
  the Kubernetes test), so a failure in one doesn't hold up the other. Both are recorded here, on #226, so the
  two don't conflict in these notes.
- **The Kubernetes test moves to the new releases** (install v1.36.6, upgrade to v1.37.2), so CI runs what was
  added; the older pins stay in the catalog and the refused-version message lists all four.
- **Unsigned images:** Debian and CentOS Stream publish no signatures for their cloud images; their checksums come
  over HTTPS and the check is review plus CI's boot tests, as before.
- **Review findings acted on:** the plan review found the plan claimed signed checksums for those images, that
  `make k3s-catalog` would undo a hand-chosen chart, and that the test docs named the old versions. QA found two
  badly wrapped doc paragraphs. All fixed. No findings were declined.

## 2026-11-30: show the SSH keys before they're installed

Job `ssh-key-fingerprints`, [#225](https://github.com/HoneyBearTech/usas/pull/225).

**Decision:** the web UI shows the SSH keys a run will install (on Save, and on the Run page before a run that
writes `authorized_keys`), warns about missing or changed keys, and asks for **These are my keys** before a real
run with a warning. **Why:** the playbook already stops when it finds no keys and when the GitHub user doesn't
exist, but a typo that names another real account replaced your keys on every server (`ssh_keys_exclusive` is on
by default).

- **In the web UI, not the playbook:** the playbook has no memory of earlier runs, and a fingerprint list in the
  inventory would be a new variable for every user. Runs from the command line keep only the playbook's checks.
- **Warn, and ask for a tick only with a warning:** a tick on every run would soon be clicked without reading.
  Check runs never need it. The server checks the tick against a fresh download, bound to the saved settings and
  the web UI's key, so keys or settings that change while the page is open mean a new tick.
- **Remembered per server, fingerprints only:** a run limited to some servers updates only those. No key material
  or comments are kept, and nothing reaches the status API or the logs. The comparison is with what the web UI saw
  when each server's last run started, not with the servers themselves (that would need SSH from the web UI).
- **Blocked when the keys can't be downloaded, or there are none:** the playbook would stop at the same point
  later. Not when some servers set their own key settings: those get the tick and the playbook's own check.
- **Kept as built:** creating VMs asks for the tick but records nothing (its results don't say which VMs got
  keys); a run with a failed server records nothing; the Run page's warnings look at every server, even for a
  limited run (the page doesn't know the limit when it loads).
- **Review findings acted on:** the plan review found that today's preview asked for the wrong address with the
  default keys URL and hid the extra keys, that a reused download could start a run, and that limited runs needed
  per-server memory. The security reviews and the code audit found the download's 10-second limit wasn't one, a
  Save during the run's download could skip the tick, per-server and per-cluster key settings weren't seen,
  failed downloads were asked for on every load, and credentials in the keys URL would be shown and stored. All
  fixed.
- **Accepted as they are:** a keys server that is slow during the TLS handshake is limited per read, not by the
  10-second total; a Save in the moment between the run starting and the playbook reading the inventory isn't
  caught (as in the check-then-apply runs); a timer that fires just as a download finishes reports it as late
  (a retry). The VMs page keeps its check-first flow without the tick.
- **Ask Ansible, not a copy of its rules:** the first version found a server's own key settings by reading
  hosts.yml and the web UI's host_vars files, and missed hand-written layouts (`group_vars` files, a group split
  across hosts.yml, child groups shared by name). The maintainer asked for that to be fixed before approval. Now
  `ansible-inventory --list` and `--list --export` (with `--playbook-dir`, the Vault password file and the runs'
  environment) give each server's merged variables and `all`'s own. A server whose key variable is missing from,
  or differs from, `all`'s has its own settings; a `group_vars/all` value that differs from the Defaults page warns
  for every server. Only variable names leave the check, never values. Rejected: following more of Ansible's rules
  by hand (each review round found another one).
- **Fail safe:** if the check fails, times out (30 s), prints something unreadable, or the inventory folder can't
  be read in full (more than 20,000 entries, a broken link), the Run page warns, a real run needs the tick, "no
  keys" doesn't block, and nothing is remembered. The answer is reused while nothing under the inventory folder,
  the playbooks' vars folders or the Vault password file changes (linked folders followed, each real folder read
  once); a run's start always asks again, and the tick also covers the answer, so a change after the page was
  shown refuses the run.
- **Review findings acted on in that round:** the playbooks' own `group_vars`/`host_vars`, edits inside linked
  folders and links moved between folders, process cleanup after a timeout, unexpected parse errors, a missing
  hosts.yml beside a VMs page run's inventory, the tick not covering the settings answer, an exponential walk of
  repeated linked folders, and a cached answer reused under a fingerprint that couldn't be worked out. All fixed.
- **Accepted in that round:** a VMs page run doesn't note the settings answer when it starts, only when it ends
  (removing a VM's own settings mid-run could let its keys be remembered); files under the inventory folder are
  read without a size limit for the fingerprint. Both need write access to the data folder.

## 2026-11-29: make the Kubernetes integration test stop failing at random

Job `k8s-test-flakes`, [#224](https://github.com/HoneyBearTech/usas/pull/224).

**Decision:** in `tests/kubernetes.sh`, Argo CD's redis comes from Docker Hub and is loaded on the agent `k3s-a1`
before the Argo CD step. In `tests/verify-k3s.yml`, the pod check waits for kube-system's Jobs and Deployments to
finish before its first pod list, and leaves out pods being removed. **Why:** the Kubernetes jobs failed in 9 of the
last 40 runs (11 jobs), all passing on a re-run. 9 of the 11 were the chart's registry, `ecr-public.aws.com`,
refusing redis (`toomanyrequests: Data limit exceeded`) for the runners' shared addresses. The other 2 were k3s
still replacing traefik on its own while the check compared the pods a minute apart.

- **Docker Hub, not a retry:** the runner and the test's nodes share one address, and kubelet's own 10 minutes of
  retries had already lost. Docker Hub serves the same official image, and none of the test's Docker Hub downloads
  failed in those 40 runs.
- **Same image, checked:** the test reads redis's name, tag and pull policy from the pinned chart after checking the
  chart's SHA-256, and stops if the chart stops taking redis from `ecr-public.aws.com/docker/library/` or would
  always download it fresh. It compares the Docker Hub copy's index digest with what the chart's registry serves
  for that tag (one manifest request), stops on a difference, and goes on with a notice if that registry can't be
  reached.
- **Test-only:** real servers install the chart exactly as before. A role setting for an image mirror or a private
  registry would be a new feature; a registry login or image cache on the runner would need a workflow change.
  Neither was needed.
- **Wait for the update, don't excuse traefik:** leaving traefik out of the comparison, as kube-vip is, would hide a
  real traefik restart. The comparison itself is unchanged, so a crash loop or a pod the playbook restarts still
  fails it. Why k3s replaces traefik a second time on a new cluster wasn't looked into.
- **No regex backreferences in `until`:** the first version matched the Deployment fields with `\1` and `\3`.
  In a bare conditional (`until`, `that`, `when`) Jinja decodes escapes in string literals, so they became control
  characters and the wait never passed in CI, though the same expression worked inside `{{ }}`. The waits now
  compare the fields of `kubectl get -o json`.
- **Review findings acted on:** the plan review showed that downloading redis again from the chart's registry
  would hit the same limit (hence Docker Hub), and asked for the `k8s.io` containerd namespace and a check of the
  pull policy at run time. The code audit found that the first rollout wait could pass while a k3s `helm-install`
  Job was still running, and that the fresh pod list wasn't checked for readiness. Both security reviews asked
  that the tag-only Docker Hub pull be checked against a digest. All fixed.
- **Declined:** pinning redis by digest in the test. The chart pins only the tag, and the official image is rebuilt
  under the same tag, so a pinned digest would need updating by hand. The digest comparison covers the concern
  whenever the chart's registry answers.

## 2026-11-29: name every pip-compile input on the command line

Job `pip-compile-sources`, this pull request.

**Decision:** the pip-compile commands for `requirements-ci.txt` and `requirements-webui.txt` name
`requirements.txt` and `requirements-dev.txt` as inputs, next to the `.in` files that include them (`-r`).
**Why:** Renovate's Dependency Dashboard (#222) warned that `requirements-ci.in` and `requirements-webui.in`
reference files "which do not appear to be a requirements file managed by pip-compile". Renovate only knows a
lock file's inputs from the command in its header, so the files they include were invisible to it.

- **Nothing pinned moves:** the lock files were regenerated with the new commands (python:3.12-slim, as the comments in the `.in` files say)
  and only their header lines changed.
- **Renovate's updates don't change:** a local `renovate --platform=local --dry-run=lookup` before and after
  proposes the same packages at the same versions, all as lock-file updates with every range unchanged. It
  could edit a range in `requirements.txt` only for a release outside it; the one capped pin, ansible-core
  `<2.21`, is held there by `allowedVersions` too.
- **Kept:** the `-r` lines in the `.in` files, so `make deps` (`pip install -r requirements-webui.in`) and the
  floors check are unchanged.

## 2026-11-21: fix the wcmatch advisory in the lint tools

Job `wcmatch-advisory`, [#217](https://github.com/HoneyBearTech/usas/pull/217).

**Decision:** GHSA-53pm-wgxf-c6qf (published 2026-11-20) is fixed by hand: a `wcmatch>=11.2` floor in
`requirements-dev.txt`, like the `black` and `pygments` floors, and a lock update of only wcmatch and bracex in
`requirements-ci.txt` (`pip-compile --upgrade-package`). **Why:** the advisory failed the OSV check on every pull
request, and Renovate never edits `requirements-dev.txt`, whose lower bounds are set by hand.

- **bracex 3.2.3, not the newest 3.2.4:** wcmatch 11.2 needs bracex 3.2 or later; 3.2.4 was less than a day old,
  and dependency updates here wait 3 days after a release. 3.2.3 is a week old and has no known advisory.
- **Nothing shipped changes:** wcmatch is a lint dependency; the runtime lock, the image and the managed servers
  don't use it.
- **Seen, not changed:** ansible-lint logs that it can't load `build-installer.yml`, `provision-vms.yml` and
  `baseline.yml` for its syntax check, on `main` as on this branch, and still passes; a separate look if wanted.

## 2026-11-20: move dependency updates from Dependabot to Renovate

Job `renovate-migrate`, [#213](https://github.com/HoneyBearTech/usas/pull/213).

**Decision:** Renovate proposes and, where Dependabot's auto-merge workflow did, merges dependency updates;
Dependabot keeps only its alerts, which Renovate reads.

- **Starting point:** the hand-written configuration prepared in #188 (closed), checked against today's files.
- **Automatic merging stays as it was:** patch and minor updates of Python and npm packages and Actions, and the
  CentOS Stream test-image digests (quay.io deletes a tag's old digest within days). Renovate merges them itself
  (`platformAutomerge`), which works because `main` now requires no approving review; every required check still
  gates the merge. New: a 3-day wait after a release (not for the CentOS digests or security fixes).
- **Python lock files:** Renovate moves only the pins in `requirements-ci.txt` and `requirements-webui.txt`
  (`rangeStrategy: update-lockfile`), passing pip-compile the exact version it checked. Raising the lower bounds
  ("bump") was rejected: pip-compile could then lock a newer, younger or major release than the one checked, and
  the bounds in `requirements.txt` and `requirements-dev.txt` are hand-set security floors
  (`tests/check_floors.py`) that an edit would move without regenerating the lock files. Packages those two files
  bring into the lock files are updated too (they count as indirect, which Renovate otherwise skips).
- **Known limit:** when a lock file is regenerated for an automatic update, other pins its new version needs move
  with it, sometimes to a new major, with no wait of their own. Dependabot's auto-merge had the same property;
  the required checks gate it. Documented in `docs/dependencies.md`.
- **Lock-file maintenance is off** for every manager: Renovate's pip-compile manager turns it on by default, and
  its whole-file refresh would skip the 3-day wait.
- **`requirements-fuzz.txt`** (hash-pinned atheris) is proposed but never merged automatically: rewriting its
  hashes would add wheels the pin leaves out on purpose.
- **Signed commits:** Renovate commits through the GitHub API (`platformCommit`), which signs them, with a
  sign-off line for the DCO check.
- **Left alone:** the workflow files. `dependabot-auto-merge.yml` stays and is idle; removing it, and the
  Dependabot exemption in `dco.yml`, is the maintainer's call.

**Rejected review findings:**
- Hold back security fixes or Actions updates in the release workflow from merging on their own: both merged
  automatically under Dependabot, the maintainer asked for the same behaviour, and the 3-day wait (not for
  security fixes) is stricter than before.
- Turn off automatic merging for `requirements.txt`: no longer applies, since Renovate no longer edits that file.

## 2026-11-20: refresh the OS catalog, including Rocky Linux and the point releases

Job `os-catalog-refresh`.

**Decision.** Keep everything `make catalog` wrote: ten cloud-image pins, not the eight the weekly issue (#170)
listed. Rocky Linux 9 and 10 also had newer builds, and Rocky Linux and AlmaLinux move to point releases 9.9 and
10.3.

**Why.** The catalog tool pins the newest build of each release; both vendors update only their newest point
release, so 9.8 and 10.2 stop getting fixes. Nothing in the roles, playbooks or web UI depends on a point release:
they accept any minor version of a supported major, and image file names come from the catalog. Servers already
installed are not changed. CI's real-image boot test checks each new image with the baseline.

**Not done.** The k3s catalog half of #170 (new k3s patch releases, Helm, Argo CD chart): a separate change with its
own tests, in its own pull request. The plan file still says "eight releases"; it records what was approved, and
this entry records the difference.

**Review findings.** Fixed: the changelog said every image was checked against signed checksums, but Debian and
CentOS Stream publish no signatures (the catalog marks them `signed: false`). Noted, no change: the plan said the
installer ISO is checked "if it changed"; CI checks it on any catalog change.
