# Plan: renovate-automerge

## What Sean asked for

"review, fix, and merge PRs 241, 242, 243, 245, 246, 247, and 248. I also would like Renovate PRs for this repo to
not require a review and to auto-merge" - and, asked which updates may merge by themselves: major version updates
still wait for him; everything else merges by itself.

## What we found

- **The seven pull requests are Renovate's base-image digest updates**, each changing only the `@sha256:` pin of one
  official image (Debian 12 and 13, CentOS Stream 9, Rocky Linux 9 and 10, Ubuntu 22.04 and 24.04) in the test
  images (`tests/images/ubuntu-target/Dockerfile`, and for Debian 13 also `tests/images/pve-node/Dockerfile`). The
  maintainer approved all seven, but none can merge as they are: `main` must be up to date before a merge, five are
  behind it and two (#241, #243) conflict with the digest updates merged since.
- **#241's one failed check is not caused by its change.** It failed in the Kubernetes test on Ubuntu 26.04 (an
  upgrade-step assertion), while #241 only moves the Debian 12 image. It runs again when the pull request is
  brought up to date.
- **They wait for a person because `renovate.json` says so,** not because of the branch rule: `main` already needs
  no approving review (since 2026-11-20). Today only patch and minor package and Action updates and the CentOS
  Stream digests merge by themselves; every other image update, the Ansible collection updates, and the CI jobs'
  `python-version` / `node-version` wait for the maintainer.
- **Renovate keeps these pull requests up to date by itself** and, once a pull request may merge by itself, turns on
  GitHub's automatic merge for it. So after the new rules are on `main`, the seven merge on their own, one after
  another, as each is brought up to date and passes every required check.

## What we'll change

1. **`renovate.json`: every update except a major version merges by itself, once every required check passes.**
   - **One broad rule** replaces today's list of sources: any patch, minor or digest update (a digest is the
     `@sha256:` fingerprint that pins an image; "pinning" one adds it to an image named only by its tag), from any
     source Renovate reads, merges by itself. That covers the Python and npm packages, the GitHub Actions, the
     Ansible collections, every Docker image (the web UI image's bases, the test images, the tool images run in
     the workflows) and the CI jobs' `python-version` and `node-version`.
   - **The 3-day wait after a release** applies only where the source says when a version was published: the
     Python and npm packages, the Actions themselves and the Ansible collections. Images and the CI interpreter
     versions get no wait: their sources don't reliably give a date, and Renovate never proposes an update whose
     date it needs but can't find. Security fixes skip the wait, as today.
   - **Still waits for Sean:** major version updates; updates Renovate can't classify as patch, minor or digest;
     and a new `atheris` pin in `requirements-fuzz.txt` (its hashes need rewriting by hand, see
     `docs/dependencies.md`).
   - The rules the broad one replaces are removed (the Docker "never" rule, the CI interpreter rule, the separate
     CentOS Stream rule). The holds stay as they are: Python below 3.15, `ansible-core` below 2.21, Node.js LTS
     only, no `@types/node` majors, the release of each stage of `tests/images/ubuntu-target/Dockerfile` fixed
     (only digests move), the project's own image ignored, and that file's daily schedule.
   - *Check:* Renovate's own configuration validator in strict mode passes. A local Renovate dry run (it opens no
     pull requests and pushes nothing) shows, for one update of each kind, the outcome the rules should give:
     an image digest (the seven open ones), a `Dockerfile` base image, a workflow tool image, a Python, npm and
     Action update, an Ansible collection, a CI `python-version` / `node-version`, a major update (waits) and
     `requirements-fuzz.txt` (waits).
2. **Docs:** `docs/dependencies.md` ("What merges by itself", "What waits for the maintainer", the Ansible
   collections paragraph and its table row), `CONTRIBUTING.md` (pull requests section), `GOVERNANCE.md` (automated
   tools paragraph and table; also drop its mention of `dependabot-auto-merge.yml`, which no longer exists) and a
   `CHANGELOG.md` entry under "Unreleased". The collections paragraph keeps the monthly advisory check and says a
   collection's minor or patch release now merges once the tests pass.
   *Check:* `make lint` (YAML and Python style only), and the reviewers read each edited passage against the new
   `renovate.json` and the dry run's output.
3. **After this pull request merges: see the seven through.** All seven change the same file, so each merge puts
   the others behind `main` again: Renovate brings the next one up to date, its checks run again (about 30 to 45
   minutes), and it merges. That's seven rounds, a few hours in all. If a pull request isn't brought up to date
   within about two hours of the last merge, the team ticks the "rebase/retry" box in its description (that's how
   Renovate is asked to update its own branch). If a check fails for a reason unrelated to the change (like #241's
   Kubernetes failure), the failed jobs are re-run. Nothing is pushed to Renovate's branches by hand: an edit by
   anyone else makes Renovate stop updating that branch.
   *Check:* all seven merged, each with every required check green.
4. **Job notes:** `docs/pass-map.md` (what shipped, with the pull request links), `docs/decisions-log.md` (the
   decision, why, the alternatives and rejected review findings) and `docs/roadmap.md` (a follow-up item for the
   Kubernetes upgrade assertion if it fails again).

## Who's on it

Engineer, QA, Security Officer and a second security review (dependency updates are security-sensitive), Auditor.
No Researcher: the configuration and docs were mapped while writing this plan.

## Risks

- **Fewer human eyes on updates.** An update that passes the tests but behaves differently on a real Proxmox
  server reaches `main` without a person looking. The required checks (lint, every playbook's integration tests on
  each supported OS, the Kubernetes tests, the web UI tests, the image smoke test, CodeQL, secret and
  vulnerability scans, dependency review) still gate every merge, and releases are still tested by hand with
  `docs/release-checklist.md`. Some things the checks don't cover:
  - The release workflow and the real-VM tests (installer ISO, cloud images) don't run on these pull requests, so
    an update that breaks only them is found at the next release check.
  - Images, including the web UI image's Python and Node.js bases and the scanner tools run in CI, merge on the
    day they're published, with no 3-day wait: a bad image that still passes the checks would get in.
  - The CI jobs' Python is on 3.12; a 3.13 or 3.14 proposal counts as a minor update and would merge if every
    check passes (if the pinned tool lists don't install on it, the checks fail and it waits).
  - Ansible collection fixes still arrive only as normal updates (no scanner knows Galaxy), now with the 3-day wait.
- **Renovate's pull requests run CI with the repository's secrets**, as they already do; this change doesn't add
  any.
- **A changed rule could match more than intended** (for example a major update merging). The dry run in step 1
  and the reviews check each kind of update against the rules.
- **Flaky checks slow the seven down.** If a check fails for an unrelated reason during one of the seven rounds,
  that pull request waits until the failed jobs are re-run.
- If GitHub still holds a Renovate pull request for an approval after this, the cause is in the branch rule for
  `main`, which only Sean can change; the team would say exactly which setting.

## Out of scope

- The branch rules, repo settings, workflows and CODEOWNERS (Sean is still asked to review by CODEOWNERS, but the
  review is not required).
- The flaky Kubernetes upgrade assertion seen on #241: added to the roadmap if it shows up again.
