import shutil
import sys
import textwrap
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from usas_web import remote
from usas_web.config import from_env
from usas_web.main import create_app
from usas_web.remote import RemoteProblem
from usas_web.schema import Schema

REPO = Path(__file__).resolve().parents[2]
PASSWORD = "correct horse battery staple"
TOKEN_SECRET = "00000000-0000-4000-8000-000000000000"


def csrf(c) -> str:
    """The session's CSRF token, as the app gets it (the page shell has it too)."""
    return c.get("/api/session").json()["csrf"]


# The key GitHub has for octocat in the tests, and its fingerprint.
GITHUB_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl octocat@laptop"
GITHUB_FINGERPRINT = "SHA256:+DiY3wvvV6TuJJhbpZisF/zLDA0zPMSvHdkr4UvCOqU"
EXTRA_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA0qgVgtR4QH+3yCHmqV+jYlcGGDXNLnKEg5ggnd8WCn"


class KeysServer:
    """Stands in for every keys URL (GitHub's included), so no test downloads from the internet: answers with body,
    or fails with error, and records each URL asked for."""

    def __init__(self):
        self.body = GITHUB_KEY + "\n"
        self.error = ""
        self.urls: list[str] = []
        self.during = None  # called once, as if while the download is going (another request's change)

    def __call__(self, url: str) -> str:
        self.urls.append(url)
        if self.during is not None:
            during, self.during = self.during, None
            during()
        if self.error:
            raise RemoteProblem(self.error)
        return self.body


@pytest.fixture(autouse=True)
def keys_server(monkeypatch):
    server = KeysServer()
    monkeypatch.setattr(remote, "download_keys", server)
    return server


@pytest.fixture
def settings(tmp_path):
    return from_env({"USAS_PROJECT_DIR": str(REPO), "USAS_DATA_DIR": str(tmp_path / "data")})


@pytest.fixture
def fake_ansible(tmp_path):
    """A stand-in for ansible-playbook: prints its arguments, a secret and a few lines, then exits. FAKE_HOSTS (JSON)
    is the per-host results it writes, as the summary callback would."""
    script = tmp_path / "ansible-playbook"
    script.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import json, os, sys, time
        print("ARGS", " ".join(sys.argv[1:]), flush=True)
        if os.environ.get("FAKE_HOSTS"):
            with open(os.environ["USAS_SUMMARY_FILE"], "w") as fh:
                json.dump({{"finished": True, "hosts": json.loads(os.environ["FAKE_HOSTS"])}}, fh)
        print("SECRET {TOKEN_SECRET}", flush=True)
        print("CA", os.environ.get("SSL_CERT_FILE", "none"), flush=True)
        delay = float(os.environ.get("FAKE_DELAY", "0"))
        time.sleep(delay)
        print("PLAY RECAP ok=1 failed=0", flush=True)
        sys.exit(int(os.environ.get("FAKE_RC", "0")))
        """))
    script.chmod(0o755)
    return script


@pytest.fixture
def fake_inventory(tmp_path):
    """A stand-in for ansible-inventory: prints FAKE_INVENTORY_OUTPUT, or by default what ansible-inventory would
    for an inventory where no server sets its own SSH key settings (all's vars as hosts.yml has them, nothing for
    any host), after FAKE_INVENTORY_DELAY seconds, and exits with FAKE_INVENTORY_RC; with FAKE_INVENTORY_CALLS,
    appends its arguments to that file; FAKE_INVENTORY_DEPTH prints lists nested that deep. With
    FAKE_INVENTORY_CHILD, it first starts a process that keeps its output open for a minute (in a session of its
    own with FAKE_INVENTORY_ESCAPE) and writes its PID to that file. Its stderr holds a secret, which nothing may
    show."""
    script = tmp_path / "ansible-inventory"
    script.write_text(textwrap.dedent(f"""\
        #!{sys.executable}
        import json, os, subprocess, sys, time
        if os.environ.get("FAKE_INVENTORY_CHILD"):
            child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                                     start_new_session=bool(os.environ.get("FAKE_INVENTORY_ESCAPE")))
            with open(os.environ["FAKE_INVENTORY_CHILD"], "a") as fh:
                fh.write(f"{{child.pid}}\\n")
        if os.environ.get("FAKE_INVENTORY_CALLS"):
            with open(os.environ["FAKE_INVENTORY_CALLS"], "a") as fh:
                fh.write(" ".join(sys.argv[1:]) + "\\n")
        print("ERROR! SECRET {TOKEN_SECRET}", file=sys.stderr, flush=True)
        time.sleep(float(os.environ.get("FAKE_INVENTORY_DELAY", "0")))
        output = os.environ.get("FAKE_INVENTORY_OUTPUT")
        if os.environ.get("FAKE_INVENTORY_DEPTH"):  # lists nested this deep (too long to pass in the environment)
            depth = int(os.environ["FAKE_INVENTORY_DEPTH"])
            output = '{{"_meta": {{"hostvars": ' + "[" * depth + "]" * depth + '}}, "all": {{}}}}'
        if output is None:
            import yaml  # as the web UI reads hosts.yml (store.load_yaml)
            yaml.SafeLoader.add_constructor("!unsafe", lambda loader, node: loader.construct_scalar(node))
            with open(sys.argv[sys.argv.index("-i") + 1]) as fh:
                inventory = yaml.safe_load(fh) or {{}}
            all_vars = (inventory.get("all") or {{}}).get("vars") or {{}}
            answer = {{"_meta": {{"hostvars": {{}}}}, "all": {{"children": ["ungrouped"], "vars": all_vars}}}}
            output = json.dumps(answer)
        print(output, flush=True)
        sys.exit(int(os.environ.get("FAKE_INVENTORY_RC", "0")))
        """))
    script.chmod(0o755)
    return script


def real_ansible_inventory() -> str | None:
    """The dev environment's ansible-inventory (beside this Python, or on PATH), or None."""
    beside = Path(sys.executable).with_name("ansible-inventory")
    return str(beside) if beside.exists() else shutil.which("ansible-inventory")


@pytest.fixture
def real_inventory(ui):
    """The check of each server's own SSH key settings with the real ansible-inventory (skipped without it)."""
    command = real_ansible_inventory()
    if not command:
        pytest.skip("ansible-inventory isn't installed")
    ui.app_state.key_settings.command = command
    return ui


def make_client(settings, base_url="http://localhost"):
    app = create_app(settings)
    return TestClient(app, base_url=base_url), app


@pytest.fixture
def client(settings, fake_ansible, fake_inventory):
    c, app = make_client(replace(settings, ansible_playbook=str(fake_ansible),
                                 ansible_inventory=str(fake_inventory)))
    c.app_state = app.state
    return c


def post(c, path, data=None, files=None):
    """Posts a form to the API for a page (/proxmox posts to /api/proxmox) as the app does: the same field
    names, the session's CSRF token in X-CSRF-Token, and the page it was sent from in X-USAS-Page."""
    return c.post("/api" + path, data=data or {}, files=files,
                  headers={"X-CSRF-Token": csrf(c), "X-USAS-Page": path})


def sign_up(c) -> None:
    r = post(c, "/setup", {"setup_code": c.app_state.auth.setup_code, "password": PASSWORD, "confirm": PASSWORD})
    assert r.status_code == 200 and r.json()["redirect"] == "/proxmox", r.text[:500]


@pytest.fixture
def ui(client):
    sign_up(client)
    return client


def shown(section: str) -> dict[str, str]:
    """The hidden <name>__shown each switch's tick box comes with on a page: with it and without the box, the
    box was unticked (off)."""
    return {f"{f.name}__shown": "1" for f in Schema(REPO).sections[section] if f.kind == "bool"}


PROXMOX = {
    "pve_api_host": "pve.example.lan", "pve_api_port": "8006", "pve_api_user": "ansible@pve",
    "pve_api_token_id": "automation", "pve_api_token_secret": TOKEN_SECRET, "pve_validate_certs": "on",
    "pve_node": "pve-1", "pve_storage": "local-lvm", "pve_efidisk_format": "raw", "pve_bridge": "vmbr0",
    "pve_vlan": "", "pve_iso_storage": "local", **shown("proxmox"),
}
DEFAULTS = {
    "github_user": "octocat", "github_keys_url": "https://github.com/{{ github_user }}.keys",
    "admin_extra_ssh_keys": "", "authorize_ui_key": "on", "admin_user": "sysadmin",
    "admin_password": "admin pass {{ x }}", "timezone": "Europe/Berlin", "net_gateway": "10.0.0.1",
    "net_prefix": "24", "net_dns": "10.0.0.1, 1.1.1.1", "net_search": "example.lan",
    "time_sync_servers": "ntp1.example.lan, 192.0.2.123", "autoinstall_storage_layout": "lvm",
    "autoinstall_tmp_noexec": "on", **shown("defaults"), "authorize_ui_key__shown": "1",
}
HARDENING = {
    "ssh_port": "22", "ssh_allow_users": "", "ssh_permit_root_login": "no", "admin_sudo_nopasswd": "on",
    "firewall_ssh_limit": "on", "firewall_ssh_sources": "any", "firewall_allow": "", "fail2ban_ignoreip": "10.0.0.0/24",
    "fail2ban_maxretry": "5", "fail2ban_findtime": "10m", "fail2ban_bantime": "1h",
    "fail2ban_bantime_increment": "on", "fail2ban_bantime_maxtime": "1w", "fail2ban_sshd_mode": "normal",
    "fail2ban_banaction": "", **shown("hardening"),
}


def configure(c, servers=1):
    assert post(c, "/proxmox", {"action": "save", **PROXMOX}).status_code == 200
    assert post(c, "/defaults", {"action": "save", **DEFAULTS}).status_code == 200
    rows = {"server_count": str(servers), "action": "save"}
    for i in range(servers):
        rows.update({f"servers-{i}-name": f"web-{i:02d}", f"servers-{i}-ansible_host": f"10.0.0.{10 + i}",
                     f"servers-{i}-pve_vmid": str(4000 + i), f"servers-{i}-firewall_ports": "443/tcp"})
    assert post(c, "/servers", rows).status_code == 200


def keys_ticked(c) -> dict[str, str]:
    """What the Run page sends for a real run that writes the SSH keys, after ticking "These are my keys"."""
    return {"keys_confirm": "on", "keys_digest": c.get("/api/run").json()["keys"]["digest"]}
