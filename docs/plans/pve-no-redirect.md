# Plan: never send the Proxmox API token on a redirect

## What Sean asked for

"Yes" to the job recommended after the last one: the cluster inventory follows a redirect with the API token still
attached, even to another host.

## What we found

- **The cluster inventory sends the token on.** `plugins/inventory/usas_pve.py` (`_get`) calls Proxmox with
  Python's `urllib`. If the address answers "this has moved, go there instead" (a redirect: HTTP codes 301, 302,
  303, 307 or 308), `urllib` follows it and copies the `Authorization` header, which holds the token, to wherever
  the redirect points: another host, another port, or plain `http`.
- **The playbooks do the same.** Sixteen steps in the `proxmox_vm` and `updates` roles read the Proxmox API with
  `ansible.builtin.uri` and the token in a header (`pve_api_headers`, `updates_pve.headers`). For reads, `uri`
  follows redirects by default (`follow_redirects: safe`), and Ansible's redirect code (ansible-core 2.20,
  `module_utils/urls.py`) keeps the `Authorization` header for any host. Six more `uri` steps write (PUT, POST,
  DELETE); `safe` already refuses to follow those.
- **Not affected:** the Proxmox module the playbooks use (`community.proxmox.proxmox_kvm`, through proxmoxer) and
  the web UI's own calls both use `requests`, which drops the header when a redirect changes the host, the port or
  `https` to `http`.
- **Proxmox itself doesn't redirect its API** on `https://<host>:8006`. A redirect can come from another server
  placed in front of Proxmox (a proxy), a wrong address or port, or someone in the middle when certificate checks
  are off (`pve_validate_certs: false`). Those are the cases this job guards against.

## What we'll change

1. **The cluster inventory refuses a redirect** (`plugins/inventory/usas_pve.py`). It never follows a redirect
   answer from Proxmox. Any redirect, on any call, stops the cluster inventory with a message saying Proxmox
   answered with a redirect, that it isn't followed, and to check `api_host` / `pve_api_host` and the port. The
   message never shows the token or where the redirect pointed (that could be anything, including text an
   attacker chose). Today some later calls quietly carry on after an error (the cluster's name falls back to
   `pve`; a VM's details are skipped); a redirect on those calls stops the run too, so it is never hidden. A
   redirect answer that is malformed (no target, or a target that isn't a web address) is refused the same way.
   *Checked by:* unit tests in `webui/tests/test_pve_inventory.py`. They now catch each request below the
   redirect handling (at the connection, not at `urlopen`), so the existing tests and the new ones go through the
   real redirect handling. For each of 301, 302, 303, 307 and 308, with a target on another host, on plain
   `http`, and with no target, on the first call and on a later call (cluster name, VM details): no second request
   is made, the run stops with the new message, and neither the token nor the target appears in it.
2. **Every playbook step that sends the token refuses a redirect** (`roles/proxmox_vm/tasks/`,
   `roles/updates/tasks/`). Each `ansible.builtin.uri` step with the token header gets `follow_redirects: none`:
   the 16 reads and also the 6 writes, so a later change can't expose them. Then a redirect answer is just a
   failed answer. Checked for each step what that means:
   - every required call fails the step, and the run stops for that server with the HTTP code;
   - the two optional storage-space checks before a snapshot just leave out their warning, as they do today when
     the read fails;
   - none of the steps treats a redirect as success;
   - the two waiting loops (until the VM powers off after the install, and until a Proxmox task finishes) stop at
     the first redirect answer instead of retrying for up to an hour or three minutes.
   *Checked by:* a new offline check in `tests/tools/` (run by `make catalog-test`, like the existing check on
   `known_hosts` writes). It reads every task file under `roles/*/tasks/` and `roles/*/handlers/` (subfolders
   included) and `playbooks/`, and fails if any `uri` step (`ansible.builtin.uri` or `uri`) sends an
   `Authorization` header, directly or through `pve_api_headers` / `updates_pve.headers`, without
   `follow_redirects: none`. It has its own test cases for a step that should fail it. And two cases in
   `tests/updates.sh`. The test copy of the Proxmox API (`tests/mock_pve.py`) gets a switch to answer a chosen
   path with a redirect to a second address, which records any `Authorization` header it receives:
   - the cluster inventory against a redirected `/cluster/resources`: the run stops with the new message;
   - the updates playbook with a snapshot, against a redirected snapshot read (without the cluster inventory): the
     run stops for that server with the HTTP code.
   In both, the second address never sees the token.
3. **Docs:** `docs/interfaces.md` (the cluster inventory, and the Proxmox settings: a redirect is refused),
   `docs/security.md` and `docs/assurance-case.md` (where they describe how the token is sent), `docs/testing.md`
   (the new check, the two cases, and where `test_pve_inventory.py` now catches requests), and the CHANGELOG
   (Security: the token is no longer sent on a redirect; behaviour change: an address that answers with a
   redirect now stops the run instead of being followed).

## Who's on it

Engineer (the change), QA (tests and each step), Security Officer and a second security review (this decides where
the API token is sent), code audit, and a plain-English read of the final texts. Research is done (above).

## Risks

- **An address that worked through a redirect now stops.** Someone whose `pve_api_host` points at a proxy that
  redirects (for example from one name to another) gets an error instead. That's the point: the message tells
  them to set the address the redirect points to. In the CHANGELOG as a behaviour change.
- **Changing how the cluster inventory makes its calls** could break the existing checks on where the token goes;
  the existing tests keep running through the new code path (step 1).
- **Missing a step:** the new offline check covers every `uri` step with the token, now and later.

## Out of scope

- The web UI's calls and the Proxmox module: they already drop the token on a redirect to another host, port or
  `http`. A redirect within the same address keeps it, which sends it nowhere new.
- The web UI's Proxmox page text about a `null` `pve_validate_certs`, still on the roadmap as its own small fix.
