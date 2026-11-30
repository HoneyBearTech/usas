# Show the SSH keys before they're installed (November 2026)

**Asked for:** "yes, start the SSH key fingerprints job", the roadmap item under the web UI: show each SSH key's type,
`SHA256:` fingerprint and comment when the GitHub user or keys URL is saved, and again on the Run page before a run
that writes `authorized_keys`, with a warning when the account has no keys or its keys changed since the last run.

## What we found

- The keys are shown today only when you click **Preview the keys** on the Defaults page
  (`webui/usas_web/main.py`, `remote.preview_keys`). Nothing is shown on Save or on the Run page, and the web UI
  doesn't remember which keys were installed last time.
- The playbook already stops when it finds no keys at all (`roles/common/tasks/ssh_keys.yml`), and a user name that
  doesn't exist on GitHub fails the download. The gap is a typo that names **another real account**: its keys then
  replace yours on every server, because `ssh_keys_exclusive` is on by default.
- On the Run page, three choices write `authorized_keys` on existing servers: "Re-sync the admin user's SSH keys
  only" (`keys`), "Apply the baseline to the servers" (`baseline`) and "All three, in order" (`site`). "Create and
  install the VMs that don't exist yet" (`provision`) puts the same keys on new VMs only. The VMs page's baseline runs write them too, after a check run that already lists the keys it
  would remove.
- The key download has no limit on how often it runs, follows redirects to any address, and turns GitHub's
  rate-limit answer into an unclear error ("Couldn't fetch the keys: HTTPError.").

## What we'll change

1. **One shared key download that matches the playbook** (`webui/usas_web/remote.py`, `main.py`).
   - The keys shown are exactly the ones the playbook would install: GitHub's keys, the extra keys
     (`admin_extra_ssh_keys`) and the web UI's own key when it is allowed onto the servers, each once (by its type
     and key material, as `roles/common/tasks/ssh_keys.yml` does).
   - Today's **Preview the keys** is fixed to match: it reads the keys URL's default when the inventory leaves it
     out (today it would ask for the address "None"), shows the extra keys when GitHub has none, and works with no
     GitHub user when the extra keys are enough, as the playbook does.
   - A keys URL that starts with `http://` (a mirror on your own network) still works. Redirects are followed only
     to `https://` addresses, at most 3. The 256 KiB size limit and the 10-second timeout stay.
   - GitHub's "too many requests" answers (403, 429) and connection failures get plain messages.
   - A good result may be reused for 60 seconds, only to show the keys (saving, then opening the Run page). A
     failed download is never reused, and **Preview the keys** and the start of a run always download again.
   - Checked by new server tests (`webui/tests/test_remote.py`, `test_app.py`) with a stand-in server: the default
     URL, no GitHub user, extra keys only, duplicates, a redirect to `http://`, too many redirects, 403, 429, a
     timeout, and the reuse rules.
2. **The keys on Save** (`POST /api/defaults`, the Defaults page in `webui/frontend/src/pages/Sections.tsx`).
   - When a Save changes the GitHub user, the keys URL or the extra keys, the reply carries the keys, and the page
     shows them without a click, in a table titled by where they come from (GitHub's account, the keys URL, the
     extra keys). The button stays, to look again.
   - A failed download never fails the Save. The page says why the keys couldn't be shown.
   - Checked by server tests and app tests (`test/pages.test.tsx`).
3. **The keys on the Run page** (`GET /api/run`, `POST /api/run`, `webui/frontend/src/pages/Runs.tsx`).
   - When the chosen run puts keys on servers ("Re-sync the admin user's SSH keys only", "Apply the baseline to the
     servers", "All three, in order", or "Create and install the VMs that don't exist yet" for new VMs), the page
     shows the keys it would install, each with its type, fingerprint and comment, in a region screen readers
     announce.
   - A warning appears when:
     - the GitHub account has no keys (only the extra keys, or the web UI's own key, would be left);
     - the keys are different from the ones the servers got at their last run from the web UI, listing the
       fingerprints added and removed, and how many servers that is;
     - some servers have never had keys from the web UI (the first time, every server), asking you to check them.
   - With a warning, a real run needs a tick in **These are my keys** before it starts. The server checks this
     too: it downloads the keys again and refuses the run if they aren't the ones you ticked for. The page then
     shows the new keys and asks again. Check runs (nothing changed on the servers) never need the tick.
   - **If the keys can't be downloaded** while a GitHub user is set, a real key-writing run can't start: the
     playbook would stop at the same download. The page says why and offers to try again. Check runs and the
     other runs still start.
   - Checked by server tests for each warning, the refusal and the download failure, app tests, the keyboard and
     screen-reader checks (axe-core, Playwright), and the image smoke test (`tests/webui_smoke.py`), which already
     has a stand-in keys server.
4. **Remembering each server's keys** (`main.py`'s `run_ended`, the run-start code, a new private file on the
   data volume, for example `keys/servers.json`, owner-only like `updates/state.json`, with its path in
   `webui/usas_web/config.py`).
   - For each server, it holds the fingerprints it got at its last successful run, with the account, the keys URL
     and the time: no key material and no comments.
   - The keys a run will install are noted when it starts (the download the server just checked), and kept until
     the run ends. After a successful real run, each server the run reached without a failure gets them, from the
     run's per-server results. A server a run skipped (with a limit) keeps what it had. Check runs and failed
     servers change nothing.
   - VMs page runs count when they install keys (the full baseline, or with the `common` or `ssh_keys` part; not
     "SSH hardening and Fail2Ban"). They download the keys when they start; if that fails, the run goes ahead as
     today, and nothing is remembered for it.
   - Checked by server tests: a full run, a limited run, a VMs page run, a check run, a failed run, a failed server.
5. **Nothing new leaves the signed-in pages.** The status API (`/api/status`), the audit log and the web UI's own
   log get no keys, fingerprints or comments. The audit log may note that the keys were confirmed. A run's own
   log shows what the playbook prints, as today. Checked by a test that the status API's answer is unchanged.
6. **Existing tests that start real runs** tick **These are my keys** where needed, and no test downloads from
   the internet: the server tests' defaults (`webui/tests/conftest.py`), `test_app.py` and `test_status.py`, the
   app's fixtures and types (`webui/frontend/src/types.ts`, `test/fixtures.ts`), the browser test
   (`e2e/flow.spec.ts`), the image smoke test, and the VMs page test (`tests/webui_vms.py`).
7. **Docs:** `docs/web-ui.md` (the Defaults and Run pages, the API table, and "What is stored where" for the new
   file), `docs/security.md` (what the web UI downloads and keeps), `docs/testing.md` (the new tests), and an
   "Unreleased" entry in `CHANGELOG.md`.

All tests run with the repo's commands: `make lint`, `make webui-test` (both 80% coverage floors), `make
webui-browser`, `make webui-vms` and `make smoke`. No change to the roles, the playbooks, the inventory's
variables or the workflows.

## Who's on it

Researcher, Engineer, QA, Security Officer, a second security review, a code audit, and a plain-English read of
the final description.

## Risks

- The web UI and the playbook each download the keys. If the GitHub account changes its keys in between, the run
  installs the newer ones. The server's second download just before the run starts keeps that window short.
- "Different from the last run" compares with what the web UI saw when each server's last run started, not with
  what is on the servers now (reading the servers would need SSH from the web UI). A change made by hand on a
  server, or a run from the command line, isn't seen.
- Real key-writing runs can't start while GitHub can't be reached. That's no change in practice: the playbook
  stops at the same download today, only later.
- Runs started from the command line, outside the web UI, get none of this; the playbook's own "no keys" stop
  still applies there.
- One more download from GitHub each time the Run page shows a key-writing run; the 60-second reuse keeps it small.

## Out of scope

- Any change to the playbooks or roles (for example a fingerprint list in the inventory that the playbook checks):
  a separate roadmap item if wanted.
- Showing the keys on the VMs page (its check run already lists the keys a run would remove), though its runs do
  update the remembered keys.
- The tick on the VMs page: its runs already go through a check run first.
- Blocking downloads from addresses on your own network: a keys URL on a local mirror is supported on purpose.
