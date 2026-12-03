# Plan: fuzz-k8s-ipv6-zone

## What Sean asked for

"yes, fix the fuzz bug after this": the "Fuzz targets" check fails because the Kubernetes node fuzz target
(`tests/fuzz/fuzz_kubernetes_node.py`) crashed.

## What we found

- **The crash is in the test, not in the role.** To test the clean-up of old UFW rules, the fuzz target makes up an
  "earlier" rule from an IPv6 source. That source comes from a helper that is malformed on purpose sometimes (a zone
  `%…`, a line break). Python's `ipaddress` accepts a zone with a line break (`::%E.\nED:…/64`). The made-up UFW line
  then breaks in two, the role's clean-up rightly doesn't recognise it, and the check "an unneeded rule is stale
  exactly once" fails.
- **Such a source can't reach a server.** An IPv6 source only gets into the firewall through `firewall_allow`, and
  the firewall role checks every source against `firewall_source_pattern` (`roles/firewall/vars/main.yml`), which
  accepts no zone or line break. The web UI checks against the same pattern.
- **It isn't caused by the image change it showed up on:** the fuzzer happened to find this input in that run, and
  the check isn't required.

## What we'll change

1. **The fuzz target only uses IPv6 sources the firewall role accepts** (`tests/fuzz/fuzz_kubernetes_node.py`): the
   made-up earlier rule's IPv6 source must match `firewall_source_pattern`, read from the firewall role as other
   fuzz targets do; any other input is skipped, like the target's other unrealistic inputs.
   **Check:** the crash input (rebuilt from the CI log) no longer fails; the fuzz target runs for a few minutes
   locally without a crash (as `make fuzz` or the fuzz workflow runs it); the other fuzz targets are untouched.
2. **A short comment** in the fuzz target saying why (the role never sees such a source), and a CHANGELOG line if
   the file's style records test fixes.
3. **Job notes:** `docs/pass-map.md`, `docs/decisions-log.md`.

## Who's on it

Engineer, Security Officer, Auditor and a second security review. No Researcher, QA or plan review: a one-file
test fix; the CEO did the reading above.

## Risks

- **Skipping inputs hides a real role bug:** only if the role could get such a source, which the pattern rules out;
  the security reviews check that the pattern really rejects zones and line breaks everywhere a source enters.

## Out of scope

- The role's code and patterns (unchanged), other fuzz targets, the fuzz workflow.
