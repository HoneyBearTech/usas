# Plan: fuzz-k8s-ipv6-zone

## What Sean asked for

"yes, fix the fuzz bug after this": the "Fuzz targets" check fails because the Kubernetes node fuzz target
(`tests/fuzz/fuzz_kubernetes_node.py`) crashed.

## What we found

- **The crash is in the test, not in the role.** To test the clean-up of old UFW rules, the fuzz target makes up an
  "earlier" rule from an IPv6 source. That source comes from a helper that is malformed on purpose sometimes (a zone
  `%…`, a line break). Python's `ipaddress` accepts a zone with a line break (`::%E.\nED:…/64`). The made-up UFW line
  then holds a line break, so the role's clean-up doesn't recognise it as a rule, and the check "an unneeded rule is
  stale exactly once" fails.
- **Such a source can't reach a server.** The firewall role checks its inputs against `firewall_source_pattern`
  (`roles/firewall/vars/main.yml`), and neither UFW nor firewalld can hold a zone or a line break, which is why the
  test skips them.
- **It isn't caused by the image change it showed up on:** the fuzzer happened to find this input in that run, and
  the check isn't required.

## What we'll change

1. **The fuzz target skips sources no firewall can hold** (`tests/fuzz/fuzz_kubernetes_node.py`): a made-up earlier
   rule whose IPv6 source has a zone or a line break is skipped, like the target's other unrealistic inputs.
   **Check:** the crash input (rebuilt from the CI log) no longer fails; the fuzz target runs for a few minutes
   locally without a crash (as `make fuzz` or the fuzz workflow runs it); the other fuzz targets are untouched.
2. **A short comment** in the fuzz target saying why (no firewall can hold such a source), and a CHANGELOG line if
   the file's style records test fixes.
3. **Job notes:** `docs/pass-map.md`, `docs/decisions-log.md`.

## Who's on it

Engineer, Security Officer, Auditor and a second security review. No Researcher, QA or plan review: a one-file
test fix; the CEO did the reading above.

## Risks

- **Skipping inputs hides a real role bug:** only if a server could hold such a source, which neither UFW nor
  firewalld allows; the security reviews check this.

## Out of scope

- The role's code and patterns (unchanged), other fuzz targets, the fuzz workflow.
