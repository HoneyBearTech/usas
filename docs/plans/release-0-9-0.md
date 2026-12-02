# Plan: release-0-9-0

## What Sean asked for

"yes": get v0.9.0 ready, the first release since v0.8.1 (2026-11-02), with the 49 changes merged since.

## What we found

- **0.9.0 is the right number.** The changes since 0.8.1 add features (the SSH keys shown before they're installed,
  with a **These are my keys** tick on real runs) as well as fixes, and nothing needs an upgrade step, so it's a
  new minor version rather than a patch.
- **The release is made by pushing a signed tag.** GitHub then checks, builds, scans, signs and publishes the
  image and the release files itself, and takes the release notes from the CHANGELOG section headed exactly
  `## [0.9.0]`. A missing or misspelled heading fails the release after the image is already published.
- **Preparing it is small:** the CHANGELOG's "Unreleased" section becomes 0.9.0, and the docs' version examples
  move from 0.8.1 to 0.9.0, as the 0.8.1 preparation (#157) did. No security alert or dependency finding is open
  that would hold the release.
- **A few things need fixing on the way.** The repository's rename to `HoneyBearTech/usas` (#218) isn't in the
  CHANGELOG; one OS catalog entry wrongly says Debian's and CentOS Stream's checksums are signed; and the commands
  that check a release's origin (`docs/verifying-releases.md`) still name the old repository, which is right only
  for releases up to 0.8.1, so they'd fail for 0.9.0. The install guide also says `cd ubuntu-server-auto-setup`
  after cloning `usas`.
- **Two release steps aren't ours:** the run on real Proxmox VE (`docs/release-checklist.md`), which needs your
  servers, and creating and pushing the signed tag. The checklist doesn't yet cover what's new in 0.9.0, and no doc
  gives the tag command itself.

## What we'll change

1. **CHANGELOG.md**: the "Unreleased" section's entries move under `## [0.9.0] - 2026-12-02`, with an empty
   "Unreleased" section above it, and the links at the bottom point at v0.9.0. Two fixes to the entries: the
   three separate "OS catalog" entries become one, listing the images 0.9.0 actually pins (checked against the
   catalog file) and saying correctly which vendors sign their checksums; and a new entry says the repository is
   now `HoneyBearTech/usas`, with the old address still forwarding. Routine dependency updates stay unlisted, as in
   earlier releases.
   - Checked by: running the exact command GitHub's Release run uses to pick out the 0.9.0 section, to see it
     prints the notes without an error; the earlier versions' sections are unchanged.
2. **Version examples in the docs** move from 0.8.1 to 0.9.0: `docs/verifying-releases.md`, `docs/installing.md`,
   `docs/interfaces.md`, `docs/dockerhub.md` and `docs/release-checklist.md`. In `docs/verifying-releases.md`
   the origin checks name `HoneyBearTech/usas`, and the note about older releases says to use the old name for
   0.8.1 and earlier. `docs/installing.md` gets the right folder name after cloning.
   - Checked by: a search for 0.8.1 finds only history (the CHANGELOG's 0.8.1 section and links, the note about
     older releases, and plan files); `tests/check_dockerhub.py` passes; the origin checks are compared with the
     ones the release checklist already uses for the image.
3. **The release checklist covers 0.9.0's new parts** (`docs/release-checklist.md`), a few check boxes in the
   sections that already exist:
   - Web UI, Defaults page: **Preview the keys** and saving show each key's type and fingerprint, including with
     a Keys URL that contains `{{ github_user }}`.
   - Web UI, Run page: the first real run that installs keys warns and needs the **These are my keys** tick;
     after a key changes on GitHub, the warning lists the added and removed fingerprints; an unchanged real run
     and a check run need no tick.
   - The k3s test cluster's drain-aware updates (in the existing "A k3s upgrade and drain-aware updates" steps,
     before that cluster is removed): the server holding the cluster's address hands it over before it reboots,
     and the API keeps answering.
   - A short "Tagging" step before "The published image": the commands that sign and push the tag, on the exact
     commit the checklist ran on.
   - Checked by: the new steps match what the web UI and playbooks really do (the code, docs/web-ui.md,
     docs/updates.md), and the tag commands match how tags are verified (`docs/verifying-releases.md`).
4. **The usual checks**: `make lint`, `make syntax`, `make catalog-test` and `make webui-test`, and every check on
   GitHub for this pull request.
5. **Record the job** in docs/pass-map.md, docs/decisions-log.md and docs/roadmap.md ("releases up to v0.9.0").

## After you merge it

1. Run the release checklist on your Proxmox servers against the merged commit, and paste its "Recording the
   result" block into this pull request.
2. Create and push the signed tag (the new "Tagging" step), and wait for GitHub's Release run to finish.
3. Check the published image and files (the checklist's last sections).

If the Proxmox run finds a problem, it's fixed in its own pull request first, and the date in the CHANGELOG
heading moves to the day you tag.

## Who's on it

Researcher (done), Engineer, QA, two security reviews, a code audit, plan review and a plain-English check of what
you'll read.

## Risks

- **The date in the heading is a guess** (today). If you tag on another day, it should be corrected first.
- **Between the merge and the tag**, main's CHANGELOG already shows a dated 0.9.0 and its link leads nowhere
  until the tag exists. If the Proxmox run needs a fix, that fix's CHANGELOG entry goes under 0.9.0.
- **The release can still fail at GitHub's end:** an expired Docker Hub token, or a newly found serious, fixable
  flaw in the image's base (the image scan stops the release). Both show up in the Release run; the checklist's
  image build lets you scan before tagging.
- **Main moving before the tag:** tag the commit the checklist ran on, not whatever main is by then.

## Out of scope

- Creating or pushing the tag, publishing, and the Proxmox run (yours).
- Merging Renovate's waiting updates (#228, #229 and the dashboard's queue): nothing in the release policy needs
  them first.
- Anything under `.github/`.
