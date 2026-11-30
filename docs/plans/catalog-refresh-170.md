# Plan: catalog-refresh-170

## What Sean asked for

"yes, start the #170 job": refresh what issue #170 ("OS catalog: refresh needed") lists, in both catalogs.

## What we found

- **OS catalog** (`roles/os_catalog/vars/catalog.yml`): `make catalog-check` lists newer cloud images for Debian 13
  (in the issue) and for CentOS Stream 9 and 10 (newer than the issue). `make catalog` pins all three and changes
  nothing else. Debian and CentOS Stream publish no signatures for these images (the catalog marks them
  `signed: false`), so their checksums come over HTTPS only; review of the diff and CI's boot tests are the check.
- **k3s catalog** (`roles/k3s/vars/catalog.yml`): `make k3s-catalog` adds k3s v1.36.6 and v1.37.2 (patch releases of
  the two lines already pinned; v1.36.5 and v1.37.1 stay), kube-vip v1.3.2, Helm v4.3.2, and Argo CD's chart 10.20.2
  (Argo CD 3.6.3; today 10.11.6, Argo CD 3.5.6). No release notes list a change to the flags or values the role
  sets; the chart's redis image is unchanged, so the Kubernetes test's redis workaround still applies.
- **The chart:** docs/testing.md says to keep the chart at the version the GitOps repository's Argo CD Application
  pins, or its first sync moves Argo CD to that version. That pin is 10.17.1 (Argo CD 3.6.1), so 10.20.2 would be
  moved back down on the first sync. `make k3s-catalog` always pins the newest chart today, so running it again
  later would undo a chart chosen by hand.
- With four k3s releases pinned, tests that list the catalog's releases exactly (the refused-version message in
  `tests/kubernetes.sh`, the web UI's version choices and its test fixtures) need the new list. The Kubernetes
  test installs v1.36.5 and upgrades to v1.37.1, so on its own it wouldn't run the new releases.
- The earlier catalog refresh (#211) decided the OS and k3s halves are separate changes with their own tests, so
  each gets its own pull request.

## What we'll change

Two pull requests from this job:

**This pull request (`team/catalog-refresh-170`): the k3s catalog**

1. Run `make k3s-catalog` and keep what it writes for k3s, kube-vip and Helm.
   Check: each new entry has the checksums k3s, GHCR and Helm publish; nothing already pinned changes;
   `make k3s-catalog-check` verifies every pin.
2. Pin Argo CD's chart at **10.17.1**, the GitOps repository's version, not the newest. Change
   `tools/update_k3s_catalog.py` so the chart only moves when asked: by default it keeps the chart already pinned,
   and `make k3s-catalog CHART=<version>` (or `CHART=newest`) pins the chosen one, checked the same way as today
   (Argo's signature on the chart's checksum file, against Argo's pinned signing key, and that the chart can be
   downloaded). A version that isn't a plain release number is refused before anything is downloaded. Document
   it in docs/testing.md and in the text of the weekly issue.
   Check: unit tests in `make catalog-test` (the chart kept by default, a chosen version pinned, a bad signature
   and a malformed or unknown version refused); `make k3s-catalog-check` verifies the pin and lists 10.20.2 as
   newer, which is expected until the GitOps repository moves.
3. Move the Kubernetes integration test to the new releases: install v1.36.6 and upgrade to v1.37.2
   (`tests/kubernetes.sh`, `tests/verify-k3s.yml`, `tests/inventory/k3s.yml`, and docs/testing.md where it
   describes the test), and update the refused-version message it expects. The test's check of the chart's redis
   lines is re-checked against 10.17.1.
   Check: the "Kubernetes" CI jobs (debian-13, rocky-9, ubuntu-26.04) install, upgrade and verify the cluster
   and Argo CD 3.6.1 on this pull request.
4. Update the web UI tests that list the catalog's releases (`webui/tests/test_clusters.py` and any test that
   expects the exact list), and regenerate the app's test fixtures from the server (`USAS_UPDATE_FIXTURES=1`)
   rather than editing them by hand.
   Check: `make webui-test` and `make webui-browser`.
5. Docs: the examples that name the newest pins (docs/kubernetes.md, docs/interfaces.md,
   inventory/hosts.example.yml) where they mean "the newest", and one CHANGELOG line under "Unreleased".
   Check: `make lint` and `make syntax`.

**A second pull request (`team/catalog-refresh-170-os`): the OS catalog**

6. Run `make catalog` and keep the three new images (Debian 13, CentOS Stream 9 and 10), plus one CHANGELOG line
   (saying these checksums are unsigned, as the catalog marks them).
   Check: `make catalog-check` finds nothing newer and every pin verifies; on that pull request CI's
   "Real cloud images" jobs download, check and boot each new image with the baseline.

**Notes**

7. Each pull request records its own half in docs/pass-map.md and docs/decisions-log.md (the k3s half, with the
   chart decision, on this one; the images on the second). docs/roadmap.md doesn't track catalog refreshes.

## Who's on it

Researcher (done), Engineer, QA, Security Officer, Auditor, and a second security review, because the job changes
what the project downloads and runs on servers.

## Risks

- **Argo CD 3.6:** a new minor release. The chart's upgrade notes say every Argo CD pod restarts once (a label
  change), and the repo server and redis no longer get a service account token, which only matters to a plugin
  that uses it. CI's Kubernetes test installs it and checks the pods.
- **kube-vip v1.3.2** changes how settings left unset in its environment are treated. The Kubernetes test checks the
  virtual address and the load-balancer pool.
- **The chart held at 10.17.1** means the weekly check keeps listing 10.20.2 as newer, so #170 reopens on Mondays
  until the GitOps repository moves; then `make k3s-catalog CHART=<its version>` follows it. If Sean would rather take 10.20.2 now (and move the GitOps repository
  himself), he can say so on this pull request and step 2 becomes "keep what `make k3s-catalog` writes".
- The three new images' checksums are unsigned by their vendors (HTTPS only). A new image can break the baseline: the second pull request's boot tests catch that, and a failing release
  stays at its old pin.
- Servers and clusters already running aren't changed: the catalogs only decide what new installs and upgrades
  can choose.

## Out of scope

Removing the older pins (v1.36.5, v1.37.1, the older images); the GitOps repository itself; #222 (the dependency
dashboard); any change to `.github/workflows`.
