# Plan: k8s-test-flakes

## What Sean asked for

"fix the flaky kubernetes test"

## What we found

- **The Kubernetes integration test fails about one run in four, for reasons outside the project.** Of the last 40
  runs of the checks workflow, 9 had a failed Kubernetes job (11 jobs in all). Every one passed when re-run.
- **9 of the 11: a download limit.** Argo CD's Helm chart (10.11.6, pinned in `roles/k3s/vars/catalog.yml`) takes
  its redis image from Amazon's public registry, `ecr-public.aws.com/docker/library/redis`. That registry limits
  anonymous downloads by internet address, and GitHub's runners share addresses. When the limit is hit, redis
  never starts on the test's agent node `k3s-a1` (`toomanyrequests: Data limit exceeded`). Kubernetes keeps
  retrying for the whole 10 minutes Helm waits, and the Argo CD step fails. Retrying on the runner wouldn't help:
  the runner and the test nodes share one address, and 10 minutes of retries already lost.
- **The same redis image is on Docker Hub, which hasn't failed.** `docker/library/redis` on Amazon's registry is a
  copy of Docker's official `redis` image. The test's own base images and k3s' add-ons all come from Docker Hub,
  and none of those downloads failed in the 40 runs.
- **2 of the 11: the "no pod restarted in a minute" check caught an update, not a restart.**
  `tests/verify-k3s.yml` waits until every kube-system pod is running and ready, waits a minute, and compares the
  two pod lists. In both failures (rocky-9), the first list had two copies of traefik (an old one and a new one)
  and the second list had only the new one. k3s was still replacing traefik on its own, and the old copy was
  still listed as running and ready while it was being removed. Our playbook wasn't running. The check compares
  pods by name, so a replaced pod counts as a change.
- Both fixes stay inside `tests/` and `docs/`. The CI workflow doesn't change.

## What we'll change

1. **Get redis from Docker Hub and hand it to the agent node, before the Argo CD step** (`tests/kubernetes.sh`).
   - **Read the chart.** At the start of the test, before the cluster is built, the test downloads the pinned chart
     from the catalog's address (with `scripts/retry.sh`) and checks it against the catalog's checksum. It reads
     the redis image's exact name and tag from it. It stops with a clear message if the chart no longer takes
     redis from `ecr-public.aws.com/docker/library/`, or if the chart would always download images fresh
     (`imagePullPolicy: Always`, which would skip a preloaded copy; today it is `IfNotPresent`). A chart update
     then can't quietly undo this fix.
   - **Download it from Docker Hub.** Still at the start, the runner downloads `docker.io/library/redis` with the
     same tag, with `scripts/retry.sh`, and gives it the chart's name. If Docker Hub fails four times, it tries the
     chart's own registry once, and then stops with a message that names the download limit. That stop comes a
     few minutes into the test instead of 20.
   - **Load it on `k3s-a1`.** Just before the Argo CD step, the test loads the image straight into `k3s-a1`'s image
     store (`docker save`, then `k3s ctr -n k8s.io images import`; `k8s.io` is where Kubernetes looks). It then
     checks that Kubernetes sees it (`k3s crictl images`). The node keeps its image store on a volume, so the copy
     survives the upgrade later in the test.
   - **Same image?** Before building this, the engineer confirms that the tag has the same content digest on both
     registries, and the pull request records it.
   - **Unchanged:** Argo CD's own image and k3s' add-ons still download as before, since none of them failed. The
     production role doesn't change: real servers install the chart exactly as today.
   - Checked by: `shellcheck tests/kubernetes.sh` (run by hand: `make lint` doesn't cover shell scripts), and the
     three Kubernetes jobs on this pull request.
2. **Let updates finish before the pod check, and leave out pods on their way out** (`tests/verify-k3s.yml`).
   - The existing wait stays: every kube-system pod running and ready, or a finished job.
   - Then the test waits until every kube-system Deployment has finished updating: Kubernetes has seen the latest
     version (`observedGeneration` equals `generation`), every copy is the new version and available, and no old
     copies are left.
   - Only then does it take the first pod list, a fresh one. Pods already marked for removal are left out of both
     lists.
   - The comparison itself stays the same (name, running, ready, restart count; kube-vip still excused). A crash
     loop, or a pod our playbook restarts or replaces in that minute, still fails the test.
   - Both places that use this check (after the first install and after the upgrade) share the file, so both get
     the fix.
   - Checked by: `make lint` and `make syntax`, and the three Kubernetes jobs on this pull request.
3. **Docs and comments.** `docs/testing.md` (the Kubernetes test section) says that redis comes from Docker Hub
   and why, and what the pod check waits for. The comments at the top of `tests/kubernetes.sh` and above the pod
   check in `tests/verify-k3s.yml` say the same. Checked by review.
4. **Confidence.** The Kubernetes jobs on this pull request are run three times (the first run, then re-running the
   finished run twice). All nine job runs must pass. Any failure is read, not just re-run.

## Who's on it

Research, plan review, an engineer, QA, a security review (two independent reviewers, because the change runs in
CI for the server-setup project), and an independent code review.

## Risks

- **Docker Hub could limit us too.** GitHub's runners haven't hit its limits in 40 runs. If it does, the test
  tries Amazon's registry once and then fails early with a clear cause.
- **A test-only image swap.** In the test, redis comes from Docker Hub, not the chart's registry. It's the same
  official image (step 1 confirms the digest once), and only the test does this. Real servers still download
  what the chart names.
- **A little more time.** The rollout wait and the downloads add a minute or two to a test that takes about 25
  minutes in CI, against a 45-minute limit.
- **Three runs can't prove the flake is gone,** when it showed up in about one run in four. The pull request
  records the results, and the next weeks of CI will show the rest.

## Out of scope

- Any change under `.github/` (a registry login or an image cache on the runner). It shouldn't be needed. If the
  Docker Hub download starts failing, it goes on the roadmap as a follow-up.
- A setting in the k3s role for an image mirror or a private registry: that's a new feature, not a test fix.
- Finding out why k3s replaces traefik a second time on a fresh cluster. The test now waits for it instead of
  tripping on it.
- Loading Argo CD's own image or k3s' add-on images ahead of time.
