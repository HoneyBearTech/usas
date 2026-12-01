# Plan: cloud-boot-ssh-burst

## What Sean asked for

"yes, start the boot test fix job": stop the real-image boot test ("Boot and harden rocky-10") failing now and
then when nothing is wrong.

## What we found

- **Rocky Linux 10 failed 3 times out of roughly 30 runs, each time at the same spot, and passed on a re-run.**
  The runs were on 2026-11-01 and twice on 2026-11-20. Each time, the test's first Ansible login, at the start of
  the first baseline run, was cut off ("Connection closed by 127.0.0.1 port 2201", `UNREACHABLE`). That came
  about a second after the test's own SSH checks of the first boot had logged in fine.
- **It isn't the firewall.** The 2026-11-20 notes guessed the firewall's SSH limit, but the baseline hadn't set
  up a firewall yet when these failures happened. The test already waits 31 seconds between the later playbook
  runs for the firewall's limit (`cool_down` in `tests/cloud-image-boot.sh`); that stays.
- **The likely cause is the image's own SSH server.** Before the first playbook, the test opens many SSH
  connections from one address within seconds: a host-key scan every 2 seconds until the server answers, then
  logins until it stops refusing users during start-up, then five checks. Rocky Linux 10 ships an SSH server
  (OpenSSH 9.9) that by default briefly refuses an address that has made failed or unfinished logins
  (`PerSourcePenalties`). The project's container tests already turn this off for the same reason
  (`tests/images/ubuntu-target/Dockerfile`). The VM test can't prove it: the saved logs don't include the SSH
  server's own log.
- **The other recent failures aren't this.** AlmaLinux 10 failed once (2026-11-12) because a package mirror
  sent a broken file. Debian 12's failures were all on 2026-10-31, while the test was still being written.
  "Boot and harden" isn't a required check, but it is what catches a bad image pin.

## What we'll change

1. **Wait until Ansible itself can log in, right before the first baseline run** (`tests/cloud-image-boot.sh`).
   - Just before the first `play playbooks/baseline.yml`, after the stand-in keys server has started, the test
     pings the VM with Ansible (`ansible srv-01 -m ansible.builtin.ping`, with the test's own inventory
     `tests/inventory/hosts.yml` and settings, as the `play` helper uses). If the login is refused, it prints the
     error and tries again 10 seconds later, up to 12 times (2 minutes). A failed try doesn't stop the script
     (it runs with `set -e`). If it still can't log in, the test fails there with that message, so a server that
     truly refuses logins still fails the test.
   - The first baseline run then uses the SSH connection the ping left open (Ansible keeps it for 60 seconds and
     both use the same connection folder), so it doesn't have to log in again.
   - A short comment in the script says why the wait is there.
   - Checked by: `shellcheck tests/cloud-image-boot.sh` (run by hand: `make lint` doesn't cover shell
     scripts), `make lint`, and all eleven "Boot and harden" jobs on this pull request.
2. **Fewer SSH logins before the first baseline run** (`tests/cloud-image-boot.sh`).
   - The test's own SSH checks (`on_vm`) share one connection instead of logging in each time (OpenSSH's
     `ControlMaster`, a socket in the test's work folder, kept for 60 seconds). The five checks of the first boot
     then need one login instead of five, so the burst of logins that seems to trigger the refusal is smaller.
     The checks themselves don't change.
   - Checked by: the same runs; the checks on port 2222 at the end use the same helper.
3. **Record the cause when it happens again** (`tests/cloud-image-boot.sh`).
   - After the ping, the test reads the last 40 lines of the SSH server's log on the VM, as root, through the
     ping's open connection (`journalctl -b -u sshd`; the unit is `ssh` on Debian and Ubuntu). It does this on
     every run, so the step is tested on every run, and it can't fail the test. It prints the log only when the
     ping needed more than one try; the next time the server refuses a login, the job's output says why.
   - Checked by: this pull request's runs, which read the log on every OS. A one-off commit that forces the first
     ping to count as failed shows the printed log in CI, and the next commit takes it out again before you
     approve.
4. **Describe the wait in the test docs** (`docs/testing.md`, "Real cloud images in a VM"): one sentence. No
   CHANGELOG line, as for other test-only fixes (#224).
5. **Record the job** in docs/pass-map.md (what shipped), docs/decisions-log.md (why the test waits instead of
   turning `PerSourcePenalties` off) and docs/roadmap.md (the test item).

## Who's on it

Researcher (done), Engineer, QA, two security reviews, a code audit, plan review and a plain-English check of what
you'll read.

## Risks

- **The cause isn't proven.** The fix doesn't depend on it, though. Whatever closes the first login, the test now
  waits for a login that works, and the next refusal leaves the SSH server's own log behind.
- **A wait could hide a real problem.** It's limited to 2 minutes and only before the first baseline run, and
  every retry is printed. The baseline runs and the checks after it don't retry.
- **The first-boot checks still have no retry.** They now need a single login, so they're much less exposed, but
  if the server refused that one, the test would still fail there.
- **One clean run proves little.** The failure hit about one rocky-10 run in ten, so the weekly runs after the
  merge will show it best. The job's log shows when a retry was needed.
- A job that retries takes up to 2 minutes longer.

## Out of scope

- Turning off `PerSourcePenalties`, or changing the firewall's SSH limit, in the VM test: we'd stop testing the
  image's and the baseline's real settings.
- Retrying the playbook runs themselves.
- AlmaLinux 10's package mirror failure (2026-11-12): a separate, rare problem, which a retry when dnf downloads
  packages would cover. It can be its own job.
- Any change to `.github/workflows`.
