#!/usr/bin/env bash
# The baseline on one OS: runs playbooks/baseline.yml against a container that stands in for a freshly installed
# server of that release (tests/images/ubuntu-target, stage "target"), in check mode first, then twice (the second
# run must change nothing), checks the result with tests/verify-baseline.yml, the server's own update settings and
# its reboot check, then moves SSH to port 2222 and checks again. OS picks the release (debian-13 by default; CI
# runs each release tests/run.sh doesn't). Uses the same container name and ports as tests/run.sh, so only one of
# them runs at a time. Needs Docker (privileged containers, for systemd), Python with requirements-ci.txt and the
# Ansible collections. Run it with make test-baseline OS=<id>. See docs/testing.md.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

OS="${OS:-debian-13}"
case "$OS" in
  debian-12|debian-13|ubuntu-22.04|ubuntu-24.04|ubuntu-26.04) ;;
  centos-stream-9|centos-stream-10|rocky-9|rocky-10|alma-9|alma-10) ;;
  *) echo "OS must be an Ubuntu LTS, Debian, CentOS Stream, Rocky Linux or AlmaLinux id (see the case above)" >&2; exit 2;;
esac
TEST_TMP="$(mktemp -d "${TMPDIR:-/tmp}/usas-baseline.XXXXXX")"
export TEST_TMP
export ANSIBLE_CONFIG="$ROOT/ansible.cfg"
export ANSIBLE_CALLBACK_PLUGINS="$ROOT/tests/callback_plugins"
export ANSIBLE_CALLBACKS_ENABLED=task_coverage
export TASK_COVERAGE_FILE="$TEST_TMP/coverage.txt"
export ANSIBLE_FORCE_COLOR=0
INV=(-i tests/inventory/hosts.yml)
SRV=usas-test-srv
IMAGE="usas-test-srv:$OS"
MIN_COVERAGE="${MIN_COVERAGE:-80}"
mock_pid=""

cleanup() {
  status=$?
  if [ -n "$mock_pid" ]; then kill "$mock_pid" 2>/dev/null || true; wait "$mock_pid" 2>/dev/null || true; fi
  if [ "$status" -ne 0 ] && docker exec "$SRV" true 2>/dev/null; then
    echo "--- the container's journal (last 80 lines) and pending systemd jobs:" >&2
    docker exec "$SRV" journalctl -b --no-pager -n 80 >&2 || true
    docker exec "$SRV" systemctl list-jobs --no-pager >&2 || true
  fi
  docker rm -f "$SRV" >/dev/null 2>&1 || true
  if [ "$status" -ne 0 ]; then echo "FAILED (logs kept in $TEST_TMP)" >&2; else rm -rf "$TEST_TMP"; fi
}
trap cleanup EXIT

step() { printf '\n=== %s: %s\n' "$OS" "$*"; }

# Runs a playbook and fails unless it succeeds; with --idempotent also fails if anything changed.
play() {
  local idempotent=false
  if [ "$1" = "--idempotent" ]; then idempotent=true; shift; fi
  local log; log="$(mktemp "$TEST_TMP/play.XXXXXX")"
  last_log="$log"
  if ! ansible-playbook "${INV[@]}" "$@" >"$log" 2>&1; then
    cat "$log"; echo "ERROR: ansible-playbook $* failed" >&2; return 1
  fi
  sed -n '/PLAY RECAP/,$p' "$log"
  if $idempotent && grep -Eq 'changed=[1-9]' <(sed -n '/PLAY RECAP/,$p' "$log"); then
    grep -B3 -E '^changed:' "$log" || true
    echo "ERROR: second run of $* changed something" >&2; return 1
  fi
}

# UFW limits SSH to 6 new connections in 30 s per source, and every connection comes from Docker's one address.
cool_down() { sleep 31; }

step "Setting up keys, the keys server and the container"
ssh-keygen -q -t ed25519 -N '' -C test@ubuntu-server-auto-setup -f "$TEST_TMP/id_ed25519"
cp "$TEST_TMP/id_ed25519.pub" "$TEST_TMP/test.keys"
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=127.0.0.1 \
  -keyout "$TEST_TMP/api.key" -out "$TEST_TMP/api.crt" >/dev/null 2>&1
# Serves the public keys file that stands in for https://github.com/<user>.keys (and an API the baseline doesn't use).
python3 tests/mock_pve.py --cert "$TEST_TMP/api.crt" --key "$TEST_TMP/api.key" \
  --keys-file "$TEST_TMP/test.keys" >"$TEST_TMP/mock.log" 2>&1 &
mock_pid=$!
docker build -q -t "$IMAGE" --build-arg OS="$OS" --target target tests/images/ubuntu-target >/dev/null
docker rm -f "$SRV" >/dev/null 2>&1 || true
docker run -d --name "$SRV" --hostname srv-01 --privileged --cgroupns=host \
  -v /sys/fs/cgroup:/sys/fs/cgroup:rw --tmpfs /run --tmpfs /run/lock \
  -p 127.0.0.1:2201:22 -p 127.0.0.1:2222:2222 "$IMAGE" >/dev/null
docker exec -i "$SRV" sh -c 'cat > /home/sysadmin/.ssh/authorized_keys && chown sysadmin: /home/sysadmin/.ssh/authorized_keys && chmod 600 /home/sysadmin/.ssh/authorized_keys' \
  <"$TEST_TMP/id_ed25519.pub"
# Docker owns /etc/hosts in a container, so put the line the common role wants there up front.
docker exec "$SRV" sh -c 'echo "127.0.1.1 srv-01" >> /etc/hosts'
for _ in $(seq 1 60); do ssh-keyscan -T 2 -p 2201 127.0.0.1 >"$TEST_TMP/known_hosts" 2>/dev/null && [ -s "$TEST_TMP/known_hosts" ] && break; sleep 1; done
[ -s "$TEST_TMP/known_hosts" ] || { echo "ERROR: no SSH on port 2201" >&2; exit 1; }
# sshd answers before systemd has finished booting, and until then pam_nologin refuses every user but root
# (/run/nologin, removed by systemd-user-sessions): wait for it, as a freshly installed server would be.
for _ in $(seq 1 120); do docker exec "$SRV" test ! -e /run/nologin && break; sleep 1; done
docker exec "$SRV" test ! -e /run/nologin || { echo "ERROR: the container never finished booting" >&2; exit 1; }
# debian (Ubuntu and Debian) or rhel, and the distribution itself.
distro="$(docker exec "$SRV" sh -c '. /etc/os-release && echo "$ID"')"
case "$distro" in ubuntu|debian) family=debian ;; *) family=rhel ;; esac

step "check mode on the fresh server fails nothing and changes nothing"
play playbooks/baseline.yml --limit srv-01 --check --diff
docker exec "$SRV" sh -c '! test -e /etc/ssh/sshd_config.d/00-hardening.conf && ! command -v ufw && ! command -v firewall-cmd' >/dev/null \
  || { echo "ERROR: a check run changed the server" >&2; exit 1; }

step "first run, second run, checks"
play playbooks/baseline.yml --limit srv-01
play --idempotent playbooks/baseline.yml --limit srv-01
play tests/verify-baseline.yml
cool_down

step "check mode on a server that has the baseline reports no changes"
play --idempotent playbooks/baseline.yml --limit srv-01 --check --diff
cool_down

step "automatic updates install the distribution's own security updates"
if [ "$family" = rhel ]; then
  # Rocky Linux and AlmaLinux publish security errata; CentOS Stream doesn't, so it gets every update.
  if [ "$distro" = centos ]; then want=default; else want=security; fi
  docker exec "$SRV" grep -qx "upgrade_type = $want" /etc/dnf/automatic.conf \
    || { echo "ERROR: dnf-automatic's upgrade_type isn't $want" >&2; exit 1; }
  docker exec "$SRV" systemctl is-enabled dnf-automatic.timer >/dev/null
else
origins="$(docker exec "$SRV" cat /etc/apt/apt.conf.d/52unattended-upgrades-local)"
# shellcheck disable=SC2016 # ${distro_id} is unattended-upgrades' own placeholder
grep -q '"${distro_id}:${distro_codename}-security";' <<<"$origins"
if [ "$distro" = debian ]; then
  ! grep -q ESM <<<"$origins" || { echo "ERROR: Debian has no ESM origins" >&2; exit 1; }
else
  # shellcheck disable=SC2016 # as above
  grep -q '"${distro_id}ESM:${distro_codename}-infra-security";' <<<"$origins"
fi
fi

step "a waiting reboot is reported (Ubuntu: reboot-required; Debian: a newer kernel in /boot; RHEL: dnf)"
if [ "$family" = rhel ]; then
  # dnf needs-restarting compares core packages' install times with the boot: a fresh boot has nothing waiting,
  # and glibc installed again after it wants a reboot.
  docker restart "$SRV" >/dev/null
  for _ in $(seq 1 60); do ssh-keyscan -T 2 -p 2201 127.0.0.1 >/dev/null 2>&1 && break; sleep 1; done
  play playbooks/baseline.yml --limit srv-01 --tags common
  if grep -q 'needs a reboot' "$last_log"; then echo "ERROR: a reboot was reported right after one" >&2; exit 1; fi
  docker exec "$SRV" dnf -y -q reinstall glibc >/dev/null
elif [ "$distro" = debian ]; then
  docker exec "$SRV" sh -c 'mkdir -p /boot && touch /boot/vmlinuz-99.0.0-1-amd64'
else
  docker exec "$SRV" sh -c 'echo "*** System restart required ***" > /var/run/reboot-required'
fi
play playbooks/baseline.yml --limit srv-01 --tags common
grep -q 'srv-01 needs a reboot to finish upgrades' "$last_log" \
  || { echo "ERROR: the waiting reboot wasn't reported" >&2; exit 1; }
if [ "$family" = rhel ]; then
  docker restart "$SRV" >/dev/null
  for _ in $(seq 1 60); do ssh-keyscan -T 2 -p 2201 127.0.0.1 >/dev/null 2>&1 && break; sleep 1; done
else
  docker exec "$SRV" rm -f /boot/vmlinuz-99.0.0-1-amd64 /var/run/reboot-required
fi
play playbooks/baseline.yml --limit srv-01 --tags common
if grep -q 'needs a reboot' "$last_log"; then echo "ERROR: a reboot was reported with none waiting" >&2; exit 1; fi
cool_down

step "a release the OS catalog doesn't list is refused unless baseline_allow_unsupported; one past its support is warned about"
# Only the always-tagged checks run (--tags always): nothing on the server changes.
other='{"os_catalog": [{"id": "none-1", "name": "None", "version": "1", "eol": "2099-01-01"}]}'
if ansible-playbook "${INV[@]}" playbooks/baseline.yml --limit srv-01 --tags always -e "$other" >"$TEST_TMP/refused.log" 2>&1; then
  cat "$TEST_TMP/refused.log"; echo "ERROR: an OS the catalog doesn't list wasn't refused" >&2; exit 1
fi
grep -q "which the baseline doesn't support. Supported: None 1. Set baseline_allow_unsupported" "$TEST_TMP/refused.log" \
  || { cat "$TEST_TMP/refused.log"; echo "ERROR: the refusal doesn't say why" >&2; exit 1; }
play playbooks/baseline.yml --limit srv-01 --tags always -e "$other" -e baseline_allow_unsupported=true
grep -q "isn't tested on; running it because baseline_allow_unsupported is true" "$last_log"
play playbooks/baseline.yml --limit srv-01 --tags always \
  -e "{\"os_catalog\": [{\"id\": \"$OS\", \"name\": \"Old\", \"version\": \"1\", \"eol\": \"2000-01-01\"}]}"
grep -q 'past the end of its standard support (2000-01-01)' "$last_log"
cool_down

step "move SSH to port 2222, check, rerun on the new port"
play playbooks/baseline.yml --limit srv-01 -e ssh_port=2222
cool_down
play tests/verify-baseline.yml -e expect_port=2222 -e ansible_port=2222
cool_down
play --idempotent playbooks/baseline.yml --limit srv-01 -e ssh_port=2222 -e ansible_port=2222

step "the firewall: SSH from anywhere, an IPv4 network and an IPv6 network, each in its own family's rules"
# Documentation networks: the test's own connection keeps coming in through "any".
SOURCES='{"firewall_ssh_sources": ["any", "192.0.2.0/24", "2001:db8::/64"]}'
cool_down
play playbooks/baseline.yml --limit srv-01 --tags firewall -e ssh_port=2222 -e ansible_port=2222 -e "$SOURCES"
cool_down
play --idempotent playbooks/baseline.yml --limit srv-01 --tags firewall -e ssh_port=2222 -e ansible_port=2222 -e "$SOURCES"
cool_down
play tests/verify-baseline.yml -e expect_port=2222 -e ansible_port=2222 -e "$SOURCES" \
  -e '{"expect_ssh_sources": ["any", "192.0.2.0/24", "2001:db8::/64"]}'

step "the firewall: a source that isn't an address or network is refused before any rule changes"
fw_rules() {
  if [ "$family" = rhel ]; then docker exec "$SRV" firewall-cmd --permanent --list-all
  else docker exec "$SRV" sh -c 'cat /etc/ufw/user.rules /etc/ufw/user6.rules'; fi
}
before="$(fw_rules)"
for bad in '{"firewall_ssh_sources": ["10.0.0.0/8 port 22"]}' '{"firewall_ssh_sources": "2001:db8::/64"}' \
  '{"firewall_allow": [{"port": "8443", "from": "2001:db8::/64\" accept rule family=\"ipv4"}]}' \
  '{"firewall_allow": [{"port": "8443", "from": "2001:db8::1::2"}]}'; do
  if ansible-playbook "${INV[@]}" playbooks/baseline.yml --limit srv-01 --tags firewall -e ssh_port=2222 \
    -e ansible_port=2222 -e "$bad" >"$TEST_TMP/source.log" 2>&1; then
    cat "$TEST_TMP/source.log"; echo "ERROR: the firewall source in $bad wasn't refused" >&2; exit 1
  fi
  grep -q "Each source, and each rule's from, is any or an IPv4 or IPv6 address or network" "$TEST_TMP/source.log" \
    || { cat "$TEST_TMP/source.log"; echo "ERROR: the refusal of $bad doesn't say why" >&2; exit 1; }
done
[ "$(fw_rules)" = "$before" ] || { echo "ERROR: the firewall's rules changed before the refusal" >&2; exit 1; }

if [ "$family" = debian ]; then
  step "UFW on a kernel with IPv6 off: an IPv6 source is refused with a plain message before any rule changes"
  # A container shares the host's kernel, which has IPv6: the kernel booted with ipv6.disable=1 is stood in for by
  # the result of the role's look at /proc/sys/net/ipv6 (an extra variable overrides the registered one).
  for bad in '{"firewall_ssh_sources": ["192.0.2.0/24", "2001:db8::/64"]}' \
    '{"firewall_allow": [{"port": "8443", "from": "2001:db8::10"}]}'; do
    if ansible-playbook "${INV[@]}" playbooks/baseline.yml --limit srv-01 --tags firewall -e ssh_port=2222 \
      -e ansible_port=2222 -e '{"firewall_kernel_ipv6": {"stat": {"exists": false}}}' -e "$bad" \
      >"$TEST_TMP/source.log" 2>&1; then
      cat "$TEST_TMP/source.log"; echo "ERROR: the IPv6 source in $bad wasn't refused with IPv6 off" >&2; exit 1
    fi
    grep -q "kernel has IPv6 switched off (no /proc/sys/net/ipv6), so UFW can't add a rule from an IPv6 source" \
      "$TEST_TMP/source.log" || { cat "$TEST_TMP/source.log"; echo "ERROR: the refusal of $bad doesn't say why" >&2; exit 1; }
  done
  [ "$(fw_rules)" = "$before" ] || { echo "ERROR: the firewall's rules changed before the refusal" >&2; exit 1; }

  step "UFW set up with IPV6=no (IPv6 dropped, no IPv6 rules): IPV6=yes, the IPv6 SSH rule, then a rerun that changes nothing"
  # As on a server whose UFW was set up with IPv6 off: its rules have no IPv6 copies, and UFW drops all IPv6.
  docker exec "$SRV" sh -c 'sed -i "s/^IPV6=.*/IPV6=no/" /etc/default/ufw && ufw --force reset >/dev/null \
    && ufw limit 2222/tcp comment ssh >/dev/null && ufw --force enable >/dev/null'
  docker exec "$SRV" sh -c '! ip6tables -S ufw6-user-input 2>/dev/null | grep -q -- "--dport 2222 "' \
    || { echo "ERROR: UFW has an IPv6 SSH rule with IPV6=no" >&2; exit 1; }
  cool_down
  play playbooks/baseline.yml --limit srv-01 --tags firewall -e ssh_port=2222 -e ansible_port=2222
  cool_down
  play --idempotent playbooks/baseline.yml --limit srv-01 --tags firewall -e ssh_port=2222 -e ansible_port=2222
  cool_down
  play tests/verify-baseline.yml -e expect_port=2222 -e ansible_port=2222
fi

step "notifications, a mail relay, time sources and passwordless sudo on, a rerun that changes nothing, then off again"
# tests/hardening-vars.yml without the kernel, audit and AppArmor parts (tests/run.sh covers those on Ubuntu).
python3 -c 'import sys, yaml; d = yaml.safe_load(open(sys.argv[1]))
yaml.safe_dump({k: v for k, v in d.items() if not k.startswith("hardening_")}, open(sys.argv[2], "w"))' \
  tests/hardening-vars.yml "$TEST_TMP/notify.yml"
P2222=(-e ssh_port=2222 -e ansible_port=2222)
cool_down
play playbooks/baseline.yml --limit srv-01 "${P2222[@]}" -e "@$TEST_TMP/notify.yml" -e admin_sudo_nopasswd=true
cool_down
play --idempotent playbooks/baseline.yml --limit srv-01 "${P2222[@]}" -e "@$TEST_TMP/notify.yml" -e admin_sudo_nopasswd=true
docker exec "$SRV" sh -c 'test -s /etc/msmtprc && test -e /etc/sudoers.d/90-ansible-sysadmin' \
  || { echo "ERROR: the mail relay or passwordless sudo wasn't set up" >&2; exit 1; }
cool_down
play tests/verify-time-sync.yml -e ansible_port=2222
cool_down
play playbooks/baseline.yml --limit srv-01 "${P2222[@]}"
docker exec "$SRV" sh -c '! test -e /etc/sudoers.d/90-ansible-sysadmin' \
  || { echo "ERROR: passwordless sudo wasn't removed again" >&2; exit 1; }
cool_down
play tests/verify-time-sync.yml -e ansible_port=2222 -e expect_time_sync=false

if [ "$family" = debian ]; then
  step "chrony in place of systemd-timesyncd: the time sources on, a rerun that changes nothing, then off again"
  # With chrony installed (which removes systemd-timesyncd), the role writes the sources to chrony instead.
  docker exec -e DEBIAN_FRONTEND=noninteractive "$SRV" sh -c 'apt-get update -qq && apt-get install -y -qq chrony' \
    >/dev/null
  python3 -c 'import sys, yaml; d = yaml.safe_load(open(sys.argv[1]))
yaml.safe_dump({k: v for k, v in d.items() if k.startswith("time_sync_")}, open(sys.argv[2], "w"))' \
    tests/hardening-vars.yml "$TEST_TMP/time-sync.yml"
  cool_down
  play playbooks/baseline.yml --limit srv-01 --tags common "${P2222[@]}" -e "@$TEST_TMP/time-sync.yml"
  cool_down
  play --idempotent playbooks/baseline.yml --limit srv-01 --tags common "${P2222[@]}" -e "@$TEST_TMP/time-sync.yml"
  cool_down
  play tests/verify-time-sync.yml -e ansible_port=2222
  cool_down
  play playbooks/baseline.yml --limit srv-01 --tags common "${P2222[@]}"
  docker exec "$SRV" sh -c '! test -e /etc/chrony/sources.d/usas.sources && ! grep -rq "#usas-time-sync#" /etc/chrony' \
    || { echo "ERROR: the time sources set for chrony weren't removed again" >&2; exit 1; }
  cool_down
  play tests/verify-time-sync.yml -e ansible_port=2222 -e expect_time_sync=false
fi

if [ "$family" = rhel ]; then
step "firewall_docker_enabled is refused on the RHEL family, before firewalld changes"
cool_down
before="$(docker exec "$SRV" firewall-cmd --list-all)"
if ansible-playbook "${INV[@]}" playbooks/baseline.yml --limit srv-01 --tags firewall "${P2222[@]}" \
  -e firewall_docker_enabled=true >"$TEST_TMP/docker.log" 2>&1; then
  cat "$TEST_TMP/docker.log"; echo "ERROR: firewall_docker_enabled wasn't refused on $OS" >&2; exit 1
fi
grep -q "firewall_docker_enabled isn't available on" "$TEST_TMP/docker.log" \
  || { cat "$TEST_TMP/docker.log"; echo "ERROR: the refusal doesn't say why" >&2; exit 1; }
[ "$(docker exec "$SRV" firewall-cmd --list-all)" = "$before" ] \
  || { echo "ERROR: firewalld changed before the refusal" >&2; exit 1; }
else
step "firewall_docker_enabled without Docker writes no rules and says so"
cool_down
play playbooks/baseline.yml --limit srv-01 --tags firewall "${P2222[@]}" -e firewall_docker_enabled=true \
  -e '{"firewall_docker_sources": ["192.0.2.0/24"], "firewall_docker_allow": [{"port": 8080}]}'
grep -q "Docker isn't installed on srv-01: no DOCKER-USER rules were written" "$last_log" \
  || { echo "ERROR: the run didn't say Docker isn't installed" >&2; exit 1; }
docker exec "$SRV" sh -c '! grep -q DOCKER-USER /etc/ufw/after.rules /etc/ufw/after6.rules' \
  || { echo "ERROR: DOCKER-USER rules were written without Docker" >&2; exit 1; }
fi

# The Kubernetes node profile (roles/kubernetes_node), shared with tests/run.sh.
# shellcheck source=tests/kubernetes-node.sh
. tests/kubernetes-node.sh

step "Task coverage of the baseline roles on $OS"
# Each run counts its own family's task files: the other family's are left out (docker.yml is UFW's).
if [ "$family" = rhel ]; then other='*/Debian.yml,roles/firewall/tasks/docker.yml'
else other='*/RedHat.yml,roles/common/tasks/epel.yml,roles/kubernetes_node/tasks/selinux.yml'; fi
python3 tests/coverage.py "$TASK_COVERAGE_FILE" --min "$MIN_COVERAGE" --roles "common,firewall,ssh_hardening,fail2ban${k8s_coverage:+,$k8s_coverage}" \
  --skip-files "$other"
echo "=== $OS: the baseline passed"
