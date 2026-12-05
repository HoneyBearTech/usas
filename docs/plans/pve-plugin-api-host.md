# Plan: the cluster inventory takes a Proxmox address with dots

## What Sean asked for

"Yes" to the roadmap item found in the last job: the cluster inventory refuses an API host name with dots
(`pve.example.com`), because it uses the node-name pattern.

## What we found

- **The cluster inventory checks the Proxmox address with the wrong rule.** Before it sends the API token, the
  cluster inventory (`plugins/inventory/usas_pve.py`, `_api_settings`) checks that the API host is "a host name or
  an IPv4 address". The host name rule it uses (`HOSTNAME_PATTERN` in `plugins/module_utils/usas_vms.py`) is the
  rule for a single Proxmox node or VM name: one word, no dots. So `pve.example.com` is refused with "the API
  host must be a host name or an IPv4 address", and the cluster inventory can't be used at all with a full domain
  name.
- **Everything else takes it.** The playbooks put `pve_api_host` straight into the API address
  (`https://<host>:<port>/api2/json`), and the web UI's Proxmox page accepts names with dots and an IPv6 address
  in square brackets (`API_HOST` in `webui/usas_web/schema.py`). The web UI's own tests use `pve.example.lan`. An
  IPv6 address in brackets (`[fd00::1]`) is refused by the cluster inventory too.
- **The check is there for a reason and stays.** The address goes into the URL the token is sent to, so anything
  that could change where the request goes (a path, a user name before an `@`, a port, spaces, a template the
  cluster inventory can't fill in) must still be refused.
- **No test covers this check today.**

## What we'll change

1. **A rule for the API host of its own** (`plugins/inventory/usas_pve.py`). The cluster inventory accepts, for
   `api_host` in its own file or `pve_api_host` in the main inventory:
   - a host name of one or more parts separated by dots (`pve`, `pve.example.com`), each part 1 to 63 letters,
     digits or hyphens, not starting or ending with a hyphen, 253 characters at most in all, with no dot at the
     start or the end;
   - an IPv4 address (as today); a name whose last part is all digits counts as an attempted IPv4 address, so
     `10.0.0.300` is refused rather than looked up as a name;
   - an IPv6 address in square brackets (`[fd00::1]`), as the web UI's Proxmox page writes it, without a zone
     (`[fe80::1%eth0]` is refused: Python's address reader takes almost any text after the `%`, which would then
     go into the URL).
   Anything else is refused before any call to Proxmox, as today. The node-name rule used for nodes and VM names
   is not changed. The message names the setting and where it came from (`api_host` in the cluster file, by its
   path, or `pve_api_host` in the main inventory) and gives the forms that work, without showing the value.
   *Checked by:* unit tests in `webui/tests/test_pve_inventory.py` (loaded the way Ansible loads them). For accepted
   names, IPv4 and bracketed IPv6 addresses, the request is caught at the point it would leave (Python's
   `urlopen`, not the plugin's own `_get`), so the tests see the real address the token would be sent to
   (`https://pve.example.com:8006/api2/json/...`). Refused values stop before any request: a path
   (`pve.example.com/x`), `user@host`, `host:8006`, spaces, an empty part (`pve..example.com`), a dot or hyphen at
   the start or end of a part (`.pve`, `pve-.example.com`), a part over 63 characters, a name over 253 characters,
   `10.0.0.300`, an IPv6 address without brackets, one with a zone (`[fe80::1%eth0]`), malformed brackets
   (`[999:999]`), and a template the cluster inventory can't fill in (`{{ pve_host }}`). The accepted-name cases fail
   on the current code.
2. **Integration test** (`tests/updates.sh`, beside the existing cluster-inventory cases): a cluster file with an
   API host the rule refuses (`api_host: pve.example.com/x`) stops with the new message before any call. A name with
   dots can't be shown working there: the test copy of the Proxmox API answers only at `127.0.0.1`, and the test
   can't rely on a name lookup on the machine it runs on. The unit tests above cover that, with the real request
   caught just before it leaves; the PR says so, as the repo's contributing guide asks.
   *Checked by:* `make test-updates`.
3. **Docs:** the plugin's own documentation block (`api_host`), the cluster inventory's row in `docs/interfaces.md`,
   the `test_pve_inventory.py` entry in `docs/testing.md` and the test file's own opening description (both say it
   covers only the certificate setting today), and a "Fixed" line in the CHANGELOG's Unreleased section. The roadmap and the other notes are updated when the job is recorded.
   *Checked by:* `make lint`, and a read-through against the code.

Every check: `make lint`, `make syntax`, `make webui-test`, `make test-updates`.

## Who's on it

Engineer (the change), QA (tests and each step), Security Officer and a second security review (the check guards
where the Proxmox API token is sent), code audit, and a plain-English read of the final texts. No separate research
step: the research is above.

## Risks

- The check guards where the API token goes. A rule that is too loose could send the token somewhere unexpected;
  the tests above cover the values that could change the request's destination.
- A few values the web UI's Proxmox page lets through are refused: an empty part (`pve..example.com`), a part over
  63 characters, a hyphen next to a dot (`pve-.example.com`), `10.0.0.300`, and malformed text in brackets
  (`[999:999]`). Such a name can't be reached anyway, and the message says what
  to write.

## Out of scope

- Whether the playbooks' Proxmox modules work with an IPv6 API address: the cluster inventory only stops refusing
  the form the web UI writes.
- The web UI's Proxmox page text about a `null` `pve_validate_certs` (the other item found in the last job), which
  stays on the roadmap as its own small fix.
