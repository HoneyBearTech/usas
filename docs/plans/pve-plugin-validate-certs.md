# Plan: the cluster inventory reads the certificate setting as the playbooks do

## What Sean asked for

"Start the certificate setting fix": the roadmap item "the `usas_pve` inventory plugin reads a text
`pve_validate_certs` (`"false"`) differently from the Proxmox modules".

## What we found

- **Two readings of one setting.** `pve_validate_certs` says whether the Proxmox API's certificate is checked.
  The playbooks hand it to the Proxmox modules and Ansible's `uri` module, which read it with Ansible's own strict
  switch reading: `true`, `yes`, `on`, `1`, `y`, `t` and `false`, `no`, `off`, `0`, `n`, `f`, in any case, with
  spaces around the word ignored, and the numbers 1, 0, 1.0 and 0.0. Anything else stops the task with an error,
  `null` and an empty value included. Not set at all means "check" (the roles' default is `true`).
- **The cluster inventory (`plugins/inventory/usas_pve.py`, `_api_settings`) reads it its own way:** only
  `false`, `no`, `0` and `off` turn the check off; everything else turns it on. So `"f"`, `"n"`, `" false"` (with a
  space) or `0.0` mean "don't check" to the playbooks but "check" to the cluster inventory, which then fails on a
  self-signed certificate the playbooks accept. And a value the playbooks refuse (`"nope"`, `2`) is quietly taken
  as "check" instead of being refused (`null` and an empty value too).
- **The cluster file's own `validate_certs` option is read too loosely.** The cluster inventory has a small
  settings file of its own (`pve.usas_pve.yml`). Its `validate_certs` is declared as a switch, so Ansible converts it
  with its lenient reading, where any word it doesn't know means "off": `validate_certs: nope` there turns the
  certificate check off without a word.
- **The differences don't lower the protection today:** wherever the cluster inventory checks and the playbooks
  don't, the playbooks already send the same token without the check. The fix makes the two agree, and refuses
  values neither should guess about.

## What we'll change

1. **One reading for the certificate setting in the cluster inventory** (`plugins/inventory/usas_pve.py`). The
   setting can come from two places: the cluster file's own `validate_certs`, or `pve_validate_certs` in the main
   inventory (`hosts.yml` and its `group_vars`, after templates and the Vault are filled in, as today). Both are
   read exactly as the modules check them (Ansible's own `check_type_bool`, the strict reading above):
   - In the main inventory: not set at all means "check", as with the roles' default. `null`, an empty value or
     anything else the modules refuse stops the cluster inventory, as it stops the playbooks.
   - In the cluster file: left out, empty or `null` means "not set here", as for its other options, so the main
     inventory's value is used (the same one the playbooks use). Any other value is read strictly; one the modules
     would refuse stops the cluster inventory.
   The message comes before any call to Proxmox, names the setting and the file it came from (the cluster file or
   the main inventory) and lists the words that work. The cluster file's option stops being declared as a switch, so
   Ansible hands over the value as written instead of converting it loosely first; its documentation lists the
   words that work.
   *Checked by:* unit tests (next to the plugin's existing ones in `webui/tests/test_vms.py`, or a new test file
   beside them) over a table of values for both sources: every word and number the modules take, both cases,
   spaces around them, not set (check), templates and the Vault (with values loaded the way Ansible loads them, so
   templates are really filled in), and refused values (`"nope"`, `2`, a list, and `null` and `""` in the main
   inventory), each confirming no call to Proxmox is made on a refusal. Each new test fails on the current code.
2. **Integration test** (`tests/updates.sh`, beside the existing cluster-inventory cases against the mock Proxmox
   API, which uses a self-signed certificate): an inventory with `pve_validate_certs: "n"` lists the cluster's VMs
   (today it fails on the certificate); an inventory file with `validate_certs: nope` stops the run with the new
   message (today it silently turns the check off).
   *Checked by:* `make test-updates` passing, and failing on the current plugin.
3. **Docs:** the plugin's own documentation block, the cluster inventory's row in `docs/interfaces.md` (the
   `validate_certs` setting), `inventory/pve.usas_pve.example.yml` if its comment names the setting, the new tests
   in `docs/testing.md`, and a "Fixed" line in the CHANGELOG's Unreleased section. The roadmap and the other
   notes are updated when the job is recorded.
   *Checked by:* `make lint`, and a read-through against the code.

Every check: `make lint`, `make syntax`, `make webui-test`, `make test-updates`.

## Who's on it

Engineer (the change), QA (tests and each step), Security Officer and a second security review (this is about
certificate checks on the Proxmox API token), code audit, and a plain-English read of the final texts. No
separate research step: the research is above.

## Risks

- An inventory with a certificate setting the playbooks would refuse (`null`, an empty value, an unknown word) now
  also stops the cluster inventory, instead of being taken as "check". The playbooks already stop on such an
  inventory at their first Proxmox call, so only a cluster-inventory-only use of it (listing VMs, an updates run
  without snapshots) stops where it worked before, with a message saying what to write.
- A cluster file whose `validate_certs` is an unknown word now stops with an error instead of silently turning
  the check off. That is the point.
- `"f"`, `"n"` and similar now turn the check off in the cluster inventory too, only where the playbooks already
  run without it for the same inventory.

## Out of scope

- The web UI's own Proxmox calls keep checking the certificate unless `pve_validate_certs` is a real `false`
  (an unquoted `false`; decided in the web UI fix, #255: text set by hand keeps the check on). How the web UI
  describes a `null` value on its Proxmox page ("the module's own default applies") is a small follow-up for the
  roadmap.
- Other switches, and the other open web UI items on the roadmap.
