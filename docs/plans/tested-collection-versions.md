# Plan: tested-collection-versions

## What Sean asked for

"yes, start the tested versions job": the roadmap item "A tested list of collection versions" (Supply chain).

## What we found

- **The Ansible add-on packages (collections) are the one dependency that isn't pinned.** `requirements.yml`
  allows a range for each one (`community.proxmox` 1.6.0 up to 3.0, `community.general` 10.0 up to 13.0,
  `ansible.posix` 2.0 up to 3.0), so every install takes the newest release in the range. `community.general`
  puts out new releases almost every day, so two CI runs, the container image and your own control node can each
  get a different, untested version. Everything else the project installs is already exact
  (`requirements-ci.txt`, `requirements-webui.txt`, the app's lock file, image digests).
- **Pinning `requirements.yml` reaches every install without changing CI.** CI, the release, the weekly image
  tests, the container image (`Dockerfile`) and `make deps` all install from that one file. A pull request that
  changes it already runs the full integration tests (CI only skips them for files the playbooks never read).
  The CI cache added by #236 is keyed on the file's contents, so a new pin installs afresh.
- **CI's last runs on main used `community.proxmox` 2.1.0, `community.general` 12.6.8 and `ansible.posix` 2.2.2**,
  the newest in each range, so those are the tested set. Newer major versions exist (`community.general` 13 and
  14) but have never been tried with these playbooks.
- **Signatures or checksums aren't practical here.** Galaxy publishes no signatures for these collections, and
  `ansible-galaxy` can't check a file fingerprint (checksum) that we write down. Renovate already watches
  `requirements.yml`, but today it only proposes widening a range.

## What we'll change

1. **Exact versions in `requirements.yml`**: `community.proxmox` 2.1.0, `community.general` 12.6.8,
   `ansible.posix` 2.2.2 (what CI tests today; no upgrades in this pull request), each written as a plain
   version number such as `"2.1.0"`. A short comment says why they're exact and how they move (it replaces the
   old note about the lowest usable `community.proxmox`).
   - Checked by: every CI job on this pull request installs and runs with them (the integration tests run
     because `requirements.yml` changed); `make deps` in a fresh folder installs exactly these.
2. **A test that keeps them exact**: a small test (in `tests/tools/`, which `make catalog-test` and CI's lint job
   already run) fails if `requirements.yml` lists no collections, or any collection has a range, a missing
   version, anything other than a plain `1.2.3` version, or appears twice.
   - Checked by: the test passes on the new file, and fails on copies with each of those mistakes.
3. **Renovate proposes each new version as its own pull request** (`renovate.json`): it no longer widens ranges
   but moves the exact version, and its pull request runs the full tests. Collection updates still wait for you
   to merge, as the Docker image updates do now (no automatic merging).
   - Checked by: Renovate's local dry run (`renovate --platform=local --dry-run=lookup`) before and after,
     showing it finds all three collections and proposes exact updates.
4. **The release notes check the pins** (`scripts/tested-versions.sh`): the "Tested with" section says the
   versions are the ones `requirements.yml` pins, and the script fails, before it prints anything, if an
   installed collection's version differs from its pin, so a release can't list versions it didn't test with.
   It reads `requirements.yml` as YAML rather than by pattern-matching lines.
   - Checked by: a new test in `tests/tools/` (so it runs on every pull request, not only at release time) that
     runs the script against stand-in Ansible commands reporting matching and different versions.
5. **Existing setups get the pinned versions** (`Makefile`, `make deps`): `ansible-galaxy` leaves a collection
   that's already installed alone, whatever its version, so someone who already ran `make deps` would keep the
   versions they have. `make deps` will replace any collection whose version differs from its pin (the Engineer
   tests which `ansible-galaxy` option does that without downloading everything again when nothing changed).
   - Checked by: `make deps` in a folder with older and with newer collections installed ends with exactly the
     pinned versions.
6. **Docs**: `docs/dependencies.md` (the dependency table; in the "why ranges" paragraph only the collection
   sentences, since the Python packages in `requirements.txt` keep their ranges; the Renovate table; the monthly
   collection check; what "fixed" means for a vulnerability; and the release gate), `docs/installing.md`,
   `docs/upgrading.md`, `docs/testing.md`, `docs/verifying-releases.md`, `CONTRIBUTING.md` and any other page
   that says the collections pick up new versions on their own, plus the command that replaces collections
   installed by hand outside `make deps`. One CHANGELOG line.
   - Checked by: `make lint`, and a search for leftover "range" wording about the collections.
7. **Record the job** in docs/pass-map.md, docs/decisions-log.md (why exact pins, why no checksums or
   signatures) and docs/roadmap.md (the Supply chain item marked done).

## Who's on it

Researcher (done), Engineer, QA, two security reviews, a code audit, plan review and a plain-English check of what
you'll read.

## Risks

- **People who set up their own control node no longer get collection fixes on their own.** A fix now arrives
  through a Renovate pull request you merge, then a release. That's the point of the change, but a security fix
  in a collection waits for that pull request.
- **Someone who installs collections by hand** (not with `make deps`) keeps whatever versions they already
  have, older or newer. The docs give the command that replaces them.
- **No security alert covers the collections.** The vulnerability scanners in CI and Renovate's alerts don't
  know Galaxy collections (as today), so a collection security fix shows up as a normal Renovate pull request on
  a Monday, or in the monthly check the docs ask of the maintainer.
- **Renovate's collection pull requests don't run the real-VM tests.** The installer and cloud-image boot tests
  only start for changes to their own files (set in workflows we may not change), so a collection update is
  checked by the container tests on its pull request, and on real VMs by the next weekly run.
- **Renovate's behaviour is only checked by a dry run.** If the first Monday after the merge brings no pull
  requests, or too many, it's a `renovate.json` fix.
- **Renovate will soon propose `community.general` 14** (a major version). Like any update, it runs the full
  tests, but read its changelog before merging.

## Out of scope

- Moving to newer collection versions: Renovate's pull requests do that afterwards, one at a time.
- Checking collection downloads against recorded checksums: CI installs them itself, in files we may not change,
  so it wouldn't cover CI. Could be its own roadmap item.
- Any change under `.github/`. The CI cache step (`.github/actions/ansible-collections/action.yml`) still starts
  afresh each week and its comment still talks about ranges; that's harmless, and it's yours to tidy if you
  want.
- Automatic merging of collection updates.
