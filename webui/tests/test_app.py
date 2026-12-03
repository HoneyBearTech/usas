"""The web UI over HTTP: the page shell, sign-in, the guards, the API behind every page and form, and runs."""

import asyncio
import importlib
import json
import re
import stat
import subprocess
import time
from dataclasses import replace

import pytest
import requests
from fastapi.testclient import TestClient
from usas_web import keysettings, remote
from usas_web import main as m
from usas_web.remote import PveResult, RemoteProblem
from usas_web.sshkeys import HostKey, KeyProblem
from usas_web.store import dump_yaml, load_yaml, write_private

from .conftest import (
    DEFAULTS,
    EXTRA_KEY,
    GITHUB_FINGERPRINT,
    GITHUB_KEY,
    HARDENING,
    PASSWORD,
    PROXMOX,
    REPO,
    TOKEN_SECRET,
    configure,
    csrf,
    keys_ticked,
    make_client,
    post,
    sign_up,
)

PAGES = ["/", "/proxmox", "/ssh", "/defaults", "/servers", "/hardening", "/vms", "/run", "/runs", "/account"]
API = ["/api/overview", "/api/proxmox", "/api/ssh", "/api/defaults", "/api/servers", "/api/hardening", "/api/run",
       "/api/runs", "/api/clusters"]


def get(c, path):
    return c.get(path, headers={"X-USAS-Page": path.removeprefix("/api") or "/"})


# --- First run and sign-in --------------------------------------------------------------------------------


def test_first_run_sends_everything_to_setup(client):
    for path in PAGES + ["/login"]:
        r = client.get(path)
        assert r.url.path == "/setup", path
    for path in API:
        r = client.get(path)
        assert r.status_code == 401 and r.json()["redirect"] == "/setup", path
    assert client.get("/api/session").json()["configured"] is False


def test_setup_needs_the_code_and_a_good_password(client):
    code = client.app_state.auth.setup_code
    r = post(client, "/setup", {"setup_code": "AAAA-BBBB-CCCC", "password": PASSWORD, "confirm": PASSWORD})
    assert r.status_code == 422 and "setup code is wrong" in r.json()["error"]
    r = post(client, "/setup", {"setup_code": code, "password": "short", "confirm": "short"})
    assert r.status_code == 422 and "at least 12" in r.json()["error"]
    before = csrf(client)
    sign_up(client)
    assert csrf(client) != before  # a new session, with a new token
    assert client.get("/setup").url.path == "/"
    r = post(client, "/setup", {"setup_code": code, "password": PASSWORD, "confirm": PASSWORD})
    assert r.status_code == 409 and r.json()["redirect"] == "/login"


def test_setup_attempts_are_throttled(client):
    for _ in range(6):
        r = post(client, "/setup", {"setup_code": "WRONG", "password": PASSWORD, "confirm": PASSWORD})
    assert r.status_code == 429 and "Too many attempts" in r.json()["error"]


def test_login_logout(ui):
    r = post(ui, "/logout")
    assert r.json()["redirect"] == "/login" and "usas_session" not in ui.cookies
    assert ui.get("/servers").url.path == "/login"
    assert "next=/servers" in str(ui.get("/servers").url)
    r = get(ui, "/api/servers")
    assert r.status_code == 401 and r.json()["redirect"] == "/login?next=/servers"
    r = post(ui, "/login", {"password": "wrong password", "next": "/servers"})
    assert r.status_code == 401 and "wrong" in r.json()["error"]
    r = post(ui, "/login", {"password": PASSWORD, "next": "/servers"})
    assert r.status_code == 200 and r.json()["redirect"] == "/servers"
    assert r.json()["csrf"] == csrf(ui)
    assert ui.get("/login").url.path == "/"
    assert ui.get("/login?next=/runs").url.path == "/runs"


def test_login_before_setup(client):
    r = post(client, "/login", {"password": PASSWORD})
    assert r.status_code == 409 and r.json()["redirect"] == "/setup"


@pytest.mark.parametrize("target", ["https://evil.example/", "//evil.example", "/\\evil", "/nowhere",
                                    "/runs/../etc", "/runs/20200101-000000-abcdef"])
def test_login_never_redirects_elsewhere(ui, target):
    post(ui, "/logout")
    r = post(ui, "/login", {"password": PASSWORD, "next": target})
    assert r.json()["redirect"] == "/"


def test_login_can_return_to_a_run(ui):
    configure(ui)
    run_id = post(ui, "/run", {"playbook": "site", **keys_ticked(ui)}).json()["run"]["id"]
    wait_done(ui, run_id)
    post(ui, "/logout")
    assert ui.get(f"/runs/{run_id}").url.path == "/login"
    r = post(ui, "/login", {"password": PASSWORD, "next": f"/runs/{run_id}"})
    assert r.json()["redirect"] == f"/runs/{run_id}"


def test_login_is_throttled(ui):
    post(ui, "/logout")
    for _ in range(6):
        r = post(ui, "/login", {"password": "wrong password"})
    assert r.status_code == 429
    r = post(ui, "/login", {"password": PASSWORD})
    assert r.status_code == 429  # even the right password waits


def test_session_id_changes_at_sign_in(client):
    client.get("/setup")
    before = client.cookies.get("usas_session")
    sign_up(client)
    assert client.cookies.get("usas_session") not in (None, before)


def test_change_password(ui, settings):
    other = TestClient(ui.app, base_url="http://localhost")
    post(other, "/login", {"password": PASSWORD})
    assert other.get("/servers").url.path == "/servers"
    r = post(ui, "/account", {"current": "nope", "password": "a new long password", "confirm": "a new long password"})
    assert r.status_code == 422 and "current password is wrong" in r.json()["error"]
    r = post(ui, "/account", {"current": PASSWORD, "password": "short", "confirm": "short"})
    assert r.status_code == 422
    r = post(ui, "/account", {"current": PASSWORD, "password": "a new long password",
                              "confirm": "a new long password"})
    assert "Password changed" in r.json()["message"]
    assert other.get("/servers").url.path == "/login"
    assert ui.get("/servers").url.path == "/servers"


# --- Guards ------------------------------------------------------------------------------------------------


def test_csrf_token_is_required(ui):
    r = ui.post("/api/proxmox", data={"action": "save", **PROXMOX})
    assert r.status_code == 403 and "form expired" in r.json()["error"]
    r = ui.post("/api/proxmox", data={"action": "save", **PROXMOX}, headers={"X-CSRF-Token": "forged"})
    assert r.status_code == 403
    # A token in the form, as a page on another site could send it, isn't enough: it must be the header.
    r = ui.post("/api/proxmox", data={"csrf_token": csrf(ui), "action": "save", **PROXMOX})
    assert r.status_code == 403
    assert ui.app_state.store.load().values == {}


def test_cross_site_posts_are_refused(ui):
    headers = {"X-CSRF-Token": csrf(ui)}
    r = ui.post("/api/proxmox", headers={**headers, "Origin": "http://evil.example"})
    assert r.status_code == 403 and "Cross-site" in r.text
    r = ui.post("/api/proxmox", headers={**headers, "Origin": "null"})
    assert r.status_code == 403
    r = ui.post("/api/proxmox", headers={**headers, "Sec-Fetch-Site": "cross-site"})
    assert r.status_code == 403
    # What a browser sends for the app's own posts.
    r = ui.post("/api/proxmox", data={"action": "remove-ca"},
                headers={**headers, "Origin": "http://localhost", "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200 and "was removed" in r.json()["message"]


def test_old_form_posts_are_gone(ui):
    # The pages only answer GET; their forms post to /api/<page>.
    assert ui.post("/proxmox", data={"action": "save"}, headers={"X-CSRF-Token": csrf(ui)}).status_code == 405


def test_unknown_host_names_are_refused(settings):
    c, _ = make_client(settings, base_url="http://attacker.example")
    r = c.get("/")
    assert r.status_code == 400 and "USAS_ALLOWED_HOSTS" in r.text
    assert c.get("/api/session").status_code == 400


def test_other_host_names_need_https(settings):
    s = replace(settings, allowed_hosts=("usas.example.lan",) + settings.allowed_hosts)
    c, _ = make_client(s, base_url="http://usas.example.lan")
    assert c.get("/").status_code == 400
    c, _ = make_client(s, base_url="https://usas.example.lan")
    r = c.get("/setup")
    assert r.status_code == 200
    cookie = r.headers["set-cookie"]
    assert cookie.startswith("__Host-usas_session=") and "Secure" in cookie and "HttpOnly" in cookie
    assert "SameSite=strict" in cookie or "SameSite=Strict" in cookie


def test_ipv6_loopback_is_allowed(settings):
    c, _ = make_client(settings, base_url="http://[::1]:8080")
    assert c.get("/healthz").text == "ok"


def test_security_headers(client):
    cookie = client.get("/setup").headers["set-cookie"]
    assert "HttpOnly" in cookie and "Secure" not in cookie  # plain HTTP on localhost (Safari drops Secure there)
    for path in ("/setup", "/api/session"):
        r = client.get(path)
        csp = r.headers["content-security-policy"]
        assert "script-src 'self'" in csp and "style-src 'self'" in csp and "font-src 'self'" in csp
        assert "frame-ancestors 'none'" in csp and "unsafe-inline" not in csp and "unsafe-eval" not in csp
        assert r.headers["x-frame-options"] == "DENY" and r.headers["x-content-type-options"] == "nosniff"
        assert r.headers["cache-control"] == "no-store" and r.headers["referrer-policy"] == "same-origin"
    assert client.get("/static/favicon.svg").headers["cache-control"].startswith("private")
    assert "set-cookie" not in client.get("/healthz").headers


def test_api_answers_json_only_to_the_same_site(ui):
    r = get(ui, "/api/overview")
    assert r.headers["content-type"].startswith("application/json")
    assert "access-control-allow-origin" not in r.headers
    r = ui.options("/api/proxmox", headers={"Origin": "http://evil.example", "Access-Control-Request-Method": "POST",
                                             "Access-Control-Request-Headers": "x-csrf-token"})
    assert "access-control-allow-origin" not in r.headers


def test_favicon_needs_no_sign_in(client):
    for path in ("/static/favicon.svg", "/favicon.ico"):
        r = client.get(path)
        assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
        assert r.text.startswith("<svg") and "set-cookie" not in r.headers
        assert r.headers["cache-control"].startswith("private") and "default-src 'none'" in r.headers[
            "content-security-policy"]
    page = client.get("/setup").text
    assert f'<link rel="icon" href="{m.asset_urls(m.HERE / "static")["favicon.svg"]}" type="image/svg+xml">' in page


def test_asset_urls_carry_a_hash_of_the_contents(tmp_path):
    urls = m.asset_urls(m.HERE / "static")
    assert re.fullmatch(r"/static/favicon\.svg\?v=[0-9a-f]{12}", urls["favicon.svg"])
    (tmp_path / "favicon.svg").write_text("old")
    before = m.asset_urls(tmp_path)
    (tmp_path / "favicon.svg").write_text("new")
    assert m.asset_urls(tmp_path) != before


def test_the_shell_links_the_built_app(client, tmp_path, monkeypatch):
    app_dir = tmp_path / "static" / "app"
    (app_dir / ".vite").mkdir(parents=True)
    (app_dir / ".vite" / "manifest.json").write_text(json.dumps({
        "src/main.tsx": {"file": "assets/main-abc123.js", "css": ["assets/main-def456.css"], "isEntry": True}}))
    assert m.frontend_assets(app_dir) == {"js": "/static/app/assets/main-abc123.js",
                                          "css": ["/static/app/assets/main-def456.css"]}
    monkeypatch.setattr(m, "HERE", tmp_path)
    (tmp_path / "templates").symlink_to(m.Path(m.__file__).parent / "templates")
    (tmp_path / "static" / "favicon.svg").write_text("<svg/>")
    c, _ = make_client(client.app_state.settings)
    page = c.get("/setup").text
    assert '<script type="module" src="/static/app/assets/main-abc123.js"></script>' in page
    assert '<link rel="stylesheet" href="/static/app/assets/main-def456.css">' in page
    assert "isn't built" not in page


def test_the_shell_without_a_build(tmp_path):
    assert m.frontend_assets(tmp_path) is None
    (tmp_path / ".vite").mkdir()
    (tmp_path / ".vite" / "manifest.json").write_text("{not json")
    assert m.frontend_assets(tmp_path) is None
    (tmp_path / ".vite" / "manifest.json").write_text('{"other.ts": {}}')
    assert m.frontend_assets(tmp_path) is None


def test_the_shell(client, monkeypatch):
    monkeypatch.setattr(m, "frontend_assets", lambda app_dir: None)
    r = client.get("/setup")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    page = r.text
    assert '<html lang="en" data-theme="dark">' in page and "<title>Set up · USAS</title>" in page
    assert f'data-csrf="{csrf(client)}"' in page
    assert "needs JavaScript" in page and "isn't built" in page


def test_version_comes_from_the_environment(client, monkeypatch):
    import usas_web

    assert f'data-version="{usas_web.__version__}"' in client.get("/setup").text
    assert client.get("/api/session").json()["version"] == usas_web.__version__
    try:
        monkeypatch.setenv("USAS_VERSION", " 1.2.3 ")
        assert importlib.reload(usas_web).__version__ == "1.2.3"
        monkeypatch.setenv("USAS_VERSION", "")
        assert importlib.reload(usas_web).__version__ == "dev"
    finally:
        monkeypatch.undo()
        importlib.reload(usas_web)


def test_forced_secure_cookies(settings):
    c, _ = make_client(replace(settings, secure_cookies="true"))
    assert "Secure" in c.get("/setup").headers["set-cookie"]


# --- Theme --------------------------------------------------------------------------------------------------


def test_dark_is_the_default_theme(client):
    assert 'data-theme="dark"' in client.get("/setup").text
    assert '<meta name="color-scheme" content="dark">' in client.get("/setup").text
    assert client.get("/api/session").json()["theme"] == "dark"


@pytest.mark.parametrize("theme, scheme", [("light", "light"), ("system", "dark light"), ("dark", "dark")])
def test_the_theme_is_remembered(client, theme, scheme):
    r = post(client, "/theme", {"theme": theme})
    assert r.status_code == 200 and r.json()["theme"] == theme
    cookie = r.headers["set-cookie"]
    assert cookie.startswith(f"usas_theme={theme};") and "HttpOnly" in cookie and "Max-Age=" in cookie
    assert "SameSite=strict" in cookie or "SameSite=Strict" in cookie
    page = client.get("/setup").text
    assert f'data-theme="{theme}"' in page and f'<meta name="color-scheme" content="{scheme}">' in page
    assert client.get("/api/session").json()["theme"] == theme


def test_problems_send_only_their_message(ui, monkeypatch):
    from usas_web.problems import Problem

    class Wrapped(RemoteProblem):
        pass

    def failing(*args):
        try:
            raise OSError("/internal/path: permission denied")
        except OSError as inner:
            raise Wrapped("Couldn't connect to pve.example.lan:8006.") from inner

    monkeypatch.setattr(m, "test_proxmox", failing)
    r = post(ui, "/proxmox", {"action": "test", **PROXMOX})
    assert r.json() == {"test_error": "Couldn't connect to pve.example.lan:8006."}
    assert issubclass(KeyProblem, Problem) and issubclass(RemoteProblem, Problem)


def test_the_theme_needs_a_known_value_and_the_token(client):
    r = post(client, "/theme", {"theme": "neon"})
    assert r.status_code == 422 and "set-cookie" not in r.headers or "usas_theme" not in r.headers.get("set-cookie", "")
    assert client.post("/api/theme", data={"theme": "light"}).status_code == 403
    client.cookies.set("usas_theme", "<script>")
    assert 'data-theme="dark"' in client.get("/setup").text


def test_the_theme_cookie_is_secure_over_https(settings):
    s = replace(settings, allowed_hosts=("usas.example.lan",) + settings.allowed_hosts)
    c, _ = make_client(s, base_url="https://usas.example.lan")
    r = post(c, "/theme", {"theme": "light"})
    assert "Secure" in r.headers["set-cookie"]


# --- Pages and sections ----------------------------------------------------------------------------------


def test_every_page_answers_with_the_shell(ui):
    for path, title in m.PAGES.items():
        r = ui.get(path)
        assert r.status_code == 200 and r.url.path == path, path
        assert f"<title>{title} · USAS</title>" in r.text and f"<h1>{title}</h1>" in r.text


def test_every_api_needs_sign_in(ui):
    for path in API:
        assert get(ui, path).status_code == 200, path
    post(ui, "/logout")
    for path in API:
        r = get(ui, path)
        assert r.status_code == 401 and r.json()["redirect"].startswith("/login"), path
    for path in ["/proxmox", "/defaults", "/hardening", "/servers", "/ssh", "/run", "/account", "/runs/x/stop"]:
        assert post(ui, path, {}).status_code == 401, path


def test_overview_shows_the_steps(ui):
    data = get(ui, "/api/overview").json()
    assert [s["done"] for s in data["steps"]] == [False] * 5 and data["runs"] == []
    assert data["current_run"] is None and data["node"] == ""
    configure(ui)
    data = get(ui, "/api/overview").json()
    assert sum(s["done"] for s in data["steps"]) == 3  # the SSH key and the node's host key are still missing
    assert data["steps"][0] == {"label": "Proxmox API host, token and node", "done": True, "href": "/proxmox"}
    assert data["node"] == "pve-1"


def test_section_fields_describe_the_form(ui):
    data = get(ui, "/api/proxmox").json()
    assert data["title"] == "Proxmox API"
    fields = {f["name"]: f for f in data["fields"]}
    assert list(fields)[:3] == ["pve_api_host", "pve_api_port", "pve_api_user"]
    assert fields["pve_api_port"]["default"] == "8006" and fields["pve_api_port"]["kind"] == "int"
    assert fields["pve_api_token_secret"] == {**fields["pve_api_token_secret"], "kind": "secret", "saved": False,
                                              "variable": "vault_pve_api_token_secret", "default": None}
    assert fields["pve_efidisk_format"]["choices"] == ["raw", "qcow2"]
    assert fields["pve_api_timeout"]["advanced"] is True and fields["pve_api_timeout"]["default"] == "60"
    assert data["values"]["pve_validate_certs"] is True and data["values"]["pve_api_port"] == "8006"
    assert data["cluster"] == {} and data["ca"] == []


def test_proxmox_save_and_secrets(ui, settings):
    r = post(ui, "/proxmox", {"action": "save", **PROXMOX})
    assert r.status_code == 200 and r.json()["message"] == "Saved the Proxmox settings."
    data = get(ui, "/api/proxmox").json()
    assert TOKEN_SECRET not in json.dumps(data)
    assert data["values"]["pve_api_token_secret"] == "" and data["values"]["pve_api_token_id"] == "automation"
    assert {f["name"]: f for f in data["fields"]}["pve_api_token_secret"]["saved"] is True
    # Leaving the secret empty keeps it.
    r = post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_api_token_secret": "", "pve_api_port": "8007"})
    assert r.status_code == 200
    store = ui.app_state.store
    assert store.read_secrets()["vault_pve_api_token_secret"] == TOKEN_SECRET
    assert store.load().values["pve_api_port"] == 8007


def test_proxmox_errors(ui):
    r = post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_api_host": "", "pve_api_token_secret": "",
                              "pve_api_port": "99999", "pve_node": "bad node"})
    assert r.status_code == 422
    errors = r.json()["errors"]
    assert set(errors) == {"pve_api_host", "pve_api_token_secret", "pve_api_port", "pve_node"}
    assert ui.app_state.store.load().values == {}


def test_proxmox_connection_test(ui, monkeypatch):
    seen = {}

    def fake(host, port, user, token_id, secret, validate, ca):
        seen.update(host=host, port=port, token_id=token_id, secret=secret, validate=validate)
        return PveResult(version="9.1.1", nodes=["pve-1", "pve-2"])

    monkeypatch.setattr(m, "test_proxmox", fake)
    r = post(ui, "/proxmox", {"action": "test", **PROXMOX, "pve_node": ""})  # the node isn't needed for a test
    data = r.json()
    assert r.status_code == 200 and "Connected to Proxmox VE 9.1.1." in data["message"]
    assert "Nodes: pve-1, pve-2" in data["message"] and "Nothing was saved yet" in data["message"]
    assert data["test_result"] == {"version": "9.1.1", "cluster": "", "nodes": ["pve-1", "pve-2"], "iso_storages": [],
                                 "import_storages": None}
    assert seen == {"host": "pve.example.lan", "port": 8006, "token_id": "automation", "secret": TOKEN_SECRET,
                    "validate": True}
    assert TOKEN_SECRET not in r.text
    assert ui.app_state.store.load().values == {}  # a test saves nothing
    r = post(ui, "/proxmox", {"action": "test", **PROXMOX, "pve_node": "pve-9"})
    assert "isn't one of them" in r.json()["message"]

    def failing(*args):
        raise RemoteProblem("Proxmox refused the token (401).")

    monkeypatch.setattr(m, "test_proxmox", failing)
    r = post(ui, "/proxmox", {"action": "test", **PROXMOX})
    assert r.status_code == 200 and "refused the token" in r.json()["test_error"]
    r = post(ui, "/proxmox", {"action": "test", **PROXMOX, "pve_api_host": "bad host"})
    assert r.status_code == 422 and "pve_api_host" in r.json()["errors"]


def test_proxmox_ca(ui, monkeypatch, settings):
    from .test_sshkeys import make_ca

    r = post(ui, "/proxmox", {"action": "save-ca", "ca_pem": make_ca()})
    assert "Saved the CA certificate CN=Proxmox Virtual Environment" in r.json()["message"]
    assert settings.ca_bundle.exists()
    ca = get(ui, "/api/proxmox").json()["ca"]
    assert len(ca) == 1 and ca[0]["subject"].startswith("CN=Proxmox Virtual Environment")
    r = post(ui, "/proxmox", {"action": "save-ca", "ca_pem": "junk"})
    assert r.status_code == 422 and "PEM certificate" in r.json()["ca_error"]
    users = []
    monkeypatch.setattr(ui.app_state.keys, "fetch_ca", lambda host, user: users.append(user) or make_ca())
    r = post(ui, "/proxmox", {"action": "fetch-ca"})
    assert "Saved the CA certificate" in r.json()["message"] and users == ["root"]
    r = post(ui, "/proxmox", {"action": "remove-ca"})
    assert "was removed" in r.json()["message"] and not settings.ca_bundle.exists()


def test_defaults_save_and_preview(ui, keys_server):
    r = post(ui, "/defaults", {"action": "save", **DEFAULTS})
    assert r.json()["message"] == "Saved the defaults."
    data = get(ui, "/api/defaults").json()
    assert "admin pass {{ x }}" not in json.dumps(data)
    assert data["values"]["net_dns"] == "10.0.0.1\n1.1.1.1" and data["authorize_ui_key"] is True
    assert "Europe/Berlin" in data["timezones"] and data["ui_key"] == ""
    config = ui.app_state.store.load()
    assert config.values["net_dns"] == ["10.0.0.1", "1.1.1.1"] and config.values["timezone"] == "Europe/Berlin"
    key = f"{EXTRA_KEY} laptop"
    r = post(ui, "/defaults", {"action": "preview", "github_user": "octocat", "admin_extra_ssh_keys": key,
                               "github_keys_url": "https://github.com/{{ github_user }}.keys"})
    data = r.json()["keys"]
    assert keys_server.urls[-1] == "https://github.com/octocat.keys" and data["github_user"] == "octocat"
    assert [(k["comment"], k["source"]) for k in data["keys"]] == [("octocat@laptop", "github"), ("laptop", "extra")]
    assert data["keys"][0]["fingerprint"] == GITHUB_FINGERPRINT and data["error"] == ""
    assert data["sources"] == ["github", "extra"] and data["downloaded"] == 1
    # The keys URL's default when the field is left out, as the inventory leaves it.
    r = post(ui, "/defaults", {"action": "preview", "github_user": "octocat"})
    assert keys_server.urls[-1] == "https://github.com/octocat.keys" and r.json()["keys"]["downloaded"] == 1
    # No keys on GitHub: the extra keys are what the servers would get.
    keys_server.body = ""
    r = post(ui, "/defaults", {"action": "preview", "github_user": "octocat", "admin_extra_ssh_keys": key})
    data = r.json()["keys"]
    assert data["downloaded"] == 0 and [k["source"] for k in data["keys"]] == ["extra"]
    # No GitHub user: nothing is downloaded, and the extra keys are enough.
    asked = len(keys_server.urls)
    r = post(ui, "/defaults", {"action": "preview", "github_user": "", "admin_extra_ssh_keys": key})
    data = r.json()["keys"]
    assert len(keys_server.urls) == asked and data["url"] == "" and data["downloaded"] is None
    assert [k["comment"] for k in data["keys"]] == ["laptop"]
    r = post(ui, "/defaults", {"action": "preview", "github_user": "not a user"})
    assert r.status_code == 422 and "github_user" in r.json()["errors"]
    keys_server.error = "No such GitHub user."
    r = post(ui, "/defaults", {"action": "preview", "github_user": "nobody"})
    assert r.json()["keys"]["error"] == "No such GitHub user." and r.json()["keys"]["keys"] == []


def test_defaults_preview_lists_the_ui_key_once(ui, keys_server):
    ui.app_state.keys.generate()
    ui_key = ui.app_state.keys.public_key()
    keys_server.body = f"{GITHUB_KEY}\n{ui_key.rsplit(' ', 1)[0]} published\n"
    r = post(ui, "/defaults", {"action": "preview", "github_user": "octocat", "authorize_ui_key": "on",
                               "admin_extra_ssh_keys": f"{GITHUB_KEY.rsplit(' ', 1)[0]} again"})
    data = r.json()["keys"]
    # Each key once, by its type and key material; the later entry's comment is kept.
    assert [(k["comment"], k["source"]) for k in data["keys"]] == [
        ("again", "extra"), ("ubuntu-server-auto-setup-webui", "ui")]
    r = post(ui, "/defaults", {"action": "preview", "github_user": "octocat"})  # not authorized onto the servers
    assert [k["source"] for k in r.json()["keys"]["keys"]] == ["github", "github"]


def test_defaults_save_shows_the_keys_when_they_change(ui, keys_server):
    r = post(ui, "/defaults", {"action": "save", **DEFAULTS})
    assert r.json()["keys"]["keys"][0]["fingerprint"] == GITHUB_FINGERPRINT
    asked = len(keys_server.urls)
    # The same keys settings: nothing to show, nothing downloaded.
    r = post(ui, "/defaults", {"action": "save", **DEFAULTS, "timezone": "Etc/UTC"})
    assert "keys" not in r.json() and len(keys_server.urls) == asked
    r = post(ui, "/defaults", {"action": "save", **DEFAULTS, "admin_extra_ssh_keys": f"{EXTRA_KEY} laptop"})
    assert [k["source"] for k in r.json()["keys"]["keys"]] == ["github", "extra"]
    assert len(keys_server.urls) == asked  # the download of a moment ago is shown again
    # A download that fails doesn't fail the Save: the reply says why.
    keys_server.error = "github.com answered “too many requests” (HTTP 429): wait a few minutes, then try again."
    r = post(ui, "/defaults", {"action": "save", **DEFAULTS, "github_user": "octocat2"})
    assert r.status_code == 200 and r.json()["message"] == "Saved the defaults."
    assert "HTTP 429" in r.json()["keys"]["error"] and ui.app_state.store.load().values["github_user"] == "octocat2"
    r = post(ui, "/defaults", {"action": "save", **DEFAULTS, "github_keys_url": "http://mirror.lan/{{ github_user }}"})
    assert keys_server.urls[-1] == "http://mirror.lan/octocat"


def test_defaults_errors(ui):
    r = post(ui, "/defaults", {"action": "save", **DEFAULTS, "timezone": "Mars/Olympus", "admin_password": "",
                               "net_gateway": "10.0.0.256", "admin_user": "Admin"})
    assert r.status_code == 422
    errors = r.json()["errors"]
    assert "time zone" in errors["timezone"] and "Admin password is required" in errors["admin_password"]
    assert "Gateway isn't" in errors["net_gateway"] and "Admin user isn't" in errors["admin_user"]


ENCRYPTION = {**DEFAULTS, "vm_secure_boot": "on", "vm_disk_encryption": "on",
              "vm_disk_passphrase": "correct horse battery staple"}


def test_disk_encryption(ui, settings):
    r = post(ui, "/defaults", {"action": "save", **ENCRYPTION})
    assert r.json()["message"] == "Saved the defaults."
    store = ui.app_state.store
    assert store.load().values["vm_disk_encryption"] is True
    assert store.read_secrets()["vault_disk_passphrase"] == ENCRYPTION["vm_disk_passphrase"]
    text = settings.inventory_file.read_text()
    assert "vm_disk_encryption: true" in text and "vm_disk_passphrase: '{{ vault_disk_passphrase }}'" in text
    assert ENCRYPTION["vm_disk_passphrase"] not in text
    # Never sent back: the page only says a value is saved.
    data = get(ui, "/api/defaults").json()
    assert ENCRYPTION["vm_disk_passphrase"] not in json.dumps(data) and data["values"]["vm_disk_passphrase"] == ""
    fields = {f["name"]: f for f in data["fields"]}
    assert fields["vm_disk_passphrase"]["saved"] is True and fields["vm_disk_encryption"]["advanced"] is False
    # Leaving it empty keeps it; removing it while encryption is on is refused.
    assert post(ui, "/defaults", {"action": "save", **ENCRYPTION, "vm_disk_passphrase": ""}).status_code == 200
    assert store.read_secrets()["vault_disk_passphrase"] == ENCRYPTION["vm_disk_passphrase"]
    r = post(ui, "/defaults", {"action": "save", **ENCRYPTION, "vm_disk_passphrase": "",
                               "vm_disk_passphrase__clear": "on"})
    assert r.status_code == 422 and "Set a disk passphrase" in r.json()["errors"]["vm_disk_passphrase"]
    # Turned off, the passphrase can go, and the inventory no longer refers to it.
    off = {k: v for k, v in ENCRYPTION.items() if k != "vm_disk_encryption"}
    r = post(ui, "/defaults", {"action": "save", **off, "vm_disk_passphrase": "", "vm_disk_passphrase__clear": "on"})
    assert r.status_code == 200 and "vault_disk_passphrase" not in store.read_secrets()
    assert "vm_disk_encryption" not in settings.inventory_file.read_text()
    assert "vm_disk_passphrase" not in settings.inventory_file.read_text()


def test_disk_encryption_needs_secure_boot_lvm_and_a_passphrase(ui):
    form = {**ENCRYPTION, "autoinstall_storage_layout": "direct", "vm_disk_passphrase": ""}
    form.pop("vm_secure_boot")
    r = post(ui, "/defaults", {"action": "save", **form})
    assert r.status_code == 422
    errors = r.json()["errors"]
    assert errors["vm_disk_encryption"] == ("Encrypting the root disk needs Secure Boot keys (under Installation, "
                                            "More settings) and the lvm or lvm-split disk layout.")
    assert "Set a disk passphrase" in errors["vm_disk_passphrase"]
    assert "vm_disk_encryption" not in ui.app_state.store.load().values  # nothing was saved


SPLIT = {**DEFAULTS, "autoinstall_storage_layout": "lvm-split"}


def test_lvm_split_layout_and_its_volume_sizes(ui, settings):
    data = get(ui, "/api/defaults").json()
    fields = {f["name"]: f for f in data["fields"]}
    # The layouts and the sizes' default come from the role.
    assert fields["autoinstall_storage_layout"]["choices"] == ["lvm", "lvm-split", "direct", "zfs"]
    assert fields["autoinstall_lvm_volumes"]["default"] == ("root 10, var 6, var_log 3, var_log_audit 1, tmp 2, "
                                                            "home 2, swap 2")
    assert data["values"]["autoinstall_lvm_volumes"] == fields["autoinstall_lvm_volumes"]["default"]
    assert fields["autoinstall_tmp_noexec"]["kind"] == "bool" and data["values"]["autoinstall_tmp_noexec"] is True
    # Saved in the role's order, as whole numbers, with /tmp noexec off.
    form = {**SPLIT, "autoinstall_lvm_volumes": "swap 1,\n var 8, root 12", "autoinstall_tmp_noexec": ""}
    r = post(ui, "/defaults", {"action": "save", **form})
    assert r.status_code == 200, r.json()
    inventory = load_yaml(settings.inventory_file.read_text())["all"]["vars"]
    assert inventory["autoinstall_storage_layout"] == "lvm-split"
    assert list(inventory["autoinstall_lvm_volumes"].items()) == [("root", 12), ("var", 8), ("swap", 1)]
    assert inventory["autoinstall_tmp_noexec"] is False
    assert get(ui, "/api/defaults").json()["values"]["autoinstall_lvm_volumes"] == "root 12, var 8, swap 1"
    # Left empty, the role's defaults apply and the inventory doesn't set them.
    assert post(ui, "/defaults", {"action": "save", **SPLIT, "autoinstall_lvm_volumes": ""}).status_code == 200
    assert "autoinstall_lvm_volumes" not in settings.inventory_file.read_text()
    assert "autoinstall_tmp_noexec" not in settings.inventory_file.read_text()


@pytest.mark.parametrize(("sizes", "message"), [
    ("var 6", "Give root (/) a size"),
    ("root 4", "root needs at least 5 GB"),
    ("root 10, opt 2", "the folders are root, var, var_log, var_log_audit, tmp, home, swap"),
    ("root 10, var 0", "whole number of GB, at least 1"),
    ("root 10, var 1.5", "whole number of GB, at least 1"),
    ("root 10G", "whole number of GB, at least 1"),
    ("root 10, root 12", "give root once"),
    ("root=10", "write a folder and its size in GB"),
    ("root 10 var 6", "write a folder and its size in GB"),
    ("root {{x}}", "whole number of GB, at least 1"),
])
def test_lvm_split_sizes_the_role_would_refuse_are_refused(ui, sizes, message):
    r = post(ui, "/defaults", {"action": "save", **SPLIT, "autoinstall_lvm_volumes": sizes})
    assert r.status_code == 422 and set(r.json()["errors"]) == {"autoinstall_lvm_volumes"}
    assert message in r.json()["errors"]["autoinstall_lvm_volumes"]
    assert "autoinstall_lvm_volumes" not in ui.app_state.store.load().values


def test_lvm_split_volumes_must_fit_each_servers_disk(ui):
    configure(ui, servers=2)  # web-00 and web-01, on the default 32 GB disk
    servers = {"server_count": "2", "servers-0-name": "web-00", "servers-0-ansible_host": "10.0.0.10",
               "servers-0-pve_vmid": "4000", "servers-1-name": "web-01", "servers-1-ansible_host": "10.0.0.11",
               "servers-1-pve_vmid": "4001"}
    # 26 GB of volumes and 4 for the boot partitions and headers fit 32 GB; 29 GB don't.
    assert post(ui, "/defaults", {"action": "save", **SPLIT}).status_code == 200
    r = post(ui, "/defaults", {"action": "save", **SPLIT, "autoinstall_lvm_volumes": "root 20, var 9"})
    assert r.status_code == 422 and r.json()["errors"] == {"autoinstall_lvm_volumes": (
        "web-00: The lvm-split volumes add up to 29 GB, and with the 4 GB the boot partitions and headers take, "
        "that's 33 GB: more than the 32 GB disk. Make the volumes smaller or the disk bigger.")}
    # Not with a bigger disk on each server; a server built from a cloud image keeps the vendor's layout.
    rows = {**servers, "servers-0-vm_disk_gb": "33", "servers-1-vm_install_method": "cloud_image"}
    assert post(ui, "/servers", rows).status_code == 200
    assert post(ui, "/defaults", {"action": "save", **SPLIT, "autoinstall_lvm_volumes": "root 20, var 9"}).status_code \
        == 200
    # The Servers page checks a server's disk against the saved sizes; the lvm layout needs no check.
    r = post(ui, "/servers", {**servers, "servers-0-vm_disk_gb": "32"})
    assert r.status_code == 422 and set(r.json()["errors"]) == {"servers-0-vm_disk_gb", "servers-1-vm_disk_gb"}
    assert "add up to 29 GB" in r.json()["errors"]["servers-0-vm_disk_gb"]
    assert post(ui, "/defaults", {"action": "save", **DEFAULTS}).status_code == 200
    assert post(ui, "/servers", {**servers, "servers-0-vm_disk_gb": "8"}).status_code == 200


def test_disk_encryption_with_the_lvm_split_layout(ui):
    r = post(ui, "/defaults", {"action": "save", **ENCRYPTION, "autoinstall_storage_layout": "lvm-split"})
    assert r.status_code == 200, r.json()
    assert ui.app_state.store.load().values["autoinstall_storage_layout"] == "lvm-split"


def test_lvm_split_sizes_set_by_hand_are_shown(ui, settings):
    """Sizes edited by hand in the inventory (as text, as a mapping of strings, or as something else) are shown as
    they are, and saved again in the field's format if they parse."""
    configure(ui)
    for value, shown in (("root 12, swap 1", "root 12, swap 1"), ({"root": "12", "home": 3}, "root 12, home 3"),
                         ({"root": "12G"}, "root 12G"), (["root"], '["root"]'), (12, "12")):
        inventory = load_yaml(settings.inventory_file.read_text())
        inventory["all"]["vars"]["autoinstall_lvm_volumes"] = value
        write_private(settings.inventory_file, dump_yaml(inventory))
        data = get(ui, "/api/defaults").json()
        assert data["values"]["autoinstall_lvm_volumes"] == shown
        r = post(ui, "/defaults", {"action": "save", **SPLIT, "autoinstall_lvm_volumes": shown})
        if isinstance(value, list | int) or value == {"root": "12G"}:
            assert r.status_code == 422 and "autoinstall_lvm_volumes" in r.json()["errors"], shown
            continue
        assert r.status_code == 200, shown
        written = load_yaml(settings.inventory_file.read_text())["all"]["vars"]["autoinstall_lvm_volumes"]
        assert written == ({"root": 12, "swap": 1} if isinstance(value, str) else {"root": 12, "home": 3})


def test_lvm_split_check_leaves_servers_with_settings_elsewhere_to_the_run(ui, settings):
    """A server whose layout, volume sizes, disk size or install method is also set outside the Defaults page and
    its row (host_vars/, group_vars/, a group in the inventory, an encrypted file) isn't checked: the role's own
    check stops a bad size before anything is created, and the web UI doesn't guess which value Ansible uses."""
    configure(ui, servers=2)
    folder = settings.inventory_file.parent
    big = {**SPLIT, "autoinstall_lvm_volumes": "root 20, var 9"}  # 33 GB with the boot partitions: not on 32

    def refused() -> set[str]:
        """The servers named in the Defaults page's refusal of the big volumes."""
        r = post(ui, "/defaults", {"action": "save", **big})
        if r.status_code == 200:
            return set()
        assert r.status_code == 422 and set(r.json()["errors"]) == {"autoinstall_lvm_volumes"}, r.json()
        return {r.json()["errors"]["autoinstall_lvm_volumes"].split(":")[0]}

    def write(path, text):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    assert refused() == {"web-00"}
    for path, text in [
            ("host_vars/web-00.yml", "autoinstall_lvm_volumes: {root: 10}\n"),
            ("host_vars/web-00", "vm_disk_gb: 64\n"),
            ("host_vars/web-00/disk/size.yaml", "vm_disk_gb: 64\n"),
            ("host_vars/web-00/vault.yml", "$ANSIBLE_VAULT;1.1;AES256\n6162\n"),
            ("group_vars/all/layout.yml", "autoinstall_storage_layout: lvm\n"),
            ("group_vars/servers.yml", "vm_install_method: cloud_image\n")]:
        write(folder / path, text)
        # web-00 is left to the run; web-01 is still checked, unless the file applies to every server.
        assert refused() == (set() if path.startswith("group_vars") else {"web-01"}), path
        (folder / path).unlink()
    # Other variables there, or the same ones for another server or for a group it isn't in, don't matter.
    write(folder / "host_vars/web-00.yml", "vm_cores: 4\n")
    write(folder / "host_vars/web-09.yml", "vm_disk_gb: 64\n")
    write(folder / "group_vars/k8s_other.yml", "vm_disk_gb: 64\n")
    assert refused() == {"web-00"}
    # A Kubernetes cluster's vars, its member group's, or the member group's entry for the server.
    for cluster in ({"vars": {"vm_disk_gb": 64}, "children": {"k8s_lab_servers": {"hosts": {"web-00": {}}}}},
                    {"children": {"k8s_lab_servers": {"vars": {"autoinstall_lvm_volumes": {"root": 5}},
                                                      "hosts": {"web-00": {}}}}},
                    {"children": {"k8s_lab_servers": {"hosts": {"web-00": {"vm_disk_gb": 64}}}}}):
        inventory = load_yaml(settings.inventory_file.read_text())
        inventory["all"]["children"]["servers"]["children"] = {"k8s_lab": cluster}
        write_private(settings.inventory_file, dump_yaml(inventory))
        assert refused() == {"web-01"}, cluster
        assert post(ui, "/defaults", {"action": "save", **DEFAULTS}).status_code == 200
        inventory = load_yaml(settings.inventory_file.read_text())
        inventory["all"]["children"]["servers"].pop("children", None)
        write_private(settings.inventory_file, dump_yaml(inventory))
    # Set by hand in the server's own entry, besides its row's variables.
    inventory = load_yaml(settings.inventory_file.read_text())
    inventory["all"]["children"]["servers"]["hosts"]["web-00"]["autoinstall_lvm_volumes"] = {"root": 5}
    write_private(settings.inventory_file, dump_yaml(inventory))
    assert refused() == {"web-01"}


def test_lvm_split_check_with_templates(ui, settings):
    """A template in the disk size or the volume sizes skips only the sum; the volume rules are still checked
    whenever the volumes aren't a template. A template layout or install method leaves the server to the run."""
    configure(ui)
    rows = {"server_count": "1", "servers-0-name": "web-00", "servers-0-ansible_host": "10.0.0.10",
            "servers-0-pve_vmid": "4000"}

    def servers_page(**all_vars):
        inventory = load_yaml(settings.inventory_file.read_text())
        inventory["all"]["vars"].update({"autoinstall_storage_layout": "lvm-split", **all_vars})
        write_private(settings.inventory_file, dump_yaml(inventory))
        r = post(ui, "/servers", rows)
        return r.json().get("errors", {}).get("servers-0-vm_disk_gb", "") if r.status_code == 422 else ""

    assert "add up to 30 GB" in servers_page(autoinstall_lvm_volumes={"root": 30})
    assert "root needs at least 5 GB" in servers_page(autoinstall_lvm_volumes={"root": 4})
    assert servers_page(autoinstall_lvm_volumes="{{ volumes }}") == ""
    assert servers_page(autoinstall_lvm_volumes={"root": 30, "var": "{{ v }}"}) == ""
    assert servers_page(autoinstall_lvm_volumes={"root": 30}, autoinstall_storage_layout="{{ layout }}") == ""
    # vm_disk_gb in all's vars isn't the Defaults page's: the server is left to the run.
    assert servers_page(autoinstall_lvm_volumes={"root": 30}, vm_disk_gb=40) == ""
    # A disk size written as a template in the server's own entry skips only the sum (the Defaults page's check
    # reads the saved servers).
    inventory = load_yaml(settings.inventory_file.read_text())
    inventory["all"]["vars"].pop("vm_disk_gb", None)
    inventory["all"]["children"]["servers"]["hosts"]["web-00"]["vm_disk_gb"] = "{{ disk }}"
    write_private(settings.inventory_file, dump_yaml(inventory))
    assert post(ui, "/defaults", {"action": "save", **SPLIT, "autoinstall_lvm_volumes": "root 30"}).status_code == 200
    inventory["all"]["children"]["servers"]["hosts"]["web-00"]["vm_disk_gb"] = 24
    write_private(settings.inventory_file, dump_yaml(inventory))
    r = post(ui, "/defaults", {"action": "save", **SPLIT, "autoinstall_lvm_volumes": "root 30"})
    assert r.status_code == 422 and "more than the 24 GB disk" in r.json()["errors"]["autoinstall_lvm_volumes"]


@pytest.mark.parametrize(("value", "shown"), [("", '""'), ("  ", '"  "'), (None, "null"), ({}, "{}"), ([], "[]"),
                                              (False, "false")])
def test_lvm_split_volumes_set_empty_by_hand_are_refused(ui, settings, value, shown):
    """Only volume sizes not set at all are the role's defaults: an empty or other value the role would refuse,
    set by hand, is shown as written and refused on save (on the field on the Defaults page), never checked as
    if it were the defaults."""
    configure(ui)
    inventory = load_yaml(settings.inventory_file.read_text())
    inventory["all"]["vars"].update(autoinstall_storage_layout="lvm-split", autoinstall_lvm_volumes=value)
    write_private(settings.inventory_file, dump_yaml(inventory))
    assert get(ui, "/api/defaults").json()["values"]["autoinstall_lvm_volumes"] == shown
    r = post(ui, "/defaults", {"action": "save", **SPLIT, "autoinstall_lvm_volumes": shown})
    assert r.status_code == 422 and set(r.json()["errors"]) == {"autoinstall_lvm_volumes"}
    rows = {"server_count": "1", "servers-0-name": "web-00", "servers-0-ansible_host": "10.0.0.10",
            "servers-0-pve_vmid": "4000"}
    r = post(ui, "/servers", rows)
    assert r.status_code == 422
    assert r.json()["errors"]["servers-0-vm_disk_gb"].startswith("The lvm-split volume sizes would be refused: ")
    # Cleared on the page, the field takes the role's defaults.
    assert post(ui, "/defaults", {"action": "save", **SPLIT, "autoinstall_lvm_volumes": ""}).status_code == 200
    assert "autoinstall_lvm_volumes" not in load_yaml(settings.inventory_file.read_text())["all"]["vars"]


@pytest.mark.parametrize("value", [{"root": "12G"}, {"root": 10, "opt": 2}, {"var": 6}, {"root": 4}, {"root": True},
                                   {"root": 10.5}, {"root": 10, "var": 0}, ["root"], "root 10"])
def test_lvm_split_volumes_the_role_would_refuse_are_not_kept(ui, settings, value):
    """Volume sizes set by hand that the role would refuse stop a save of the lvm-split layout, and the Servers
    page's, rather than being kept for the run to refuse."""
    configure(ui)
    inventory = load_yaml(settings.inventory_file.read_text())
    inventory["all"]["vars"].update(autoinstall_storage_layout="lvm-split", autoinstall_lvm_volumes=value)
    write_private(settings.inventory_file, dump_yaml(inventory))
    rows = {"server_count": "1", "servers-0-name": "web-00", "servers-0-ansible_host": "10.0.0.10",
            "servers-0-pve_vmid": "4000"}
    r = post(ui, "/servers", rows)
    assert r.status_code == 422, value
    assert r.json()["errors"]["servers-0-vm_disk_gb"].startswith("The lvm-split volume sizes would be refused: ")
    assert post(ui, "/servers", {**rows, "servers-0-vm_install_method": "cloud_image"}).status_code == 200


@pytest.mark.parametrize("passphrase", ["too short", "has {{ braces }} in it", "tab\there is not ok",
                                        "ünïcödé passphrase", "x" * 513])
def test_disk_passphrases_the_role_would_refuse_are_refused(ui, passphrase):
    r = post(ui, "/defaults", {"action": "save", **ENCRYPTION, "vm_disk_passphrase": passphrase})
    assert r.status_code == 422 and set(r.json()["errors"]) == {"vm_disk_passphrase"}
    assert "12 to 512 printable ASCII" in r.json()["errors"]["vm_disk_passphrase"]
    assert "vault_disk_passphrase" not in ui.app_state.store.read_secrets()


def test_hardening(ui):
    r = post(ui, "/hardening", {**HARDENING, "ssh_port": "2222", "firewall_allow": "443/tcp\n9100/tcp from 10.0.0.0/8"})
    assert r.json()["message"] == "Saved the hardening settings."
    values = ui.app_state.store.load().values
    assert values["ssh_port"] == 2222 and len(values["firewall_allow"]) == 2
    assert "9100/tcp from 10.0.0.0/8" in get(ui, "/api/hardening").json()["values"]["firewall_allow"]
    r = post(ui, "/hardening", {**HARDENING, "ssh_allow_users": "deploy"})
    assert r.status_code == 422 and "Add the admin user (sysadmin)" in r.json()["errors"]["ssh_allow_users"]
    r = post(ui, "/hardening", {**HARDENING, "fail2ban_ignoreip": "10.0.0.0/8 enabled=false", "firewall_allow": "x"})
    assert r.status_code == 422 and len(r.json()["errors"]) == 2


EXTRAS = {
    "hardening_sysctl_enabled": "on", "hardening_auditd_enabled": "on", "hardening_apparmor_enabled": "on",
    "unattended_upgrades_mail": "updates@example.com", "unattended_upgrades_mail_report": "only-on-error",
    "fail2ban_destemail": "security@example.com", "fail2ban_webhook_url": "https://ntfy.example.com/bans?auth=tk_1",
    "fail2ban_webhook_format": "text", "mail_relay_enabled": "on", "mail_relay_host": "smtp.example.com",
    "mail_relay_port": "465", "mail_relay_tls": "tls", "mail_relay_from": "srv@example.com",
    "mail_relay_user": "relay", "mail_relay_password": 'p "w" \\ x',
}


def test_hardening_extras_and_notifications(ui, settings):
    r = post(ui, "/hardening", {**HARDENING, **EXTRAS})
    assert r.json()["message"] == "Saved the hardening settings."
    store = ui.app_state.store
    values = store.load().values
    assert values["hardening_sysctl_enabled"] is True and "hardening_auditd_immutable" not in values  # the default
    assert values["mail_relay_port"] == 465 and values["unattended_upgrades_mail_report"] == "only-on-error"
    secrets = store.read_secrets()
    assert secrets["vault_fail2ban_webhook_url"] == EXTRAS["fail2ban_webhook_url"]
    assert secrets["vault_mail_relay_password"] == EXTRAS["mail_relay_password"]
    text = settings.inventory_file.read_text()
    assert "fail2ban_webhook_url: '{{ vault_fail2ban_webhook_url }}'" in text and "tk_1" not in text
    assert "mail_relay_password: '{{ vault_mail_relay_password }}'" in text
    data = get(ui, "/api/hardening").json()
    fields = {f["name"]: f for f in data["fields"]}
    assert fields["fail2ban_webhook_url"]["saved"] is True and data["values"]["fail2ban_webhook_url"] == ""

    # Leaving a saved secret empty keeps it; ticking "Remove the saved value" removes it from the Vault and
    # the inventory.
    post(ui, "/hardening", {**HARDENING, **EXTRAS, "fail2ban_webhook_url": "", "mail_relay_password": ""})
    assert store.read_secrets()["vault_fail2ban_webhook_url"] == EXTRAS["fail2ban_webhook_url"]
    post(ui, "/hardening", {**HARDENING, **EXTRAS, "fail2ban_webhook_url": "", "fail2ban_webhook_url__clear": "on"})
    assert "vault_fail2ban_webhook_url" not in store.read_secrets()
    assert "fail2ban_webhook_url" not in settings.inventory_file.read_text()


@pytest.mark.parametrize("name,raw", [
    ("fail2ban_webhook_url", "https://ntfy.example.com/x'$(id)'"),
    ("fail2ban_webhook_url", "https://ntfy.example.com/%(action_)s"),
    ("fail2ban_destemail", "a@example.com\naction = x"),
    ("unattended_upgrades_mail", 'a@example.com";'),
    ("mail_relay_host", "smtp.example.com host"),
    ("mail_relay_user", 'relay"'),
    ("mail_relay_password", "two\nlines"),
    ("mail_relay_tls", "maybe"),
])
def test_notification_values_that_could_inject_settings_are_refused(ui, name, raw):
    r = post(ui, "/hardening", {**HARDENING, **EXTRAS, name: raw})
    assert r.status_code == 422 and set(r.json()["errors"]) == {name}


def test_servers(ui):
    configure(ui, servers=2)
    data = get(ui, "/api/servers").json()
    assert [c["name"] for c in data["columns"]][:6] == ["name", "ansible_host", "net_mode", "net_mac", "net6_mode",
                                                        "net6_address"]
    assert data["rows"][1]["name"] == "web-01" and data["rows"][0]["firewall_ports"] == "443/tcp"
    assert data["rows"][0]["vm_cores"] == ""
    base = {"server_count": "3", "servers-0-name": "web-00", "servers-0-ansible_host": "10.0.0.10",
            "servers-0-pve_vmid": "4000", "servers-1-name": "web-01", "servers-1-ansible_host": "10.0.0.11",
            "servers-1-pve_vmid": "4001"}
    bad = {**base, "servers-1-name": "web-00", "servers-1-pve_vmid": "abc", "servers-2-name": "pve-1",
           "servers-2-ansible_host": "10.0.0.10", "servers-2-pve_vmid": "4002", "servers-2-firewall_ports": "443/sctp"}
    r = post(ui, "/servers", {"action": "save", **bad})
    assert r.status_code == 422
    errors = r.json()["errors"]
    assert errors["servers-1-name"] == "Another server already uses this."
    assert "VM ID must be a whole number" in errors["servers-1-pve_vmid"]
    assert errors["servers-2-name"] == "That is the name of a Proxmox node."
    assert "'443/sctp'" in errors["servers-2-firewall_ports"]
    # Errors keep the row numbers of the form, also after an empty row.
    r = post(ui, "/servers", {"server_count": "2", "servers-1-name": "bad name", "servers-1-ansible_host": "10.0.0.9",
                              "servers-1-pve_vmid": "4009"})
    assert list(r.json()["errors"]) == ["servers-1-name"]
    r = post(ui, "/servers", {"action": "save", **base, "servers-0-vm_cores": "4"})
    assert r.json()["message"] == "Saved 2 server(s)."
    servers = ui.app_state.store.load().servers
    assert servers[0]["vm_cores"] == 4 and "vm_cores" not in servers[1]
    r = post(ui, "/servers", {"server_count": "lots"})
    assert r.json()["message"] == "Saved 0 server(s)."


def test_servers_os(ui):
    configure(ui)
    data = get(ui, "/api/servers").json()
    column = next(c for c in data["columns"] if c["name"] == "vm_os")
    catalog = load_yaml((REPO / "roles/os_catalog/vars/catalog.yml").read_text())["os_catalog"]
    assert column["choices"] == [e["id"] for e in catalog]  # all still supported
    assert column["choice_labels"]["ubuntu-24.04"].startswith("Ubuntu 24.04 (noble) · until ")
    assert column["choice_labels"]["debian-13"].startswith("Debian 13 (trixie) · until ")
    assert data["default_os"] == "ubuntu-26.04" and data["default_install_method"] == "autoinstall"
    method = next(c for c in data["columns"] if c["name"] == "vm_install_method")
    assert method["choices"] == ["autoinstall", "cloud_image"]
    assert method["choice_labels"]["cloud_image"] == "Cloud image"
    row = {"server_count": "1", "servers-0-name": "app-01", "servers-0-ansible_host": "10.0.0.20",
           "servers-0-pve_vmid": "4100"}
    r = post(ui, "/servers", {**row, "servers-0-vm_os": "debian-11"})
    assert r.status_code == 422 and "OS must be one of: ubuntu-22.04" in r.json()["errors"]["servers-0-vm_os"]
    # Debian has no installer ISO here: the default method, autoinstall, is refused as the role would.
    r = post(ui, "/servers", {**row, "servers-0-vm_os": "debian-13"})
    assert r.status_code == 422 and r.json()["errors"] == {"servers-0-vm_install_method": (
        "Debian 13 can't be installed with the Ubuntu installer, which takes only Ubuntu: choose Cloud image.")}
    assert post(ui, "/servers", {**row, "servers-0-vm_os": "debian-13",
                                 "servers-0-vm_install_method": "cloud_image"}).status_code == 200
    host = load_yaml(ui.app_state.settings.inventory_file.read_text())["all"]["children"]["servers"]["hosts"]["app-01"]
    assert host["vm_os"] == "debian-13" and host["vm_install_method"] == "cloud_image"
    assert get(ui, "/api/servers").json()["rows"][0]["vm_install_method"] == "cloud_image"
    assert post(ui, "/servers", {**row, "servers-0-vm_os": "ubuntu-24.04"}).status_code == 200
    assert get(ui, "/api/servers").json()["rows"][0]["vm_os"] == "ubuntu-24.04"
    post(ui, "/servers", row)
    assert "vm_os" not in ui.app_state.store.load().servers[0]
    defaults = {f["name"]: f for f in get(ui, "/api/defaults").json()["fields"]}
    assert defaults["vm_os"]["label"] == "Default OS" and defaults["vm_os"]["default"] == "ubuntu-26.04"
    assert defaults["vm_install_method"]["default"] == "autoinstall"


def test_defaults_check_the_servers_that_use_them(ui):
    configure(ui)  # web-00, with the default OS and install method
    r = post(ui, "/defaults", {**DEFAULTS, "vm_os": "rocky-9"})
    assert r.status_code == 422 and r.json()["errors"]["vm_install_method"].startswith(
        "web-00: Rocky Linux 9 can't be installed with the Ubuntu installer")
    cloud = {"vm_os": "rocky-9", "vm_install_method": "cloud_image"}
    assert post(ui, "/defaults", {**DEFAULTS, **cloud}).status_code == 200
    text = ui.app_state.settings.inventory_file.read_text()
    assert "vm_os: !unsafe 'rocky-9'" in text and "vm_install_method: !unsafe 'cloud_image'" in text
    # A cloud image comes unencrypted.
    r = post(ui, "/defaults", {**ENCRYPTION, **cloud})
    assert r.status_code == 422 and r.json()["errors"] == {"vm_disk_encryption": (
        "web-00: Disk encryption (Defaults page) needs the Ubuntu installer: a cloud image comes unencrypted.")}
    # A server with its own OS and method isn't the defaults' problem.
    post(ui, "/servers", {"server_count": "1", "servers-0-name": "web-00", "servers-0-ansible_host": "10.0.0.10",
                          "servers-0-pve_vmid": "4000", "servers-0-vm_os": "debian-13",
                          "servers-0-vm_install_method": "cloud_image"})
    assert post(ui, "/defaults", {**DEFAULTS, "vm_os": "rocky-9"}).status_code == 200


def test_cloud_images_need_import_content(ui, monkeypatch):
    configure(ui)
    monkeypatch.setattr(m, "test_proxmox", lambda *a: PveResult(
        version="9.1.1", nodes=["pve-1"], status={"pve-1": "online"},
        iso_storages={"local": "dir", "nas": "nfs, shared"}, import_storages=["nas"]))
    data = post(ui, "/proxmox", {"action": "test", **PROXMOX}).json()
    assert "Import content, which cloud images need, is allowed on nas." in data["message"]
    assert data["test_result"]["import_storages"] == ["nas"]
    assert get(ui, "/api/proxmox").json()["cluster"]["import_storages"] == ["nas"]
    row = {"server_count": "1", "servers-0-name": "web-00", "servers-0-ansible_host": "10.0.0.10",
           "servers-0-pve_vmid": "4000", "servers-0-vm_os": "debian-13", "servers-0-vm_install_method": "cloud_image"}
    r = post(ui, "/servers", row)  # the ISO storage is local
    assert r.status_code == 422 and r.json()["errors"]["servers-0-vm_install_method"].startswith(
        "local doesn't allow Import content, which cloud images need. Allow it in Proxmox (Datacenter → Storage → "
        "local → Edit → Content: Import)")
    assert post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_iso_storage": "nas"}).status_code == 200
    assert post(ui, "/servers", row).status_code == 200
    r = post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_iso_storage": "local"})
    assert r.status_code == 422 and "local doesn't allow Import content" in r.json()["errors"]["pve_iso_storage"]
    # The Run page plans the image into the storage's Import folder.
    plan = get(ui, "/api/run").json()["iso_plan"]
    catalog = {e["id"]: e for e in load_yaml((REPO / "roles/os_catalog/vars/catalog.yml").read_text())["os_catalog"]}
    assert [(p["node"], p["iso"], p["image"], p["servers"]) for p in plan["pairs"]] == [
        ("pve-1", catalog["debian-13"]["methods"]["cloud_image"]["file"], True, ["web-00"])]
    monkeypatch.setattr(m, "test_proxmox", lambda *a: PveResult(
        version="9.1.1", nodes=["pve-1"], status={"pve-1": "online"}, iso_storages={"nas": "nfs, shared"},
        import_storages=[]))
    assert "None of them allows Import content" in post(ui, "/proxmox", {"action": "test", **PROXMOX}).json()["message"]


def test_x86_64_v3_releases_need_the_node_s_cpu(ui, monkeypatch):
    configure(ui)
    post(ui, "/ssh", {"action": "address", "node": "pve-1", "node_address": "10.0.0.2"})
    keys = ui.app_state.keys
    monkeypatch.setattr(keys, "test_login", lambda host, user: "Logged in.")
    monkeypatch.setattr(keys, "cpu", lambda host, user: ("Intel(R) Xeon(R) CPU E5-2470 v2 @ 2.40GHz",
                                                         {"fpu", "sse4_2", "avx", "aes"}))
    message = post(ui, "/ssh", {"action": "test", "node": "pve-1"}).json()["message"]
    assert message == ("Logged in. Its CPU (Intel(R) Xeon(R) CPU E5-2470 v2 @ 2.40GHz) lacks avx2, bmi2, fma, movbe: "
                       "servers on pve-1 can't install CentOS Stream 10 or Rocky Linux 10, which need x86-64-v3.")
    node = get(ui, "/api/ssh").json()["nodes"][0]
    assert node["cpu"] == {"model": "Intel(R) Xeon(R) CPU E5-2470 v2 @ 2.40GHz",
                           "missing": ["avx2", "bmi2", "fma", "movbe"]}
    row = {"server_count": "1", "servers-0-name": "web-00", "servers-0-ansible_host": "10.0.0.10",
           "servers-0-pve_vmid": "4000", "servers-0-vm_install_method": "cloud_image"}
    r = post(ui, "/servers", {**row, "servers-0-vm_os": "rocky-10"})
    assert r.status_code == 422 and r.json()["errors"] == {"servers-0-vm_os": (
        "Rocky Linux 10 needs an x86-64-v3 CPU, and node pve-1's (Intel(R) Xeon(R) CPU E5-2470 v2 @ 2.40GHz) lacks "
        "avx2, bmi2, fma, movbe. Choose another node, or AlmaLinux 10, which runs on older CPUs.")}
    assert post(ui, "/servers", {**row, "servers-0-vm_os": "alma-10"}).status_code == 200
    r = post(ui, "/defaults", {**DEFAULTS, "vm_os": "centos-stream-10", "vm_install_method": "cloud_image"})
    assert r.status_code == 200  # web-00 has its own OS
    r = post(ui, "/servers", row)  # and now the default one
    assert r.status_code == 422 and r.json()["errors"]["servers-0-vm_os"].startswith("CentOS Stream 10 needs")
    assert post(ui, "/defaults", {**DEFAULTS, "vm_install_method": "cloud_image"}).status_code == 200
    assert post(ui, "/servers", row).status_code == 200
    r = post(ui, "/defaults", {**DEFAULTS, "vm_os": "centos-stream-10", "vm_install_method": "cloud_image"})
    assert r.status_code == 422
    assert r.json()["errors"]["vm_os"].startswith("web-00: CentOS Stream 10 needs an x86-64-v3")
    # A newer node runs them.
    monkeypatch.setattr(keys, "cpu", lambda host, user: ("", {"avx2", "bmi2", "fma", "movbe", "avx"}))
    message = post(ui, "/ssh", {"action": "test", "node": "pve-1"}).json()["message"]
    assert message == "Logged in. Its CPU is x86-64-v3: it runs every release in the OS catalog."
    assert post(ui, "/servers", {**row, "servers-0-vm_os": "rocky-10"}).status_code == 200


def test_an_unreadable_cpu_is_left_to_the_playbooks(ui, monkeypatch):
    configure(ui)
    post(ui, "/ssh", {"action": "address", "node": "pve-1", "node_address": "10.0.0.2"})
    keys = ui.app_state.keys
    monkeypatch.setattr(keys, "test_login", lambda host, user: "Logged in.")

    def fails(host, user):
        raise KeyProblem("no")

    monkeypatch.setattr(keys, "cpu", fails)
    assert post(ui, "/ssh", {"action": "test", "node": "pve-1"}).json()["message"] == "Logged in."
    monkeypatch.setattr(keys, "cpu", lambda host, user: ("", set()))
    assert post(ui, "/ssh", {"action": "test", "node": "pve-1"}).json()["message"] == "Logged in."
    assert get(ui, "/api/ssh").json()["nodes"][0]["cpu"] is None


def test_run_page_plans_each_release_s_iso(ui, monkeypatch):
    configure(ui, servers=2)
    cluster_test(ui, monkeypatch, ["pve-1"], {"local": "dir"})
    post(ui, "/servers", {"server_count": "3", "servers-0-name": "web-00", "servers-0-ansible_host": "10.0.0.10",
                          "servers-0-pve_vmid": "4000", "servers-1-name": "web-01",
                          "servers-1-ansible_host": "10.0.0.11", "servers-1-pve_vmid": "4001",
                          "servers-1-vm_os": "ubuntu-24.04", "servers-2-name": "web-02",
                          "servers-2-ansible_host": "10.0.0.12", "servers-2-pve_vmid": "4002"})
    plan = get(ui, "/api/run").json()["iso_plan"]
    catalog = {e["id"]: e for e in load_yaml((REPO / "roles/os_catalog/vars/catalog.yml").read_text())["os_catalog"]}
    iso = {os: catalog[os]["methods"]["autoinstall"]["file"] for os in ("ubuntu-24.04", "ubuntu-26.04")}
    assert [(p["node"], p["iso"], p["servers"]) for p in plan["pairs"]] == [
        ("pve-1", iso["ubuntu-24.04"], ["web-01"]), ("pve-1", iso["ubuntu-26.04"], ["web-00", "web-02"])]
    assert plan["builders"] == ["pve-1"]


def test_servers_networks(ui):
    configure(ui)
    row = {"server_count": "1", "servers-0-name": "app-01", "servers-0-pve_vmid": "4100"}

    def errors(**fields):
        r = post(ui, "/servers", {**row, **{f"servers-0-{k}": v for k, v in fields.items()}})
        assert r.status_code == 422
        return r.json()["errors"]

    assert "static IP address, or choose dhcp" in errors(net_mode="static")["servers-0-ansible_host"]
    assert "Address must be one of: static, dhcp" in errors(net_mode="bootp")["servers-0-net_mode"]
    assert "isn't in the accepted format" in errors(net_mode="dhcp", net_mac="01:00:00:00:00:01")["servers-0-net_mac"]
    assert "remove via" in errors(net_mode="dhcp", vm_extra_nics="vmbr1 10.2.0.5/24 via 10.2.0.1")[
        "servers-0-vm_extra_nics"]
    assert "Only one card" in errors(ansible_host="10.0.0.9", vm_extra_nics="vmbr1 10.2.0.5/24 via 10.2.0.1, "
                                     "vmbr2 10.3.0.5/24 via 10.3.0.1")["servers-0-vm_extra_nics"]
    assert "its own MAC address" in errors(net_mode="dhcp", net_mac="bc:24:11:00:00:01",
                                           vm_extra_nics="vmbr1 dhcp mac BC:24:11:00:00:01")["servers-0-vm_extra_nics"]
    assert "vlan takes a VLAN tag" in errors(net_mode="dhcp", vm_extra_nics="vmbr1 vlan 0 dhcp")[
        "servers-0-vm_extra_nics"]
    two = {"server_count": "2", "servers-0-name": "a", "servers-0-pve_vmid": "4100", "servers-0-net_mode": "dhcp",
           "servers-0-net_mac": "BC:24:11:00:00:01", "servers-1-name": "b", "servers-1-pve_vmid": "4101",
           "servers-1-net_mode": "dhcp", "servers-1-net_mac": "bc:24:11:00:00:01"}
    assert post(ui, "/servers", two).json()["errors"] == {"servers-1-net_mac": "Another server already uses this."}

    # Saved: no address for the DHCP server, the cards as the role's list, and the gateway moved to a card.
    r = post(ui, "/servers", {"server_count": "3", "servers-0-name": "app-01", "servers-0-pve_vmid": "4100",
                              "servers-0-net_mode": "dhcp", "servers-0-net_mac": "bc:24:11:00:00:01",
                              "servers-0-vm_extra_nics": "vmbr1 vlan 30 dhcp, vmbr2 none",
                              "servers-1-name": "gw-01", "servers-1-pve_vmid": "4101", "servers-1-net_mode": "static",
                              "servers-1-ansible_host": "10.0.0.11",
                              "servers-1-vm_extra_nics": "vmbr1 vlan 20 10.20.0.11/24 via 10.20.0.1 mtu 9000",
                              "servers-2-net_mode": "static"})
    assert r.json()["message"] == "Saved 2 server(s)."
    text = ui.app_state.settings.inventory_file.read_text()
    hosts = load_yaml(text)["all"]["children"]["servers"]["hosts"]
    assert hosts["app-01"] == {"pve_vmid": 4100, "net_mode": "dhcp", "net_mac": "BC:24:11:00:00:01",
                               "vm_extra_nics": [{"mode": "dhcp", "bridge": "vmbr1", "vlan": 30},
                                                 {"mode": "none", "bridge": "vmbr2"}]}
    assert hosts["gw-01"]["net_gateway"] == "" and "net_mode" not in hosts["gw-01"]
    assert hosts["gw-01"]["vm_extra_nics"] == [{"mode": "static", "bridge": "vmbr1", "vlan": 20,
                                                "address": "10.20.0.11", "prefix": 24, "gateway": "10.20.0.1",
                                                "mtu": 9000}]
    assert "!unsafe 'vmbr1'" in text  # every typed string is tagged
    rows = get(ui, "/api/servers").json()["rows"]
    assert rows[0]["ansible_host"] == "" and rows[0]["net_mode"] == "dhcp"
    assert rows[0]["vm_extra_nics"] == "vmbr1 vlan 30 dhcp, vmbr2 none"
    assert rows[1]["vm_extra_nics"] == "vmbr1 vlan 20 10.20.0.11/24 via 10.20.0.1 mtu 9000"


def test_servers_ipv6(ui):
    """net6_mode and net6_address per server, with the role's checks; the prefix and gateway on the Defaults page."""
    configure(ui)
    row = {"server_count": "1", "servers-0-name": "app-01", "servers-0-pve_vmid": "4100",
           "servers-0-ansible_host": "10.0.0.20"}

    def errors(**fields):
        r = post(ui, "/servers", {**row, **{f"servers-0-{k}": v for k, v in fields.items()}})
        assert r.status_code == 422
        return r.json()["errors"]

    assert "IPv6 must be one of: none, auto, static" in errors(net6_mode="dhcp6")["servers-0-net6_mode"]
    assert "isn't in the accepted format" in errors(net6_mode="static", net6_address="2001:db8::1::2")[
        "servers-0-net6_address"]
    assert "isn't in the accepted format" in errors(net6_mode="static", net6_address="2001:db8::10/64")[
        "servers-0-net6_address"]
    for unusable in ("::", "::1", "0:0:0:0:0:0:0:1", "ff02::1"):  # unspecified, loopback, multicast: as the role
        assert "isn't in the accepted format" in errors(net6_mode="static", net6_address=unusable)[
            "servers-0-net6_address"], unusable
    assert "Enter the server's IPv6 address" in errors(net6_mode="static")["servers-0-net6_address"]
    # The Defaults page's IPv6 is none: an address needs static on the row.
    assert "needs IPv6 static" in errors(net6_address="2001:db8::10")["servers-0-net6_address"]
    assert "needs IPv6 static" in errors(net6_mode="auto", net6_address="2001:db8::10")["servers-0-net6_address"]

    r = post(ui, "/servers", {**row, "server_count": "3", "servers-0-net6_mode": "static",
                              "servers-0-net6_address": "2001:DB8::10", "servers-1-name": "app-02",
                              "servers-1-pve_vmid": "4101", "servers-1-ansible_host": "10.0.0.21",
                              "servers-1-net6_mode": "auto", "servers-2-name": "app-03", "servers-2-pve_vmid": "4102",
                              "servers-2-ansible_host": "10.0.0.22"})
    assert r.json()["message"] == "Saved 3 server(s)."
    hosts = load_yaml(ui.app_state.settings.inventory_file.read_text())["all"]["children"]["servers"]["hosts"]
    assert hosts["app-01"]["net6_mode"] == "static" and hosts["app-01"]["net6_address"] == "2001:DB8::10"
    assert hosts["app-02"]["net6_mode"] == "auto" and "net6_address" not in hosts["app-02"]
    assert "net6_mode" not in hosts["app-03"] and "net6_address" not in hosts["app-03"]
    data = get(ui, "/api/servers").json()
    assert data["default_net6_mode"] == "none"
    assert [r["net6_mode"] for r in data["rows"]] == ["static", "auto", ""]
    assert data["rows"][0]["net6_address"] == "2001:DB8::10"

    # The Defaults page: the IPv6 prefix and gateway, IPv6 DNS servers, and a default mode the servers can take.
    r = post(ui, "/defaults", {**DEFAULTS, "net6_mode": "auto", "net6_prefix": "56", "net6_gateway": "fe80::1",
                               "net_dns": "10.0.0.1, 2001:db8::53"})
    assert r.status_code == 200
    values = load_yaml(ui.app_state.settings.inventory_file.read_text())["all"]["vars"]
    assert (values["net6_mode"], values["net6_prefix"], values["net6_gateway"]) == ("auto", 56, "fe80::1")
    assert values["net_dns"] == ["10.0.0.1", "2001:db8::53"]
    # static as the default needs an address on every server that takes it (app-03 has none).
    r = post(ui, "/defaults", {**DEFAULTS, "net6_mode": "static"})
    assert r.status_code == 422 and r.json()["errors"] == {
        "net6_mode": "app-03: Enter the server's IPv6 address, or choose none or auto as its IPv6."}
    for field, value in (("net6_prefix", "129"), ("net6_prefix", "0"), ("net6_gateway", "2001:db8::/64"),
                         ("net_dns", "10.0.0.1, 2001:db8::53::1"), ("net6_gateway", "::1"), ("net6_gateway", "::"),
                         ("net6_gateway", "ff02::2"), ("net_dns", "10.0.0.1, ::1"), ("net_dns", "ff02::fb")):
        r = post(ui, "/defaults", {**DEFAULTS, field: value})
        assert r.status_code == 422 and field in r.json()["errors"], (field, value)

    gateway_step = next(s for s in get(ui, "/api/overview").json()["steps"] if "gateway" in s["label"])
    # Without a gateway on the Defaults page, a static server needs a card with one.
    assert post(ui, "/defaults", {"action": "save", **{**DEFAULTS, "net_gateway": ""}}).status_code == 200
    assert "gateway on the Defaults page" in errors(ansible_host="10.0.0.9")["servers-0-vm_extra_nics"]
    assert post(ui, "/servers", {**row, "servers-0-ansible_host": "10.0.0.9",
                                 "servers-0-vm_extra_nics": "vmbr1 10.2.0.5/24 via 10.2.0.1"}).status_code == 200
    def gateway_done():
        return {s["label"]: s["done"] for s in get(ui, "/api/overview").json()["steps"]}[gateway_step["label"]]

    assert gateway_step["done"] and gateway_done()  # every server has its default route without that gateway
    post(ui, "/servers", {"server_count": "0"})
    assert not gateway_done()


def test_servers_spread_groups_and_extra_disks(ui):
    configure(ui, servers=2)
    rows = {"server_count": "2", "servers-0-name": "web-00", "servers-0-ansible_host": "10.0.0.10",
            "servers-0-pve_vmid": "4000", "servers-1-name": "web-01", "servers-1-ansible_host": "10.0.0.11",
            "servers-1-pve_vmid": "4001"}
    r = post(ui, "/servers", {**rows, "servers-0-vm_spread_group": "lab servers",
                              "servers-1-vm_extra_disks": "100 data /srv/data, 20 data /srv/more"})
    assert "isn't in the accepted format" in r.json()["errors"]["servers-0-vm_spread_group"]
    assert "its own label" in r.json()["errors"]["servers-1-vm_extra_disks"]
    assert "system folder" in post(ui, "/servers", {**rows, "servers-1-vm_extra_disks": "10 data /var"}).json()[
        "errors"]["servers-1-vm_extra_disks"]
    r = post(ui, "/servers", {**rows, "servers-0-vm_spread_group": "k8s-lab", "servers-1-vm_spread_group": "k8s-lab",
                              "servers-1-vm_extra_disks": "100 longhorn /var/lib/longhorn, 50 pg /srv/pg xfs on nfs"})
    assert r.status_code == 200
    hosts = load_yaml(ui.app_state.settings.inventory_file.read_text())["all"]["children"]["servers"]["hosts"]
    assert hosts["web-00"]["vm_spread_group"] == "k8s-lab" and "vm_extra_disks" not in hosts["web-00"]
    assert hosts["web-01"]["vm_extra_disks"] == [
        {"size_gb": 100, "label": "longhorn", "mount": "/var/lib/longhorn"},
        {"size_gb": 50, "storage": "nfs", "label": "pg", "mount": "/srv/pg", "fs": "xfs"}]
    data = get(ui, "/api/servers").json()
    assert data["rows"][1]["vm_extra_disks"] == "100 longhorn /var/lib/longhorn, 50 pg /srv/pg xfs on nfs"
    assert data["rows"][1]["vm_spread_group"] == "k8s-lab" and data["notes"] == [{}, {}]

    # Set by hand as something the fields can't show: kept through a save of the page, by the server's name, and
    # noted on the field; host_vars/<server> is noted too.
    path = ui.app_state.settings.inventory_file
    inventory = load_yaml(path.read_text())
    inventory["all"]["children"]["servers"]["hosts"]["web-01"]["vm_spread_group"] = "{{ group_name }}"
    write_private(path, dump_yaml(inventory))
    (path.parent / "host_vars").mkdir()
    (path.parent / "host_vars" / "web-00.yml").write_text("vm_extra_disks: []\nunrelated: 1\n")
    data = get(ui, "/api/servers").json()
    assert data["rows"][1]["vm_spread_group"] == ""
    assert "kept as written" in data["notes"][1]["vm_spread_group"]
    assert "host_vars/web-00 sets this" in data["notes"][0]["vm_extra_disks"] and len(data["notes"][0]) == 1
    swapped = {"server_count": "2", "servers-0-name": "web-01", "servers-0-ansible_host": "10.0.0.11",
               "servers-0-pve_vmid": "4001", "servers-1-name": "web-00", "servers-1-ansible_host": "10.0.0.10",
               "servers-1-pve_vmid": "4000"}
    assert post(ui, "/servers", swapped).status_code == 200
    hosts = load_yaml(path.read_text())["all"]["children"]["servers"]["hosts"]
    assert hosts["web-01"]["vm_spread_group"] == "{{ group_name }}" and "vm_spread_group" not in hosts["web-00"]
    assert post(ui, "/servers", {**swapped, "servers-0-vm_spread_group": "lab"}).status_code == 200
    assert load_yaml(path.read_text())["all"]["children"]["servers"]["hosts"]["web-01"]["vm_spread_group"] == "lab"
    assert get(ui, "/api/servers").json()["notes"][0] == {}


# --- SSH key and host key ------------------------------------------------------------------------------------


def test_ssh_key_lifecycle(ui, monkeypatch):
    post(ui, "/proxmox", {"action": "save", **PROXMOX})
    data = get(ui, "/api/ssh").json()
    assert data["public_key"] == "" and data["key_info"] is None and data["pve_node"] == "pve-1"
    r = post(ui, "/ssh", {"action": "generate"})
    assert "Created a new Ed25519 key" in r.json()["message"]
    data = get(ui, "/api/ssh").json()
    pub = ui.app_state.keys.public_key()
    assert data["public_key"] == pub and data["key_info"]["type"] == "ssh-ed25519"
    assert pub in ui.app_state.settings.inventory_file.read_text()  # authorized on the servers
    r = ui.get("/ssh/id_ed25519.pub")
    assert r.text.strip() == pub and "attachment" in r.headers["content-disposition"]
    r = post(ui, "/ssh", {"action": "generate"})
    assert r.status_code == 422 and "Tick the box" in r.json()["error"] and r.json()["area"] == "key"
    r = post(ui, "/ssh", {"action": "generate", "replace": "on"})
    assert ui.app_state.keys.public_key() != pub
    r = post(ui, "/ssh", {"action": "upload", "key_text": "garbage"})
    assert r.status_code == 422 and "isn't an OpenSSH" in r.json()["error"] and r.json()["area"] == "key"
    from cryptography.hazmat.primitives.asymmetric import ed25519

    from .test_sshkeys import openssh

    key = openssh(ed25519.Ed25519PrivateKey.generate())
    r = post(ui, "/ssh", {"action": "upload"}, files={"key_file": ("id", key)})
    assert "Saved the uploaded key" in r.json()["message"]
    r = post(ui, "/ssh", {"action": "nonsense"})
    assert r.status_code == 403


def test_a_node_user_other_than_root(ui, monkeypatch):
    post(ui, "/proxmox", {"action": "save", **PROXMOX})
    post(ui, "/ssh", {"action": "address", "node": "pve-1", "node_address": "10.0.0.2"})
    assert get(ui, "/api/ssh").json()["node_user"] == "root"
    r = post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_ssh_user": "usas-build;id"})
    assert r.status_code == 422 and "pve_ssh_user" in r.json()["errors"]
    r = post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_ssh_user": "usas-build"})
    assert r.status_code == 200 and get(ui, "/api/ssh").json()["node_user"] == "usas-build"
    text = ui.app_state.settings.inventory_file.read_text()
    assert "pve_ssh_user: !unsafe 'usas-build'" in text and "ansible_user: !unsafe 'usas-build'" in text
    # Every node is reached as that user.
    config = ui.app_state.store.load()
    config.node_addresses["pve-2"] = "10.0.0.3"
    ui.app_state.store.save(config)
    hosts = load_yaml(ui.app_state.settings.inventory_file.read_text())["all"]["children"]["proxmox_nodes"]["hosts"]
    assert {host["ansible_user"] for host in hosts.values()} == {"usas-build"} and set(hosts) == {"pve-1", "pve-2"}
    r = post(ui, "/ssh", {"action": "generate"})
    assert "Add its public key to usas-build's authorized_keys" in r.json()["message"]
    keys = ui.app_state.keys
    monkeypatch.setattr(keys, "test_login", lambda host, user: f"Logged in to {user}@{host} with the UI's key.")
    assert "usas-build@10.0.0.2" in post(ui, "/ssh", {"action": "test", "node": "pve-1"}).json()["message"]


def test_no_public_key_yet(ui):
    assert ui.get("/ssh/id_ed25519.pub").status_code == 404


def cluster_test(ui, monkeypatch, nodes, iso_storages=None):
    """A connection test that lists these nodes (and ISO storages), so the UI knows the cluster."""
    monkeypatch.setattr(m, "test_proxmox", lambda *a: PveResult(
        version="9.1.1", nodes=nodes, status=dict.fromkeys(nodes, "online"), cluster="homelab",
        iso_storages=iso_storages or {}))
    assert post(ui, "/proxmox", {"action": "test", **PROXMOX}).status_code == 200


def test_servers_pick_their_node_from_the_cluster(ui, monkeypatch):
    configure(ui, servers=2)
    cluster_test(ui, monkeypatch, ["pve-1", "pve-2"])
    data = get(ui, "/api/servers").json()
    assert data["nodes"] == ["pve-1", "pve-2"] and data["default_node"] == "pve-1"
    names = [c["name"] for c in data["columns"]]
    assert names[names.index("pve_vmid") + 1] == "pve_node" and data["rows"][0]["pve_node"] == ""
    base = {"server_count": "2", "servers-0-name": "web-00", "servers-0-ansible_host": "10.0.0.10",
            "servers-0-pve_vmid": "4000", "servers-1-name": "web-01", "servers-1-ansible_host": "10.0.0.11",
            "servers-1-pve_vmid": "4001"}
    r = post(ui, "/servers", {**base, "servers-0-pve_node": "PVE-2", "servers-1-pve_node": "bad node"})
    errors = r.json()["errors"]
    assert "PVE-2 isn't a node in the cluster (pve-1, pve-2)" in errors["servers-0-pve_node"]
    assert "did you mean pve-2?" in errors["servers-0-pve_node"]
    assert "accepted format" in errors["servers-1-pve_node"]
    # A server can't be named like a node, the default one or another server's.
    r = post(ui, "/servers", {**base, "servers-0-pve_node": "pve-2", "servers-1-name": "pve-2"})
    assert r.json()["errors"] == {"servers-1-name": "That is the name of a Proxmox node."}
    r = post(ui, "/servers", {**base, "servers-1-pve_node": "pve-2"})
    assert r.json()["message"] == "Saved 2 server(s)."
    config = ui.app_state.store.load()
    assert "pve_node" not in config.servers[0] and config.servers[1]["pve_node"] == "pve-2"
    assert config.nodes_in_use() == ["pve-1", "pve-2"]
    assert get(ui, "/api/servers").json()["rows"][1]["pve_node"] == "pve-2"


@pytest.mark.parametrize(("storage", "kind", "expected"), [
    ("local", "dir", [("pve-1", "local", False, "pve-1"), ("pve-2", "local", False, "pve-2")]),
    ("synology-nfs", "nfs, shared",
     [("pve-1", "synology-nfs", True, "pve-1"), ("pve-2", "synology-nfs", True, "pve-1")]),
])
def test_run_page_shows_where_the_iso_goes(ui, monkeypatch, storage, kind, expected):
    configure(ui, servers=2)
    cluster_test(ui, monkeypatch, ["pve-1", "pve-2"], {storage: kind})
    post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_iso_storage": storage})
    post(ui, "/servers", {"server_count": "2", "servers-0-name": "web-00", "servers-0-ansible_host": "10.0.0.10",
                          "servers-0-pve_vmid": "4000", "servers-1-name": "web-01",
                          "servers-1-ansible_host": "10.0.0.11", "servers-1-pve_vmid": "4001",
                          "servers-1-pve_node": "pve-2"})
    plan = get(ui, "/api/run").json()["iso_plan"]
    assert plan["storage"] == storage and plan["known"] is True and plan["shared"] == ("shared" in kind)
    assert [(p["node"], p["storage"], p["shared"], p["built_by"]) for p in plan["pairs"]] == expected
    assert plan["pairs"][1]["servers"] == ["web-01"]
    assert plan["builders"] == sorted({e[3] for e in expected})


def test_run_page_plan_before_a_connection_test(ui):
    configure(ui)
    plan = get(ui, "/api/run").json()["iso_plan"]
    assert plan["known"] is False and plan["pairs"][0]["node"] == "pve-1" and plan["pairs"][0]["servers"] == ["web-00"]


def test_node_host_key(ui, monkeypatch):
    r = post(ui, "/ssh", {"action": "address", "node": "pve-1", "node_address": "10.0.0.2"})
    assert r.status_code == 422 and "isn't one of the nodes" in r.json()["error"]
    assert get(ui, "/api/ssh").json()["nodes"] == []
    post(ui, "/proxmox", {"action": "save", **PROXMOX})
    r = post(ui, "/ssh", {"action": "address", "node": "pve-1", "node_address": "-oProxyCommand=id"})
    assert r.status_code == 422 and r.json()["area"] == "address" and r.json()["node"] == "pve-1"
    r = post(ui, "/ssh", {"action": "address", "node": "pve-1", "node_address": "10.0.0.2"})
    assert "Saved node pve-1's SSH address" in r.json()["message"]
    keys = ui.app_state.keys
    offered = [HostKey("10.0.0.2", "ssh-ed25519", "AAAAC3NzaC1lZDI1NTE5AAAAIOMq")]
    monkeypatch.setattr(keys, "scan", lambda host: offered)
    r = post(ui, "/ssh", {"action": "scan", "node": "pve-1"})
    assert r.status_code == 200
    data = get(ui, "/api/ssh").json()
    assert data["pending"] == {"node": "pve-1",
                               "keys": [{"keytype": "ssh-ed25519", "fingerprint": offered[0].fingerprint}]}
    assert data["nodes"] == [{"name": "pve-1", "address": "10.0.0.2", "default": True, "in_use": True,
                              "servers": [], "trusted": [], "cpu": None}]
    r = post(ui, "/ssh", {"action": "trust", "node": "pve-1"})
    assert r.status_code == 422 and "tick the box" in r.json()["error"] and r.json()["area"] == "hostkey"
    post(ui, "/ssh", {"action": "scan", "node": "pve-1"})
    r = post(ui, "/ssh", {"action": "trust", "node": "pve-1", "confirm": "on"})
    assert "Trusted 10.0.0.2" in r.json()["message"] and keys.trusted("10.0.0.2") == offered
    assert get(ui, "/api/ssh").json()["nodes"][0]["trusted"][0]["fingerprint"] == offered[0].fingerprint
    monkeypatch.setattr(keys, "test_login", lambda host, user: f"Logged in to {user}@{host} with the UI's key.")
    assert "Logged in to root@10.0.0.2" in post(ui, "/ssh", {"action": "test", "node": "pve-1"}).json()["message"]

    def failing(host, user):
        raise KeyProblem("SSH to root@10.0.0.2 failed: Permission denied")

    monkeypatch.setattr(keys, "test_login", failing)
    r = post(ui, "/ssh", {"action": "test", "node": "pve-1"})
    assert r.status_code == 422 and "Permission denied" in r.json()["error"] and r.json()["area"] == "hostkey"
    r = post(ui, "/ssh", {"action": "forget", "node": "pve-1"})
    assert "Forgot" in r.json()["message"] and keys.trusted("10.0.0.2") == []
    # A new address drops host keys scanned for the old one.
    post(ui, "/ssh", {"action": "scan", "node": "pve-1"})
    post(ui, "/ssh", {"action": "address", "node": "pve-1", "node_address": "10.0.0.3"})
    assert get(ui, "/api/ssh").json()["pending"] is None


def test_scan_needs_an_address(ui):
    post(ui, "/proxmox", {"action": "save", **PROXMOX})
    r = post(ui, "/ssh", {"action": "scan", "node": "pve-1"})
    assert r.status_code == 422 and "Save node pve-1's SSH address first" in r.json()["error"]


def test_each_node_in_use_gets_its_own_address_and_host_key(ui, monkeypatch):
    configure(ui, servers=3)
    cluster_test(ui, monkeypatch, ["pve-1", "pve-2", "pve-3"])
    rows = {"server_count": "3", "servers-0-name": "web-00", "servers-0-ansible_host": "10.0.0.10",
            "servers-0-pve_vmid": "4000", "servers-1-name": "web-01", "servers-1-ansible_host": "10.0.0.11",
            "servers-1-pve_vmid": "4001", "servers-1-pve_node": "pve-2", "servers-2-name": "web-02",
            "servers-2-ansible_host": "10.0.0.12", "servers-2-pve_vmid": "4002", "servers-2-pve_node": "pve-2"}
    assert post(ui, "/servers", rows).status_code == 200
    data = get(ui, "/api/ssh").json()
    assert [(n["name"], n["default"], n["servers"]) for n in data["nodes"]] == [
        ("pve-1", True, ["web-00"]), ("pve-2", False, ["web-01", "web-02"])]
    keys = ui.app_state.keys
    monkeypatch.setattr(keys, "scan", lambda host: [HostKey(host, "ssh-ed25519", "AAAAC3NzaC1lZDI1NTE5AAAAIOMq")])
    for node, address in (("pve-1", "10.0.0.2"), ("pve-2", "10.0.0.3")):
        assert post(ui, "/ssh", {"action": "address", "node": node, "node_address": address}).status_code == 200
    # Keys scanned for one node can't be trusted for another.
    post(ui, "/ssh", {"action": "scan", "node": "pve-1"})
    r = post(ui, "/ssh", {"action": "trust", "node": "pve-2", "confirm": "on"})
    assert r.status_code == 422 and keys.trusted("10.0.0.3") == []
    post(ui, "/ssh", {"action": "scan", "node": "pve-1"})
    post(ui, "/ssh", {"action": "trust", "node": "pve-1", "confirm": "on"})
    steps = {s["label"]: s["done"] for s in get(ui, "/api/overview").json()["steps"]}
    assert steps["Each Proxmox node's SSH address and trusted host key"] is False  # pve-2 isn't trusted yet
    post(ui, "/ssh", {"action": "scan", "node": "pve-2"})
    post(ui, "/ssh", {"action": "trust", "node": "pve-2", "confirm": "on"})
    steps = {s["label"]: s["done"] for s in get(ui, "/api/overview").json()["steps"]}
    assert steps["Each Proxmox node's SSH address and trusted host key"] is True
    inventory = ui.app_state.settings.inventory_file.read_text()
    hosts = load_yaml(inventory)["all"]["children"]["proxmox_nodes"]["hosts"]
    assert {name: host["ansible_host"] for name, host in hosts.items()} == {"pve-1": "10.0.0.2", "pve-2": "10.0.0.3"}
    assert "ansible_host: !unsafe '10.0.0.3'" in inventory and "pve_node: !unsafe 'pve-2'" in inventory
    assert {"pve-1", "pve-2"} <= ui.app_state.store.host_names()
    # A node no server uses any more keeps its address until it is removed; one in use can't be removed.
    r = post(ui, "/ssh", {"action": "remove", "node": "pve-2"})
    assert r.status_code == 422 and "Servers still use pve-2" in r.json()["error"]
    rows.pop("servers-1-pve_node")
    rows.pop("servers-2-pve_node")
    post(ui, "/servers", rows)
    data = get(ui, "/api/ssh").json()
    assert [(n["name"], n["in_use"]) for n in data["nodes"]] == [("pve-1", True), ("pve-2", False)]
    assert "Removed node pve-2's" in post(ui, "/ssh", {"action": "remove", "node": "pve-2"}).json()["message"]
    assert [n["name"] for n in get(ui, "/api/ssh").json()["nodes"]] == ["pve-1"]


# --- Runs ------------------------------------------------------------------------------------------------------


def wait_done(ui, run_id, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        run = ui.app_state.runner.get(run_id)
        if run.done:
            return run
        time.sleep(0.05)
    raise AssertionError("run didn't finish")


def test_run_needs_an_inventory(ui):
    r = post(ui, "/run", {"playbook": "site"})
    assert r.status_code == 422 and "Save the settings first" in r.json()["error"]
    r = post(ui, "/run", {"playbook": "nope"})
    assert r.status_code == 422 and "Choose what to run" in r.json()["error"]


def test_run_page_data(ui):
    data = get(ui, "/api/run").json()
    assert [p["key"] for p in data["playbooks"]] == ["build-installer", "provision", "baseline", "site", "keys",
                                                     "updates-check", "updates"]
    assert data["playbooks"][4] == {"key": "keys", "playbook": "playbooks/baseline.yml",
                                    "description": "Re-sync the admin user's SSH keys only",
                                    "extra": ["--tags", "ssh_keys"], "writes_keys": True}
    assert data["playbooks"][5] == {"key": "updates-check", "playbook": "playbooks/updates.yml",
                                    "description": "List each server's pending updates, changing nothing",
                                    "extra": ["--check"], "writes_keys": False}
    assert [p["key"] for p in data["playbooks"] if p["writes_keys"]] == ["provision", "baseline", "site", "keys"]
    assert "all" in data["names"] and data["current_run"] is None and len(data["steps"]) == 5


def test_run_stream_and_history(ui):
    configure(ui)
    data = get(ui, "/api/run").json()
    assert "web-00" in data["names"] and not all(s["done"] for s in data["steps"])
    for hostile in ("web-00; id", "-e @/etc/passwd", "--become", "web-00\nid", "-web-00"):
        r = post(ui, "/run", {"playbook": "provision", "check": "on", "limit": hostile})
        assert r.status_code == 422 and "isn't a" in r.json()["error"], hostile
    for hostile in ("provision --become", "-e @/etc/passwd", "site;id"):
        r = post(ui, "/run", {"playbook": hostile})
        assert r.status_code == 422 and "Choose what to run" in r.json()["error"], hostile
    assert ui.app_state.runner.history() == []
    r = post(ui, "/run", {"playbook": "provision", "check": "on", "diff": "on", "limit": "web-00"})
    run_id = r.json()["run"]["id"]
    assert r.json()["redirect"] == f"/runs/{run_id}"
    run = wait_done(ui, run_id)
    assert run.status == "succeeded" and run.check and run.limit == "web-00"
    stream = ui.get(f"/runs/{run_id}/stream").text
    assert "data: ARGS -i" in stream and "--check --diff --limit=web-00 playbooks/provision-vms.yml" in stream
    assert TOKEN_SECRET not in stream and "data: SECRET ********" in stream
    assert stream.rstrip().endswith("event: end\ndata: succeeded")
    resumed = ui.get(f"/runs/{run_id}/stream", headers={"Last-Event-ID": "999999"}).text
    assert "ARGS" not in resumed and "event: end" in resumed
    detail = get(ui, f"/api/runs/{run_id}").json()
    assert "PLAY RECAP" in detail["log"] and detail["offset"] == len(detail["log"].encode())
    assert detail["run"]["status"] == "succeeded" and detail["run"]["done"] is True
    assert detail["run"]["playbook"] == "playbooks/provision-vms.yml" and detail["run"]["returncode"] == 0
    assert ui.get(f"/runs/{run_id}").url.path == f"/runs/{run_id}"
    log = ui.get(f"/runs/{run_id}/log")
    assert log.headers["content-type"].startswith("text/plain") and "PLAY RECAP" in log.text
    runs = get(ui, "/api/runs").json()["runs"]
    assert [(r["id"], r["action"], r["check"], r["diff"], r["limit"]) for r in runs] == [
        (run_id, "provision", True, True, "web-00")]
    assert get(ui, "/api/overview").json()["runs"][0]["id"] == run_id
    assert ui.get("/runs/20200101-000000-abcdef").url.path == "/runs"
    r = get(ui, "/api/runs/20200101-000000-abcdef")
    assert r.status_code == 404 and r.json()["redirect"] == "/runs"
    r = ui.get("/runs/..%2F..%2Fetc")
    assert r.url.path == "/runs" or r.status_code == 404
    assert get(ui, "/api/runs/..%2F..%2Fetc").status_code == 404


def test_run_uses_the_ca_bundle(ui):
    from .test_sshkeys import make_ca

    configure(ui)
    post(ui, "/proxmox", {"action": "save-ca", "ca_pem": make_ca()})
    run_id = post(ui, "/run", {"playbook": "build-installer"}).json()["run"]["id"]
    wait_done(ui, run_id)
    assert f"CA {ui.app_state.settings.ca_bundle}" in ui.get(f"/runs/{run_id}/log").text


def test_stop_a_run(ui):
    configure(ui)
    ui.app_state.settings.run_env["FAKE_DELAY"] = "30"
    run_id = post(ui, "/run", {"playbook": "site", **keys_ticked(ui)}).json()["run"]["id"]
    data = get(ui, "/api/run").json()
    assert data["current_run"]["id"] == run_id and data["current_run"]["status"] == "running"
    assert get(ui, "/api/overview").json()["current_run"]["id"] == run_id
    assert get(ui, f"/api/runs/{run_id}").json()["run"]["done"] is False
    r = post(ui, "/run", {"playbook": "baseline"})
    assert r.status_code == 422 and "Another run" in r.json()["error"]
    r = post(ui, f"/runs/{run_id}/stop")
    assert "Stopping the run" in r.json()["message"] and r.json()["kind"] == "warning"
    assert wait_done(ui, run_id).status == "stopped"
    r = post(ui, f"/runs/{run_id}/stop")
    assert r.json()["message"] == "The run isn't running any more."
    ui.app_state.settings.run_env.pop("FAKE_DELAY")


def test_runs_need_sign_in(ui):
    configure(ui)
    run_id = post(ui, "/run", {"playbook": "site", **keys_ticked(ui)}).json()["run"]["id"]
    wait_done(ui, run_id)
    post(ui, "/logout")
    for path in (f"/runs/{run_id}", f"/runs/{run_id}/log", f"/runs/{run_id}/stream", "/ssh/id_ed25519.pub"):
        assert ui.get(path).url.path == "/login", path
    assert get(ui, f"/api/runs/{run_id}").status_code == 401


def test_module_entry_point(monkeypatch, settings, capsys):
    import usas_web.__main__ as entry

    seen = {}
    monkeypatch.setattr(entry, "from_env", lambda: settings)
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **kw: seen.update(kw))
    entry.main()
    out = capsys.readouterr().out
    assert "Setup code: " in out and seen["port"] == 8080 and seen["server_header"] is False
    assert seen["proxy_headers"] is False
    record = entry.logging.LogRecord("uvicorn.access", 20, "", 0, '"GET /healthz HTTP/1.1" 200', None, None)
    assert not entry._QuietHealthChecks().filter(record)


def test_the_entry_point_logs_what_happens_at_start_up(monkeypatch, settings, capsys):
    # The Vault repair (and anything else create_app logs) used to go nowhere: the handler came after it.
    import usas_web.__main__ as entry

    def create_app(s):
        entry.logging.getLogger("usas_web").info("Rewrote the Vault")
        return m.create_app(s)

    monkeypatch.setattr(entry, "from_env", lambda: settings)
    monkeypatch.setattr(entry, "create_app", create_app)
    monkeypatch.setattr(entry.uvicorn, "run", lambda app, **kw: None)
    ui_log = entry.logging.getLogger("usas_web")
    before = list(ui_log.handlers)
    try:
        entry.main()
    finally:
        for handler in ui_log.handlers[len(before):]:
            ui_log.removeHandler(handler)
    assert "INFO:     Rewrote the Vault" in capsys.readouterr().err


def test_the_node_is_picked_from_the_cluster(ui, monkeypatch):
    # Before a connection test there is no node list.
    assert get(ui, "/api/proxmox").json()["cluster"] == {}

    monkeypatch.setattr(m, "test_proxmox", lambda *a: PveResult(
        version="9.1.1", nodes=["hephaestus", "zeus"], status={"hephaestus": "online", "zeus": "offline"},
        cluster="homelab"))
    r = post(ui, "/proxmox", {"action": "test", **PROXMOX, "pve_node": ""})
    data = r.json()
    assert "cluster homelab" in data["message"] and "now a list" in data["message"]
    assert data["cluster"] == {"name": "homelab", "nodes": {"hephaestus": "online", "zeus": "offline"},
                               "iso_storages": {}}
    assert ui.app_state.store.load().values == {}  # the test still saves no form values
    assert get(ui, "/api/proxmox").json()["cluster"] == data["cluster"]

    # A name that isn't in the cluster is refused, with a hint when only the case differs.
    r = post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_node": "Hephaestus"})
    assert r.status_code == 422
    error = r.json()["errors"]["pve_node"]
    assert "Hephaestus isn't a node in the cluster (hephaestus, zeus)" in error
    assert "case-sensitive: did you mean hephaestus?" in error
    r = post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_node": "athena"})
    assert r.status_code == 422 and "did you mean" not in r.json()["errors"]["pve_node"]

    r = post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_node": "hephaestus"})
    assert r.json()["message"] == "Saved the Proxmox settings."
    assert ui.app_state.store.load().values["pve_node"] == "hephaestus"
    assert get(ui, "/api/proxmox").json()["values"]["pve_node"] == "hephaestus"


def test_a_damaged_settings_file_is_ignored(ui, settings):
    settings.settings_file.write_text("{not json")
    assert ui.app_state.store.cluster() == {}
    settings.settings_file.write_text('{"cluster": {"name": "x", "nodes": ["not", "a", "dict"]}}')
    assert ui.app_state.store.cluster() == {}
    r = post(ui, "/proxmox", {"action": "save", **PROXMOX})  # no node list: any valid name is accepted
    assert r.json()["message"] == "Saved the Proxmox settings."


def test_the_api_timeout_is_an_advanced_proxmox_setting(ui):
    fields = {f["name"]: f for f in get(ui, "/api/proxmox").json()["fields"]}
    assert fields["pve_api_timeout"]["advanced"] and fields["pve_api_timeout"]["default"] == "60"
    r = post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_api_timeout": "120"})
    assert r.status_code == 200
    assert ui.app_state.store.load().values["pve_api_timeout"] == 120
    r = post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_api_timeout": "1"})
    assert r.status_code == 422


def test_the_iso_storage_is_picked_from_the_storages_that_allow_isos(ui, monkeypatch):
    monkeypatch.setattr(m, "test_proxmox", lambda *a: PveResult(
        version="9.1.1", nodes=["pve-1"], status={"pve-1": "online"},
        iso_storages={"local": "dir", "synology-nfs": "nfs, shared"}))
    r = post(ui, "/proxmox", {"action": "test", **PROXMOX})
    data = r.json()
    assert "the ISO storage a list of the storages that allow ISO images (local, synology-nfs)" in data["message"]
    assert data["test_result"]["iso_storages"] == ["local", "synology-nfs"]
    assert get(ui, "/api/proxmox").json()["cluster"]["iso_storages"] == {"local": "dir", "synology-nfs": "nfs, shared"}

    r = post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_iso_storage": "backup-nfs"})
    assert r.status_code == 422
    assert "backup-nfs isn't a storage that allows ISO images" in r.json()["errors"]["pve_iso_storage"]
    r = post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_iso_storage": "synology-nfs"})
    assert r.status_code == 200
    assert ui.app_state.store.load().values["pve_iso_storage"] == "synology-nfs"
    r = post(ui, "/proxmox", {"action": "save", **PROXMOX, "pve_iso_storage": "bad;id"})
    assert r.status_code == 422


# --- VMs ----------------------------------------------------------------------------------------------------


def fake_pve(monkeypatch, version="9.1.1", agent_status=200, resources=None, calls=None, extra=None):
    """Answers the VMs page's API calls: two VMs, one with an agent; extra adds answers by path."""
    def get(url, **kw):
        path = url.split("/api2/json", 1)[1]
        if calls is not None:
            calls.append((url, kw))
        data = {
            "/version": {"version": version},
            "/cluster/resources?type=vm": [
                {"vmid": 4000, "name": "web-00", "node": "pve-1", "type": "qemu", "status": "running"},
                {"vmid": 101, "name": "app", "node": "pve-1", "type": "qemu", "status": "running"},
            ] if resources is None else resources,
            "/nodes/pve-1/qemu/4000/config": {"ostype": "l26"},
            "/nodes/pve-1/qemu/101/config": {"agent": "1", "ostype": "l26"},
            "/nodes/pve-1/qemu/101/agent/network-get-interfaces": {"result": [
                {"name": "eth0", "ip-addresses": [{"ip-address": "10.0.0.51", "ip-address-type": "ipv4"}]}]},
            "/nodes/pve-1/qemu/101/agent/get-osinfo": {"result": {"id": "ubuntu", "version-id": "26.04"}},
            "/nodes/pve-1/qemu/101/agent/get-host-name": {"result": {"host-name": "app"}},
            **(extra or {}),
        }.get(path)
        status = agent_status if "/agent/" in path else 200 if data is not None else 500
        response = requests.Response()
        response.status_code = status
        response._content = json.dumps({"data": data} if status < 400 else {"data": None, "message": "nope"}).encode()
        return response
    monkeypatch.setattr(remote.requests, "get", get)


def test_vms_needs_sign_in_and_the_api(ui, monkeypatch):
    r = get(ui, "/api/vms")
    assert r.status_code == 409 and r.json()["setup"] == "/proxmox" and "Proxmox API first" in r.json()["error"]
    post(ui, "/logout")
    r = get(ui, "/api/vms")
    assert r.status_code == 401 and r.json()["redirect"] == "/login?next=/vms"


def test_vms_lists_the_cluster(ui, monkeypatch):
    configure(ui)
    calls = []
    fake_pve(monkeypatch, calls=calls)
    r = get(ui, "/api/vms")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["version"] == "9.1.1" and data["complete"] and data["notes"] == [] and data["fetched"] > 0
    rows = {row["vmid"]: row for row in data["vms"]}
    # The inventory knows VM 4000 (web-00); the guest agent knows VM 101.
    assert (rows[4000]["ip"], rows[4000]["ip_source"], rows[4000]["inventory_name"]) == \
        ("10.0.0.10", "inventory", "web-00")
    assert (rows[101]["ip"], rows[101]["ip_source"], rows[101]["support"]) == ("10.0.0.51", "agent", "supported")
    url, kw = calls[0]
    assert url.startswith("https://pve.example.lan:8006/api2/json/")
    assert kw["headers"]["Authorization"] == f"PVEAPIToken=ansible@pve!automation={TOKEN_SECRET}"
    assert kw["verify"] is True and kw["timeout"] == m.VM_API_TIMEOUT  # verified TLS, a short timeout
    assert TOKEN_SECRET not in r.text


@pytest.mark.parametrize("version,words", [("9.1.1", "add VM.GuestAgent.Audit"), ("8.4.14", "needs VM.Monitor")])
def test_vms_explains_a_forbidden_agent(ui, monkeypatch, version, words):
    configure(ui)
    fake_pve(monkeypatch, version=version, agent_status=403)
    data = get(ui, "/api/vms").json()
    assert data["forbidden"] == 1 and len(data["notes"]) == 1 and words in data["notes"][0]["message"]
    assert "of 1 VM for" in data["notes"][0]["message"]


def test_vms_without_tls_verification_says_so(ui, monkeypatch):
    configure(ui)
    post(ui, "/proxmox", {"action": "save", **{**PROXMOX, "pve_validate_certs": ""}})
    calls = []
    fake_pve(monkeypatch, calls=calls)
    data = get(ui, "/api/vms").json()
    assert calls[0][1]["verify"] is False and "isn't verified" in data["notes"][0]["message"]


def test_vms_when_the_cluster_cant_be_listed(ui, monkeypatch):
    configure(ui)

    def down(url, **kw):
        raise requests.exceptions.ConnectionError()
    monkeypatch.setattr(remote.requests, "get", down)
    r = get(ui, "/api/vms")
    assert r.status_code == 502 and "Couldn't connect to pve.example.lan:8006" in r.json()["error"]


# --- VMs: selecting VMs and running the baseline against them in check mode ------------------------------------

ED = "AAAAC3NzaC1lZDI1NTE5AAAAIOMq"


def finished(c, run_id):
    # A run is done before the runner calls its finish hook, which writes a VM run's run.finished entry: wait for
    # that too, or a test may read the entry of an earlier run.
    deadline = time.time() + 20
    while time.time() < deadline:
        run = c.app_state.runner.get(run_id)
        if run.done and (run.kind not in m.VM_RUNS or any(
                e["event"] == "run.finished" and e.get("run") == run_id for e in c.app_state.audit.entries())):
            return run
        time.sleep(0.05)
    raise AssertionError("the run didn't finish")


def scan_answers(monkeypatch, calls=None):
    from usas_web import sshkeys

    def run(argv, **kw):
        if calls is not None:
            calls.append(argv)
        if argv[0] == "ssh-keyscan":
            return sshkeys.subprocess.CompletedProcess(argv, 0, f"{argv[-1]} ssh-ed25519 {ED}\n", "")
        return sshkeys.subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(sshkeys.subprocess, "run", run)


def test_vms_pin_plan_and_check(ui, monkeypatch):
    configure(ui)
    fake_pve(monkeypatch)
    calls = []
    scan_answers(monkeypatch, calls)
    rows = {row["vmid"]: row for row in get(ui, "/api/vms").json()["vms"]}
    assert rows[101]["selectable"] and rows[101]["alias"] == "usas-pve-101" and rows[101]["pinned"] == []
    data = get(ui, "/api/vms").json()
    assert data["run"]["default_preset"] == "full" and data["run"]["max_hosts"] == 25
    assert data["run"]["user"] == "sysadmin"

    # Pin VM 101's key: scan, then trust only with the box ticked.
    r = post(ui, "/vms/hostkey", {"action": "scan", "vmid": "101", "address": "10.0.0.51", "port": "2222"})
    assert r.status_code == 200 and r.json()["scanned"][0]["fingerprint"].startswith("SHA256:")
    assert calls[-1][-4:] == ["-p", "2222", "--", "10.0.0.51"]
    assert post(ui, "/vms/hostkey", {"action": "trust", "vmid": "101"}).status_code == 422
    post(ui, "/vms/hostkey", {"action": "scan", "vmid": "101", "address": "10.0.0.51", "port": ""})
    r = post(ui, "/vms/hostkey", {"action": "trust", "vmid": "101", "confirm": "on"})
    assert r.status_code == 200 and r.json()["pinned"]
    assert "usas-pve-101" in ui.app_state.keys.pins()
    ui.app_state.keys.generate()
    r = post(ui, "/vms/hostkey", {"action": "test", "vmid": "101", "address": "10.0.0.51", "port": "",
                                  "user": "ubuntu"})
    assert r.status_code == 200 and "ubuntu@10.0.0.51" in r.json()["message"]
    r = post(ui, "/vms/hostkey", {"action": "test", "vmid": "101", "address": "10.0.0.51", "user": "Root"})
    assert r.status_code == 422 and "Linux user name" in r.json()["error"]

    # web-00 (VM 4000) has no pin yet, and no known key: the plan says so per VM.
    plan = {"vmid": ["101", "4000"], "preset": "full", "vm-101-address": "10.0.0.51", "vm-101-user": "ubuntu"}
    r = post(ui, "/vms/plan", plan)
    assert r.status_code == 422 and "Trust VM 4000" in r.json()["errors"]["vm-4000-hostkey"]
    # A server the project installed was trusted then: its pin starts from that entry.
    known = ui.app_state.settings.known_hosts
    known.write_text(known.read_text() + f"10.0.0.10 ssh-ed25519 {ED}\n")
    r = post(ui, "/vms/plan", plan)
    assert r.status_code == 200, r.text
    reviewed = r.json()
    assert [t["name"] for t in reviewed["plan"]["targets"]] == ["vm-101", "web-00"]
    assert any("firewall" in w for w in reviewed["plan"]["warnings"])

    r = post(ui, "/vms/run", {"plan_id": reviewed["plan_id"], "mode": "apply"})
    assert r.status_code == 422 and "check mode first" in r.json()["error"]
    r = post(ui, "/vms/run", {"plan_id": "nope", "mode": "check"})
    assert r.status_code == 422 and "expired" in r.json()["error"]
    r = post(ui, "/vms/run", {"plan_id": reviewed["plan_id"], "mode": "check"})
    assert r.status_code == 200, r.text
    run = finished(ui, r.json()["run"]["id"])
    assert (run.kind, run.check, run.diff, run.plan) == ("vms", True, True, reviewed["plan"]["digest"])
    assert [t["vmid"] for t in run.targets] == [101, 4000]
    log = ui.app_state.runner.log_path(run.id).read_text()
    assert "--check --diff --limit=vm-101,web-00 playbooks/baseline.yml" in log
    assert f"{run.id}.inventory.yml" in log and "--tags" not in log
    inventory = ui.app_state.runner.path(run.id, ".inventory.yml").read_text()
    assert TOKEN_SECRET not in inventory and "admin pass" not in inventory
    detail = get(ui, f"/api/runs/{run.id}").json()
    assert detail["hosts"] is None and detail["run"]["kind"] == "vms"
    ui.app_state.runner.path(run.id, ".hosts.json").write_text(json.dumps(
        {"finished": True, "hosts": {"vm-101": {"ok": 1, "failed_tasks": [{"task": "t", "message": TOKEN_SECRET}]}}}))
    hosts = get(ui, f"/api/runs/{run.id}/hosts").json()
    assert hosts["done"] and hosts["hosts"]["hosts"]["vm-101"]["failed_tasks"][0]["message"] == "********"
    assert get(ui, "/api/runs/20250101-000000-abcdef/hosts").status_code == 404

    assert post(ui, "/vms/hostkey", {"action": "forget", "vmid": "101"}).status_code == 200
    assert "usas-pve-101" not in ui.app_state.keys.pins()


def test_vms_plan_refuses(ui, monkeypatch):
    configure(ui)
    fake_pve(monkeypatch)
    scan_answers(monkeypatch)
    for data in ({"action": "scan", "vmid": "12"}, {"action": "rm", "vmid": "101"}):
        assert post(ui, "/vms/hostkey", data).status_code == 403
    r = post(ui, "/vms/hostkey", {"action": "scan", "vmid": "101", "address": "-oProxyCommand=id"})
    assert r.status_code == 422
    assert post(ui, "/vms/plan", {"vmid": ["101;id"], "preset": "full"}).status_code == 403
    r = post(ui, "/vms/plan", {"vmid": ["101"], "preset": "everything"})
    assert r.status_code == 422 and "preset" in r.json()["errors"]
    r = post(ui, "/vms/plan", {"vmid": [str(n) for n in range(100, 126)], "preset": "full"})
    assert r.status_code == 422 and "at most 25" in r.json()["errors"]["selection"]
    ui.app_state.keys.generate()
    r = post(ui, "/vms/plan", {"vmid": ["101"], "preset": "keys", "vm-101-address": "10.0.0.51",
                               "vm-101-user": "ubuntu"})
    assert r.status_code == 422 and "Trust VM 101" in r.json()["errors"]["vm-101-hostkey"]


def test_vms_plan_needs_the_api_and_a_cluster(ui, monkeypatch):
    r = post(ui, "/vms/plan", {"vmid": ["101"], "preset": "full"})
    assert r.status_code == 409
    configure(ui)
    ui.app_state.keys.generate()

    def down(url, **kw):
        raise requests.exceptions.ConnectionError()
    monkeypatch.setattr(remote.requests, "get", down)
    r = post(ui, "/vms/plan", {"vmid": ["101"], "preset": "full"})
    assert r.status_code == 502


def test_vms_run_refused_while_another_runs(ui, monkeypatch):
    configure(ui)
    fake_pve(monkeypatch)
    scan_answers(monkeypatch)
    r = post(ui, "/vms/plan", {"vmid": ["101"], "preset": "keys"})
    assert r.status_code == 422 and "SSH key first" in r.json()["errors"]["selection"]
    ui.app_state.keys.generate()
    post(ui, "/vms/hostkey", {"action": "scan", "vmid": "101", "address": "10.0.0.51"})
    post(ui, "/vms/hostkey", {"action": "trust", "vmid": "101", "confirm": "on"})
    reviewed = post(ui, "/vms/plan", {"vmid": ["101"], "preset": "keys", "vm-101-address": "10.0.0.51",
                                      "vm-101-user": "ubuntu"}).json()
    ui.app_state.runner.settings.run_env["FAKE_DELAY"] = "5"
    first = post(ui, "/vms/run", {"plan_id": reviewed["plan_id"], "mode": "check"}).json()["run"]
    r = post(ui, "/vms/run", {"plan_id": reviewed["plan_id"], "mode": "check"})
    assert r.status_code == 422 and "Another run" in r.json()["error"]
    ui.app_state.runner.stop(first["id"])
    finished(ui, first["id"])
    # Plans expire.
    session_plans = next(iter(ui.app_state.auth._sessions.values())).vm_plans
    for key, (_, plan) in list(session_plans.items()):
        session_plans[key] = (0.0, plan)
    r = post(ui, "/vms/run", {"plan_id": reviewed["plan_id"], "mode": "check"})
    assert r.status_code == 422 and "expired" in r.json()["error"]


# --- VMs: real runs after a passing check run, and the audit log ------------------------------------------------


def checked(ui, monkeypatch, override=False):
    """A finished check run of a plan for VM 101 (outside the inventory), with its key pinned."""
    configure(ui)
    ui.app_state.keys.generate()
    resources = [{"vmid": 101, "name": "app", "node": "pve-1", "type": "qemu", "status": "running"}]
    fake_pve(monkeypatch, resources=resources)
    scan_answers(monkeypatch)
    post(ui, "/vms/hostkey", {"action": "scan", "vmid": "101", "address": "10.0.0.51", "port": "2222"})
    post(ui, "/vms/hostkey", {"action": "trust", "vmid": "101", "confirm": "on"})
    form = {"vmid": ["101"], "preset": "keys", "vm-101-address": "10.0.0.51", "vm-101-user": "ubuntu"}
    if override:
        form["vm-101-override"] = "on"
    reviewed = post(ui, "/vms/plan", form).json()
    started = post(ui, "/vms/run", {"plan_id": reviewed["plan_id"], "mode": "check"}).json()["run"]
    return finished(ui, started["id"])


def events(ui):
    return [e["event"] for e in reversed(ui.app_state.audit.entries())]


def test_a_passing_check_run_can_be_applied_once(ui, monkeypatch):
    check = checked(ui, monkeypatch, override=True)
    detail = get(ui, f"/api/runs/{check.id}").json()
    assert detail["apply"]["possible"] and detail["apply"]["until"] == int(check.finished) + m.CHECK_TTL
    r = post(ui, "/vms/apply", {"run_id": check.id})
    assert r.status_code == 422 and "Tick the box" in r.json()["error"]
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    assert r.status_code == 200, r.text
    real = finished(ui, r.json()["run"]["id"])
    assert (real.check, real.diff, real.applied_from, real.plan, real.tags) == (False, True, check.id, check.plan,
                                                                               ["ssh_keys"])
    runner = ui.app_state.runner
    assert runner.path(real.id, ".inventory.yml").read_text() == runner.path(check.id, ".inventory.yml").read_text()
    log = runner.log_path(real.id).read_text()
    assert "--check" not in log and "--tags=ssh_keys --diff --limit=vm-101 playbooks/baseline.yml" in log
    assert get(ui, f"/api/runs/{real.id}").json()["apply"] is None
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    assert r.status_code == 422 and "run already" in r.json()["error"]
    assert events(ui) == ["hostkey.pin", "vm.override", "run.check", "run.finished", "run.refused", "run.apply",
                          "run.finished", "run.refused"]
    entries = {e["event"]: e for e in ui.app_state.audit.entries()}
    pin = entries["hostkey.pin"]
    assert (pin["vmid"], pin["address"], pin["port"], pin["alias"]) == (101, "10.0.0.51", 2222, "usas-pve-101")
    assert pin["session"] and pin["client"] and pin["fingerprints"][0].startswith("SHA256:")
    applied = entries["run.apply"]
    assert applied["check"] == check.id and applied["confirmed"] and applied["targets"][0]["address"] == "10.0.0.51"
    assert entries["run.finished"]["status"] == "succeeded"
    assert TOKEN_SECRET not in ui.app_state.audit.read().decode()
    # Downloadable from History, signed in only.
    r = ui.get("/audit.jsonl")
    assert r.status_code == 200 and r.headers["content-disposition"].endswith('"usas-audit.jsonl"')
    assert r.content == ui.app_state.audit.read()


@pytest.mark.parametrize("change, words", [
    ("failed", "didn't succeed"), ("old", "more than 30 minutes"), ("settings", "Settings were saved"),
    ("pin", "pinned host keys changed"), ("inventory", "inventory is gone"), ("playbook", "started from the VMs"),
])
def test_a_real_run_needs_a_fresh_passing_check_of_the_same_plan(ui, monkeypatch, change, words):
    check = checked(ui, monkeypatch)
    runner = ui.app_state.runner
    if change == "failed":
        check.status = "failed"
        runner._save(check)
    elif change == "old":
        check.finished -= m.CHECK_TTL + 1
        runner._save(check)
    elif change == "settings":
        post(ui, "/hardening", HARDENING)
    elif change == "pin":
        from usas_web.sshkeys import HostKey as Key
        ui.app_state.keys.trust("usas-pve-101", [Key("usas-pve-101", "ssh-ed25519", "AAAAC3NzaC1lZDI1NTE5AAAAIOMr")])
    elif change == "inventory":
        runner.path(check.id, ".inventory.yml").unlink()
    elif change == "playbook":
        check = finished(ui, post(ui, "/run", {"playbook": "baseline", "check": "on"}).json()["run"]["id"])
    detail = get(ui, f"/api/runs/{check.id}").json()
    assert detail["apply"] is None if change == "playbook" else not detail["apply"]["possible"]
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    assert r.status_code == 422 and words in r.json()["error"]
    assert ui.app_state.audit.entries()[0]["event"] == "run.refused"


def test_apply_refused_while_another_runs_and_for_unknown_runs(ui, monkeypatch):
    check = checked(ui, monkeypatch)
    r = post(ui, "/vms/apply", {"run_id": "nope", "confirm": "on"})
    assert r.status_code == 422 and "started from the VMs page" in r.json()["error"]
    ui.app_state.runner.settings.run_env["FAKE_DELAY"] = "5"
    other = post(ui, "/run", {"playbook": "keys", **keys_ticked(ui)}).json()["run"]
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    assert r.status_code == 422 and "Another run" in r.json()["error"]
    ui.app_state.runner.stop(other["id"])
    finished(ui, other["id"])


# --- VMs: the updates playbook ---------------------------------------------------------------------------------

SNAPSHOT_OK = {"/access/permissions?path=/vms/101": {"/vms/101": {"VM.Audit": 1, "VM.Snapshot": 1}},
               "/nodes/pve-1/qemu/101/feature?feature=snapshot": {"hasFeature": 1}}


def pinned(ui, monkeypatch, extra=None):
    """VM 101 (outside the inventory, tagged for an update group and managed by HA) with its key pinned."""
    configure(ui)
    ui.app_state.keys.generate()
    resources = [{"vmid": 101, "name": "app", "node": "pve-1", "type": "qemu", "status": "running",
                  "tags": "usas-group-web;prod", "hastate": "started"}]
    fake_pve(monkeypatch, resources=resources, extra=extra)
    scan_answers(monkeypatch)
    post(ui, "/vms/hostkey", {"action": "scan", "vmid": "101", "address": "10.0.0.51"})
    post(ui, "/vms/hostkey", {"action": "trust", "vmid": "101", "confirm": "on"})


UPDATES_FORM = {"vmid": ["101"], "preset": "updates", "vm-101-address": "10.0.0.51", "vm-101-user": "ubuntu",
                "vm-101-ufw": "8080/tcp", "vm-101-hostname": "on"}


def test_vms_updates_check_then_apply(ui, monkeypatch):
    pinned(ui, monkeypatch)
    data = get(ui, "/api/vms").json()
    assert data["run"]["updates"] == {"updates-scope": ["all", "security"], "updates-reboot": ["never", "if_required"]}
    form = {**UPDATES_FORM, "updates-reboot": "if_required", "updates-window": "on"}
    r = post(ui, "/vms/plan", form)
    assert r.status_code == 200, r.text
    plan = r.json()["plan"]
    assert (plan["playbook"], plan["preset_label"], plan["tags"]) == ("updates", "Updates", [])
    assert plan["options"] == {"updates_scope": "all", "updates_reboot": "if_required", "updates_snapshot": "false",
                               "updates_ignore_window": "true"}
    assert any("reboot if an update asks for it" in w and "vm-101" in w for w in plan["warnings"])
    assert any("window" in w and "audit log" in w for w in plan["warnings"])
    started = post(ui, "/vms/run", {"plan_id": r.json()["plan_id"], "mode": "check"}).json()["run"]
    check = finished(ui, started["id"])
    assert (check.kind, check.action, check.check, check.diff) == ("updates", "updates", True, False)
    assert check.options == plan["options"]
    runner = ui.app_state.runner
    log = runner.log_path(check.id).read_text()
    assert f"-e @{runner.path(check.id, '.vars.yml')} --check --limit=vm-101 playbooks/updates.yml" in log
    variables = runner.path(check.id, ".vars.yml").read_text()
    assert "updates_reboot: !unsafe 'if_required'" in variables
    assert f"updates_report_dir: !unsafe '{ui.app_state.settings.data_dir / 'updates' / 'reports'}'" in variables
    inventory = runner.path(check.id, ".inventory.yml").read_text()
    host = load_yaml(inventory)["all"]["children"]["usas_vms"]["hosts"]["vm-101"]
    # The baseline's per-VM settings don't apply; the cluster's facts order the waves.
    assert "webui_firewall_allow_host" not in host and "manage_hostname" not in host
    assert host["usas_pve_tags"] == ["usas-group-web", "prod"] and host["usas_pve_hastate"] == "started"
    assert host["ansible_become_password"] == "" and host["ansible_user"] == "ubuntu"
    entries = {e["event"]: e for e in ui.app_state.audit.entries()}
    assert entries["updates.window_ignored"]["vms"] == [101] and entries["updates.window_ignored"]["run"] == check.id
    assert entries["run.check"]["playbook"] == "updates" and entries["run.check"]["options"] == plan["options"]
    detail = get(ui, f"/api/runs/{check.id}").json()
    assert detail["apply"]["possible"] and detail["run"]["options"] == plan["options"]

    ui.app_state.runner.settings.run_env["FAKE_DELAY"] = "1"
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    assert r.status_code == 200, r.text
    # What the playbook reported, as the summary callback writes it, reaches the audit log's entry.
    real_id = r.json()["run"]["id"]
    runner.path(real_id, ".hosts.json").write_text(json.dumps(
        {"finished": True, "hosts": {"vm-101": {"ok": 3, "changed": 1, "failed": 0, "unreachable": 0}},
         "updates": {"hosts": {"vm-101": {"status": "updated"}}}}))
    real = finished(ui, real_id)
    assert (real.kind, real.action, real.check, real.applied_from, real.options) == (
        "updates", "updates", False, check.id, plan["options"])
    log = runner.log_path(real.id).read_text()
    assert "--check" not in log and "--limit=vm-101 playbooks/updates.yml" in log
    entries = {}
    for e in ui.app_state.audit.entries():  # the newest of each
        entries.setdefault(e["event"], e)
    assert entries["run.apply"]["playbook"] == "updates" and entries["run.apply"]["options"] == plan["options"]
    assert entries["run.finished"]["hosts"]["vm-101"]["updates"] == "updated"
    # The newest result of each server is kept for the Updates page.
    state = json.loads((ui.app_state.settings.data_dir / "updates" / "state.json").read_text())
    assert state["hosts"]["vm-101"] == {"run": real.id, "check": False, "finished": real.finished,
                                        "result": {"status": "updated"}}
    assert (ui.app_state.settings.data_dir / "updates" / "state.json").stat().st_mode & 0o777 == 0o600


def test_vms_updates_options_are_checked(ui, monkeypatch):
    pinned(ui, monkeypatch)
    for name, value in (("updates-scope", "everything"), ("updates-reboot", "always")):
        r = post(ui, "/vms/plan", {**UPDATES_FORM, name: value})
        assert r.status_code == 422 and name in r.json()["errors"]
    # A tampered check run's options make another plan: no real run.
    reviewed = post(ui, "/vms/plan", UPDATES_FORM).json()
    started = post(ui, "/vms/run", {"plan_id": reviewed["plan_id"], "mode": "check"}).json()["run"]
    check = finished(ui, started["id"])
    check.options = {**check.options, "updates_reboot": "if_required"}
    ui.app_state.runner._save(check)
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    assert r.status_code == 422 and "run the check again" in r.json()["error"]


def test_vms_updates_snapshots_need_the_privilege_and_the_disks(ui, monkeypatch):
    pinned(ui, monkeypatch, extra={"/access/permissions?path=/vms/101": {"/vms/101": {"VM.Audit": 1}}})
    r = post(ui, "/vms/snapshots", {"vmid": ["101", "999"]})
    assert r.status_code == 200, r.text
    assert r.json()["vms"] == [
        {"vmid": 101, "possible": False,
         "reason": 'The API token\'s role lacks VM.Snapshot (docs/updates.md, "Snapshots").'},
        {"vmid": 999, "possible": False, "reason": "It isn't on the cluster any more."}]
    r = post(ui, "/vms/plan", {**UPDATES_FORM, "updates-snapshot": "on"})
    assert r.status_code == 422 and "VM.Snapshot" in r.json()["errors"]["updates-snapshot"]
    assert post(ui, "/vms/snapshots", {"vmid": ["1;id"]}).status_code == 403

    ui.app_state.lister = None
    fake_pve(monkeypatch, resources=[{"vmid": 101, "name": "app", "node": "pve-1", "type": "qemu",
                                      "status": "running"}],
             extra={**SNAPSHOT_OK, "/nodes/pve-1/qemu/101/feature?feature=snapshot": {"hasFeature": 0}})
    assert post(ui, "/vms/snapshots", {"vmid": ["101"]}).json()["vms"][0]["reason"] == (
        "Proxmox says its disks don't support snapshots.")
    fake_pve(monkeypatch, resources=[{"vmid": 101, "name": "app", "node": "pve-1", "type": "qemu",
                                      "status": "running"}], extra=SNAPSHOT_OK)
    answer = post(ui, "/vms/snapshots", {"vmid": ["101"]}).json()
    assert answer["vms"] == [{"vmid": 101, "possible": True, "reason": ""}]
    r = post(ui, "/vms/plan", {**UPDATES_FORM, "updates-snapshot": "on"})
    assert r.status_code == 200 and r.json()["plan"]["options"]["updates_snapshot"] == "true"


def test_updates_from_the_run_page_write_their_report_to_the_data_folder(ui):
    configure(ui)
    run = finished(ui, post(ui, "/run", {"playbook": "updates-check"}).json()["run"]["id"])
    runner = ui.app_state.runner
    assert run.extra_vars and run.options == {}
    assert "--check" in runner.log_path(run.id).read_text()
    assert "updates_report_dir" in runner.path(run.id, ".vars.yml").read_text()


def test_pins_forgotten_and_adopted_are_audited(ui, monkeypatch):
    configure(ui)
    ui.app_state.keys.generate()
    fake_pve(monkeypatch)
    scan_answers(monkeypatch)
    known = ui.app_state.settings.known_hosts
    known.write_text(f"10.0.0.10 ssh-ed25519 {ED}\n")
    post(ui, "/vms/plan", {"vmid": ["4000"], "preset": "keys"})
    post(ui, "/vms/hostkey", {"action": "forget", "vmid": "4000"})
    adopt, forget = reversed(ui.app_state.audit.entries())
    assert (adopt["event"], adopt["vmid"], adopt["address"]) == ("hostkey.adopt", 4000, "10.0.0.10")
    assert forget["event"] == "hostkey.forget" and forget["fingerprints"] == adopt["fingerprints"]
    post(ui, "/logout")
    assert ui.get("/audit.jsonl", follow_redirects=False).status_code in (302, 303, 307)


# --- Updates: the page, its settings and the schedules ---------------------------------------------------------


def test_the_updates_page_and_its_settings(ui):
    configure(ui)
    data = get(ui, "/api/updates").json()
    names = [f["name"] for f in data["fields"]]
    assert names[:3] == ["updates_scope", "updates_apt_upgrade", "updates_kernel"] and "updates_serial" in names
    assert data["values"]["updates_serial"] == "25%" and data["hosts"] == {} and data["schedules"] == []
    assert data["days"][0] == "mon" and data["timezone"] == "Europe/Berlin" and data["minutes"] == [30, 720]
    r = post(ui, "/updates", {"updates_scope": "all", "updates_serial": "{{ lookup('pipe','id') }}"})
    assert r.status_code == 422 and "updates_serial" in r.json()["errors"]
    r = post(ui, "/updates", {"updates_scope": "security", "updates_apt_upgrade": "safe", "updates_reboot": "never",
                              "updates_serial": "2", "updates_notify": "always", "updates_kernel": "on"})
    assert r.status_code == 200, r.text
    saved = load_yaml(ui.app_state.settings.inventory_file.read_text())["all"]["vars"]
    assert (saved["updates_scope"], saved["updates_serial"], saved["updates_notify"]) == ("security", "2", "always")
    assert "updates_apt_upgrade" not in saved  # the role's default is left out


def schedule_form(run_id, **kw):
    start = time.strftime("%H:%M", time.gmtime(time.time() - 3600))
    return {"action": "create", "run_id": run_id, "name": "Nightly", "kind": "apply", "start": start,
            "minutes": "720", "timezone": "Etc/UTC", "schedule_current": PASSWORD,
            **{f"day-{d}": "on" for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}, **kw}


def updates_check(ui, monkeypatch):
    pinned(ui, monkeypatch)
    reviewed = post(ui, "/vms/plan", {**UPDATES_FORM, "updates-window": "on"}).json()
    started = post(ui, "/vms/run", {"plan_id": reviewed["plan_id"], "mode": "check"}).json()["run"]
    return finished(ui, started["id"])


def test_a_schedule_is_made_from_a_passing_check_with_the_password(ui, monkeypatch):
    check = updates_check(ui, monkeypatch)
    r = post(ui, "/updates/schedules", schedule_form(check.id, schedule_current="wrong"))
    assert r.status_code == 422 and "password is wrong" in r.json()["errors"]["schedule_current"]
    r = post(ui, "/updates/schedules", schedule_form(check.id, timezone="Nowhere/Land", start="25:00"))
    assert r.status_code == 422 and {"timezone", "start"} <= set(r.json()["errors"])
    baseline = finished(ui, post(ui, "/run", {"playbook": "baseline", "check": "on"}).json()["run"]["id"])
    r = post(ui, "/updates/schedules", schedule_form(baseline.id))
    assert r.status_code == 422 and "updates check run" in r.json()["error"]
    assert post(ui, "/updates/schedules", {"action": "rm"}).status_code == 403
    r = post(ui, "/updates/schedules", schedule_form(check.id))
    assert r.status_code == 200, r.text
    [made] = get(ui, "/api/updates").json()["schedules"]
    assert (made["name"], made["kind"], made["open"], made["made_from"]) == ("Nightly", "apply", True, check.id)
    assert made["targets"] == [{"vmid": 101, "name": "vm-101", "address": "10.0.0.51"}]
    # A schedule never ignores the update windows, whatever its check did.
    assert "updates_ignore_window" not in made["options"] and made["next"] > time.time()
    entry = ui.app_state.audit.entries()[0]
    assert entry["event"] == "schedule.created" and entry["session"] and entry["check"] == check.id
    assert ui.app_state.schedules.path.stat().st_mode & 0o777 == 0o600
    check.finished -= m.CHECK_TTL + 1
    ui.app_state.runner._save(check)
    r = post(ui, "/updates/schedules", schedule_form(check.id))
    assert r.status_code == 422 and "30 minutes" in r.json()["error"]
    r = post(ui, "/updates/schedules", {"action": "delete", "id": made["id"]})
    assert r.status_code == 200 and get(ui, "/api/updates").json()["schedules"] == []
    assert post(ui, "/updates/schedules", {"action": "delete", "id": made["id"]}).status_code == 404
    assert ui.app_state.audit.entries()[0]["event"] == "schedule.deleted"


def test_a_scheduled_apply_checks_first_and_installs_only_when_nothing_surprises(ui, monkeypatch):
    check = updates_check(ui, monkeypatch)
    post(ui, "/updates/schedules", schedule_form(check.id))
    sched, runner = ui.app_state.scheduler, ui.app_state.runner
    [s] = ui.app_state.schedules.load()
    # The check reports nothing (the fake playbook writes no results): no update follows.
    run_id = sched.run(s, "manual")
    first = finished(ui, run_id)
    assert (first.kind, first.check, first.schedule, first.options["updates_ignore_window"]) == (
        "updates", True, s.id, "false")
    deadline = time.time() + 5
    while "Not installed" not in ui.app_state.schedules.load()[0].last_outcome and time.time() < deadline:
        time.sleep(0.05)
    assert ui.app_state.schedules.load()[0].last_outcome == "Not installed: the check reported no server."
    assert not [r for r in runner.history() if r.applied_from == first.id]
    # A check whose servers are all fine is followed by the update with the same plan.
    runner.settings.run_env["FAKE_DELAY"] = "1"
    run_id = sched.run(ui.app_state.schedules.load()[0], "manual-2")
    runner.path(run_id, ".hosts.json").write_text(json.dumps(
        {"finished": True, "hosts": {}, "updates": {"hosts": {"vm-101": {"status": "pending"}}}}))
    finished(ui, run_id)
    deadline = time.time() + 10
    while not [r for r in runner.history() if r.applied_from == run_id] and time.time() < deadline:
        time.sleep(0.05)
    [real] = [r for r in runner.history() if r.applied_from == run_id]
    real = finished(ui, real.id)
    assert (real.check, real.schedule, real.plan) == (False, s.id, runner.get(run_id).plan)
    assert "--check" not in runner.log_path(real.id).read_text()
    assert "schedule.apply" in [e["event"] for e in ui.app_state.audit.entries()][:4]
    # A VM whose key isn't pinned any more refuses the whole run before anything is contacted.
    ui.app_state.keys.forget("usas-pve-101")
    assert sched.run(ui.app_state.schedules.load()[0], "manual-3") == ""
    assert ui.app_state.schedules.load()[0].last_outcome.startswith("Refused: Trust VM 101")


# --- The SSH keys a run installs: shown, confirmed, and remembered per server -----------------------------------

OTHER_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEXvN4hTFWhqcLvuKq0xEuTCHUoOfNUzvN0MXnXT1uSb"
REACHED = {"ok": 3, "changed": 1, "failed": 0, "unreachable": 0}


def run_keys(ui):
    return get(ui, "/api/run").json()["keys"]


def keys_run(ui, monkeypatch, playbook="keys", hosts=None, tick=True, **form):
    """Starts a real run (ticking "These are my keys" if tick), with the per-host results hosts (all servers
    reached by default), and waits until it ended and its keys were recorded."""
    names = [s["name"] for s in ui.app_state.store.load().servers]
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_HOSTS",
                        json.dumps(hosts if hosts is not None else {n: REACHED for n in names}))
    r = post(ui, "/run", {"playbook": playbook, **(keys_ticked(ui) if tick else {}), **form})
    assert r.status_code == 200, r.text
    return recorded(ui, r.json()["run"]["id"])


def recorded(ui, run_id):
    run = wait_done(ui, run_id)
    deadline = time.time() + 10
    while run_id in ui.app_state.pending_keys and time.time() < deadline:
        time.sleep(0.02)
    return run


def a_minute_later(ui):
    """The downloads kept to show the keys again are older than a minute now."""
    fetcher = ui.app_state.key_fetcher
    later = fetcher.clock() + 61
    fetcher.clock = lambda: later


def server_keys(ui):
    path = ui.app_state.settings.server_keys_file
    return json.loads(path.read_text())["servers"] if path.exists() else {}


def test_the_run_page_shows_the_keys_and_every_new_server_needs_a_look(ui):
    configure(ui, servers=2)
    keys = run_keys(ui)
    assert [(k["type"], k["fingerprint"], k["comment"], k["source"]) for k in keys["keys"]] == [
        ("ssh-ed25519", GITHUB_FINGERPRINT, "octocat@laptop", "github")]
    assert keys["github_user"] == "octocat" and keys["url"] == "https://github.com/octocat.keys"
    # The first time, no server has had keys from the web UI.
    assert keys["warnings"] == {"no_github_keys": False, "changed": None, "unknown": ["web-00", "web-01"],
                                 "own_settings": None, "own_unchecked": False,
                                 "all_settings": None, "none_for_others": False}
    assert keys["confirm"] is True and keys["blocked"] is False


def test_a_real_key_run_needs_the_tick_for_the_keys_shown(ui, monkeypatch, keys_server):
    configure(ui)
    digest = run_keys(ui)["digest"]
    asked = len(keys_server.urls)
    r = post(ui, "/run", {"playbook": "baseline", "limit": "web-00; id"})
    assert r.status_code == 422 and "isn't a host or group" in r.json()["error"]  # before the keys
    assert len(keys_server.urls) == asked
    r = post(ui, "/run", {"playbook": "baseline"})
    assert r.status_code == 409 and "tick “These are my keys”" in r.json()["error"]
    assert r.json()["keys"]["keys"][0]["fingerprint"] == GITHUB_FINGERPRINT
    assert len(keys_server.urls) == asked + 1  # the start of a run always downloads again
    # The keys changed after the page showed them: refused, with the new keys to look at.
    keys_server.body = f"{OTHER_KEY} new\n"
    r = post(ui, "/run", {"playbook": "baseline", "keys_confirm": "on", "keys_digest": digest})
    assert r.status_code == 409 and "changed since the page showed them" in r.json()["error"]
    assert [k["comment"] for k in r.json()["keys"]["keys"]] == ["new"]
    assert ui.app_state.runner.history() == []
    # Check runs change nothing on the servers: no tick.
    r = post(ui, "/run", {"playbook": "baseline", "check": "on"})
    assert r.status_code == 200
    recorded(ui, r.json()["run"]["id"])
    assert server_keys(ui) == {}
    run = keys_run(ui, monkeypatch, "baseline")
    assert run.status == "succeeded"
    # The audit log notes the confirmation, with no keys, fingerprints or comments.
    confirmed = next(e for e in ui.app_state.audit.entries() if e["event"] == "keys.confirmed")
    assert confirmed["run"] == run.id and confirmed["playbook"] == "baseline" and confirmed["session"]
    audit = ui.app_state.audit.read().decode()
    assert "SHA256:" not in audit and "AAAA" not in audit and "new" not in audit.replace("\"news", "")


def test_what_a_successful_run_remembers(ui, monkeypatch):
    configure(ui, servers=2)
    run = keys_run(ui, monkeypatch, "site")
    found = server_keys(ui)
    assert set(found) == {"web-00", "web-01"}
    assert found["web-00"] == {"fingerprints": [GITHUB_FINGERPRINT], "github_user": "octocat",
                               "url": "https://github.com/octocat.keys", "run": run.id, "time": int(run.finished)}
    path = ui.app_state.settings.server_keys_file
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700
    text = path.read_text()
    assert "AAAA" not in text and "octocat@laptop" not in text  # no key material, no comments
    # The same keys again: nothing to look at, and no tick.
    assert run_keys(ui)["warnings"] == {"no_github_keys": False, "changed": None, "unknown": None,
                                        "own_settings": None, "own_unchecked": False,
                                 "all_settings": None, "none_for_others": False}
    assert run_keys(ui)["confirm"] is False
    assert keys_run(ui, monkeypatch, "keys", tick=False).status == "succeeded"


def test_changed_keys_and_an_account_without_keys_are_warned_about(ui, monkeypatch, keys_server):
    configure(ui, servers=3)
    keys_run(ui, monkeypatch, "keys", hosts={"web-00": REACHED, "web-01": REACHED})
    keys_server.body = f"{OTHER_KEY} desk\n"
    assert run_keys(ui)["warnings"]["changed"] is None  # the download of a moment ago, shown again
    a_minute_later(ui)
    keys = run_keys(ui)
    other = next(k["fingerprint"] for k in keys["keys"])
    assert keys["warnings"]["changed"] == {"servers": ["web-00", "web-01"], "added": [other],
                                           "removed": [GITHUB_FINGERPRINT]}
    assert keys["warnings"]["unknown"] == ["web-02"] and keys["confirm"]
    # GitHub has no keys: only the extra keys would be left.
    keys_server.body = ""
    a_minute_later(ui)
    post(ui, "/defaults", {"action": "save", **DEFAULTS, "admin_extra_ssh_keys": f"{EXTRA_KEY} laptop"})
    keys = get(ui, "/api/run").json()["keys"]
    assert keys["warnings"]["no_github_keys"] is True and [k["source"] for k in keys["keys"]] == ["extra"]


def test_a_limited_run_and_a_failed_server_keep_what_they_had(ui, monkeypatch, keys_server):
    configure(ui, servers=3)
    keys_run(ui, monkeypatch, "keys", hosts={n: REACHED for n in ("web-00", "web-01")})
    first = server_keys(ui)
    keys_server.body = f"{OTHER_KEY} desk\n"
    a_minute_later(ui)
    failed = {**REACHED, "failed": 1}
    run = keys_run(ui, monkeypatch, "keys", limit="web-00,web-01",
                   hosts={"web-00": REACHED, "web-01": failed, "pve-1": REACHED})
    found = server_keys(ui)
    assert found["web-00"]["run"] == run.id and found["web-00"]["fingerprints"] != first["web-00"]["fingerprints"]
    assert found["web-01"] == first["web-01"]  # a failure: it keeps what it had
    assert "web-02" not in found and "pve-1" not in found  # not reached; not a server


def test_failed_check_and_provision_runs_remember_nothing(ui, monkeypatch):
    configure(ui)
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_RC", "2")
    assert keys_run(ui, monkeypatch, "keys").status == "failed"
    monkeypatch.delitem(ui.app_state.settings.run_env, "FAKE_RC")
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_HOSTS", json.dumps({"web-00": REACHED}))
    recorded(ui, post(ui, "/run", {"playbook": "keys", "check": "on"}).json()["run"]["id"])
    # Provisioning puts the keys on the VMs it creates (so it needs the tick), but skips those that exist.
    assert keys_run(ui, monkeypatch, "provision").status == "succeeded"
    assert server_keys(ui) == {} and ui.app_state.pending_keys == {}


def test_keys_that_cant_be_downloaded_stop_real_key_runs_only(ui, monkeypatch, keys_server):
    configure(ui)
    keys_server.error = "github.com answered “too many requests” (HTTP 429): wait a few minutes, then try again."
    a_minute_later(ui)
    keys = run_keys(ui)
    assert keys["blocked"] is True and "HTTP 429" in keys["error"] and keys["keys"] == []
    for playbook in ("keys", "baseline", "site", "provision"):
        r = post(ui, "/run", {"playbook": playbook, "keys_confirm": "on", "keys_digest": keys["digest"]})
        assert r.status_code == 409 and "couldn't be downloaded" in r.json()["error"], playbook
        assert "try again" in r.json()["error"] and r.json()["keys"]["blocked"]
    for form in ({"playbook": "keys", "check": "on"}, {"playbook": "build-installer"}):
        r = post(ui, "/run", form)
        assert r.status_code == 200, form
        wait_done(ui, r.json()["run"]["id"])
    # A failed download is shown again for 10 seconds, so reloading the page doesn't ask GitHub again; Try again
    # (and the start of a run) downloads again.
    keys_server.error = ""
    asked = len(keys_server.urls)
    assert run_keys(ui)["blocked"] is True and len(keys_server.urls) == asked
    assert get(ui, "/api/run?keys=fresh").json()["keys"]["blocked"] is False and len(keys_server.urls) == asked + 1


def test_without_a_github_user_nothing_is_downloaded(ui, monkeypatch, keys_server):
    configure(ui)
    post(ui, "/defaults", {"action": "save", **DEFAULTS, "github_user": "", "admin_extra_ssh_keys": EXTRA_KEY})
    keys_server.error = "should not be asked"
    asked = len(keys_server.urls)
    keys = run_keys(ui)
    assert not keys["blocked"] and keys["url"] == "" and [k["source"] for k in keys["keys"]] == ["extra"]
    assert keys_run(ui, monkeypatch, "keys").status == "succeeded"
    assert len(keys_server.urls) == asked and server_keys(ui)["web-00"]["github_user"] == ""


def test_a_vms_page_run_that_installs_keys_is_remembered(ui, monkeypatch, keys_server):
    check = checked(ui, monkeypatch)  # the "SSH keys only" preset, for vm-101
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_HOSTS", json.dumps({"vm-101": REACHED}))
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    real = recorded(ui, r.json()["run"]["id"])
    assert server_keys(ui)["vm-101"]["run"] == real.id
    assert server_keys(ui)["vm-101"]["fingerprints"] == sorted(
        k["fingerprint"] for k in run_keys(ui)["keys"])


def test_a_vms_page_run_goes_ahead_when_the_keys_cant_be_downloaded(ui, monkeypatch, keys_server):
    check = checked(ui, monkeypatch)
    keys_server.error = "Couldn't connect to github.com. Check the network and the keys URL."
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_HOSTS", json.dumps({"vm-101": REACHED}))
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    assert r.status_code == 200
    assert recorded(ui, r.json()["run"]["id"]).status == "succeeded" and server_keys(ui) == {}


def test_a_vms_page_run_that_doesnt_install_keys_downloads_nothing(ui, monkeypatch, keys_server):
    configure(ui)
    ui.app_state.keys.generate()
    fake_pve(monkeypatch, resources=[{"vmid": 101, "name": "app", "node": "pve-1", "type": "qemu",
                                      "status": "running"}])
    scan_answers(monkeypatch)
    post(ui, "/vms/hostkey", {"action": "scan", "vmid": "101", "address": "10.0.0.51"})
    post(ui, "/vms/hostkey", {"action": "trust", "vmid": "101", "confirm": "on"})
    reviewed = post(ui, "/vms/plan", {"vmid": ["101"], "preset": "ssh", "vm-101-address": "10.0.0.51",
                                      "vm-101-user": "ubuntu"}).json()
    check = finished(ui, post(ui, "/vms/run", {"plan_id": reviewed["plan_id"], "mode": "check"}).json()["run"]["id"])
    asked = len(keys_server.urls)
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_HOSTS", json.dumps({"vm-101": REACHED}))
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    recorded(ui, r.json()["run"]["id"])
    assert len(keys_server.urls) == asked and server_keys(ui) == {}


def another_user_saved(ui):
    """Saves another GitHub user, as another request could while a download is going."""
    store = ui.app_state.store
    config = store.load()
    config.values["github_user"] = "someone-else"
    store.save(config)


def test_settings_saved_during_the_download_refuse_the_run(ui, monkeypatch, keys_server):
    configure(ui)
    ticked = keys_ticked(ui)
    keys_server.during = lambda: another_user_saved(ui)
    r = post(ui, "/run", {"playbook": "baseline", **ticked})
    assert r.status_code == 409 and "settings changed while the SSH keys were downloaded" in r.json()["error"]
    assert r.json()["keys"]["github_user"] == "someone-else"  # the keys the run would install now
    assert keys_server.urls[-1] == "https://github.com/someone-else.keys"
    assert ui.app_state.runner.history() == [] and ui.app_state.pending_keys == {}
    assert "keys.confirmed" not in [e["event"] for e in ui.app_state.audit.entries()]
    # Without a change meanwhile, the same tick for the new keys starts it.
    assert keys_run(ui, monkeypatch, "baseline").status == "succeeded"
    assert server_keys(ui)["web-00"]["github_user"] == "someone-else"


def test_a_vms_page_run_refuses_settings_saved_during_the_download(ui, monkeypatch, keys_server):
    check = checked(ui, monkeypatch)
    keys_server.during = lambda: another_user_saved(ui)
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    assert r.status_code == 422 and "Settings were saved since the check run" in r.json()["error"]
    assert [x for x in ui.app_state.runner.history() if x.applied_from == check.id] == []
    assert ui.app_state.pending_keys == {}


def test_a_vms_page_run_doesnt_record_keys_when_the_ui_key_changes_meanwhile(ui, monkeypatch, keys_server):
    check = checked(ui, monkeypatch)
    keys_server.during = ui.app_state.keys.generate  # a new UI key: the keys downloaded aren't the run's
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_HOSTS", json.dumps({"vm-101": REACHED}))
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    assert r.status_code == 200, r.text
    assert recorded(ui, r.json()["run"]["id"]).status == "succeeded"
    assert server_keys(ui) == {}


def own_key_settings_in_host_vars(ui, name, text="github_user: someone-else\n"):
    folder = ui.app_state.settings.inventory_file.parent / "host_vars"
    folder.mkdir(exist_ok=True)
    (folder / f"{name}.yml").write_text(text)


def test_servers_with_their_own_key_settings_are_named_and_never_remembered(ui, monkeypatch, keys_server,
                                                                             real_inventory):
    configure(ui, servers=3)
    keys_run(ui, monkeypatch, "keys")  # every server remembered: nothing to look at
    assert run_keys(ui)["confirm"] is False
    own_key_settings_in_host_vars(ui, "web-00", "ssh_keys_exclusive: false\n")
    own_key_settings_in_host_vars(ui, "web-02", "vm_cores: 4\n")  # not a key setting
    # A Kubernetes member whose cluster group sets them.
    path = ui.app_state.settings.inventory_file
    inventory = load_yaml(path.read_text())
    inventory["all"]["children"]["servers"].setdefault("children", {})["k8s_lab"] = {
        "children": {"k8s_lab_servers": {"hosts": {"web-01": {"admin_extra_ssh_keys": [OTHER_KEY]}}}}}
    path.write_text(dump_yaml(inventory))
    keys = run_keys(ui)
    assert keys["warnings"]["own_settings"] == ["web-00", "web-01"]
    assert keys["warnings"]["changed"] is None and keys["warnings"]["unknown"] is None
    assert keys["confirm"] is True
    r = post(ui, "/run", {"playbook": "keys"})
    assert r.status_code == 409 and "tick “These are my keys”" in r.json()["error"]
    # Their records stay as they were: a run with other keys changes only web-02's.
    before = server_keys(ui)
    keys_server.body = f"{OTHER_KEY} new\n"
    a_minute_later(ui)
    run = keys_run(ui, monkeypatch, "keys")
    after = server_keys(ui)
    assert after["web-00"] == before["web-00"] and after["web-01"] == before["web-01"]
    assert after["web-02"]["run"] == run.id and after["web-02"]["fingerprints"] != before["web-02"]["fingerprints"]


def test_a_server_with_its_own_key_settings_is_never_written(ui, monkeypatch, real_inventory):
    configure(ui, servers=2)
    own_key_settings_in_host_vars(ui, "web-01")
    keys = run_keys(ui)
    assert keys["warnings"]["own_settings"] == ["web-01"] and keys["warnings"]["unknown"] == ["web-00"]
    keys_run(ui, monkeypatch, "baseline")
    assert set(server_keys(ui)) == {"web-00"}


def test_turning_the_ui_key_off_on_save_shows_the_keys(ui):
    configure(ui)
    ui.app_state.keys.generate()
    with_ui = post(ui, "/defaults", {"action": "save", **DEFAULTS}).json()
    assert "keys" not in with_ui  # nothing changed
    off = {k: v for k, v in DEFAULTS.items() if k != "authorize_ui_key"}
    without = post(ui, "/defaults", {"action": "save", **off})
    assert [k["source"] for k in without.json()["keys"]["keys"]] == ["github"]
    again = post(ui, "/defaults", {"action": "save", **DEFAULTS}).json()
    assert [k["source"] for k in again["keys"]["keys"]] == ["github", "ui"]


def test_the_keys_url_is_kept_and_shown_without_credentials(ui, monkeypatch, keys_server):
    # The page's own field takes no user name, query or fragment; an inventory edited by hand may have them.
    configure(ui)
    path = ui.app_state.settings.inventory_file
    inventory = load_yaml(path.read_text())
    inventory["all"]["vars"]["github_keys_url"] = "https://reader:hunter22@keys.example.lan/octocat.keys?token=abc123#frag"
    path.write_text(dump_yaml(inventory))
    keys = run_keys(ui)
    assert keys_server.urls[-1] == "https://reader:hunter22@keys.example.lan/octocat.keys?token=abc123#frag"
    assert keys["url"] == "https://keys.example.lan/octocat.keys" and keys["sources"] == ["url"]
    keys_run(ui, monkeypatch, "keys")
    text = ui.app_state.settings.server_keys_file.read_text()
    assert "hunter22" not in text and "abc123" not in text and "reader" not in text and "frag" not in text
    assert server_keys(ui)["web-00"]["url"] == "https://keys.example.lan/octocat.keys"
    a_minute_later(ui)
    assert run_keys(ui)["warnings"]["changed"] is None  # the same keys: nothing to look at
    assert "hunter22" not in get(ui, "/api/run").text


def test_a_run_that_doesnt_start_leaves_nothing_noted(ui, monkeypatch):
    configure(ui)
    ticked = keys_ticked(ui)

    real_popen = subprocess.Popen

    def broken(argv, *args, **kwargs):  # ansible-playbook only: the key settings check still runs
        if argv[0] == ui.app_state.settings.ansible_playbook:
            raise OSError("no such program")
        return real_popen(argv, *args, **kwargs)

    monkeypatch.setattr("usas_web.runner.subprocess.Popen", broken)
    with pytest.raises(OSError):
        post(ui, "/run", {"playbook": "keys", **ticked})
    assert ui.app_state.pending_keys == {}


def test_no_keys_at_all_stop_real_key_runs_only(ui, monkeypatch, keys_server):
    configure(ui)
    form = {k: v for k, v in DEFAULTS.items() if k != "authorize_ui_key"}
    r = post(ui, "/defaults", {"action": "save", **form, "github_user": "", "admin_extra_ssh_keys": ""})
    assert r.status_code == 200
    keys = run_keys(ui)
    assert keys["keys"] == [] and keys["blocked"] is True and keys["no_keys"] is True and keys["error"] == ""
    for playbook in ("keys", "baseline", "site", "provision"):
        r = post(ui, "/run", {"playbook": playbook, "keys_confirm": "on", "keys_digest": keys["digest"]})
        assert r.status_code == 409 and "no SSH keys to install" in r.json()["error"], playbook
        assert "Defaults page" in r.json()["error"]
    for form in ({"playbook": "keys", "check": "on"}, {"playbook": "build-installer"}):
        r = post(ui, "/run", form)
        assert r.status_code == 200, form
        wait_done(ui, r.json()["run"]["id"])


def in_clusters(ui, clusters):
    """Lists servers in Kubernetes clusters' server groups, as an inventory edited by hand can: clusters maps a
    cluster's name to (its group vars, {host: host vars})."""
    path = ui.app_state.settings.inventory_file
    inventory = load_yaml(path.read_text())
    groups = inventory["all"]["children"]["servers"].setdefault("children", {})
    for name, (group_vars, hosts) in clusters.items():
        body = {"children": {f"k8s_{name}_servers": {"hosts": hosts}}}
        if group_vars:
            body["vars"] = group_vars
        groups[f"k8s_{name}"] = body
    path.write_text(dump_yaml(inventory))


@pytest.mark.parametrize("second", [({}, {"web-00": {"github_user": "someone-else"}}),
                                    ({"github_user": "someone-else"}, {"web-00": {}})])
def test_every_cluster_a_server_is_in_counts(ui, monkeypatch, second, real_inventory):
    configure(ui, servers=2)
    keys_run(ui, monkeypatch, "keys")
    before = server_keys(ui)
    # web-00 is a member of two clusters; the second one sets its GitHub user (on its entry, or for the group).
    in_clusters(ui, {"a": ({}, {"web-00": {}}), "b": second})
    assert ui.app_state.store.load().clusters[0].name == "a"  # the store's own membership is the first cluster
    keys = run_keys(ui)
    assert keys["warnings"]["own_settings"] == ["web-00"] and keys["confirm"] is True
    r = post(ui, "/run", {"playbook": "keys"})
    assert r.status_code == 409 and "tick “These are my keys”" in r.json()["error"]
    a_minute_later(ui)
    run = keys_run(ui, monkeypatch, "keys")
    after = server_keys(ui)
    assert after["web-00"] == before["web-00"]  # not remembered
    assert after["web-01"]["run"] == run.id


def no_keys_here(ui):
    form = {k: v for k, v in DEFAULTS.items() if k != "authorize_ui_key"}
    r = post(ui, "/defaults", {"action": "save", **form, "github_user": "", "admin_extra_ssh_keys": ""})
    assert r.status_code == 200


@pytest.mark.parametrize("where", ["host_vars", "cluster"])
def test_no_keys_here_doesnt_block_servers_with_their_own(ui, monkeypatch, keys_server, where, real_inventory):
    configure(ui, servers=2)
    no_keys_here(ui)
    if where == "host_vars":
        own_key_settings_in_host_vars(ui, "web-01", f"admin_extra_ssh_keys:\n  - {OTHER_KEY}\n")
    else:
        in_clusters(ui, {"lab": ({"github_user": "someone-else"}, {"web-01": {}})})
    asked = len(keys_server.urls)
    keys = run_keys(ui)
    assert len(keys_server.urls) == asked  # no GitHub user here: nothing downloaded
    assert keys["keys"] == [] and keys["blocked"] is False and keys["no_keys"] is False
    assert keys["warnings"]["own_settings"] == ["web-01"] and keys["warnings"]["none_for_others"] is True
    assert keys["warnings"]["changed"] is None and keys["warnings"]["unknown"] is None
    assert keys["confirm"] is True
    r = post(ui, "/run", {"playbook": "keys"})
    assert r.status_code == 409 and "tick “These are my keys”" in r.json()["error"]
    # With the tick it starts: the playbook's own check stops it for web-00, which has no keys.
    run = keys_run(ui, monkeypatch, "keys", hosts={"web-00": {**REACHED, "failed": 1}, "web-01": REACHED})
    assert run.status == "succeeded"
    assert server_keys(ui) == {}  # web-01's keys aren't these, web-00 failed


def inventory_fails(ui, monkeypatch, rc="2"):
    """ansible-inventory fails from now on (its stderr has a secret in it)."""
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_INVENTORY_RC", rc)


def test_own_key_settings_that_cant_be_checked_need_the_tick_and_nothing_is_remembered(ui, monkeypatch):
    configure(ui, servers=2)
    keys_run(ui, monkeypatch, "keys")  # every server remembered: nothing to look at
    before = server_keys(ui)
    assert run_keys(ui)["confirm"] is False
    inventory_fails(ui, monkeypatch)
    r = get(ui, "/api/run?keys=fresh")
    keys = r.json()["keys"]
    assert keys["warnings"] == {"no_github_keys": False, "changed": None, "unknown": None, "own_settings": None,
                                "own_unchecked": True, "all_settings": None, "none_for_others": False}
    assert keys["confirm"] is True and keys["blocked"] is False and keys["no_keys"] is False
    assert TOKEN_SECRET not in r.text and "ERROR!" not in r.text  # nothing ansible-inventory printed
    r = post(ui, "/run", {"playbook": "keys"})
    assert r.status_code == 409 and "tick “These are my keys”" in r.json()["error"]
    # With the tick the run starts, and nothing it installs is remembered.
    run = keys_run(ui, monkeypatch, "keys")
    assert run.status == "succeeded" and server_keys(ui) == before
    audit = ui.app_state.audit.read().decode()
    assert TOKEN_SECRET not in audit and "ERROR!" not in audit
    # It works again: the next run is remembered.
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_INVENTORY_RC", "0")
    run = keys_run(ui, monkeypatch, "keys")
    assert {r["run"] for r in server_keys(ui).values()} == {run.id}


def test_no_keys_here_and_an_unchecked_inventory_warns_instead_of_blocking(ui, monkeypatch):
    configure(ui, servers=2)
    no_keys_here(ui)
    assert run_keys(ui)["no_keys"] is True  # checked: no server has keys of its own
    inventory_fails(ui, monkeypatch)
    keys = get(ui, "/api/run?keys=fresh").json()["keys"]
    assert keys["blocked"] is False and keys["no_keys"] is False and keys["confirm"] is True
    assert keys["warnings"]["own_unchecked"] is True and keys["warnings"]["none_for_others"] is True
    assert keys["warnings"]["unknown"] is None  # none of these keys go anywhere
    r = post(ui, "/run", {"playbook": "keys"})
    assert r.status_code == 409 and "tick “These are my keys”" in r.json()["error"]


def test_the_run_page_asks_ansible_again_only_when_the_inventory_changed(ui, monkeypatch, tmp_path):
    configure(ui, servers=2)
    log = tmp_path / "inventory-calls"
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_INVENTORY_CALLS", str(log))

    def asked():
        return len(log.read_text().splitlines()) // 2 if log.exists() else 0  # two answers a check

    run_keys(ui)
    run_keys(ui)
    assert asked() == 1  # the second load reused the answer
    folder = ui.app_state.settings.inventory_file.parent / "host_vars"
    folder.mkdir()
    (folder / "web-01.yml").write_text("vm_cores: 4\n")
    run_keys(ui)
    assert asked() == 2
    post(ui, "/defaults", {"action": "save", **DEFAULTS, "github_user": "someone"})
    run_keys(ui)
    assert asked() == 3
    get(ui, "/api/run?keys=fresh")  # Try again
    assert asked() == 4
    ticked = keys_ticked(ui)
    assert asked() == 4
    r = post(ui, "/run", {"playbook": "keys", **ticked})  # the start of a real run asks again
    assert r.status_code == 200
    assert asked() == 5
    recorded(ui, r.json()["run"]["id"])


def test_ansible_finds_every_kind_of_own_key_settings(real_inventory, monkeypatch):
    """The real ansible-inventory, with an inventory that has each way a server can get key settings other than
    the Defaults page's, and the Defaults page's own (all's vars, group_vars/all with a Vault file)."""
    ui = real_inventory
    configure(ui, servers=8)
    assert post(ui, "/clusters", {"cluster_count": "1", "clusters-0-name": "lab",
                                  "clusters-0-k8s_version": "v1.36.5+k3s1"}).status_code == 200
    rows = {"server_count": "8", "action": "save"}
    for i in range(8):
        rows.update({f"servers-{i}-name": f"web-{i:02d}", f"servers-{i}-ansible_host": f"10.0.0.{10 + i}",
                     f"servers-{i}-pve_vmid": str(4000 + i)})
    rows.update({"servers-6-k8s_cluster": "lab", "servers-6-k8s_role": "server",
                 "servers-7-k8s_cluster": "lab", "servers-7-k8s_role": "agent"})
    assert post(ui, "/servers", rows).status_code == 200, "cluster members"
    store, folder = ui.app_state.store, ui.app_state.settings.inventory_file.parent
    assert [c.name for c in store.load().clusters] == ["lab"]
    path = ui.app_state.settings.inventory_file
    inventory = load_yaml(path.read_text())
    groups = inventory["all"]["children"]
    groups.update({
        # web-00 is in a group that sets the Defaults page's own value again, and one that group_vars/all/
        # overrides (Ansible's order: a group's vars in hosts.yml, then group_vars/all, then group_vars/<group>):
        # neither is its own.
        "same": {"hosts": {"web-00": {}}, "vars": {"webui_authorize_ui_key": True, "github_user": "someone-else"}},
        "labgv": {"hosts": {"web-01": {}}},  # group_vars/labgv/
        "labyml": {"hosts": {"web-02": {}}},  # group_vars/labyml.yml
        # A group whose vars are in one place and its hosts in another, under the same name.
        "split": {"vars": {"authorize_ui_key": False}},
        "racks": {"children": {"split": {"hosts": {"web-03": {}}}}},
        # A child group shared by two hand-written groups: one lists the host, the other sets its vars.
        "hand1": {"children": {"shared": {"hosts": {"web-04": {}}}}},
        "hand2": {"children": {"shared": {"vars": {"admin_extra_ssh_keys": [OTHER_KEY]}}}},
    })
    path.write_text(dump_yaml(inventory))
    (folder / "group_vars" / "labgv").mkdir()
    (folder / "group_vars" / "labgv" / "keys.yml").write_text("github_user: lab-user\n")
    (folder / "group_vars" / "labyml.yml").write_text(f"admin_extra_ssh_keys:\n  - {OTHER_KEY}\n")
    (folder / "host_vars" / "web-05").mkdir(parents=True)
    (folder / "host_vars" / "web-05" / "keys.yml").write_text("ssh_keys_exclusive: false\n")
    # The web UI's cluster: its agents' group sets its own; its server members don't.
    (folder / "group_vars" / "k8s_lab_agents.yml").write_text("github_keys_url: https://keys.example.lan/{user}\n")
    # group_vars/all repeating the Defaults page's own, for every server: a plain file and an encrypted one.
    (folder / "group_vars" / "all" / "keys.yml").write_text("github_user: octocat\n")
    write_private(folder / "group_vars" / "all" / "more-vault.yml",
                  store._vault().encrypt(b"webui_authorize_ui_key: true\nvault_extra: s3cret-value\n"))
    r = get(ui, "/api/run?keys=fresh")
    keys = r.json()["keys"]
    assert keys["warnings"]["own_unchecked"] is False and keys["warnings"]["all_settings"] is None
    assert keys["warnings"]["own_settings"] == ["web-01", "web-02", "web-03", "web-04", "web-05", "web-07"]
    assert "s3cret-value" not in r.text and "lab-user" not in r.text and "someone-else" not in r.text
    # A run remembers the keys of the servers without their own only.
    run = keys_run(ui, monkeypatch, "keys")
    assert sorted(n for n, rec in server_keys(ui).items() if rec["run"] == run.id) == ["web-00", "web-06"]


def test_a_vms_page_run_doesnt_remember_a_vm_with_its_own_key_settings(real_inventory, monkeypatch, keys_server):
    ui = real_inventory
    check = checked(ui, monkeypatch)  # vm-101, outside the inventory: in the run's own inventory
    folder = ui.app_state.settings.inventory_file.parent / "host_vars"
    folder.mkdir()
    (folder / "vm-101.yml").write_text("github_user: someone-else\n")
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_HOSTS", json.dumps({"vm-101": REACHED}))
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    assert recorded(ui, r.json()["run"]["id"]).status == "succeeded"
    assert server_keys(ui) == {}


def test_a_vms_page_run_remembers_nothing_when_its_own_settings_cant_be_checked(ui, monkeypatch, keys_server):
    check = checked(ui, monkeypatch)
    inventory_fails(ui, monkeypatch)
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_HOSTS", json.dumps({"vm-101": REACHED}))
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    assert recorded(ui, r.json()["run"]["id"]).status == "succeeded"
    assert server_keys(ui) == {}


def test_a_change_to_host_vars_during_the_download_refuses_the_run(ui, monkeypatch, keys_server):
    configure(ui)
    ticked = keys_ticked(ui)

    def edited():
        folder = ui.app_state.settings.inventory_file.parent / "host_vars"
        folder.mkdir(exist_ok=True)
        (folder / "web-00.yml").write_text("github_user: someone-else\n")

    keys_server.during = edited
    r = post(ui, "/run", {"playbook": "keys", **ticked})
    assert r.status_code == 409 and "settings changed while the SSH keys were downloaded" in r.json()["error"]
    assert ui.app_state.runner.history() == []


@pytest.mark.parametrize("encrypted", [False, True])
def test_group_vars_all_other_than_the_defaults_page_warns_for_every_server(real_inventory, monkeypatch, keys_server,
                                                                          encrypted):
    ui = real_inventory
    configure(ui, servers=2)
    keys_run(ui, monkeypatch, "keys")  # every server remembered: nothing to look at
    before = server_keys(ui)
    folder = ui.app_state.settings.inventory_file.parent / "group_vars"
    target = folder / "all" / "keys.yml"

    def write(text):
        data = text.encode()
        write_private(target, ui.app_state.store._vault().encrypt(data) if encrypted else data)

    # The same GitHub user as the Defaults page's: nothing to look at.
    write("github_user: octocat\n")
    keys = run_keys(ui)
    assert keys["warnings"]["all_settings"] is None and keys["confirm"] is False
    # group_vars/all.yml beside the folder group_vars/all/ (which holds the Vault): Ansible doesn't read it.
    (folder / "all.yml").write_text("github_user: someone-else\n")
    keys = run_keys(ui)
    assert keys["warnings"]["all_settings"] is None and keys["confirm"] is False
    # Another one in the folder: every server would get other keys than those shown.
    write("github_user: someone-else\nssh_keys_exclusive: false\n")
    r = get(ui, "/api/run")
    keys = r.json()["keys"]
    assert keys["warnings"]["all_settings"] == ["github_user", "ssh_keys_exclusive"]
    assert keys["warnings"]["own_settings"] is None and keys["warnings"]["own_unchecked"] is False
    assert keys["warnings"]["changed"] is None and keys["warnings"]["unknown"] is None
    assert keys["confirm"] is True and keys["blocked"] is False
    assert "someone-else" not in r.text  # the variables' names only
    r = post(ui, "/run", {"playbook": "keys"})
    assert r.status_code == 409 and "tick “These are my keys”" in r.json()["error"]
    keys_server.body = f"{OTHER_KEY} new\n"
    a_minute_later(ui)
    run = keys_run(ui, monkeypatch, "keys")
    assert run.status == "succeeded" and server_keys(ui) == before  # nothing remembered
    assert "someone-else" not in ui.app_state.audit.read().decode()


def test_group_vars_all_with_keys_when_the_defaults_page_has_none_doesnt_block(real_inventory, monkeypatch):
    ui = real_inventory
    configure(ui, servers=2)
    no_keys_here(ui)
    (ui.app_state.settings.inventory_file.parent / "group_vars" / "all" / "keys.yml").write_text(
        "github_user: someone-else\n")
    keys = run_keys(ui)
    assert keys["blocked"] is False and keys["no_keys"] is False and keys["confirm"] is True
    assert keys["warnings"]["all_settings"] == ["github_user"] and keys["warnings"]["none_for_others"] is False


def test_a_vms_page_run_remembers_nothing_when_group_vars_all_differs(real_inventory, monkeypatch, keys_server):
    ui = real_inventory
    check = checked(ui, monkeypatch)
    (ui.app_state.settings.inventory_file.parent / "group_vars" / "all" / "keys.yml").write_text(
        f"admin_extra_ssh_keys:\n  - {OTHER_KEY}\n")
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_HOSTS", json.dumps({"vm-101": REACHED}))
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    assert recorded(ui, r.json()["run"]["id"]).status == "succeeded"
    assert server_keys(ui) == {}


def test_the_playbooks_own_group_vars_and_host_vars_count(real_inventory, monkeypatch, tmp_path):
    ui = real_inventory
    configure(ui, servers=3)
    check = ui.app_state.key_settings
    # Runs use the project's playbooks/, whose group_vars/ and host_vars/ outrank the inventory's; the project
    # ships none, so a plain inventory warns about nothing.
    assert check.playbook_dir == REPO / "playbooks"
    assert not (REPO / "playbooks" / "group_vars").exists() and not (REPO / "playbooks" / "host_vars").exists()
    keys = get(ui, "/api/run?keys=fresh").json()["keys"]
    assert keys["warnings"]["own_settings"] is None and keys["warnings"]["all_settings"] is None
    playbooks = tmp_path / "playbooks"
    check.playbook_dir = playbooks  # a copy's, to write in
    (playbooks / "group_vars").mkdir(parents=True)
    (playbooks / "host_vars").mkdir()
    keys_run(ui, monkeypatch, "keys")
    before = server_keys(ui)
    path = ui.app_state.settings.inventory_file
    inventory = load_yaml(path.read_text())
    inventory["all"]["children"]["lab"] = {"hosts": {"web-00": {}}}
    path.write_text(dump_yaml(inventory))
    (playbooks / "group_vars" / "lab.yml").write_text("github_user: different-owner\n")
    (playbooks / "host_vars" / "web-01.yml").write_text("ssh_keys_exclusive: false\n")
    keys = run_keys(ui)
    assert keys["warnings"]["own_settings"] == ["web-00", "web-01"] and keys["confirm"] is True
    r = post(ui, "/run", {"playbook": "keys"})
    assert r.status_code == 409 and "tick “These are my keys”" in r.json()["error"]
    # playbooks/group_vars/all outranks the inventory's group_vars/all: every server.
    (playbooks / "group_vars" / "all.yml").write_text("github_user: different-owner\n")
    keys = run_keys(ui)
    assert keys["warnings"]["all_settings"] == ["github_user"] and "different-owner" not in json.dumps(keys)
    run = keys_run(ui, monkeypatch, "keys")
    assert run.status == "succeeded" and server_keys(ui) == before


def test_the_tick_covers_which_servers_the_keys_apply_to(real_inventory, monkeypatch):
    ui = real_inventory
    configure(ui, servers=2)
    ticked = keys_ticked(ui)  # the tick is needed already: the servers never had keys from the web UI
    folder = ui.app_state.settings.inventory_file.parent / "host_vars"
    folder.mkdir()
    (folder / "web-01.yml").write_text("github_user: someone-else\n")  # edited before Start is clicked
    r = post(ui, "/run", {"playbook": "keys", **ticked})
    assert r.status_code == 409 and "the servers they apply to, changed" in r.json()["error"]
    assert r.json()["keys"]["warnings"]["own_settings"] == ["web-01"]
    assert ui.app_state.runner.history() == []
    # The same keys, ticked again with the new warning shown: it starts.
    r = post(ui, "/run", {"playbook": "keys", "keys_confirm": "on", "keys_digest": r.json()["keys"]["digest"]})
    assert r.status_code == 200, r.text
    recorded(ui, r.json()["run"]["id"])


def test_the_tick_covers_a_check_that_fails_meanwhile(ui, monkeypatch):
    configure(ui, servers=2)
    ticked = keys_ticked(ui)
    inventory_fails(ui, monkeypatch)
    r = post(ui, "/run", {"playbook": "keys", **ticked})
    assert r.status_code == 409 and r.json()["keys"]["warnings"]["own_unchecked"] is True


def test_a_failure_while_remembering_still_ends_the_run(ui, monkeypatch):
    configure(ui)
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_DELAY", "1")
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_HOSTS", json.dumps({"web-00": REACHED}))
    r = post(ui, "/run", {"playbook": "keys", **keys_ticked(ui)})
    assert r.status_code == 200

    def broken(*args, **kwargs):
        raise RuntimeError("unexpected")

    monkeypatch.setattr(ui.app_state.key_settings, "check", broken)
    run = recorded(ui, r.json()["run"]["id"])
    assert run.status == "succeeded" and ui.app_state.pending_keys == {} and server_keys(ui) == {}



def test_a_vars_folder_link_moved_to_another_folder_gives_a_fresh_answer(real_inventory, monkeypatch, keys_server):
    ui = real_inventory
    configure(ui, servers=2)
    folder = ui.app_state.settings.inventory_file.parent
    (folder / "definitions" / "first").mkdir(parents=True)
    (folder / "definitions" / "second").mkdir()
    (folder / "definitions" / "first" / "keys.yml").write_text("github_user: octocat\n")  # the Defaults page's
    (folder / "definitions" / "second" / "keys.yml").write_text("github_user: someone-else\n")
    link = folder / "group_vars" / "servers"  # the group every server is in

    def point_to(name):
        if link.is_symlink():
            link.unlink()
        link.symlink_to(folder / "definitions" / name)

    point_to("first")
    keys_run(ui, monkeypatch, "keys")
    before = server_keys(ui)
    assert run_keys(ui)["warnings"]["own_settings"] is None
    point_to("second")
    keys = run_keys(ui)  # a plain page load, which may reuse an answer: not this one
    assert keys["warnings"]["own_settings"] == ["web-00", "web-01"] and keys["confirm"] is True
    point_to("first")
    ticked = keys_ticked(ui)
    keys_server.during = lambda: point_to("second")  # moved while the keys download, at the run's start
    r = post(ui, "/run", {"playbook": "keys", **ticked})
    assert r.status_code == 409 and "settings changed while the SSH keys were downloaded" in r.json()["error"]
    run = keys_run(ui, monkeypatch, "keys")
    assert run.status == "succeeded" and server_keys(ui) == before  # their own keys: nothing remembered


def test_the_runs_start_reads_the_folders_off_the_event_loop(ui, monkeypatch):
    configure(ui)
    check = ui.app_state.key_settings
    original = check.fingerprint
    loops = []

    def fingerprint(*args, **kwargs):
        try:
            asyncio.get_running_loop()
            loops.append(True)
        except RuntimeError:  # a worker thread has none
            loops.append(False)
        return original(*args, **kwargs)

    monkeypatch.setattr(check, "fingerprint", fingerprint)
    run = keys_run(ui, monkeypatch, "keys")
    assert run.status == "succeeded" and loops and not any(loops)


def test_too_many_entries_never_lend_a_trusted_answer_to_a_vms_page_run(ui, monkeypatch, keys_server):
    # The audit's sequence, at the real limit: while a VMs page run goes, the inventory folder grows past what the
    # fingerprint may read and hosts.yml goes; the Run page is loaded (no inventory, nothing it can check); the
    # run's end must not reuse that as "no VM sets its own settings".
    check = checked(ui, monkeypatch)
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_DELAY", "2")
    monkeypatch.setitem(ui.app_state.settings.run_env, "FAKE_HOSTS", json.dumps({"vm-101": REACHED}))
    r = post(ui, "/vms/apply", {"run_id": check.id, "confirm": "on"})
    assert r.status_code == 200, r.text
    folder = ui.app_state.settings.inventory_file.parent / "definitions"
    folder.mkdir()
    for i in range(keysettings.MAX_ENTRIES + 1):
        (folder / f"{i:05d}").touch()
    ui.app_state.settings.inventory_file.unlink()
    assert ui.app_state.key_settings.check().checked is False  # what a Run page load asks
    get(ui, "/api/run")
    run = recorded(ui, r.json()["run"]["id"])
    assert run.status == "succeeded" and server_keys(ui) == {}
