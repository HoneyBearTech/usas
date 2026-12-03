# Plan: ci-image-tests

## What Sean asked for

Renovate's pull requests for the test images run every CI check "when they aren't touching everything in the repo".
Asked whether CI could run only the matching system's tests for such an update: "let's go with the smarter step".

## What we found

- **CI already skips the long integration suites** (playbooks, updates, baseline, Kubernetes) for changes they never
  read: the `changes` job in `.github/workflows/checks.yml` lists those files, and the required "Integration tests"
  check passes with the suites skipped.
- **Every test-image update runs all of them anyway**, about 30 jobs, because it changes
  `tests/images/ubuntu-target/Dockerfile` (and, for Debian 13, `tests/images/pve-node/Dockerfile`). Most such
  updates change one `FROM` line: one system's base image (for example `debian-12`).
- **What reads which image:**
  - `tests/run.sh` (the playbooks job) builds the default system, `ubuntu-26.04`, and the mock Proxmox node
    (`tests/images/pve-node`).
  - `tests/updates.sh`, `tests/baseline.sh` and `tests/kubernetes.sh` (the updates, baseline and Kubernetes jobs)
    build one system each, from the job's list. The Kubernetes test also builds a git server from `ubuntu-26.04`.
  - The web UI and VM jobs use `ubuntu-26.04` and run on every pull request anyway.
- **The required checks don't change:** only the "Integration tests" summary check is required, not the jobs under
  it, so no branch rule needs to change.

## What we'll change

1. **The `changes` job works out which systems a pull request changes** (`.github/workflows/checks.yml`, with the
   logic in a small script, `tests/ci-changes.sh`, so it can be tested on its own). It narrows the run only when a
   pull request just swaps existing base images for newer ones, that is, when all of these are true:
   - every changed file is either one the suites never read (today's list) or one of the two test-image files;
   - in `tests/images/ubuntu-target/Dockerfile`, every changed line is the `FROM <image> AS <system>` line of one of
     the eleven systems, and the same systems appear on the removed and the added lines (no system added, removed
     or renamed);
   - in `tests/images/pve-node/Dockerfile`, every changed line is a `FROM` line;
   - each image file in the list has at least one such changed line (a change with no changed lines, such as a file
     mode change, runs everything).

   Then:
   - a changed system other than `ubuntu-26.04` runs only that system's updates, baseline and (where it has one)
     Kubernetes job;
   - a changed `ubuntu-26.04` runs everything, as today. Many tests use it (the playbooks job, its own updates job,
     the Kubernetes test's git server), so we keep the simple, safe answer;
   - a changed mock Proxmox node runs the playbooks job (all three parts) and its task-coverage job.

   Anything else (any other line in those files, any other file, a push to `main`, a manual run) runs everything, as
   today.
   **Check:** a test script, `tests/ci-changes-test.sh`, gives the script made-up file changes and checks its answer:
   - one system's `FROM` line (for example Debian 12);
   - Debian 13 in both image files;
   - the mock Proxmox node alone;
   - `ubuntu-26.04`;
   - a non-`FROM` line in the image;
   - a `FROM` line that isn't a system's (`target`, `git-server`);
   - different systems on the removed and added lines;
   - an image file listed with no changed lines;
   - an image change plus another file;
   - docs only;
   - a push to `main` and a manual run.

   At least one case runs against a real throwaway git repository, so the script's own `git diff` is tested too.
   The lint job runs the test script. `shellcheck` checks both new scripts, and `actionlint` (already in the lint
   job) checks the workflow.
2. **The test jobs take their instructions from the `changes` job.**
   - The `changes` job gives:
     - one yes/no answer for each suite (playbooks, updates, baseline, Kubernetes);
     - the list of systems for each of the updates, baseline and Kubernetes jobs, instead of each job's fixed list.
       The full lists move into the script, unchanged.
   - A suite whose answer is "no" is skipped. So a job never starts with an empty list, which GitHub would reject.
   - The playbooks task-coverage job follows the playbooks job.
   - The "Integration tests" summary check stays strict. Each suite must have passed, or have been skipped because
     the `changes` job said it wasn't needed. A suite skipped by mistake fails the check.

   **Check:** on this pull request's own CI everything runs (it changes the workflow). After it merges, the next
   Renovate test-image update shows only its own system's jobs, and the summary check passes.
3. **Docs and comments:** `docs/testing.md` (the paragraph on what pull requests skip, and the lint row for the new
   test), the comments in `checks.yml` on the `changes` and summary jobs, and a CHANGELOG line.
   **Check:** read against the script.
4. **Job notes:** `docs/pass-map.md` (a row for this job), `docs/decisions-log.md` (the decision, why, the
   findings we declined) and `docs/roadmap.md` (marked done).

## Who's on it

Engineer, QA, Security Officer, Auditor, second security review, plan review and a plain-English read. No
Researcher: the CEO did the reading above.

## Risks

- **Fewer tests on an image update.** A new Debian 12 base image is tested only on Debian 12, which is the only
  system it can affect. Every merge to `main` still runs the full set, so anything missed shows on `main` straight
  away.
- **A mistake in the script could skip tests it should run.** It runs everything whenever it isn't sure (any line
  or file it doesn't recognise), and the test script covers the cases above.
- **A pull request could edit the script to skip its own tests.** That is already true of the workflow today, and
  `main` still runs everything. Renovate's pull requests can't change it.
- **The image updates still open** (#241, #242, #243, #245, #247, #248): any of them brought up to date with `main`
  after this merges already gets the shorter run.
- **The lists must stay in step.** Adding or removing a supported system, or a new test that builds a test image,
  means updating `tests/ci-changes.sh` too. Its header and `docs/testing.md` will say so. If it's missed, a new
  system's image update runs everything rather than too little.

## Out of scope

- The other workflows, including the installer ISO workflow, which still runs on every mock Proxmox node change.
- Branch rules and the list of required checks (unchanged).
- Narrowing the run for any other kind of change.
