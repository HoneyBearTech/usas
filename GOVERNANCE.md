# Governance

ubuntu-server-auto-setup is a personal open-source project with a single maintainer. This document says how
decisions are made, who does what, and how the project carries on if the maintainer can't.

## Decision model

The project follows a "benevolent dictator" model: the maintainer makes the final call on every decision,
including what is in scope, which pull requests are merged, and when a release is made.

Decisions happen in the open wherever possible:

- **Bugs, features and questions** are discussed in [GitHub Issues](https://github.com/HoneyBearTech/usas/issues).
  Anyone can open one or comment.
- **Changes** land only through pull requests to `main`, which is protected: every pull request must pass
  the required CI checks, and it is squash-merged. The pull request description records what changed and
  why.
- **Direction** is published in the [roadmap](docs/roadmap.md), including what the project does not
  intend to do. Larger design choices are explained in the pull requests that make them.
- **Security reports** are handled privately, as described in [SECURITY.md](SECURITY.md), until a fix is
  released.

If you disagree with a decision, say so in the issue or pull request. The maintainer will explain the
reasoning, and may change course. Because the code is MIT-licensed, you can always fork it.

## Roles and responsibilities

| Role | Who | Responsibilities |
| --- | --- | --- |
| Maintainer | Sean Stoube ([@HoneyBearTech](https://github.com/HoneyBearTech)) | Triage issues; review and merge pull requests; keep CI, dependencies and documentation current; test changes against real Proxmox VE and Ubuntu versions; respond to vulnerability reports as described in [SECURITY.md](SECURITY.md); cut and sign releases; enforce the [Code of Conduct](CODE_OF_CONDUCT.md); keep this document and the continuity arrangements below up to date. |
| Contributor | Anyone who opens an issue or pull request | Follow [CONTRIBUTING.md](CONTRIBUTING.md) (coding standards, testing, sign-off) and the [Code of Conduct](CODE_OF_CONDUCT.md); report vulnerabilities privately. |
| Security reporter | Anyone who reports a vulnerability | Report privately and allow time for a fix before disclosing, as described in [SECURITY.md](SECURITY.md). |

Automated tools also take part: Renovate proposes updates to the pins in the Python lock files, the npm
packages, the Ansible collections, the GitHub Actions and the base images (the hand-set floors in
`requirements.txt` and `requirements-dev.txt` are never edited by it). Its patch, minor and digest updates merge by
themselves once every required check passes, except a digest update of a GitHub Action or of a tool image run in the
workflows: those are pinned to an exact release tag, so it means the tag was moved to other content, and it waits
for the maintainer. Patch and minor updates of the Python and npm packages, the GitHub Actions and the Ansible
collections first wait 3 days after the release (security fixes skip the wait); container images and the CI
interpreter versions have no wait. An automatic update may bring along other pins its new version requires,
sometimes a new major. The release workflow doesn't run on these pull requests, and the real-VM tests only when one
touches what they cover (and weekly). Major updates, those digest updates, anything Renovate can't classify and a
new `atheris` pin wait for the maintainer. CI, CodeQL, secret scanning and OpenSSF Scorecard check every change.

## Access to sensitive resources

Who can change the code, releases and project settings, as of the date of this file's last change:

| Resource | Who has access | Through |
| --- | --- | --- |
| Repository administration (settings, rulesets, secrets, merging) | the maintainer (@HoneyBearTech) | GitHub account owner |
| Publishing releases | the release workflow, on a version tag pushed by the maintainer | GitHub Actions, short-lived `GITHUB_TOKEN` and Sigstore identity |
| The container image on Docker Hub (`honeybeartech/ubuntu-server-auto-setup`) and its GHCR mirror | the maintainer (Docker Hub account `honeybeartech`, GitHub account); the release workflow pushes | a Docker Hub access token (Read, Write, Delete: Docker Hub requires Delete scope to update the repository's description) in the `release` environment; `GITHUB_TOKEN` for GHCR |
| Signing version tags | the maintainer | personal SSH key |
| The [OpenSSF Best Practices entry](https://www.bestpractices.dev/projects/15740) | the maintainer | GitHub sign-in |
| Security advisories and private vulnerability reports | the maintainer | GitHub |
| Automated changes | Renovate (pull requests only, configured in `renovate.json`; its pull requests are branches of this repository, so their checks run with its secrets). The updates described above merge by themselves only after every required check passes; the maintainer reviews and merges the rest. Dependabot only raises alerts | GitHub |

There are no other collaborators. Workflows use the per-job `GITHUB_TOKEN`, read-only unless a job asks
for more. The only stored secrets are the Docker Hub user name and access token, held in the `release`
environment: only workflow runs for a `v*` tag can deploy to it, and only the release workflow's image job
uses it, so no pull request, branch or other workflow can read them. There are no repository-wide secrets.

## Granting elevated access

Nobody gets write, maintain or admin access to the repository, or any of the resources above, without
this review:

1. The person has a public track record with the project: several merged pull requests of good quality
   over at least three months, and participation in reviews or issues.
2. Their identity is established: a GitHub account with history, two-factor authentication on, and a way
   for the maintainer to confirm who they are (for example a known employer, a long-standing open-source
   profile, or meeting in person).
3. The maintainer decides, records the decision and the role in a pull request that updates the tables in
   this file, and grants the least access that role needs.
4. Access is removed when someone steps back or is inactive for a year, also by a pull request here.

## The project's own secrets

The credentials the project (not your deployment) holds, and how they're handled:

- **What exists**: the maintainer's GitHub account and its recovery codes, the SSH key that signs tags,
  the Docker Hub account `honeybeartech` and its two-factor recovery codes, and one Docker Hub access token
  (Read, Write, Delete; Docker Hub needs Delete scope to update the repository description) that the release workflow uses. Releases and images are signed
  keylessly (Sigstore), so there is no long-lived signing key.
- **Storage**: in the maintainer's password manager, never in the repository, CI configuration, issues or
  logs. The Docker Hub token is also stored as a secret of the `release` environment, which only `v*` tags
  can deploy to. GitHub secret scanning with push protection blocks committed secrets, gitleaks scans every change
  and the whole history in CI, and `.gitignore` excludes real inventories, Vault files, vault password
  files, keys and `.env` files.
- **Access**: the maintainer only, plus the successor through the lockbox described under Continuity.
- **Rotation**: recovery codes are regenerated after use and at least yearly, and the lockbox updated;
  the tag-signing key is replaced (and `.github/allowed_signers` updated) if it may have been exposed;
  the Docker Hub token is rotated at least yearly and after any doubt (create a new one, update the
  `release` environment, revoke the old one).
  Any secret that might have leaked is revoked and replaced at once, and the incident handled as in
  [SECURITY.md](SECURITY.md).
- Any further secret CI needs goes into a GitHub environment restricted to the refs that need it (and with
  required reviewers where a run could be triggered without the maintainer), available only to the job
  that uses it, with this section updated.

Your own secrets (the Vault password, the Proxmox API token, the admin password) never leave your
control node and your Proxmox nodes; the project has no access to them.

## Continuity

The project must be able to carry on, with issues opened and closed, changes accepted and releases made,
within a week of it being confirmed that the maintainer can no longer support it. To make that possible:

- **A lockbox**: the credentials needed to run the project are kept in a password-manager vault that a
  trusted person the maintainer has chosen can open through the password manager's **emergency access**,
  after a waiting period of a few days (short enough to act within the week). It holds the login and
  two-factor recovery codes of the GitHub account that owns the repository, access to that account's
  email address (GitHub asks it to confirm sign-ins from new devices), the SSH key that signs release
  tags, and the login and two-factor recovery codes of the Docker Hub account `honeybeartech` that
  publishes the image. Release files are signed keylessly by GitHub Actions, so whoever controls the repository can keep
  publishing verifiable releases.
- **A succession note**, kept with the maintainer's personal papers and referenced from the lockbox, gives
  that person the right to continue the project or to hand it to a new maintainer.
- Everything else needed to keep working on the project is in this repository: the code, the CI
  configuration, the release process and the documentation.

Names and credentials are deliberately not published here. If the maintainer becomes unable to continue,
the successor will announce it in a pinned issue and update this file.

This is still a one-person project, so its "bus factor" is 1: these arrangements keep the project from
being stranded, but they don't replace a second active maintainer. People who contribute regularly may be
invited to become maintainers; this document will be updated when that happens.
