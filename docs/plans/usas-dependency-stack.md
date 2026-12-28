# Plan: take Renovate's seven waiting updates in one pull request

**What the owner asked for:** "fix the PRs, stacking where possible" - here, Renovate's #274 to #280, which all
fail their checks.

## What we found

- **No update broke anything itself.** Two causes, both outside the updates:
  - **wcmatch advisory, already true of `main`:** `requirements-ci.txt` pins `wcmatch==11.2`, which has
    GHSA-5fhc-4v76-7q52 (medium, a slow-pattern denial of service; fixed in 13.0). `Vulnerability scan (OSV)` fails
    for it on #275-#280, and would on `main` (its last run was 12-19). wcmatch comes in only through ansible-lint, a
    lint tool; nothing on a managed server or in the web UI uses it.
  - **Ansible Galaxy outage:** since about 07:20 UTC today galaxy.ansible.com answers HTTP 503, so every job that
    installs Ansible collections fails (the image build, lint, web UI, VMs page and all integration jobs on
    #277-#280). It was still down at 17:14 UTC. No pull request, this one included, can go green until it recovers.
- **#274** (Renovate's wcmatch 13.0 fix) passes the scan but fails the "floor" check: `requirements-dev.txt` sets
  the *lowest* version allowed of some packages (security floors, set by hand; `tests/check_floors.py` checks them),
  and it still says `wcmatch>=11.2`. Renovate never edits those floors, so #274 can't pass on its own.
- The seven updates:
  - #274 wcmatch 13.0 and #280 annotated-doc 0.0.7 (a small part of the web UI's Python framework): both change
    the exact, hash-pinned package list CI installs (`requirements-ci.txt`); #280 also the web UI's
    (`requirements-webui.txt`).
  - #275 and #276: new fingerprints (digests) of the Debian and Ubuntu base images two test images start from
    (`tests/images/pve-node/Dockerfile`, `tests/images/ubuntu-target/Dockerfile`); same OS versions.
  - #277 and #278: new digests of the Node 24 and Python 3.14 base images the app's image is built from
    (`Dockerfile`); same versions.
  - #279: @types/react 19.3.4 (the type definitions used to check the web UI's code) in `webui/frontend`.
  None changes anything under `.github/workflows`. Tried together locally with the floor fixed: the floors, the
  OSV scan, a hash-checked install, lint, syntax, ansible-lint (same results with wcmatch 13.0 as with 11.2), the
  tool tests, the CI job selection test, the frontend build and tests, and the two test images all pass. The app
  image build couldn't be tried (Galaxy).

## What we'll change

All seven updates and the floor fix go in one pull request, so you review and merge once and the scan stops
blocking everything. Each change is our own signed-off commit (the repository checks every commit for a sign-off).

1. **`requirements-dev.txt`:** `wcmatch>=13.0  # through ansible-lint; 13.0 fixes GHSA-5fhc-4v76-7q52`, replacing
   the 11.2 floor. *Check:* `tests/check_floors.py` on the requirements files passes.
2. **Package lists, regenerated once with both Python updates** (not copied from the two pull requests, which each
   rewrite `requirements-ci.txt`): `requirements-ci.txt` with the documented command in `requirements-ci.in`
   (Python 3.12 image) and `--upgrade-package wcmatch==13.0 --upgrade-package annotated-doc==0.0.7`;
   `requirements-webui.txt` with the command in `requirements-webui.in` and
   `--upgrade-package annotated-doc==0.0.7`. *Check:* only wcmatch, annotated-doc and anything they need move;
   every other pin and hash stays; the result matches #274's and #280's versions.
3. **Base images and the frontend, as Renovate's pull requests have them when the work starts** (Renovate may refresh
   a digest meanwhile): the digests in `Dockerfile` (#277 Node, #278 Python, both the `build` and `runtime` stages),
   in the two test images (#275, #276), and #279's `package.json` and lock file. *Check:* each file matches its pull
   request's head, and each digest points to the same version it replaces.
4. **`CHANGELOG.md`, Unreleased / Security:** one line for wcmatch, like the earlier wcmatch entry. Digest and
   small updates get no entry, as before (#268-#273).
5. **Run the checks that work without Galaxy:** `tests/check_floors.py`; the same osv-scanner image and command as
   CI; a hash-checked install of `requirements-ci.txt` in a clean Python 3.12 container; a wheel-only, hash-checked
   install of `requirements-webui.txt` in the new Python 3.14 image; hadolint on `Dockerfile`; the app's frontend
   stage (`docker build --target frontend .`) and `make app`; `make webui-test`; `make catalog-test`;
   `tests/ci-changes-test.sh` (which CI jobs a change runs); rebuilding the two changed test images; `make lint` and
   `make syntax` (these need the Ansible collections already installed on this machine; if they aren't, CI runs
   them). The app image build, `make smoke` and the integration tests need Galaxy; CI runs them once it is back.
6. **Job notes:** `docs/pass-map.md` (what shipped) and `docs/decisions-log.md` (why the updates were combined and
   the floor raised).

Nothing in `.github/workflows` changes.

## After you approve the finished work

- We wait for Galaxy to recover and every required check to pass. Right before you merge we compare our copy
  with Renovate's pull requests again; if Renovate refreshed one, we take the new digest and you approve again.
  Then you merge, and Renovate closes #274-#280 as done (we check that it did).
- Merging deploys nothing by itself: USAS images are only built and published when a release is tagged
  (`release.yml`).

## Who's on it

Engineer, QA, Security Officer, Auditor, second security review (dependency updates).

## Risks

- **Galaxy:** we can't know when it recovers; until then the pull request stays red, like every other.
- **The full test run.** Because the package lists change, CI runs every integration suite on all 11 systems, not
  just the changed test images, so an unrelated failure on one system holds up all seven. (CentOS Stream image
  pins that expire while we wait are repinned with `tests/repin-centos-stream.sh`.)
- **Dropping an update isn't free.** If one breaks something once CI can run: a base-image or frontend update can
  be left to Renovate with a note; annotated-doc needs the package lists regenerated without it; the wcmatch fix
  and the floor must stay, or the scan fails everywhere again.
- wcmatch 13 is a major version; ansible-lint accepts it and gave the same results locally.
- `main` must be up to date before merging (the branch rules require it), so a merge elsewhere means a refresh.

## Out of scope

- Issue #170 (catalog refresh): its own jobs, after this one, so they start from a `main` that passes the scan.
- Changing `.github/workflows/checks.yml`: not needed. Its job selection already narrows pull requests that only
  change test images; this one changes the package lists too, so it rightly runs everything.
