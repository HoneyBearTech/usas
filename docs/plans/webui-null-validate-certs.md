# Plan: the web UI says the playbooks refuse a blank certificate setting

## What Sean asked for

"Yes" to the next small roadmap item: the web UI's Proxmox page describes a blank (`null`) `pve_validate_certs`
wrongly.

## What we found

- **The page can't tell, but the answer is known.** When `pve_validate_certs` is set by hand to something other
  than true or false, the Proxmox page shows how the playbooks will read it (`webui/usas_web/readings.py`,
  `switch_reading`). For a blank value (`pve_validate_certs:` with nothing after it, or `null`), and for a list or
  a mapping, it says "the web UI can't tell how the playbooks read it". The code's own comment says a blank value
  means "the module's own default applies".
- **That's wrong: the playbooks stop on it.** The Proxmox steps pass the setting to Ansible as their
  `validate_certs` option, which must be true or false. Ansible (ansible-core 2.20, checked) refuses a blank value
  there, because the option's default is `true`, not blank; it refuses a list or a mapping too. The cluster
  inventory already stops on a blank value for the same reason (#256).
- **Nothing else changes with it.** The web UI's own checks act only on a value it reads as certainly on or
  certainly off, and its own calls to Proxmox check the certificate unless the value is `false` itself. A blank
  value stays "not certainly on or off" for them.

## What we'll change

1. **The page says the playbooks refuse it** (`webui/usas_web/readings.py`). For `pve_validate_certs`, any value
   that isn't true/false, text, or a number (a blank value, a list, a mapping) reads as "the playbooks refuse this
   value", as an unknown word already does. The code comment is corrected.
   *Checked by:* the existing reading tests in `webui/tests/test_readings.py`, changed for blank, a list and a
   mapping; and a page test that the Proxmox page's note for a blank value says the playbooks refuse it.
2. **CHANGELOG:** a "Fixed" line under Unreleased.

Every check: `make lint`, `make webui-test`.

## Who's on it

A small change: Engineer, Security Officer and a second security review (this repo's changes always get both), and
a code audit, plus a plain-English read of the final texts. No separate research, test or plan-check steps: the
research is above, and the tests are part of the change.

## Risks

- None for runs: only the note on the page changes. Someone with a blank value already had runs stop; the page now
  says so.

## Out of scope

- How the web UI's own Proxmox calls read the setting (decided in #255: they check unless it's `false` itself).
