# Plan: the web UI never changes a setting you didn't touch

## What Sean asked for

"Start the web UI switches fix": the roadmap item where an on/off setting written by hand as text shows as on and
gets turned on by an unrelated save, and where templates in settings are changed or lost on save. A fix must never
let an unrelated save turn a security setting off.

## What we found

- **Every switch written by hand as text shows as on.** The web UI reads a stored value the way Python does, so
  `"false"`, `"off"` and a template such as `"{{ encrypt_all }}"` all show ticked
  (`webui/usas_web/main.py`, `value_json`). Saving that page, for any other change, then writes the switch as on.
  Reproduced for the switches on the Proxmox, Defaults and Hardening pages: for example `admin_sudo_nopasswd:
  "false"` becomes passwordless sudo, and a deliberate `pve_validate_certs: "false"` becomes certificate checks on.
  The "Authorize the web UI's key" switch on the Defaults page does the same, on any save of any page
  (`webui/usas_web/store.py`, `load`). The Clusters page keeps such values but shows the default instead.
- **Showing switches "as the playbooks read them" can't be the whole fix.** That was tried in the last job and
  undone: the playbooks read the same text differently per setting (the Proxmox modules take `y`, `t`, `f`; the
  `| bool` filter doesn't; some roles refuse anything but `true`/`false`), and a template can't be read at all, so
  a guessed display, saved unchanged, turned disk encryption or certificate checks off.
- **Templates are lost by saves from other pages.** No settings field accepts `{{ }}` text, so a template in a
  Defaults-page field can't be saved on its own page, and a save on any other page (Servers, Clusters, SSH,
  Updates) rewrites it as text that the playbooks no longer fill in (`!unsafe`). For a switch, that can silently
  turn it off: `vm_disk_encryption: "{{ encrypt_all }}"` saved from the Servers page turns encryption off for new
  VMs. A drop-down holding a template or an unknown value silently switches to its first choice. Some values are
  lost or broken on load (a template in the extra SSH keys or the firewall rules), and some pages fail with an
  error when a number setting holds a template.
- **A server's extra network cards written as a list of templates are dropped** by any Servers save, without a
  word. Two other server settings (spread group, extra disks) already have a "kept as written" rule that this can
  reuse (`SERVER_KEPT_VARS` in `store.py`, and the note the Servers page shows).
- **The web UI's own checks read switches the Python way too**: a stored `vm_disk_encryption: "false"` makes the
  Defaults page ask for a disk passphrase, and a stored `vm_secure_boot: "false"` counts as on.

## What we'll change

The rule: **a setting the page shows and you don't change is written back exactly as it was stored**, including
whether it's a template. Only settings you change are checked and rewritten. Templates you type in a form are
still stored as text the playbooks never fill in (`!unsafe`), as today, so nothing typed in the web UI can run on
the server.

1. **Keep how each stored value was written.** Today the web UI forgets, when it reads the inventory, whether a
   value was a template the playbooks fill in or text marked never to be filled in (`!unsafe`), and writes both
   back as `!unsafe`. It will remember which, for values read from the file only: anything else (typed in a form,
   built by the web UI) is still written as `!unsafe`. A hand-written value equal to a default but of another type
   (`0` for a switch whose default is off) is kept, not dropped. (`webui/usas_web/store.py`.) Checked by store tests
   that load and save inventories with both kinds, in every place a value can be (settings, server rows, cluster
   settings), with Ansible reading the saved file, and that a template typed in a form is still stored as
   `!unsafe`.
2. **Don't rewrite settings you didn't change.** When a page is saved, each field is compared with what the page
   showed for the value stored on disk at that moment (on the server, not from anything the browser sends back;
   server and cluster rows matched to their stored row, line endings in lists ignored). If they're the same, the
   stored value is kept as it was; it isn't rewritten. If you changed it, it's checked and written as today. This
   applies to every page that saves settings: Proxmox, Defaults, Hardening, Updates, SSH, Servers and Clusters,
   and to the "Authorize the web UI's key" switch. A stored value the playbooks would refuse is kept as written
   too (the playbooks still refuse it before any VM is created); the Defaults page's disk-layout sizes join this
   rule, and their tests change to match. (`webui/usas_web/main.py`, `clusters.py`.) Checked by tests that store
   text switches (`"false"`, `"off"`, `"f"`, `"y"`, `0`), templates and padded text in every switch and field
   kind, save the page and another page with a different change, and check the stored values didn't change; and
   tests that changing such a setting writes a real value.
3. **Show a value set by hand honestly.** A switch stored as anything but a plain on or off shows as a three-way
   choice instead of a tick box: "As written: `off` (the playbooks read it as off)", "On" and "Off". For a template
   or a value the playbooks refuse it says so ("depends on the template", "the playbooks refuse this value"). The
   first choice keeps the stored value; picking On or Off writes a real on or off. A drop-down holding a template
   or a value it doesn't list gets the same "As written" choice; a text field shows the value as written with a
   note that it's kept until changed. (`webui/usas_web/main.py`, `schema.py`, `webui/frontend/src` Field,
   FieldSet, the pages that pass values, types, styles.) Checked by the web UI tests, the page tests and the
   keyboard and accessibility checks.
4. **Checks that read other settings** (a cross-field check, such as "the admin user must be in the allowed SSH
   users", or the disk-encryption checks) read a value set by hand the way the playbooks would where that's
   certain, and leave a template or unknown value to the playbooks' own checks, instead of refusing the save or
   failing with an error. A number setting holding a template no longer makes a page fail. The checks that decide
   whether disk encryption needs a passphrase, Secure Boot or a newer Ubuntu read the switches that way too.
   Checked by tests for each such check.
5. **Lists and server columns:** a value the page can't show exactly is kept as written, with the note the spread
   group and extra disks already get: a server's extra network cards (a template, or a list with templates), the
   extra SSH keys, the firewall rules and a cluster's disabled components when they hold a template; the checks
   that read the network cards (for example a gateway coming from one) use the kept value. Checked by Servers,
   Clusters and Defaults tests, including ones where other columns change.
6. **Docs:** `docs/web-ui.md` (what's kept as written, the three-way choice, and why), `docs/interfaces.md` (the
   kept values), the CHANGELOG under Unreleased, Fixed.
7. **Notes:** the team's notes (`docs/roadmap.md`, `docs/decisions-log.md`, `docs/pass-map.md`).

All of this is checked with `make lint`, `make syntax`, the web UI's Python and page tests (`make webui-test`,
which also keeps test coverage at 80% or more), the browser tests (`make webui-browser`), and `make smoke`. The
page tests' saved answers (`sections.json`) are regenerated where the answers change.

## Who's on it

Researcher (done), Engineer, QA, Security Officer, a second security review, code audit, a plain-English check of
the final report.

## Risks

- **Security:** keeping a stored template as a template must only ever apply to a value read from the inventory
  file and left unchanged, never to anything typed in the form or built by the web UI; any value whose origin is
  unknown is written as `!unsafe`, as today. The tests check this for every place a value can be.
- **"Unchanged" is decided on the server**, against the file as it is when you save; if the file changed in
  between, the field counts as changed and is checked as today.
- This touches every save path and several pages. The last job needed three review rounds to get a similar
  "kept as written" rule right, so expect careful review and possibly a larger change than usual.

## Out of scope

- The Proxmox inventory plugin reading a text `pve_validate_certs` (it checks certificates for `"false"`, the
  safe side). On the roadmap.
- Changing how the playbooks read switches.
- Anything under `.github/`.
