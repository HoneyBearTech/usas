"""The web UI: a JSON API that writes the inventory and the Vault and runs the playbooks, and the pages of the
React app (webui/frontend) that uses it.

Every page URL answers with the same small HTML shell, after the same sign-in checks as the API; the app then
asks /api/<page> for the page's data and posts its forms there, with the same field names as the forms had.
The server checks everything it is sent: the app only shows what the server says.
"""

import asyncio
import hashlib
import json
import logging
import os
import re
import secrets
import time
import zoneinfo
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import __version__, clusters, nodes, scheduler, status, vmplan, vms
from .audit import AuditLog, session_fingerprint
from .auth import Auth, csrf_ok, password_problem
from .config import LOOPBACK_HOSTS, Settings, from_env
from .keysettings import KeySettingsCheck
from .passkeys import MAX_NAME, MAX_PASSKEYS, PasskeyError, Passkeys, clean_name, loggable
from .readings import (
    READING_TEXT,
    certainly_on,
    readable_int,
    switch_reading,
    templated,
    ui_switch,
    ui_switch_text,
)
from .remote import KeyFetcher, KeySet, PveApi, RemoteProblem, VmLister, authorized_keys, test_proxmox, tls_verify
from .runner import GATED, PLAYBOOKS, UPDATE_ACTIONS, Run, RunError, Runner, parse_limit
from .schema import Field, Invalid, Schema, display_value, form_value, parse_value, token_vault_name
from .sshkeys import (
    KeyProblem,
    Keys,
    check_host,
    describe_public_key,
    remove_ca,
    save_ca,
    saved_ca,
    vm_alias,
)
from .store import (
    MISSING,
    Config,
    Store,
    common_rules_read,
    hand_firewall,
    is_default,
    same,
    ui_firewall,
    write_private,
)

HERE = Path(__file__).parent
# The page URLs and their titles (the browser tab shows the title before the app has loaded).
PAGES = {
    "/": "Overview",
    "/proxmox": "Proxmox API",
    "/ssh": "SSH key",
    "/defaults": "Defaults",
    "/servers": "Servers",
    "/hardening": "Hardening",
    "/vms": "VMs",
    "/updates": "Updates",
    "/run": "Run",
    "/runs": "History",
    "/account": "Account",
}
SECTION_TITLES = {"proxmox": "Proxmox API", "defaults": "Defaults for every server", "hardening": "Hardening",
                  "updates": "Updates"}
UNSAFE_METHODS = ("POST", "PUT", "PATCH", "DELETE")
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; "
    "connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
)
MAX_PART = 256 * 1024
API_FIELDS = ("pve_api_host", "pve_api_port", "pve_api_user", "pve_api_token_id", "pve_api_token_secret",
              "pve_validate_certs")
ASSETS = ("favicon.svg",)
PUBLIC_PATHS = ("/healthz", "/favicon.ico")
STATUS_PATH = "/api/status"  # for dashboards: its own token, no session (status.py)
THEMES = ("dark", "light", "system")  # dark is the default
THEME_COOKIE = "usas_theme"
FRONTEND_ENTRY = "src/main.tsx"
VM_API_TIMEOUT = 10  # longest a VMs page call to the API may take, whatever pve_api_timeout says
PLAN_TTL = 600  # a reviewed plan can be run for 10 minutes
CHECK_TTL = 1800  # a real run needs a passing check run of the same plan from the last 30 minutes
# The kinds of run the VMs page starts (Run.kind), and the playbook each runs.
VM_RUNS = {"vms": "baseline", "updates": "updates"}
# A Kubernetes run (Run.kind) of playbooks/kubernetes.yml, and what each tag does.
K8S_KIND = "kubernetes"
K8S_ACTIONS = {"install": "Build the cluster, or add new members", "upgrade": "Upgrade the cluster to its version"}
# The Run page's runs that put the admin user's SSH keys on the servers (provision: on the VMs it creates), and
# those whose end records each server's keys (provision skips the VMs that exist already, and its results don't
# say which ones it installed).
KEY_RUNS = ("keys", "baseline", "site", "provision")
RECORDED_KEY_RUNS = ("keys", "baseline", "site")
# The Defaults page's fields the keys come from: a Save that changes one (or the web UI's key authorization)
# shows the keys.
KEY_FIELDS = ("github_user", "github_keys_url", "admin_extra_ssh_keys")
# Sign-ins and passkey changes, in the container's log (python -m usas_web sets it up).
log = logging.getLogger("usas_web")


def asset_urls(static_dir: Path) -> dict[str, str]:
    """The static files' URLs, each with a hash of its contents: a changed file gets a new URL, so a browser
    never keeps an old file after an upgrade."""
    return {name: f"/static/{name}?v={hashlib.sha256((static_dir / name).read_bytes()).hexdigest()[:12]}"
            for name in ASSETS}


def frontend_assets(app_dir: Path) -> dict[str, Any] | None:
    """The built app's entry script and stylesheets, from Vite's manifest (their names carry a hash of their
    contents already); None if the app hasn't been built (npm run build in webui/frontend)."""
    try:
        entry = json.loads((app_dir / ".vite" / "manifest.json").read_text())[FRONTEND_ENTRY]
        return {"js": f"/static/app/{entry['file']}", "css": [f"/static/app/{c}" for c in entry.get("css", [])]}
    except (OSError, ValueError, KeyError, TypeError):
        return None


class Redirect(Exception):
    def __init__(self, url: str):
        self.url = url


class SignIn(Exception):
    """An API call that needs a sign-in (or the first-run setup): the app goes to url."""

    def __init__(self, url: str):
        self.url = url


class Forbidden(Exception):
    pass


@dataclass
class Problems:
    """Errors per field name, shown next to the fields and in a summary at the top of the form."""

    errors: dict[str, str]

    def __bool__(self) -> bool:
        return bool(self.errors)


def reply(status: int = 200, **data: Any) -> JSONResponse:
    return JSONResponse(data, status_code=status)


def run_json(run: Run | None) -> dict[str, Any] | None:
    if run is None:
        return None
    data = asdict(run)
    data["done"] = run.done
    data["playbook"] = PLAYBOOKS[run.action][0] if run.action in PLAYBOOKS else None
    return data


def field_json(f: Field, config: Config | None = None) -> dict[str, Any]:
    """What the app needs to draw a field: the same label, help, default and variable name the forms showed."""
    shown_default = None
    if f.default not in (None, "", []) and f.kind != "secret":
        shown_default = ", ".join(str(display_value(f, f.default)).splitlines())
    data = {"name": f.name, "label": f.label, "kind": f.kind, "help": f.help, "required": f.required,
            "advanced": f.advanced, "variable": f.vault or f.name, "default": shown_default,
            "choices": list(f.choices) if f.choices else None}
    if f.choice_labels:
        data["choice_labels"] = dict(f.choice_labels)
    if f.kind == "secret":
        data["saved"] = bool(config and config.secret_is_set(f.vault))
    return data


# A switch set by hand as anything but true or false shows as a choice of three; the first, this, keeps it as written.
AS_WRITTEN = "as-written"


def value_json(f: Field, value: Any) -> str | bool:
    """What a field shows for a value: a switch ticked or not (AS_WRITTEN for a switch set by hand as something
    else), the text of any other field."""
    if f.kind == "bool":
        return value if isinstance(value, bool) else AS_WRITTEN
    if f.kind == "secret":
        return ""  # a secret is never sent back
    shown = display_value(f, value)
    return "" if shown is None else str(shown)


def firewall_text(read: tuple[str, Any]) -> str:
    """What roles/firewall reads for a server (store.firewall_read), as the pages name it."""
    kind, rules = read
    if isinstance(rules, list) and not templated(rules):
        # A rule set by hand without a port is shown as written, not as None/tcp.
        listed = ", ".join(vmplan.rule_text(r) if isinstance(r, dict) and r.get("port") not in (None, "")
                           else written_text(r) for r in rules) or "none"
    else:
        listed = f"{written_text(rules)}, set by hand"
    if kind == "every":
        return "the rules for every server" + (f" and its own ({listed})" if rules else " alone")
    return f"its own rules ({listed}) instead of those for every server"


def firewall_change_text(was: tuple[str, Any], now: tuple[str, Any]) -> str:
    """How a save changes what roles/firewall reads for a server (store.rules_turned_on)."""
    if was == now:
        return ("its rules involve a template set by hand (or a value that isn't a list of rules), which may read "
                "the firewall variables this save would set, change or move for it, so the web UI can't tell what "
                "it would read")
    return f"it reads {firewall_text(was)} now, and would read {firewall_text(now)}"


def written_text(value: Any) -> str:
    """A value set by hand as the page names it: text as it is, anything else as YAML's flow form writes it."""
    if isinstance(value, str):
        return value
    return json.dumps(value, default=str)


def shows_exactly(f: Field, value: Any) -> bool:
    """Whether a field shows value as it is: what it shows reads back as the same value, of the same type."""
    try:
        return is_default(parse_value(f, display_value(f, value)), value) and not templated(value)
    except (Invalid, TypeError, ValueError, AttributeError):
        return False


KEPT_NOTE = "kept as written until you change it."
SWITCH_NOTE = ("Set by hand in the inventory as {written} ({reading}). As written keeps it as it is; On or Off writes "
               "true or false.")


def value_note(f: Field, value: Any, reading: str = "") -> dict[str, str] | None:
    """The note of a field whose value was set by hand as something it can't show as it is, which the page keeps
    as written while it isn't changed: a switch as a choice of three (with how the playbooks read it, reading), a
    drop-down with the value as an extra choice, any other field with the value as written."""
    if f.kind == "secret" or (f.kind == "bool" and isinstance(value, bool)):
        return None
    if f.kind == "bool":
        return {"kind": "switch", "written": written_text(value), "reading": reading,
                "message": SWITCH_NOTE.format(written=written_text(value), reading=reading)}
    if f.kind == "choice" or (f.kind == "list" and f.choices is not None):
        listed = (value in (f.choices or ()) if isinstance(value, str) and f.kind == "choice"
                  else isinstance(value, list) and all(isinstance(v, str) and v in (f.choices or ()) for v in value))
        if listed and not templated(value):
            return None
        what = "a template, which the playbooks fill in" if templated(value) else "a value this list doesn't offer"
        return {"kind": "choice", "written": str(value_json(f, value)),
                "message": f"Set by hand in the inventory as {what}: {KEPT_NOTE}"}
    if shows_exactly(f, value):
        return None
    what = ("a template, which the playbooks fill in" if templated(value)
            else "something this field doesn't take as it is")
    return {"kind": "text", "message": f"Set by hand in the inventory as {what}: {KEPT_NOTE}"}


def form_text(value: Any, single_line: bool) -> str:
    """A form value as compared with what the page showed: line endings as the browser may send them don't count,
    and a one-line input can't hold a line break at all."""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    return text.replace("\n", "") if single_line else text


class Changed(Invalid):
    """A switch posted as kept as written whose stored value is now something else (the inventory changed since
    the page was loaded)."""


def unchanged(f: Field, stored: Any, raw: Any, single_line: bool | None = None) -> bool:
    """Whether a form value (schema.form_value) is what the page showed for the stored value: then the stored value
    is kept as it was. A field left out of the form (None: an API client's; the page sends a switch's tick box as
    unticked with its hidden <name>__shown) counts as unchanged. A required field left empty is never unchanged,
    so it is checked."""
    if raw is None and not (f.required and stored in (None, "", [])):
        return True
    shown = value_json(f, stored)
    if f.kind == "bool":
        if shown != AS_WRITTEN:
            if raw == AS_WRITTEN:
                raise Changed(f"{f.label} was changed in the inventory since the page was loaded: reload the page.")
            return False  # a tick box: read as ticked or not (the same value as stored if left alone)
        return raw == AS_WRITTEN
    if f.required and stored in (None, "", []):
        return False
    if f.kind == "list" and f.choices is not None:
        # Ticked in the page's order, which may not be the stored one, and each once. A value set by hand that
        # isn't a set of the choices is one more box, sent as AS_WRITTEN: kept while it alone is ticked.
        items = {item for item in form_text(raw, False).split("\n") if item}
        as_written = value_note(f, stored) is not None
        if AS_WRITTEN in items:
            if not as_written:
                raise Changed(f"{f.label} was changed in the inventory since the page was loaded: reload the page.")
            if items != {AS_WRITTEN}:
                raise Invalid(f"Untick As written to choose from {f.label}, or untick the others to keep it.")
            return True
        return not as_written and items == {item for item in str(shown).split("\n") if item}
    one_line = f.kind not in ("list", "multiline") if single_line is None else single_line
    return form_text(raw, one_line) == form_text(shown, one_line)


def create_app(settings: Settings | None = None, *, background: bool = True) -> FastAPI:
    """The web UI. background=False is the command line's (python -m usas_web updates): no scheduler thread,
    and the run history's running runs are left alone (the web UI may be running one)."""
    settings = settings or from_env()
    os.umask(0o077)
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    schema = Schema(settings.project_dir)
    # What an x86-64-v3 release needs of the node's CPU (roles/proxmox_vm/tasks/cpu_check.yml).
    x86_64_v3_ids = tuple(str(i) for i in schema.roles.var("os_catalog_x86_64_v3_ids"))
    x86_64_v3_flags = tuple(str(f) for f in schema.roles.var("provision_x86_64_v3_flags"))
    # The words autoinstall_tmp_noexec may be written as (readings.WORD_SWITCHES).
    bool_words = tuple(str(w) for w in schema.roles.var("provision_bool_words"))
    store = Store(settings, schema)
    auth = Auth(settings)
    passkeys = Passkeys(settings)
    audit = AuditLog(settings.data_dir / "audit.jsonl")

    updates_state = settings.data_dir / "updates" / "state.json"

    def remember_updates(run: Run, results: dict[str, Any]) -> None:
        """Keeps each server's newest updates result (updates/state.json, 0600), for the Updates page."""
        try:
            state = json.loads(updates_state.read_text())
        except (OSError, ValueError):
            state = {}
        hosts = state.get("hosts") if isinstance(state, dict) and isinstance(state.get("hosts"), dict) else {}
        for name, result in results.items():
            if isinstance(result, dict):
                hosts[str(name)] = {"run": run.id, "check": run.check, "finished": run.finished, "result": result}
        write_private(updates_state, json.dumps({"hosts": hosts}) + "\n")

    def server_keys() -> dict[str, dict[str, Any]]:
        """The fingerprints each server got at its last successful run from the web UI (keys/servers.json)."""
        try:
            data = json.loads(settings.server_keys_file.read_text())
        except (OSError, ValueError):
            return {}
        found = data.get("servers") if isinstance(data, dict) else None
        if not isinstance(found, dict):
            return {}
        return {str(name): record for name, record in found.items()
                if isinstance(record, dict) and isinstance(record.get("fingerprints"), list)}

    def own_key_settings(names: list[str], inventories: tuple[Path, ...] = (),
                         fresh: bool = False) -> tuple[list[str] | None, list[str]]:
        """The servers of names that set their own SSH key settings, as Ansible reads the inventory (and
        inventories, such as a VMs page run's): anywhere but all's vars and group_vars/all; None if
        ansible-inventory couldn't tell. And the SSH key variables all has other than the Defaults page's (a file
        in group_vars/all overrides them): then no server gets the keys the Run page shows. The playbook uses
        theirs, so the keys the Run page shows don't apply to them (keysettings.py)."""
        found = own_keys_check.check(inventories, fresh=fresh)
        return found.own(names), sorted(found.all_differs)

    def remember_keys(run: Run, installed: dict[str, Any]) -> None:
        """Gives each server the run reached without a failure the keys it installed (keys/servers.json, 0600).
        A server it didn't reach (a limit) keeps what it had; one with its own SSH key settings gets nothing, and
        nothing is remembered if it couldn't be checked which servers set their own, or the inventory's settings for
        every server differ from the Defaults page's (at the start or now)."""
        if installed.get("unchecked") or installed.get("all_settings"):
            return
        names = ({str(t.get("name")) for t in run.targets} if run.kind in VM_RUNS
                 else {str(s["name"]) for s in store.load().servers})
        inventories = (runner.path(run.id, ".inventory.yml"),) if run.inventory else ()
        own, all_settings = own_key_settings(sorted(names), inventories)
        if own is None or all_settings:
            return
        names -= set(installed.get("skip") or ()) | set(own)
        hosts = (runner.hosts(run.id) or {}).get("hosts") or {}
        reached = [name for name, r in hosts.items()
                   if name in names and isinstance(r, dict) and not r.get("failed") and not r.get("unreachable")]
        if not reached:
            return
        state = server_keys()
        record = {k: installed.get(k) for k in ("fingerprints", "github_user", "url")}
        for name in reached:
            state[name] = {**record, "run": run.id, "time": int(run.finished or time.time())}
        write_private(settings.server_keys_file, json.dumps({"servers": state}) + "\n")

    def run_ended(run: Run) -> None:
        installed = pending_keys.get(run.id)
        try:
            if installed is not None and run.status == "succeeded" and not run.check:
                remember_keys(run, installed)
        except Exception as exc:  # the rest of the run's end still happens; nothing is remembered
            log.error("Remembering the SSH keys of run %s failed (%s)", run.id, type(exc).__name__)
        finally:
            pending_keys.pop(run.id, None)
        if run.id in pending_applies:
            continue_schedule(run, pending_applies.pop(run.id))
        if run.action in UPDATE_ACTIONS:
            found = ((runner.hosts(run.id) or {}).get("updates") or {}).get("hosts")
            if isinstance(found, dict) and found:
                remember_updates(run, found)
        if run.kind in (*VM_RUNS, K8S_KIND):
            data = runner.hosts(run.id) or {}
            hosts = data.get("hosts") or {}
            results = {name: {k: r.get(k) for k in ("ok", "changed", "failed", "unreachable")}
                       for name, r in hosts.items() if isinstance(r, dict)}
            # An updates run also records what the playbook says each server ended as (updated, nothing, ...).
            for name, r in ((data.get("updates") or {}).get("hosts") or {}).items():
                if isinstance(r, dict):
                    results.setdefault(name, {})["updates"] = r.get("status")
            audit.record("run.finished", run=run.id, check=run.check, status=run.status, returncode=run.returncode,
                         hosts=results)

    pending_applies: dict[str, str] = {}  # a scheduled apply's check run -> its schedule
    # A key-writing run -> the keys it installs (their fingerprints, the account and the keys URL), until it ends.
    pending_keys: dict[str, dict[str, Any]] = {}
    key_fetcher = KeyFetcher()
    runner = Runner(settings, on_finish=run_ended, recover=background)
    own_keys_check = KeySettingsCheck(settings, runner.environment)
    keys = Keys(settings)
    lister = VmLister(releases=vms.catalog_releases(schema.os_catalog))
    tokens = status.StatusTokens(settings.status_token_file, store.vault_password)
    throttle = status.Throttle()
    counts = status.ClusterCounts()
    plan = nodes.load_plan(settings.project_dir)
    store.vault_password()  # creates it on the first run
    if store.repair_secrets():
        log.info("Rewrote the Vault so that values such as an all-digit password load as text")
    try:
        timezones = sorted(zoneinfo.available_timezones())
    except OSError:  # pragma: no cover (no tz database)
        timezones = []

    app = FastAPI(title="ubuntu-server-auto-setup web UI", version=__version__, docs_url=None, redoc_url=None,
                  openapi_url=None)
    app.state.settings, app.state.auth, app.state.store, app.state.runner = settings, auth, store, runner
    app.state.schema, app.state.keys, app.state.vm_lister = schema, keys, lister
    app.state.passkeys = passkeys
    app.state.key_fetcher, app.state.pending_keys = key_fetcher, pending_keys
    app.state.key_settings = own_keys_check
    app.state.audit = audit
    schedules = scheduler.ScheduleStore(settings.data_dir / "schedules.json")
    app.state.schedules = schedules
    app.state.status_tokens, app.state.status_throttle, app.state.cluster_counts = tokens, throttle, counts
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=HERE / "templates")
    templates.env.globals.update(version=__version__, assets=asset_urls(HERE / "static"))

    def is_https(request: Request) -> bool:
        return request.url.scheme == "https" or settings.secure_cookies == "true"

    def cookie_name(request: Request) -> str:
        return "__Host-usas_session" if is_https(request) else "usas_session"

    # --- Guard: allowed hosts, sessions, Origin checks and security headers -------------------------------

    @app.middleware("http")
    async def guard(request: Request, call_next):
        host = (request.url.hostname or "").lower()
        host = f"[{host}]" if ":" in host else host
        if host not in settings.allowed_hosts:
            return PlainTextResponse(
                "This host name isn't allowed. Open the UI at http://localhost:<port>, or add the name to "
                "USAS_ALLOWED_HOSTS (see docs/web-ui.md).", status_code=400)
        if host not in LOOPBACK_HOSTS and request.url.scheme != "https":
            return PlainTextResponse("Beyond localhost the UI only works over HTTPS (see docs/web-ui.md).",
                                     status_code=400)
        path = request.url.path
        if path in PUBLIC_PATHS or path.startswith("/static/"):
            response = await call_next(request)
            return _headers(response, cache=path != "/healthz")
        if path == STATUS_PATH:
            # A dashboard's call: the route checks its token; it gets no session and no cookie.
            return _headers(await call_next(request))
        session = auth.get_session(request.cookies.get(cookie_name(request)))
        fresh = session is None
        if session is None:
            session = auth.new_session()
        request.state.session = session
        request.state.logout = False
        if request.method in UNSAFE_METHODS:
            origin = request.headers.get("origin")
            expected = f"{request.url.scheme}://{request.url.netloc}"
            site = request.headers.get("sec-fetch-site")
            if (origin and origin != expected) or (site and site not in ("same-origin", "none")):
                return PlainTextResponse("Cross-site request refused.", status_code=403)
        response = await call_next(request)
        current = request.state.session
        if request.state.logout:
            response.delete_cookie(cookie_name(request), path="/", secure=is_https(request), httponly=True,
                                   samesite="strict")
        elif fresh or current.sid != session.sid:
            response.set_cookie(cookie_name(request), current.sid, path="/", secure=is_https(request),
                                httponly=True, samesite="strict")
        return _headers(response)

    def _headers(response: Response, cache: bool = False) -> Response:
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        # same-origin, not no-referrer: with no-referrer, browsers send "Origin: null" on posts, which the
        # Origin check above would refuse. Nothing is sent to other sites either way.
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
        response.headers["Cross-Origin-Resource-Policy"] = "same-origin"
        response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=(), interest-cohort=()"
        response.headers["Cache-Control"] = "private, max-age=300" if cache else "no-store"
        return response

    @app.exception_handler(Redirect)
    async def _redirect(request: Request, exc: Redirect):
        return RedirectResponse(exc.url, status_code=303)

    @app.exception_handler(SignIn)
    async def _sign_in(request: Request, exc: SignIn):
        return reply(401, error="Sign in first.", redirect=exc.url)

    @app.exception_handler(Forbidden)
    async def _forbidden(request: Request, exc: Forbidden):
        return reply(403, error="The form expired or didn't come from this page. Reload the page and try again.")

    # --- Helpers -----------------------------------------------------------------------------------------

    def theme(request: Request) -> str:
        value = request.cookies.get(THEME_COOKIE, "")
        return value if value in THEMES else "dark"

    def require_login(request: Request, api: bool = True):
        """The signed-in session. Otherwise a page redirects to the sign-in (or the first-run setup), and an
        API call answers 401 with where the app should go."""
        if not auth.is_configured():
            url = "/setup"
        elif not request.state.session.authenticated:
            target = request.headers.get("x-usas-page", "") if api else request.url.path
            url = "/login" + (f"?next={quote(safe_next(target))}" if safe_next(target) != "/" else "")
        else:
            return request.state.session
        raise SignIn(url) if api else Redirect(url)

    async def checked_form(request: Request):
        """The posted form, if the request carries the session's CSRF token in its X-CSRF-Token header. A page
        on another site can't set that header without the browser asking this server first (it never agrees)."""
        if not csrf_ok(request.state.session, request.headers.get("x-csrf-token")):
            raise Forbidden()
        return await request.form(max_files=2, max_fields=2000, max_part_size=MAX_PART)

    def shell(request: Request, title: str) -> HTMLResponse:
        session = request.state.session
        # The manifest is read each time (it is small), so a rebuilt app shows without a restart.
        return templates.TemplateResponse(request, "app.html", {
            "title": title, "theme": theme(request), "csrf": session.csrf, "signed_in": session.authenticated,
            "frontend": frontend_assets(HERE / "static" / "app")})

    def safe_next(target: str | None) -> str:
        if not target or not target.startswith("/") or target.startswith("//") or "\\" in target:
            return "/"
        path = urlsplit(target).path
        if path in PAGES or (path.startswith("/runs/") and "/" not in path[6:] and runner.get(path[6:])):
            return path
        return "/"

    def who(request: Request) -> dict[str, str]:
        """The session and the client, as the audit log names them."""
        return {"session": session_fingerprint(request.state.session.sid), "client": client(request)}

    def client(request: Request) -> str:
        return request.client.host if request.client else "?"

    # --- Health, icon, the app's pages ----------------------------------------------------------------------

    @app.get("/healthz", include_in_schema=False)
    async def healthz():
        return PlainTextResponse("ok")

    # Browsers and bookmark tools ask for /favicon.ico whatever the page links; answer with the SVG icon.
    @app.get("/favicon.ico", include_in_schema=False)
    async def favicon():
        return FileResponse(HERE / "static" / "favicon.svg", media_type="image/svg+xml")

    def page_route(path: str, title: str):
        async def page(request: Request):
            require_login(request, api=False)
            return shell(request, title)

        app.add_api_route(path, page, methods=["GET"], response_class=HTMLResponse, include_in_schema=False)

    for path, title in PAGES.items():
        page_route(path, title)

    @app.get("/runs/{run_id}", response_class=HTMLResponse)
    async def run_page(request: Request, run_id: str):
        require_login(request, api=False)
        if runner.get(run_id) is None:
            raise Redirect("/runs")
        return shell(request, "Run")

    @app.get("/setup", response_class=HTMLResponse)
    async def setup_page(request: Request):
        if auth.is_configured():
            raise Redirect("/login")
        return shell(request, "Set up")

    @app.get("/login", response_class=HTMLResponse)
    async def login_page(request: Request, next: str = "/"):
        if not auth.is_configured():
            raise Redirect("/setup")
        if request.state.session.authenticated:
            raise Redirect(safe_next(next))
        return shell(request, "Sign in")

    # --- Session, theme, first run, sign-in -------------------------------------------------------------------

    def passkey_info() -> dict[str, Any]:
        """What the sign-in page needs to offer passkeys: whether any is registered, whether one is required,
        and the host name they belong to (the page hides them where the browser can't use them)."""
        return {"registered": passkeys.count() > 0, "required": passkeys.required(), "rp_id": settings.rp_id,
                "public_url": settings.public_url}

    @app.get("/api/session")
    async def session_info(request: Request):
        session = request.state.session
        return reply(configured=auth.is_configured(), signed_in=session.authenticated, csrf=session.csrf,
                     version=__version__, theme=theme(request), passkeys=passkey_info())

    @app.post("/api/theme")
    async def set_theme(request: Request):
        form = await checked_form(request)
        # The cookie holds one of the fixed names, never the text that was sent.
        value = {name: name for name in THEMES}.get(str(form.get("theme", "")))
        if value is None:
            return reply(422, error="Choose dark, light or system.")
        response = reply(theme=value)
        response.set_cookie(THEME_COOKIE, value, max_age=400 * 24 * 3600, path="/", secure=is_https(request),
                            httponly=True, samesite="strict")
        return response

    @app.post("/api/setup")
    async def setup(request: Request):
        if auth.is_configured():
            return reply(409, error="The password is set already.", redirect="/login")
        form = await checked_form(request)
        wait = auth.wait_seconds(client(request))
        if wait:
            return reply(429, error=f"Too many attempts. Try again in {wait} seconds.")
        if not auth.check_setup_code(str(form.get("setup_code", ""))):
            auth.record_failure(client(request))
            return reply(422, error="That setup code is wrong. It is in the container's log: docker logs usas")
        problem = password_problem(str(form.get("password", "")), str(form.get("confirm", "")))
        if problem:
            return reply(422, error=problem)
        auth.set_password(str(form["password"]))
        auth.clear_failures(client(request))
        request.state.session = auth.log_in(request.state.session)
        return reply(message="Password set. Start with the Proxmox API.", redirect="/proxmox",
                     csrf=request.state.session.csrf)

    @app.post("/api/login")
    async def login(request: Request):
        if not auth.is_configured():
            return reply(409, error="Set the password first.", redirect="/setup")
        form = await checked_form(request)
        target = safe_next(str(form.get("next", "/")))
        if passkeys.required():
            # The password isn't checked at all, so it can't be guessed here either.
            log.warning("Password sign-in refused from %s: a passkey is required", client(request))
            return reply(403, error="Sign in with a passkey: signing in with the password is turned off.")
        wait = auth.wait_seconds(client(request))
        if wait:
            return reply(429, error=f"Too many failed attempts. Try again in {wait} seconds.")
        if not auth.verify_password(str(form.get("password", ""))):
            auth.record_failure(client(request))
            log.warning("Sign-in with a wrong password from %s", client(request))
            return reply(401, error="That password is wrong.")
        auth.clear_failures(client(request))
        request.state.session = auth.log_in(request.state.session)
        log.info("Signed in with the password from %s", client(request))
        return reply(redirect=target, csrf=request.state.session.csrf)

    @app.post("/api/logout")
    async def logout(request: Request):
        await checked_form(request)
        auth.end(request.state.session)
        request.state.logout = True
        return reply(redirect="/login")

    @app.post("/api/account")
    async def account(request: Request):
        session = require_login(request)
        form = await checked_form(request)
        if not auth.verify_password(str(form.get("current", ""))):
            return reply(422, error="The current password is wrong.")
        problem = password_problem(str(form.get("password", "")), str(form.get("confirm", "")))
        if problem:
            return reply(422, error=problem)
        auth.set_password(str(form["password"]))
        auth.end_all_except(session)
        return reply(message="Password changed. Other sessions were signed out.")

    # --- Passkeys ----------------------------------------------------------------------------------------

    def passkey_failed(request: Request, what: str, exc: PasskeyError, status: int = 401) -> JSONResponse:
        log.warning("%s failed from %s: %s", what, client(request), exc.reason)
        return reply(status, error=exc.message)

    @app.get("/api/account")
    async def account_info(request: Request):
        session = require_login(request)
        return reply(passkeys=passkeys.listing(), require_passkey=passkeys.required(), broken=passkeys.broken(),
                     rp_id=settings.rp_id, public_url=settings.public_url, max_passkeys=MAX_PASSKEYS,
                     max_name=MAX_NAME, current=session.signed_in_with, status_token=tokens.info())

    @app.post("/api/passkeys/register-options")
    async def passkey_register_options(request: Request):
        session = require_login(request)
        form = await checked_form(request)
        # Adding a way in needs the password, as changing it does: a session left open isn't enough.
        wait = auth.wait_seconds(client(request))
        if wait:
            return reply(429, error=f"Too many failed attempts. Try again in {wait} seconds.")
        name = clean_name(str(form.get("passkey_name", "")))
        errors = {}
        if not name:
            errors["passkey_name"] = "Name the passkey, such as the device or password manager it is in."
        elif len(name) > MAX_NAME:
            errors["passkey_name"] = f"Use at most {MAX_NAME} characters."
        if not auth.verify_password(str(form.get("passkey_current", ""))):
            auth.record_failure(client(request))
            errors["passkey_current"] = "The current password is wrong."
        if errors:
            return reply(422, errors=errors)
        try:
            options = passkeys.registration_options(session, name)
        except PasskeyError as exc:
            return reply(409, error=exc.message)
        return reply(options=json.loads(options))

    @app.post("/api/passkeys/register")
    async def passkey_register(request: Request):
        session = require_login(request)
        form = await checked_form(request)
        try:
            record = passkeys.register(session, str(form.get("credential", "")))
        except PasskeyError as exc:
            return passkey_failed(request, "Adding a passkey", exc, 422)
        log.info("Passkey \"%s\" added from %s", loggable(record["name"]), client(request))
        return reply(message=f"Added the passkey “{record['name']}”.")

    @app.post("/api/passkeys/remove")
    async def passkey_remove(request: Request):
        session = require_login(request)
        form = await checked_form(request)
        credential_id = str(form.get("id", ""))
        try:
            name = passkeys.remove(credential_id)
        except PasskeyError as exc:
            return reply(409, error=exc.message)
        # Sessions signed in with it end too (this one stays, so the page can say what happened).
        ended = auth.end_all_except(session, lambda s: s.signed_in_with == credential_id)
        log.info("Passkey \"%s\" removed from %s", loggable(name), client(request))
        signed_out = " Other sessions signed in with it were signed out." if ended else ""
        return reply(message=f"Removed the passkey “{name}”.{signed_out}")

    @app.post("/api/passkeys/require")
    async def passkey_require(request: Request):
        session = require_login(request)
        form = await checked_form(request)
        on = form.get("require_passkey") == "on"
        try:
            passkeys.set_required(on)
        except PasskeyError as exc:
            return reply(409, error=exc.message)
        log.info("Passkey requirement turned %s from %s", "on" if on else "off", client(request))
        if not on:
            return reply(message="Signing in with the password works again.")
        ended = auth.end_all_except(session, lambda s: s.signed_in_with == "password")
        signed_out = " Other sessions signed in with the password were signed out." if ended else ""
        return reply(message=f"A passkey is now required to sign in.{signed_out}")

    @app.post("/api/passkeys/login-options")
    async def passkey_login_options(request: Request):
        if not auth.is_configured():
            return reply(409, error="Set the password first.", redirect="/setup")
        await checked_form(request)
        wait = auth.wait_seconds(client(request))
        if wait:
            return reply(429, error=f"Too many failed attempts. Try again in {wait} seconds.")
        try:
            options = passkeys.authentication_options(request.state.session)
        except PasskeyError as exc:
            return reply(409, error=exc.message)
        return reply(options=json.loads(options))

    @app.post("/api/passkeys/login")
    async def passkey_login(request: Request):
        if not auth.is_configured():
            return reply(409, error="Set the password first.", redirect="/setup")
        form = await checked_form(request)
        target = safe_next(str(form.get("next", "/")))
        wait = auth.wait_seconds(client(request))
        if wait:
            return reply(429, error=f"Too many failed attempts. Try again in {wait} seconds.")
        try:
            record = passkeys.authenticate(request.state.session, str(form.get("credential", "")))
        except PasskeyError as exc:
            auth.record_failure(client(request))
            return passkey_failed(request, "Sign-in with a passkey", exc)
        auth.clear_failures(client(request))
        request.state.session = auth.log_in(request.state.session, via=record["id"])
        log.info("Signed in with the passkey \"%s\" from %s", loggable(record["name"]), client(request))
        return reply(redirect=target, csrf=request.state.session.csrf)

    # --- The status API for dashboards (status.py) ----------------------------------------------------------

    @app.post("/api/status-token/create")
    async def status_token_create(request: Request):
        require_login(request)
        form = await checked_form(request)
        # A token reads the status from anywhere the UI can be reached: making one needs the password, as
        # adding a passkey does.
        wait = auth.wait_seconds(client(request))
        if wait:
            return reply(429, error=f"Too many failed attempts. Try again in {wait} seconds.")
        if not auth.verify_password(str(form.get("status_current", ""))):
            auth.record_failure(client(request))
            return reply(422, errors={"status_current": "The current password is wrong."})
        replaced = tokens.exists()
        token = tokens.create()
        log.info("Status API token %s from %s", "replaced" if replaced else "created", client(request))
        what = "Replaced the token: the old one no longer works." if replaced else "Created the token."
        return reply(token=token, message=f"{what} Copy it now: it isn't shown again.")

    @app.post("/api/status-token/revoke")
    async def status_token_revoke(request: Request):
        require_login(request)
        await checked_form(request)
        if not tokens.revoke():
            return reply(message="There is no token: the status API is off.")
        log.info("Status API token revoked from %s", client(request))
        return reply(message="Revoked the token. The status API is off.")

    def refused(status_code: int, error: str, retry: int = 0) -> JSONResponse:
        headers = {"Retry-After": str(retry)} if retry else {"WWW-Authenticate": 'Bearer realm="usas"'}
        return JSONResponse({"error": error}, status_code=status_code, headers=headers)

    def status_data() -> dict[str, Any]:
        """The summary (status.summary); the cluster is asked at most once a minute, in this thread."""
        config = store.load()
        try:
            api = pve_api(config)
        except RemoteProblem:
            api = None  # set by hand as something the web UI can't call (the VMs page says why)
        found = (counts.get(api.identity, lambda: vms.parse_resources(api.get("/cluster/resources?type=vm")))
                 if api is not None else None)
        return status.summary(__version__, runner.current(), runner.history(), readiness(config), config.servers,
                              found, time.time())

    @app.get(STATUS_PATH)
    async def status_api(request: Request):
        who = client(request)
        if not tokens.exists():
            return reply(404, error="The status API is off: create a token on the Account page.")
        wait = throttle.wait_seconds(who)
        if wait:
            return refused(429, "Too many calls with a wrong token. Try again later.", wait)
        header = request.headers.get("authorization")
        token = status.parse_bearer(header)
        if token is None or not tokens.verify(token):
            throttle.record_failure(who)
            reason = "no token" if not header else "not a status token" if token is None else "wrong token"
            log.warning("Status API call refused from %s: %s", who, reason)
            return refused(401, "The token is missing or wrong. Create one on the Account page.")
        throttle.clear_failures(who)
        wait = throttle.over_limit()
        if wait:
            return refused(429, f"At most {status.PER_MINUTE} calls a minute.", wait)
        tokens.used(who)
        if throttle.should_log(who):
            log.info("Status API used from %s", who)
        return reply(**await asyncio.to_thread(status_data))

    # --- Overview ----------------------------------------------------------------------------------------

    def nodes_ready(config: Config) -> bool:
        """Every node the servers use has an SSH address with a trusted host key."""
        used = config.nodes_in_use()
        return bool(used) and all(config.node_addresses.get(n) and keys.trusted(config.node_addresses[n])
                                  for n in used)

    def gateway_set(config: Config) -> bool:
        """Whether every server has its default route: the Defaults page's gateway, DHCP, or an extra card's."""
        if config.values.get("net_gateway"):
            return True
        return bool(config.servers) and all(
            srv.get("net_mode") == "dhcp" or any(nic.get("gateway") for nic in srv.get("vm_extra_nics") or [])
            for srv in config.servers)

    def readiness(config: Config) -> list[dict[str, Any]]:
        v = config.values
        steps = [
            ("Proxmox API host, token and node", bool(v.get("pve_api_host") and v.get("pve_node")
                                                      and config.secret_is_set("vault_pve_api_token_id")
                                                      and config.secret_is_set("vault_pve_api_token_secret")),
             "/proxmox"),
            ("SSH key", bool(keys.public_key()), "/ssh"),
            ("Each Proxmox node's SSH address and trusted host key", nodes_ready(config), "/ssh"),
            ("Admin password, gateway and SSH keys for the servers",
             bool(config.secret_is_set("vault_admin_password") and gateway_set(config)
                  and (v.get("github_user") or v.get("admin_extra_ssh_keys") or ui_switch(config.authorize_ui_key))),
             "/defaults"),
            ("At least one server", bool(config.servers), "/servers"),
        ]
        return [{"label": label, "done": done, "href": href} for label, done, href in steps]

    @app.get("/api/overview")
    async def overview(request: Request):
        require_login(request)
        config = store.load()
        return reply(steps=readiness(config), runs=[run_json(r) for r in runner.history()[:5]],
                     current_run=run_json(runner.current()), node=config.values.get("pve_node") or "",
                     cluster=store.cluster().get("name", ""))

    # --- Form sections -----------------------------------------------------------------------------------

    def form_values(fields: list[Field], config: Config) -> dict[str, Any]:
        return {f.name: config.values.get(f.name, f.default) if not f.vault else config.secrets.get(f.vault, "")
                for f in fields}

    def reading(name: str, value: Any) -> str:
        """How the playbooks read switch name set to value (readings.switch_reading)."""
        return switch_reading(name, value, bool_words)

    def is_on(config: Config, name: str) -> bool:
        """Whether the playbooks certainly read a switch as on (a template or a value they refuse isn't)."""
        return certainly_on(name, switch_setting(config, name), bool_words)

    def field_note(f: Field, value: Any) -> dict[str, str] | None:
        note = value_note(f, value, READING_TEXT[reading(f.name, value)] if f.kind == "bool" else "")
        if note is not None and f.name == "pve_validate_certs":
            note["message"] += " The web UI's own API calls verify the certificate unless this is false itself."
        if note is not None and f.name == "ssh_allow_users" and isinstance(value, str) and not templated(value):
            # Its checks pass for text holding the admin user, and its template joins the text's letters.
            note["message"] += (" Warning: SSH hardening reads text here letter by letter (AllowUsers "
                                f"{' '.join(value[:8])}…), which locks out every user, Ansible too. Enter the "
                                "users one per line before the next run.")
        return note

    def notes_json(fields: list[Field], values: dict[str, Any]) -> dict[str, dict[str, str]]:
        """The notes of the fields whose values were set by hand as something they can't show as it is."""
        return {f.name: note for f in fields if f.name in values and (note := field_note(f, values[f.name]))}

    def apply_section(section: str, form, config: Config,
                      only: tuple[str, ...] = ()) -> Problems:
        """Parses the section's fields (or only some) from form into config; returns the errors. A field the form
        sends as the page showed it keeps its stored value as it was, unchecked (unchanged)."""
        errors: dict[str, str] = {}
        for f in schema.sections[section]:
            if only and f.name not in only:
                continue
            try:
                raw = form_value(form, f.name, f)
                if f.vault and raw is None:
                    continue  # left out of the form (an API client's): the saved secret stays, a required one too
                if not f.vault and unchanged(f, config.values.get(f.name, f.default), raw):
                    continue
                value = parse_value(f, raw)
            except Invalid as exc:
                errors[f.name] = exc.message
                continue
            if f.name == "timezone" and timezones and value not in timezones:
                errors[f.name] = "Pick a time zone from the tz database, such as Europe/Berlin or Etc/UTC."
                continue
            if f.vault:
                if value:
                    config.secrets[f.vault] = value
                elif not f.required and form.get(f"{f.name}__clear") in ("on", "true"):
                    config.secrets.pop(f.vault, None)
                elif f.required and not config.secret_is_set(f.vault):
                    errors[f.name] = f"{f.label} is required."
                continue
            if value is None:  # emptied: not set (the store writes a null only if it was read as one)
                config.values.pop(f.name, None)
            else:
                config.values[f.name] = value
        return Problems(errors)

    def section_json(section: str, config: Config) -> dict[str, Any]:
        fields = schema.sections[section]
        values = form_values(fields, config)
        data: dict[str, Any] = {"title": SECTION_TITLES[section], "fields": [field_json(f, config) for f in fields],
                                "values": {f.name: value_json(f, values[f.name]) for f in fields},
                                "notes": notes_json(fields, config.values)}
        if section == "proxmox":
            data.update(cluster=store.cluster(), ca=saved_ca(settings))
        elif section == "defaults":
            authorize = config.authorize_ui_key
            shown = store.ui_switch_shown(config)
            data.update(ui_key=keys.public_key() or "", timezones=timezones,
                        authorize_ui_key=shown if isinstance(authorize, bool) else AS_WRITTEN)
            if isinstance(authorize, bool) and shown != authorize:
                data["notes"]["authorize_ui_key"] = {"kind": "text", "message": (
                    "webui_authorize_ui_key is true, but the inventory's admin_extra_ssh_keys doesn't hold the web "
                    "UI's key, so runs don't install it: tick this and save to add it." if authorize else
                    "webui_authorize_ui_key is false, but the inventory's admin_extra_ssh_keys holds the web UI's "
                    "key, so runs install it: untick this and save to remove it.")}
            if not isinstance(authorize, bool):
                text = written_text(authorize)
                data["notes"]["authorize_ui_key"] = {
                    "kind": "switch", "written": text, "reading": ui_switch_text(authorize),
                    "message": SWITCH_NOTE.format(written=text, reading=ui_switch_text(authorize))}
        return data

    def node_problem(name: str) -> str:
        """Why name can't be the node, if the last connection test listed the cluster's nodes; else ""."""
        nodes = store.cluster().get("nodes") or {}
        if not nodes or not name or name in nodes or templated(name):
            return ""
        same = [n for n in nodes if n.lower() == name.lower()]
        hint = f" Node names are case-sensitive: did you mean {same[0]}?" if same else ""
        return f"{name} isn't a node in the cluster ({', '.join(sorted(nodes))}).{hint}"

    @app.get("/api/proxmox")
    async def proxmox_data(request: Request):
        require_login(request)
        return reply(**section_json("proxmox", store.load()))

    @app.post("/api/proxmox")
    async def proxmox(request: Request):
        require_login(request)
        form = await checked_form(request)
        action = form.get("action", "save")
        config = store.load()
        if action in ("save-ca", "fetch-ca", "remove-ca"):
            try:
                if action == "remove-ca":
                    remove_ca(settings)
                    return reply(message="The CA certificate was removed.")
                if action == "save-ca":
                    pem = str(form.get("ca_pem", ""))
                else:
                    pem = keys.fetch_ca(config.node_addresses.get(config.default_node, ""), store.node_user(config))
                certs = save_ca(settings, pem)
                return reply(message="Saved the CA certificate " + ", ".join(c["subject"] for c in certs) + ".")
            except KeyProblem as exc:
                return reply(422, ca_error=exc.message)
        only = API_FIELDS if action == "test" else ()
        problems = apply_section("proxmox", form, config, only)
        if problems:
            return reply(422, errors=problems.errors)
        if action == "test":
            try:
                result = test_proxmox(
                    api_host(config), api_port(config), str(setting(config, "pve_api_user")),
                    config.secrets.get("vault_pve_api_token_id", ""),
                    config.secrets.get("vault_pve_api_token_secret", ""),
                    verify_certs(config), settings.ca_bundle,
                )
            except RemoteProblem as exc:
                return reply(test_error=exc.message)
            # The node list (names and status only) is kept for the node dropdown; the form isn't saved.
            store.save_cluster(result.cluster, result.status, result.iso_storages, result.import_storages)
            message = f"Connected to Proxmox VE {result.version}"
            message += f", cluster {result.cluster}." if result.cluster else "."
            message += f" Nodes: {', '.join(result.nodes)}. The node name is now a list of them"
            if result.iso_storages:
                message += (", and the ISO storage a list of the storages that allow ISO images "
                            f"({', '.join(result.iso_storages)})")
            message += "."
            if result.import_storages is not None and result.iso_storages:
                allowed = ", ".join(result.import_storages)
                message += (f" Import content, which cloud images need, is allowed on {allowed}." if allowed
                            else " None of them allows Import content, which cloud images need.")
            node = str(form.get("pve_node") or "")
            if node and node not in result.nodes:
                message += " The node name you entered isn't one of them."
            message += " Nothing was saved yet."
            return reply(test_result={"version": result.version, "cluster": result.cluster, "nodes": result.nodes,
                                      "iso_storages": list(result.iso_storages),
                                      "import_storages": result.import_storages},
                         message=message, cluster=store.cluster())
        errors = {}
        problem = node_problem(str(config.values.get("pve_node") or ""))
        if problem:
            errors["pve_node"] = problem
        storages = store.cluster().get("iso_storages") or {}
        iso_storage = str(config.values.get("pve_iso_storage") or "")
        # A template set by hand and unchanged is the playbooks' to fill in, and to check.
        kept_template = templated(config.values.get("pve_iso_storage")) and same(
            config.values.get("pve_iso_storage"), config.stored.get("pve_iso_storage"))
        if storages and iso_storage and iso_storage not in storages and not kept_template:
            errors["pve_iso_storage"] = (f"{iso_storage} isn't a storage that allows ISO images "
                                         f"({', '.join(storages)}). Allow ISO images on it in Proxmox "
                                         "(Datacenter → Storage → Content), then test the connection again.")
        elif any(p.kind == "import" for s in config.servers for p in os_problems(config, s)):
            errors["pve_iso_storage"] = import_problem(iso_storage)
        if errors:
            return reply(422, errors=errors)
        store.save(config)
        return reply(message="Saved the Proxmox settings.")

    def disk_encryption_problems(config: Config, errors: dict[str, str]) -> None:
        """What disk encryption needs that the defaults don't have, as the role's checks would find it."""
        passphrase = "vm_disk_passphrase"  # noqa: S105 (the field's name, not a secret)
        if passphrase in errors:
            errors[passphrase] = ("The disk passphrase must be 12 to 512 printable ASCII characters (letters, "
                                  "digits, spaces and punctuation), without braces.")
        # Switches and settings set by hand count as the playbooks read them; one the web UI can't tell (a template)
        # is left to the role's own check.
        if not is_on(config, "vm_disk_encryption") or "vm_disk_encryption" in errors:
            return
        needs = []
        if reading("vm_secure_boot", switch_setting(config, "vm_secure_boot")) == "off":
            needs.append("Secure Boot keys (under Installation, More settings)")
        layout = setting(config, "autoinstall_storage_layout")
        if not templated(layout) and layout not in ("lvm", "lvm-split"):
            needs.append("the lvm or lvm-split disk layout")
        if needs:
            errors["vm_disk_encryption"] = "Encrypting the root disk needs " + " and ".join(needs) + "."
        # A reference set by hand (or the UI's own, with the value in a file next to the inventory) supplies it.
        supplied = store.secret_reference(config, passphrase, "vault_disk_passphrase") is not MISSING
        if not supplied and passphrase not in errors:
            errors[passphrase] = "Set a disk passphrase: it unlocks the disk when the TPM doesn't."

    @app.get("/api/defaults")
    async def defaults_data(request: Request):
        require_login(request)
        return reply(**section_json("defaults", store.load()))

    def key_settings(config: Config) -> list[Any]:
        """What the keys come from on the Defaults page: a Save that changes it shows the keys."""
        return [*(setting(config, name) for name in KEY_FIELDS), config.authorize_ui_key]

    def key_set(config: Config, reuse: bool) -> KeySet:
        """The keys a run would install for the admin user now: admin_extra_ssh_keys as a save writes it. It may
        download them: call it in a thread. Keys set by hand as a template can't be known here: they are listed as
        written (templated), not left out."""
        written = store.extra_keys(config)
        ui_key = (keys.public_key() or "") if store.ui_key_installed(config) else ""
        items = written if isinstance(written, list) else []
        extra = [str(k) for k in items if isinstance(k, str) and not templated(k) and k.strip() != ui_key]
        hand = [written_text(k) for k in items if not isinstance(k, str) or templated(k)]
        if written not in (MISSING, None) and not isinstance(written, list):
            hand = [written_text(written)]
        found = authorized_keys(key_fetcher, str(config.values.get("github_user") or ""),
                                str(setting(config, "github_keys_url")), extra, ui_key, reuse)
        found.templated = hand
        return found

    @app.post("/api/defaults")
    async def defaults(request: Request):
        require_login(request)
        form = await checked_form(request)
        config = store.load()
        before = key_settings(config)
        preview = form.get("action") == "preview"
        problems = apply_section("defaults", form, config, KEY_FIELDS if preview else ())
        raw = form.get("authorize_ui_key")
        if raw is None and form.get("authorize_ui_key__shown") is not None:
            raw = ""  # the tick box sent unticked (left out of the form, it is kept as it was)
        if isinstance(config.authorize_ui_key, bool) and raw == AS_WRITTEN:
            problems.errors["authorize_ui_key"] = ("Authorizing the UI's key was changed in the inventory since the "
                                                   "page was loaded: reload the page.")
        elif raw not in (None, AS_WRITTEN):
            # A tick box (a change from what it showed: Store.ui_switch_shown), or On or Off of a value set by hand.
            ticked = raw in ("on", "true", "1")
            if not isinstance(config.authorize_ui_key, bool) or ticked != store.ui_switch_shown(config):
                config.authorize_ui_key, config.ui_switch_changed = ticked, True
        if not preview:
            disk_encryption_problems(config, problems.errors)
            default_os_problems(config, problems.errors)
            default_net6_problems(config, problems.errors)
        if problems:
            return reply(422, errors=problems.errors)
        if preview:
            # Always downloaded again: the button is there to look again.
            return reply(keys=(await asyncio.to_thread(key_set, config, False)).json())
        store.save(config)
        if key_settings(config) == before:
            return reply(message="Saved the defaults.")
        # A download that fails doesn't fail the Save: the reply says why the keys can't be shown.
        return reply(message="Saved the defaults.", keys=(await asyncio.to_thread(key_set, config, True)).json())

    @app.get("/api/hardening")
    async def hardening_data(request: Request):
        require_login(request)
        return reply(**section_json("hardening", store.load()))

    @app.post("/api/hardening")
    async def hardening(request: Request):
        require_login(request)
        form = await checked_form(request)
        config = store.load()
        problems = apply_section("hardening", form, config)
        admin = setting(config, "admin_user")
        allow = config.values.get("ssh_allow_users") or []
        # Only where it is certain: a list of users and an admin user written out, not templates. Text set by hand
        # (unchanged: the page can't make one) gets a note: the role would read it letter by letter.
        known = isinstance(allow, list) and isinstance(admin, str) and not templated(allow) and not templated(admin)
        if "ssh_allow_users" not in problems.errors and known and allow and admin not in allow:
            problems.errors["ssh_allow_users"] = f"Add the admin user ({admin}), or Ansible would be locked out."
        for name, message in store.ssh_problems(config).items():
            problems.errors.setdefault(name, message)
        if not problems and (turned_on := store.rules_turned_on(config)):
            problems.errors["firewall_allow"] = (
                "Saving these rules would also change what the firewall opens on a server whose own rules you "
                "didn't change: " + "; ".join(f"{name}: {firewall_change_text(was, now)}"
                                             for name, (was, now) in turned_on.items())
                + ". Clear or change that server's own rules on the Servers page first, then save these.")
        if problems:
            return reply(422, errors=problems.errors)
        store.save(config)
        return reply(message="Saved the hardening settings.")

    # --- Servers ------------------------------------------------------------------------------------------

    def parse_servers(form, config: Config) -> tuple[list[dict[str, Any]], dict[str, str]]:
        """The server rows of the form (fields servers-<row>-<column>, rows that are all empty skipped) and the
        errors, keyed by field name."""
        count = min(int(form.get("server_count") or 0) if str(form.get("server_count", "0")).isdigit() else 0, 500)
        rows, errors = [], {}
        by_name = {str(s["name"]): s for s in config.servers}
        matched: set[str] = set()
        for i in range(count):
            raw = {c.name: form.get(f"servers-{i}-{c.name}", "") for c in schema.server_columns}
            # A row whose fields are empty (a choice left at its default) is skipped.
            if not any(str(raw[c.name]).strip() not in ("", str(c.default) if c.kind == "choice" else "")
                       for c in schema.server_columns):
                continue
            # The stored server the row was loaded from: by the name it was loaded with (the page sends it), else
            # by its name. Its values the row leaves as the page showed them are kept as they were.
            original = form.get(f"servers-{i}-original")
            original = str(raw["name"]).strip() if original is None else str(original)
            stored = by_name.get(original) if original not in matched else None
            if stored is not None:
                matched.add(original)
            row: dict[str, Any] = {}
            same: set[str] = set()
            for c in schema.server_columns:
                if stored is not None and server_unchanged(c, stored.get(c.name), form.get(f"servers-{i}-{c.name}")):
                    row[c.name] = stored.get(c.name)
                    same.add(c.name)
                    continue
                if not str(raw[c.name]).strip() and not c.required:
                    row[c.name] = [] if c.kind == "list" else None  # the role default applies
                    continue
                try:
                    value = parse_value(c, raw[c.name])
                except Invalid as exc:
                    errors[f"servers-{i}-{c.name}"] = exc.message
                    continue
                row[c.name] = value
            # What the row's fields can't show stays until a value is entered there (with the gateway on the first
            # card that extra cards set by hand may need).
            kept = {var: value for var, value in ((stored or {}).get("kept") or {}).items()
                    if row.get(var) in (None, "", [])}
            if "vm_extra_nics" not in kept:
                kept.pop("net_gateway", None)
            row.update(_index=i, _same=same, _kept=kept, _original=original if stored is not None else None)
            rows.append(row)
        seen: dict[str, dict[Any, int]] = {"name": {}, "ansible_host": {}, "pve_vmid": {}, "net_mac": {}}
        # Servers and nodes are hosts of the same inventory, so their names can't be the same.
        node_names = {*(store.cluster().get("nodes") or {}), *config.node_names(),
                      *(r["pve_node"] for r in rows if r.get("pve_node") and isinstance(r["pve_node"], str))}
        for row in rows:
            i = row["_index"]
            network_problem(row, config, errors)
            for key in seen:
                value = row.get(key)
                if value in (None, "") or templated(value) or isinstance(value, list | dict):
                    continue  # a template set by hand: the playbooks' to check
                if key == "pve_vmid" and readable_int(value) is not None:
                    value = readable_int(value)
                elif key == "net_mac":
                    value = str(value).upper()
                if value in seen[key]:
                    errors[f"servers-{i}-{key}"] = "Another server already uses this."
                seen[key][value] = i
            if row.get("name") and row.get("name") in node_names:
                errors[f"servers-{i}-name"] = "That is the name of a Proxmox node."
            node = row.get("pve_node")
            problem = node_problem(node) if isinstance(node, str) else ""  # a list set by hand: the role's to check
            if problem and f"servers-{i}-pve_node" not in errors:
                errors[f"servers-{i}-pve_node"] = problem
            if f"servers-{i}-vm_os" not in errors and f"servers-{i}-vm_install_method" not in errors:
                for p in os_problems(config, row):
                    errors.setdefault(f"servers-{i}-{p.field}", p.message)
            member_problems(row, config, errors)
        return rows, errors

    def member_problems(row: dict[str, Any], config: Config, errors: dict[str, str]) -> None:
        """A server's Kubernetes cluster and role: a cluster of the Defaults page, a name Kubernetes takes, and an
        address that is the server's own (roles/kubernetes_node and roles/k3s check them again)."""
        i = row["_index"]
        cluster, role = row.get("k8s_cluster") or "", row.get("k8s_role") or "none"
        address = str(row.get("ansible_host") or "")
        problem = clusters.address_problem(address, config)
        if problem and f"servers-{i}-ansible_host" not in errors:
            errors[f"servers-{i}-ansible_host"] = problem
        if f"servers-{i}-k8s_cluster" in errors or f"servers-{i}-k8s_role" in errors:
            return
        if bool(cluster) != (role != "none"):
            errors[f"servers-{i}-k8s_role" if cluster else f"servers-{i}-k8s_cluster"] = (
                "Choose both the cluster and the role (server or agent), or neither.")
            return
        if not cluster:
            return
        if cluster not in {c.name for c in config.clusters}:
            errors[f"servers-{i}-k8s_cluster"] = (f"There is no cluster {cluster}: add it under Kubernetes clusters "
                                                  "on the Defaults page first.")
            return
        name = str(row.get("name") or "")
        if name and not re.match(schema.roles.var("k3s_node_name_pattern"), name):
            errors.setdefault(f"servers-{i}-name", "A Kubernetes member's name is its node name: lowercase letters, "
                                                   "digits and -, at most 63.")
        if not address:
            errors.setdefault(f"servers-{i}-ansible_host", (
                "A Kubernetes member needs its address here, the one reserved for it on DHCP: the other members' "
                "firewall rules allow exactly that address."))

    @dataclass(frozen=True)
    class OsProblem:
        field: str  # the server's field it is shown on: vm_os or vm_install_method
        kind: str  # method, encryption, import or cpu
        message: str

    def server_os(config: Config, server: dict[str, Any]) -> tuple[str, str]:
        """A server's OS and install method: its own, or the Defaults page's."""
        return (str(server.get("vm_os") or setting(config, "vm_os")),
                str(server.get("vm_install_method") or setting(config, "vm_install_method")))

    def import_problem(storage: str) -> str:
        return (f"{storage} doesn't allow Import content, which cloud images need. Allow it in Proxmox (Datacenter → "
                f"Storage → {storage} → Edit → Content: Import), then test the connection again.")

    def encryption_release_problem(os_id: str) -> str:
        return (f"Disk encryption (Defaults page) needs Ubuntu {schema.encryption_min_ubuntu} or newer, not "
                f"{schema.os_names.get(os_id, os_id)}.")

    def value_kept(config: Config, name: str) -> bool:
        """Whether a setting of all is as read: unchanged on the page saved, or still not set."""
        if name not in config.values:
            return name not in config.stored
        return name in config.stored and same(config.values[name], config.stored[name])

    def os_kept(config: Config, server: dict[str, Any]) -> bool:
        """Whether a server's OS and install method are both as read (its own, unchanged on the Servers page, or the
        Defaults page's, unchanged there): a pair set by hand that the catalog doesn't have is kept as written, and
        left to roles/os_catalog to refuse."""
        for name in ("vm_os", "vm_install_method"):
            if "_same" in server and name not in server["_same"]:
                return False  # changed on the Servers page
            if not server.get(name) and not value_kept(config, name):
                return False  # the Defaults page's, changed there
        return True

    def os_problems(config: Config, server: dict[str, Any]) -> list[OsProblem]:
        """What roles/os_catalog and roles/proxmox_vm would refuse about a server's OS before creating its VM: an
        install method the release doesn't have, disk encryption with a cloud image or a release too old for it, an
        ISO storage without Import content (if the last connection test listed it), and an x86-64-v3 release on a node
        whose CPU lacks it (if the SSH page's login test read the node's CPU)."""
        os_id, method = server_os(config, server)
        # An OS, install method or storage set by hand as a template is the role's to check.
        known_os, known_method = not templated(os_id), not templated(method)
        name = schema.os_names.get(os_id, os_id)
        encrypt = is_on(config, "vm_disk_encryption")
        found = []
        unknown = known_os and known_method and method not in schema.os_images.get(os_id, {})
        if unknown and os_kept(config, server):
            pass  # set by hand as a pair the catalog doesn't have, and unchanged: roles/os_catalog refuses it
        elif unknown:
            found.append(OsProblem("vm_install_method", "method", (
                f"{name} can't be installed with the Ubuntu installer, which takes only Ubuntu: choose Cloud image."
                if method == "autoinstall" else f"The OS catalog has no {method} for {name}.")))
        elif known_method and method != "autoinstall" and encrypt:
            found.append(OsProblem("vm_install_method", "encryption", (
                "Disk encryption (Defaults page) needs the Ubuntu installer: a cloud image comes unencrypted.")))
        elif known_os and encrypt and not schema.can_encrypt(os_id):
            found.append(OsProblem("vm_os", "encryption", encryption_release_problem(os_id)))
        storage = str(setting(config, "pve_iso_storage"))
        imports = store.cluster().get("import_storages")
        if method == "cloud_image" and imports is not None and storage not in imports and not templated(storage):
            found.append(OsProblem("vm_install_method", "import", import_problem(storage)))
        node = config.server_node(server)
        cpu = store.node_cpus().get(node)
        if os_id in x86_64_v3_ids and cpu and cpu["missing"]:
            model = f" ({cpu['model']})" if cpu["model"] else ""
            found.append(OsProblem("vm_os", "cpu", (
                f"{name} needs an x86-64-v3 CPU, and node {node}'s{model} lacks {', '.join(cpu['missing'])}. Choose "
                "another node, or AlmaLinux 10, which runs on older CPUs.")))
        return found

    def default_os_problems(config: Config, errors: dict[str, str]) -> None:
        """os_problems of the servers that use the Defaults page's OS or install method, on those fields; and disk
        encryption with a Default OS too old for it, whether or not a server uses it yet."""
        for srv in config.servers:
            for p in os_problems(config, srv):
                if p.kind == "encryption":
                    errors.setdefault("vm_disk_encryption", f"{srv['name']}: {p.message}")
                elif not srv.get(p.field):
                    errors.setdefault(p.field, f"{srv['name']}: {p.message}")
        os_id, method = server_os(config, {})
        if (is_on(config, "vm_disk_encryption") and method == "autoinstall" and not templated(os_id)
                and not schema.can_encrypt(os_id) and not (os_id not in schema.os_images and os_kept(config, {}))):
            errors.setdefault("vm_disk_encryption", encryption_release_problem(os_id))

    def net6_problem(mode: str, address: str) -> str:
        """roles/proxmox_vm/tasks/main.yml's check of a server's IPv6 mode and address: an address with static only,
        and static with one. A mode or address set by hand as a template is the role's to check."""
        if templated(mode) or templated(address):
            return ""
        if address and mode != "static":
            return "An IPv6 address needs IPv6 static, on this row or as the Defaults page's IPv6."
        if mode == "static" and not address:
            return "Enter the server's IPv6 address, or choose none or auto as its IPv6."
        return ""

    def default_net6_problems(config: Config, errors: dict[str, str]) -> None:
        """net6_problem of the servers that use the Defaults page's IPv6 mode, on that field."""
        for srv in config.servers:
            if not srv.get("net6_mode"):
                problem = net6_problem(str(setting(config, "net6_mode")), str(srv.get("net6_address") or ""))
                if problem:
                    errors.setdefault("net6_mode", f"{srv['name']}: {problem}")

    def network_problem(row: dict[str, Any], config: Config, errors: dict[str, str]) -> None:
        """The checks of roles/proxmox_vm/tasks/main.yml that involve more than one of a row's fields."""
        i = row["_index"]
        if not ({f"servers-{i}-net6_mode", f"servers-{i}-net6_address"} & set(errors)):
            problem = net6_problem(str(row.get("net6_mode") or setting(config, "net6_mode")),
                                   str(row.get("net6_address") or ""))
            if problem:
                errors[f"servers-{i}-net6_address"] = problem
        if row.get("net_mac") and "net_mac" not in row.get("_same", ()):
            row["net_mac"] = str(row["net_mac"]).upper()  # as the role writes it, and to find it twice
        cards = row.get("vm_extra_nics") or []
        mode = row.get("net_mode")
        if templated(mode) or templated(row.get("ansible_host")):
            return  # set by hand as a template: the role's to check
        dhcp = mode == "dhcp"
        if not dhcp and not row.get("ansible_host") and f"servers-{i}-ansible_host" not in errors:
            errors[f"servers-{i}-ansible_host"] = "Enter the static IP address, or choose dhcp as the address."
        # Extra cards set by hand as something the web UI can't read for certain (a template, or kept as written)
        # may set the default route themselves: the role checks them.
        if (f"servers-{i}-vm_extra_nics" in errors or "vm_extra_nics" in row.get("_kept", {}) or templated(cards)
                or not isinstance(cards, list) or not all(isinstance(card, dict) for card in cards)):
            return
        routes = [card for card in cards if card.get("gateway")]
        macs = [str(m).upper() for m in [row.get("net_mac")] + [card.get("mac") for card in cards] if m]
        # The server's own gateway set by hand in the inventory (no column shows it) counts as the Defaults page's.
        own_gateway = (config.stored_hosts.get(str(row.get("_original"))) or {}).get("net_gateway")
        unchanged_row = row.get("_original") is not None and set(row.get("_same", ())) >= {
            c.name for c in schema.server_columns}
        if len(routes) > 1:
            errors[f"servers-{i}-vm_extra_nics"] = "Only one card can have the default route (via)."
        elif dhcp and routes:
            errors[f"servers-{i}-vm_extra_nics"] = "With dhcp, the first card gets the default route: remove via."
        elif (not dhcp and not routes and not config.values.get("net_gateway") and not own_gateway
              and not unchanged_row):
            errors[f"servers-{i}-vm_extra_nics"] = ("A static address needs the gateway on the Defaults page, or an "
                                                   "extra card with via and its gateway.")
        elif len(set(macs)) != len(macs):
            errors[f"servers-{i}-vm_extra_nics"] = "Each card needs its own MAC address."

    def server_cell(c: Field, value: Any) -> str:
        """What a column of the servers table shows for a value (a list on one line)."""
        shown = display_value(c, value)
        return ", ".join(str(shown).splitlines()) if c.kind == "list" else str(shown)

    def server_unchanged(c: Field, stored: Any, raw: Any) -> bool:
        """Whether a server's form value is what its row showed for the stored value (then it is kept as it was)."""
        if c.required and stored in (None, "", []):
            return False
        return raw is None or form_text(raw, True) == form_text(server_cell(c, stored), True)

    def server_notes(config: Config) -> list[dict[str, str]]:
        """Per server, a note on each field whose value isn't the page's to show: a value set by hand that the field
        can't show (kept as written), or one host_vars/<server> sets, which applies over the inventory's."""
        notes = []
        for srv in config.servers:
            note = {var: "Set by hand in the inventory as something this field can't show: kept as written until "
                         "you enter a value here." for var in srv.get("kept") or {} if var != "net_gateway"}
            for c in schema.server_columns:
                if c.name in srv and c.name not in note and (found := value_note(c, srv[c.name])):
                    note[c.name] = found["message"]
            if hand_firewall(config) and "firewall_ports" not in note:
                note["firewall_ports"] = (
                    "firewall_allow is set by hand in the inventory and kept as written: these rules apply only if it "
                    "adds webui_firewall_allow_host. While they don't, changing the rules for every server on the "
                    "Hardening page is refused (it would turn them on): clear them here and save first, or change "
                    "them here, which makes them this server's rules once the Hardening page's are saved.")
            for var in sorted(store.host_vars_set(str(srv["name"])) & {c.name for c in schema.server_columns}):
                note[var] = (f"host_vars/{srv['name']} sets this too, and its value applies: the web UI doesn't "
                             "write that folder.")
            notes.append(note)
        return notes

    def server_rows(config: Config) -> list[dict[str, str]]:
        return [{c.name: server_cell(c, srv.get(c.name)) for c in schema.server_columns} for srv in config.servers]

    @app.get("/api/servers")
    async def servers_data(request: Request):
        require_login(request)
        config = store.load()
        return reply(columns=[field_json(c) for c in schema.server_columns], rows=server_rows(config),
                     notes=server_notes(config), clusters=[c.name for c in config.clusters],
                     nodes=sorted(store.cluster().get("nodes") or {}), default_node=config.default_node,
                     default_os=str(setting(config, "vm_os")),
                     default_install_method=str(setting(config, "vm_install_method")),
                     default_net6_mode=str(setting(config, "net6_mode")))

    @app.post("/api/servers")
    async def servers(request: Request):
        require_login(request)
        form = await checked_form(request)
        config = store.load()
        parsed, errors = parse_servers(form, config)
        if errors:
            return reply(422, errors=errors)
        config.servers = [{k: v for k, v in r.items() if not k.startswith("_")} | ({"kept": r["_kept"]} if r["_kept"]
                                                                                   else {}) for r in parsed]
        # Each row's host vars as read, and its vars set in a cluster's member group, go with it to its new name.
        renamed = {str(r["_original"]): str(r["name"]) for r in parsed if r["_original"] is not None}
        config.stored_hosts = {new: config.stored_hosts[old] for old, new in renamed.items()
                               if old in config.stored_hosts}
        for cluster in config.clusters:
            cluster.member_host_vars = {renamed[h]: v for h, v in cluster.member_host_vars.items() if h in renamed}
        # A save may start the UI's template (rules changed for one server, where all has none): it must not turn
        # on another server's rules left over, or hide its own set by hand, unless that server's rules changed too.
        turned_on = store.rules_turned_on(config)
        if turned_on:
            row = {str(r["name"]): r["_index"] for r in parsed}  # the form's row (a blank row has none here)
            return reply(422, errors={
                f"servers-{row[name]}-firewall_ports": (
                    f"This save would change what the firewall opens on {name}, whose rules you didn't change: "
                    f"{firewall_change_text(was, now)}. Clear or change its "
                    "rules here in the same save (it then gets the rules shown), or leave the other servers' rules "
                    "as they were.")
                for name, (was, now) in turned_on.items()})
        store.save(config)
        return reply(message=f"Saved {len(config.servers)} server(s).")

    # --- Kubernetes clusters ---------------------------------------------------------------------------------

    def cluster_json(config: Config, cluster: clusters.Cluster) -> dict[str, Any]:
        """A cluster as the Defaults page shows it: its fields' values, whether each token is saved (never the
        token), its members, and the variables set by hand that the page keeps as they are."""
        fields = [f for f in schema.cluster_fields if f.name != "name"]
        stored = {f.name: clusters.stored_value(cluster, f) for f in fields}
        values = {f.name: value_json(f, stored[f.name]) for f in fields}
        values["name"] = cluster.name
        # The fields set by hand as something they can't show as it is: kept as written, with a note.
        notes = {f.name: note for f in fields if (f.name in cluster.values or f.name in cluster.extra_vars)
                 and (note := field_note(f, stored[f.name]))}
        names = {t.name: token_vault_name(t, cluster.name) for t in schema.cluster_tokens}
        members = clusters.members(config, cluster.name)
        return {"name": cluster.name, "values": values,
                "tokens": {name: config.secret_is_set(vault) for name, vault in names.items()}, "token_vars": names,
                "servers": [str(s["name"]) for s in members if s["k8s_role"] == "server"],
                "agents": [str(s["name"]) for s in members if s["k8s_role"] == "agent"],
                "kept": sorted(set(cluster.extra_vars) - set(stored)), "notes": notes,
                "other_members": sorted(h for hosts in cluster.other_members.values() for h in hosts)}

    def clusters_json(config: Config) -> dict[str, Any]:
        fields = [field_json(f) for f in schema.cluster_fields]
        fields[0]["variable"] = "k8s_<name>"  # the name is the group's, not a variable
        return {"fields": fields,
                "tokens": [field_json(t) for t in schema.cluster_tokens],
                "clusters": [cluster_json(config, c) for c in config.clusters],
                "max_clusters": clusters.MAX_CLUSTERS}

    @app.get("/api/clusters")
    async def clusters_data(request: Request):
        require_login(request)
        return reply(**clusters_json(store.load()))

    @app.post("/api/clusters")
    async def clusters_save(request: Request):
        """Saves the clusters (their group_vars) and the join tokens typed in; a token is never sent back."""
        require_login(request)
        form = await checked_form(request)
        config = store.load()
        parsed = clusters.parse(form, schema, config, unchanged)
        if parsed.errors:
            return reply(422, errors=parsed.errors)
        clusters.apply_renames(config, parsed)
        config.clusters = parsed.clusters
        config.secrets.update(parsed.tokens)
        store.save(config)
        for vault_name in sorted(parsed.tokens):
            audit.record("k8s.token_set", **who(request), token=vault_name, generated=False)
        if parsed.renamed or parsed.removed:
            audit.record("k8s.clusters", **who(request), renamed=parsed.renamed, removed=parsed.removed)
        return reply(message=f"Saved {len(config.clusters)} cluster(s).", **clusters_json(config))

    @app.post("/api/clusters/token")
    async def clusters_token(request: Request):
        """Makes a join token (secrets.token_hex(32)), saves it in the Vault and shows it this once, for the
        password manager: it is never sent again, and only that it was made goes into the audit log."""
        require_login(request)
        form = await checked_form(request)
        config = store.load()
        cluster = next((c for c in config.clusters if c.name == str(form.get("cluster", ""))), None)
        spec = next((t for t in schema.cluster_tokens if t.name == str(form.get("token", ""))), None)
        if cluster is None or spec is None:
            return reply(422, error="Save the cluster first, then make its token.")
        vault_name = token_vault_name(spec, cluster.name)
        if config.secret_is_set(vault_name) and form.get("replace") not in ("on", "true"):
            return reply(422, error=("A token is saved already. Replacing it on a running cluster needs k3s' own "
                                     "token rotation first: tick the box to replace it."))
        token = clusters.generate_token()
        config.secrets[vault_name] = token
        store.save(config)
        audit.record("k8s.token_set", **who(request), token=vault_name, generated=True)
        response = reply(token=token, variable=vault_name,
                         message=f"Saved {spec.label.lower()} of {cluster.name} in the Vault. Copy it into your "
                                 "password manager now: it isn't shown again.")
        response.headers["Cache-Control"] = "no-store"
        return response

    # --- SSH key, host key -------------------------------------------------------------------------------

    def hostkey(k) -> dict[str, str]:
        return {"keytype": k.keytype, "fingerprint": k.fingerprint}

    def node_json(config: Config, name: str) -> dict[str, Any]:
        address = config.node_addresses.get(name, "")
        return {"name": name, "address": address, "default": name == config.default_node,
                "in_use": name in config.nodes_in_use(),
                "servers": sorted(s["name"] for s in config.servers if config.server_node(s) == name),
                "trusted": [hostkey(k) for k in (keys.trusted(address) if address else [])],
                "cpu": store.node_cpus().get(name)}

    @app.get("/api/ssh")
    async def ssh_data(request: Request):
        session = require_login(request)
        config = store.load()
        pub = keys.public_key()
        pending = session.pending_hostkeys
        return reply(public_key=pub or "", key_info=describe_public_key(pub) if pub else None,
                     nodes=[node_json(config, n) for n in config.node_names()],
                     pending={"node": session.pending_node, "keys": [hostkey(k) for k in pending]} if pending else None,
                     pve_node=config.default_node, node_user=store.node_user(config))

    NODE_ACTIONS = ("address", "scan", "trust", "forget", "test", "remove")

    @app.post("/api/ssh")
    async def ssh_post(request: Request):
        session = require_login(request)
        form = await checked_form(request)
        action = str(form.get("action", ""))
        config = store.load()
        node = str(form.get("node", ""))
        if action in NODE_ACTIONS and node not in config.node_names():
            return reply(422, area="key", error="That isn't one of the nodes. Reload the page.")
        address = config.node_addresses.get(node, "")
        try:
            if action == "generate":
                if keys.public_key() and form.get("replace") is None:
                    return reply(422, area="key", error="Tick the box to confirm replacing the current key.")
                keys.generate()
                store.save(config)  # puts the new public key into admin_extra_ssh_keys
                return reply(message=f"Created a new Ed25519 key. Add its public key to {store.node_user(config)}'s "
                                     "authorized_keys on each node.")
            if action == "upload":
                upload = form.get("key_file")
                data = await upload.read(MAX_PART) if upload is not None and hasattr(upload, "read") else b""
                if not data:
                    data = str(form.get("key_text", "")).encode()
                keys.upload(data, str(form.get("passphrase", "")))
                store.save(config)
                return reply(message="Saved the uploaded key.")
            if action == "address":
                posted = str(form.get("node_address", ""))
                # The address as the page showed it is kept as it was written (a template too); a new one is checked.
                new = address if address and posted.strip() == str(address).strip() else check_host(posted)
                if new != address or session.pending_node != node:
                    session.pending_hostkeys, session.pending_node = None, ""
                config.node_addresses[node] = new
                store.save(config)
                return reply(message=f"Saved node {node}'s SSH address {new}.", node=node)
            if action == "remove":
                if node in config.nodes_in_use():
                    return reply(422, area="address", node=node, error=f"Servers still use {node}.")
                config.node_addresses.pop(node, None)
                store.save(config)
                return reply(message=f"Removed node {node}'s SSH address.", node=node)
            if action in ("scan", "trust", "forget", "test") and not address:
                return reply(422, area="address", node=node, error=f"Save node {node}'s SSH address first.")
            if action == "scan":
                session.pending_hostkeys, session.pending_node = keys.scan(address), node
                return reply(node=node)
            if action == "trust":
                pending, session.pending_hostkeys = session.pending_hostkeys, None
                if (not pending or session.pending_node != node or pending[0].host != address
                        or form.get("confirm") is None):
                    return reply(422, area="hostkey", node=node,
                                 error="Scan again, compare the fingerprints and tick the box.")
                keys.trust(address, pending)
                return reply(message=f"Trusted {address}'s host keys (node {node}).", node=node)
            if action == "forget":
                keys.forget(address)
                return reply(message=f"Forgot {address}'s host keys (node {node}).", node=node)
            if action == "test":
                message = keys.test_login(address, store.node_user(config))
                try:
                    model, flags = keys.cpu(address, store.node_user(config))
                except KeyProblem:
                    model, flags = "", set()  # the login worked; the CPU is checked again when a VM is created
                if flags:
                    missing = sorted(set(x86_64_v3_flags) - flags)
                    store.save_node_cpu(node, model, missing)
                    message += f" Its CPU{f' ({model})' if model else ''} " + (
                        f"lacks {', '.join(missing)}: servers on {node} can't install "
                        f"{' or '.join(schema.os_names.get(i, i) for i in x86_64_v3_ids)}, which need x86-64-v3."
                        if missing else "is x86-64-v3: it runs every release in the OS catalog.")
                return reply(message=message, node=node)
        except KeyProblem as exc:
            area = {"generate": "key", "upload": "key", "address": "address"}.get(action, "hostkey")
            return reply(422, area=area, node=node, error=exc.message)
        raise Forbidden()

    @app.get("/ssh/id_ed25519.pub")
    async def public_key_file(request: Request):
        require_login(request, api=False)
        if not keys.public_key():
            return PlainTextResponse("No key yet.", status_code=404)
        return PlainTextResponse(keys.public_key() + "\n", headers={
            "Content-Disposition": 'attachment; filename="ubuntu-server-auto-setup.pub"'})

    # --- VMs: a read-only list of the cluster's VMs ---------------------------------------------------------

    def setting(config: Config, name: str) -> Any:
        """A saved value, or the role default the inventory leaves it at."""
        value = config.values.get(name)
        return schema.by_name[name].default if value in (None, "") else value

    def switch_setting(config: Config, name: str) -> Any:
        """A switch's saved value as it is (even "", which the playbooks read too), or the role default if unset."""
        return config.values[name] if name in config.values else schema.by_name[name].default

    def number_setting(config: Config, name: str) -> int:
        """A number setting for the web UI's own use: the role default if it was set by hand as something the web
        UI can't read as a number (a template)."""
        number = readable_int(setting(config, name))
        return int(schema.by_name[name].default) if number is None else number

    def api_host(config: Config) -> str:
        """Where the web UI's own Proxmox calls go. A host set by hand as a template (filled in only by the playbooks)
        stops them, so the token goes nowhere else: RemoteProblem."""
        host = config.values["pve_api_host"] if "pve_api_host" in config.values else setting(config, "pve_api_host")
        if templated(host) or not isinstance(host, str) or not host.strip():
            raise RemoteProblem("The API host (pve_api_host) is set by hand in the inventory as something the web UI "
                                "can't use as it is (empty, or a template): it doesn't call the API. Enter the host "
                                "on the Proxmox page.")
        return str(host)

    def api_port(config: Config) -> int:
        """The port of the web UI's own Proxmox calls. One set by hand as something the web UI can't read as a
        port (a template) stops them, rather than trying another port with the token: RemoteProblem."""
        # Only a port that isn't set at all is the default: one set to something unreadable (empty, null, text, a
        # template) stops the calls.
        port = readable_int(config.values["pve_api_port"] if "pve_api_port" in config.values
                            else setting(config, "pve_api_port"))
        if port is None or not 1 <= port <= 65535:
            raise RemoteProblem("The API port (pve_api_port) is set by hand in the inventory as something the web UI "
                                "can't read as a port (empty, text or a template): it doesn't call the API. Enter "
                                "the port on the Proxmox page.")
        return port

    def verify_certs(config: Config) -> bool:
        """Whether the web UI's own API calls check the certificate: always, unless pve_validate_certs is false
        itself, as the Proxmox page writes it (text set by hand, "false" too, keeps the check on)."""
        return config.values.get("pve_validate_certs") is not False

    def pve_api(config: Config) -> PveApi | None:
        """The API with the saved token, or None until the Proxmox page has the host and the token. Raises
        RemoteProblem if the host or the port is set by hand as something it can't use (a template)."""
        host = config.values.get("pve_api_host") or ""
        token_id = config.secrets.get("vault_pve_api_token_id", "")
        secret = config.secrets.get("vault_pve_api_token_secret", "")
        if not (host and token_id and secret):
            return None
        return PveApi(api_host(config), api_port(config), str(setting(config, "pve_api_user")), token_id,
                      secret, verify=tls_verify(verify_certs(config), settings.ca_bundle),
                      timeout=min(number_setting(config, "pve_api_timeout"), VM_API_TIMEOUT))

    def vm_notes(data: dict[str, Any], verified: bool) -> list[dict[str, str]]:
        """Why some data is missing, and what to do about it."""
        notes = []
        if data["forbidden"]:
            count = data["forbidden"]
            vms = f"{count} VM" if count == 1 else f"{count} VMs"
            major = data["version"].split(".", 1)[0]
            if major.isdigit() and int(major) < 9:
                message = (f"The token may not ask the guest agents of {vms} for their addresses. "
                           "On Proxmox VE 8 that needs VM.Monitor, which allows much more than reading: adding it "
                           "is optional (see docs/installing.md). Without it, addresses come from the inventory "
                           "or cloud-init.")
            else:
                message = (f"The token may not ask the guest agents of {vms} for their addresses: "
                           "add VM.GuestAgent.Audit to its role (see docs/installing.md). Until then, addresses "
                           "come from the inventory or cloud-init.")
            notes.append({"kind": "warning", "message": message})
        if not verified:
            notes.append({"kind": "warning", "message": "The API's TLS certificate isn't verified (turned off on the "
                                                        "Proxmox page)."})
        return notes

    def vm_servers(config: Config) -> dict[int, dict[str, str]]:
        """The servers by VM ID (one set by hand as something else, such as a template, isn't known here)."""
        return {vmid: {"name": str(s["name"]), "ansible_host": str(s.get("ansible_host") or "")}
                for s in config.servers if (vmid := readable_int(s.get("pve_vmid"))) is not None}

    def plan_servers(config: Config) -> list[dict[str, Any]]:
        """The servers as a VMs page plan matches VMs to them: by VM ID as Ansible reads it (vm_servers), so text
        tagged !unsafe such as '0145' is VM 101, as the listing shows it. One the web UI can't read as a number (a
        template) matches no VM."""
        return [{**s, "pve_vmid": readable_int(s.get("pve_vmid"))} for s in config.servers]

    def alias_of(vmid: int) -> str:
        return vm_alias(str(store.cluster().get("name") or ""), vmid)

    async def vm_listing(config: Config, api: PveApi) -> dict[str, Any]:
        """The cluster listing, with what selecting a VM needs: whether it can be, and its pinned host keys."""
        network = vms.subnet(config.values.get("net_gateway"), setting(config, "net_prefix"))
        exclude = tuple(span for _, _, span in clusters.reserved_addresses(config))
        # The calls block (and wait for the guest agents), so they run in a thread.
        data = await asyncio.to_thread(lister.list, api, vm_servers(config), network, exclude=exclude)
        pins = keys.pins()
        drain_default = is_on(config, clusters.DRAIN_VAR)
        by_name = {c.name: c for c in config.clusters}
        for row in data["vms"]:
            ok, why = vmplan.selectable(row)
            alias = alias_of(row["vmid"])
            member = clusters.membership(config, row["vmid"], row.get("tags") or [])
            if member is not None:
                member["drain"] = member["inventory"] and clusters.drain(config, by_name.get(member["cluster"]),
                                                                        drain_default, row["vmid"])
            row.update(selectable=ok, why_not=why, alias=alias, k8s=member,
                       pinned=[hostkey(k) for k in pins.get(alias, [])])
        return data

    def plan_settings(config: Config) -> vmplan.Settings:
        # The rules for every server as the stored inventory gives them to a VM outside it (all's vars): those the
        # run's own rules for a VM are added to, as the preview shows them. Set by hand as something the web UI
        # can't read as rules (a template), they are shown as written.
        common = common_rules_read(config.stored)
        if common is MISSING:
            rules: list[str] = []
        elif isinstance(common, list) and not templated(common):
            rules = [vmplan.rule_text(r) if isinstance(r, dict) else written_text(r) for r in common]
        else:
            rules = [f"{written_text(common)} (set by hand in the inventory)"]
        kind = ui_firewall(config.stored)
        hand = hand_firewall(config)
        return vmplan.Settings(
            admin_user=str(setting(config, "admin_user")), ssh_port=number_setting(config, "ssh_port"),
            github_user=str(config.values.get("github_user") or ""),
            # The form doesn't set these: the roles' defaults apply.
            ssh_keys_exclusive=bool(schema.roles.default_for("ssh_keys_exclusive", "common")),
            ui_key_authorized=store.ui_key_installed(config) and bool(keys.public_key()),
            apt_upgrade=str(schema.roles.default_for("apt_upgrade", "common")),
            ufw_default_incoming=str(schema.roles.default_for("ufw_default_incoming", "firewall")),
            ufw_rules=rules, known_hosts=str(settings.known_hosts),
            common_rules_var=f"webui_{kind}_allow" if kind else hand or "",
            common_rules=config.stored[hand] if hand == "firewall_allow" else MISSING)

    @app.get("/api/vms")
    async def vms_data(request: Request):
        require_login(request)
        config = store.load()
        try:
            api = pve_api(config)
        except RemoteProblem as exc:
            return reply(409, error=exc.message, setup="/proxmox")
        if api is None:
            return reply(409, error="Set up the Proxmox API first: the host and the token.", setup="/proxmox")
        try:
            data = await vm_listing(config, api)
        except RemoteProblem as exc:
            return reply(502, error=exc.message)
        return reply(**data, notes=vm_notes(data, api.verify is not False), cluster=store.cluster().get("name", ""),
                     fetched=int(time.time()),
                     run={"presets": [{"key": k, "label": label, "tags": list(tags) if tags is not None else None}
                                      for k, (label, tags) in vmplan.PRESETS.items()],
                          "updates": {name: list(values) for name, (_, values) in vmplan.UPDATE_OPTIONS.items()},
                          "default_preset": vmplan.DEFAULT_PRESET, "tags": list(vmplan.TAGS),
                          "max_hosts": vmplan.MAX_HOSTS, "user": str(setting(config, "admin_user")),
                          "ssh_port": number_setting(config, "ssh_port"), "busy": runner.current() is not None,
                          "key": bool(keys.public_key())})

    HOSTKEY_ACTIONS = ("scan", "trust", "forget", "test")

    @app.post("/api/vms/hostkey")
    async def vm_hostkey(request: Request):
        """Scans a VM's host keys, pins the ones the user compared (by cluster and VM ID), forgets them, or tests
        the login."""
        session = require_login(request)
        form = await checked_form(request)
        action, vmid_text = str(form.get("action", "")), str(form.get("vmid", ""))
        if action not in HOSTKEY_ACTIONS or not vms.VMID_PATTERN.match(vmid_text):
            raise Forbidden()
        vmid = int(vmid_text)
        alias = alias_of(vmid)
        try:
            if action == "forget":
                forgotten = [k.fingerprint for k in keys.trusted(alias)]
                keys.forget(alias)
                session.pending_vm_keys.pop(vmid, None)
                audit.record("hostkey.forget", **who(request), vmid=vmid, alias=alias, fingerprints=forgotten)
                return reply(message=f"Forgot VM {vmid}'s host keys.", vmid=vmid)
            if action == "trust":
                pending = session.pending_vm_keys.pop(vmid, None)
                if not pending or pending[0].host != alias or form.get("confirm") is None:
                    return reply(422, vmid=vmid, error="Scan again, compare the fingerprints and tick the box.")
                keys.trust(alias, pending)
                audit.record("hostkey.pin", **who(request), vmid=vmid, alias=alias,
                             fingerprints=[k.fingerprint for k in pending], **session.pending_vm_from.pop(vmid, {}))
                return reply(message=f"Pinned VM {vmid}'s host keys.", vmid=vmid,
                             pinned=[hostkey(k) for k in pending])
            address = check_host(str(form.get("address", "")))
            port = vmplan.parse_port(str(form.get("port", ""))) or 22
            if action == "scan":
                found = await asyncio.to_thread(keys.scan, address, port, alias)
                session.pending_vm_keys[vmid] = found
                session.pending_vm_from[vmid] = {"address": address, "port": port}
                return reply(vmid=vmid, scanned=[hostkey(k) for k in found], address=address, port=port)
            user = vmplan.check_user(str(form.get("user", "")),
                                     vmplan.Formats(ipv4="", users=schema.by_name["admin_user"].patterns,
                                                    source=str(schema.by_name["firewall_ssh_sources"].pattern)))
            message = await asyncio.to_thread(keys.test_login, address, user, port, alias)
            return reply(message=message, vmid=vmid)
        except (KeyProblem, Invalid) as exc:
            return reply(422, vmid=vmid, error=exc.message)

    def snapshot_problems(api: PveApi, vmids: list[int]) -> dict[int, str]:
        """Why each VM can't have the snapshot an updates run would take before its update ("" if it can): the
        token's privileges on it (VM.Snapshot) and Proxmox's own check of its disks. Blocks: run it in a thread."""
        nodes_of = {vm.vmid: vm.node for vm in lister.resources(api)}
        found = {}
        for vmid in vmids:
            node = nodes_of.get(vmid)
            if node is None:
                found[vmid] = "It isn't on the cluster any more."
                continue
            try:
                privileges = api.get(f"/access/permissions?path=/vms/{vmid}") or {}
                allowed = privileges.get(f"/vms/{vmid}") if isinstance(privileges, dict) else None
                if not isinstance(allowed, dict) or not allowed.get("VM.Snapshot"):
                    found[vmid] = "The API token's role lacks VM.Snapshot (docs/updates.md, \"Snapshots\")."
                    continue
                feature = api.get(f"/nodes/{quote(node, safe='')}/qemu/{vmid}/feature?feature=snapshot") or {}
                if not (isinstance(feature, dict) and str(feature.get("hasFeature")) in ("1", "True", "true")):
                    found[vmid] = "Proxmox says its disks don't support snapshots."
                    continue
            except RemoteProblem as exc:
                found[vmid] = f"Proxmox couldn't say: {exc.message}"
                continue
            found[vmid] = ""
        return found

    @app.post("/api/vms/snapshots")
    async def vm_snapshots(request: Request):
        """Whether the selected VMs can have a snapshot before their updates, and why not."""
        require_login(request)
        form = await checked_form(request)
        selected_text = [str(x) for x in form.getlist("vmid")]
        if not all(vms.VMID_PATTERN.match(x) for x in selected_text) or len(selected_text) > vmplan.MAX_HOSTS:
            raise Forbidden()
        try:
            api = pve_api(store.load())
        except RemoteProblem as exc:
            return reply(409, error=exc.message, setup="/proxmox")
        if api is None:
            return reply(409, error="Set up the Proxmox API first: the host and the token.", setup="/proxmox")
        try:
            found = await asyncio.to_thread(snapshot_problems, api, list(dict.fromkeys(int(x) for x in selected_text)))
        except RemoteProblem as exc:
            return reply(502, error=exc.message)
        return reply(vms=[{"vmid": vmid, "possible": not why, "reason": why} for vmid, why in found.items()])

    def stored_plan(session, plan_id: str) -> vmplan.Plan | None:
        now = time.time()
        for key in [k for k, (made, _) in session.vm_plans.items() if now - made > PLAN_TTL]:
            del session.vm_plans[key]
        found = session.vm_plans.get(plan_id)
        return found[1] if found else None

    @app.post("/api/vms/plan")
    async def vm_plan(request: Request):
        """Checks the selection and each VM's settings and returns the plan to review: the hosts, what the run
        would change, and a plan ID to run it with."""
        session = require_login(request)
        form = await checked_form(request)
        config = store.load()
        try:
            api = pve_api(config)
        except RemoteProblem as exc:
            return reply(409, error=exc.message, setup="/proxmox")
        if api is None:
            return reply(409, error="Set up the Proxmox API first: the host and the token.", setup="/proxmox")
        selected_text = [str(x) for x in form.getlist("vmid")]
        if not all(vms.VMID_PATTERN.match(x) for x in selected_text):
            raise Forbidden()
        selected = list(dict.fromkeys(int(x) for x in selected_text))
        values = {k: str(val) for k, val in form.items() if isinstance(val, str) and k.startswith("vm-")}
        preset = str(form.get("preset", ""))
        updates = preset == vmplan.UPDATES
        try:
            if updates:
                tags, options = [], vmplan.update_options(
                    {k: str(val) for k, val in form.items() if isinstance(val, str) and k.startswith("updates-")})
            else:
                tags, options = vmplan.preset_tags(preset, [str(t) for t in form.getlist("tags")]), {}
        except vmplan.PlanProblem as exc:
            return reply(422, errors=exc.errors)
        if len(selected) > vmplan.MAX_HOSTS:
            return reply(422, errors={"selection": f"Select at most {vmplan.MAX_HOSTS} VMs for one run."})
        if not keys.public_key():
            return reply(422, errors={"selection": "Create or upload the web UI's SSH key first (SSH key page): "
                                                   "the runs log in with it."})
        try:
            data = await vm_listing(config, api)
        except RemoteProblem as exc:
            return reply(502, error=exc.message)
        rows = {row["vmid"]: row for row in data["vms"]}
        static = vm_servers(config)
        # A server this project installed was trusted when it was installed: its pin starts from that key.
        for vmid in selected:
            row = rows.get(vmid)
            if vmid in static and row is not None:
                address = static[vmid]["ansible_host"] or str(row.get("ip") or "")
                adopted = keys.adopt(alias_of(vmid), address) if address else []
                if adopted:
                    audit.record("hostkey.adopt", **who(request), vmid=vmid, alias=alias_of(vmid), address=address,
                                 fingerprints=[k.fingerprint for k in adopted])
        pins = {alias: [k.fingerprint for k in found] for alias, found in keys.pins().items()}
        formats = plan_formats()
        try:
            plan = vmplan.build(rows, selected, values, servers=plan_servers(config), pins=pins,
                                aliases={vmid: alias_of(vmid) for vmid in selected}, formats=formats,
                                settings=plan_settings(config), tags=tags, preset=preset,
                                playbook=vmplan.UPDATES if updates else "baseline", options=options)
        except vmplan.PlanProblem as exc:
            return reply(422, errors=exc.errors)
        if updates:
            plan.warnings.extend(clusters.drain_warnings(
                config, [(t.vmid, t.name) for t in plan.targets],
                {vmid: list(rows[vmid].get("tags") or []) for vmid in selected if vmid in rows},
                is_on(config, clusters.DRAIN_VAR)))
        if options.get("updates_snapshot") == "true":
            try:
                problems = await asyncio.to_thread(snapshot_problems, api, selected)
            except RemoteProblem as exc:
                return reply(502, error=exc.message)
            refused = "; ".join(f"VM {vmid}: {why}" for vmid, why in problems.items() if why)
            if refused:
                return reply(422, errors={"updates-snapshot": f"No snapshot is possible for {refused}"})
        plan_id = secrets.token_urlsafe(16)
        stored_plan(session, "")  # drops expired plans
        session.vm_plans[plan_id] = (time.time(), plan)
        return reply(plan_id=plan_id, plan=vmplan.plan_json(plan), expires=int(time.time()) + PLAN_TTL)

    def plan_formats() -> vmplan.Formats:
        return vmplan.Formats(ipv4=str(next(c for c in schema.server_columns if c.name == "ansible_host").pattern),
                              users=schema.by_name["admin_user"].patterns,
                              source=str(schema.by_name["firewall_ssh_sources"].pattern))

    @app.post("/api/vms/run")
    async def vm_run(request: Request):
        """Runs a reviewed plan in check mode (--check --diff): nothing on the VMs changes."""
        session = require_login(request)
        form = await checked_form(request)
        plan = stored_plan(session, str(form.get("plan_id", "")))
        if plan is None:
            return reply(422, error="That plan has expired (plans last 10 minutes). Review it again.")
        if form.get("mode") != "check":
            return reply(422, error="A plan runs in check mode first; its run's page then offers the real run.")
        kind = "updates" if plan.playbook == vmplan.UPDATES else "vms"
        try:
            started = runner.start(VM_RUNS[kind], True, kind == "vms", plan.limit, store.host_names(),
                                   secret_values(), kind=kind, inventory=plan.inventory, tags=plan.tags,
                                   targets=plan.summary(), plan=plan.digest, extra_vars=plan.options or None)
        except RunError as exc:
            return reply(422, error=exc.message)
        for target in plan.targets:
            if target.override:
                audit.record("vm.override", **who(request), run=started.id, vmid=target.vmid, name=target.name,
                             reason="its OS isn't a release of the OS catalog, or the guest didn't report it; "
                                    "run anyway")
        if plan.options.get("updates_ignore_window") == "true":
            audit.record("updates.window_ignored", **who(request), run=started.id,
                         vms=[t.vmid for t in plan.targets])
        audit.record("run.check", **who(request), run=started.id, plan=plan.digest, playbook=VM_RUNS[kind],
                     tags=plan.tags, options=plan.options, targets=plan.summary())
        return reply(redirect=f"/runs/{started.id}", run=run_json(started))

    def apply_problem(check: Run | None) -> str:
        """Why a check run's plan can't be run for real now, or "" if it can."""
        if check is None or check.kind not in VM_RUNS or not check.check or check.applied_from:
            return "Only a check run started from the VMs page can be run for real."
        if check.status != "succeeded":
            return "The check run didn't succeed: fix what failed and run the check again."
        if time.time() - (check.finished or 0) > CHECK_TTL:
            return "The check run is more than 30 minutes old: run the check again."
        if any(r.applied_from == check.id for r in runner.history()):
            return "This check run's plan has been run already: run the check again first."
        if check.settings != runner.settings_digest():
            return "Settings were saved since the check run: run the check again."
        try:
            inventory = runner.path(check.id, ".inventory.yml").read_text()
        except OSError:
            return "The check run's inventory is gone: run the check again."
        pins = {t.get("alias", alias_of(int(t["vmid"]))): [k.fingerprint for k in
                                                           keys.trusted(t.get("alias") or alias_of(int(t["vmid"])))]
                for t in check.targets}
        if vmplan.digest(check.tags, inventory, pins, VM_RUNS[check.kind], check.options) != check.plan:
            return "A VM's pinned host keys changed since the check run: run the check again."
        return ""

    def apply_json(run: Run) -> dict[str, Any] | None:
        """For a VMs page or Kubernetes check run: whether its plan can be run for real, and until when."""
        if run.kind not in (*VM_RUNS, K8S_KIND) or not run.check:
            return None
        problem = k8s_apply_problem(run) if run.kind == K8S_KIND else apply_problem(run)
        return {"possible": not problem, "problem": problem,
                "until": int((run.finished or 0) + CHECK_TTL) if run.finished else None}

    @app.post("/api/vms/apply")
    async def vm_apply(request: Request):
        """Runs a passing check run's plan for real: the same playbook, hosts, inventory, tags, options and pinned
        keys, within 30 minutes of the check, once, after the user confirmed it."""
        require_login(request)
        form = await checked_form(request)
        check = runner.get(str(form.get("run_id", "")))
        problem = apply_problem(check)
        if not problem and form.get("confirm") is None:
            problem = "Tick the box to confirm the real run."
        if problem:
            audit.record("run.refused", **who(request), check=check.id if check else None, reason=problem)
            return reply(422, error=problem)
        inventory = runner.path(check.id, ".inventory.yml").read_text()
        installed = None
        if check.kind == "vms" and vmplan.installs_keys(check.tags):
            # The keys it installs, for each VM's record; if they can't be downloaded the run goes ahead as before,
            # and nothing is recorded for it. Settings saved during the download fail the check below; a new UI
            # key only means the keys downloaded aren't recorded.
            bound = await key_binding()
            found = await asyncio.to_thread(key_set, store.load(), False)
            now = await key_binding()  # before the checks below: nothing is awaited between them and the start
            problem = apply_problem(check)
            if problem:
                audit.record("run.refused", **who(request), check=check.id, reason=problem)
                return reply(422, error=problem)
            if not found.error and now == bound:
                installed = {"fingerprints": found.fingerprints, "github_user": found.github_user, "url": found.url}
        try:
            started = start_run(installed, VM_RUNS[check.kind], False, check.kind == "vms", check.limit,
                                store.host_names(), secret_values(), kind=check.kind, inventory=inventory,
                                tags=check.tags, targets=check.targets, plan=check.plan, applied_from=check.id,
                                extra_vars=check.options or None)
        except RunError as exc:
            audit.record("run.refused", **who(request), check=check.id, reason=exc.message)
            return reply(422, error=exc.message)
        audit.record("run.apply", **who(request), run=started.id, check=check.id, plan=check.plan,
                     playbook=VM_RUNS[check.kind], tags=check.tags, options=check.options, targets=check.targets,
                     confirmed=True)
        return reply(redirect=f"/runs/{started.id}", run=run_json(started))

    # --- Kubernetes runs: playbooks/kubernetes.yml for one cluster, a check first -------------------------------

    def k8s_version(cluster: clusters.Cluster) -> Any:
        """A cluster's k3s version as the Defaults page shows it: the field's, or one set by hand that the field
        can't show (a template), kept as written; "" if not set."""
        f = next(f for f in schema.cluster_fields if f.name == "k8s_version")
        return clusters.stored_value(cluster, f) or ""

    def k8s_plan(config: Config, cluster: clusters.Cluster, action: str) -> tuple[dict[str, Any], str]:
        """What a Kubernetes run is for (the cluster, its version and members), and its hash: a real run repeats a
        check run of the same plan, with the settings unchanged since."""
        target = {"cluster": cluster.name, "action": action, "version": str(k8s_version(cluster)),
                  "members": clusters.member_names(config, cluster)}
        text = json.dumps({**target, "settings": runner.settings_digest()}, sort_keys=True)
        return target, hashlib.sha256(text.encode()).hexdigest()

    def k8s_apply_problem(check: Run | None) -> str:
        """Why a Kubernetes check run can't be run for real now, or "" if it can."""
        if check is None or check.kind != K8S_KIND or not check.check or check.applied_from or not check.targets:
            return "Only a Kubernetes check run started from the Run page can be run for real."
        if check.status != "succeeded":
            return "The check run didn't succeed: fix what failed and run the check again."
        if time.time() - (check.finished or 0) > CHECK_TTL:
            return "The check run is more than 30 minutes old: run the check again."
        if any(r.applied_from == check.id for r in runner.history()):
            return "This check run has been run for real already: run the check again first."
        if check.settings != runner.settings_digest():
            return "Settings were saved since the check run: run the check again."
        config = store.load()
        target = check.targets[0]
        cluster = next((c for c in config.clusters if c.name == target.get("cluster")), None)
        if cluster is None or k8s_plan(config, cluster, str(target.get("action")))[1] != check.plan:
            return "The cluster changed since the check run: run the check again."
        return ""

    def k8s_runs(config: Config) -> list[dict[str, Any]]:
        """The Run page's Kubernetes part: each cluster, what it needs before a run, and the actions."""
        found = []
        for cluster in config.clusters:
            needs = []
            if not k8s_version(cluster):
                needs.append("a k3s version (Defaults page)")
            for t in schema.cluster_tokens:
                if not config.secret_is_set(token_vault_name(t, cluster.name)):
                    needs.append(f"its {t.label.lower()} (Defaults page)")
            members = clusters.members(config, cluster.name)
            if not any(s["k8s_role"] == "server" for s in members) and not cluster.other_members.get("servers"):
                needs.append("at least one server (Servers page)")
            found.append({"cluster": cluster.name, "version": str(k8s_version(cluster)),
                          "members": clusters.member_names(config, cluster), "needs": needs})
        return found

    @app.post("/api/kubernetes/run")
    async def k8s_run(request: Request):
        """Runs playbooks/kubernetes.yml for one cluster in check mode (--check --diff), with the install or the
        upgrade tag: nothing on the members changes; its run's page then offers the real run."""
        require_login(request)
        form = await checked_form(request)
        config = store.load()
        action = str(form.get("action", ""))
        cluster = next((c for c in config.clusters if c.name == str(form.get("cluster", ""))), None)
        if action not in K8S_ACTIONS or cluster is None:
            return reply(422, error="Choose a cluster of the Defaults page and install or upgrade.")
        entry = next(e for e in k8s_runs(config) if e["cluster"] == cluster.name)
        if entry["needs"]:
            return reply(422, error=f"Cluster {cluster.name} needs " + ", ".join(entry["needs"]) + " first.")
        target, digest = k8s_plan(config, cluster, action)
        try:
            started = runner.start(K8S_KIND, True, True, f"k8s_{cluster.name}", store.host_names(), secret_values(),
                                   kind=K8S_KIND, tags=[action], targets=[target], plan=digest)
        except RunError as exc:
            return reply(422, error=exc.message)
        audit.record("run.check", **who(request), run=started.id, plan=digest, playbook=K8S_KIND, tags=[action],
                     targets=[target])
        return reply(redirect=f"/runs/{started.id}", run=run_json(started))

    @app.post("/api/kubernetes/apply")
    async def k8s_apply(request: Request):
        """Runs a passing Kubernetes check run for real: the same cluster, tag and settings, within 30 minutes of
        the check, once, after the user confirmed it; an upgrade's confirmation is the version typed again."""
        require_login(request)
        form = await checked_form(request)
        check = runner.get(str(form.get("run_id", "")))
        problem = k8s_apply_problem(check)
        target = check.targets[0] if check and check.targets else {}
        if not problem and form.get("confirm") is None:
            problem = "Tick the box to confirm the real run."
        if not problem and target.get("action") == "upgrade" and \
                str(form.get("confirm_version", "")).strip() != target.get("version"):
            problem = f"Type the version the cluster is upgraded to, {target.get('version')}, to confirm the upgrade."
        if problem:
            audit.record("run.refused", **who(request), check=check.id if check else None, reason=problem)
            return reply(422, error=problem)
        try:
            started = runner.start(K8S_KIND, False, True, check.limit, store.host_names(), secret_values(),
                                   kind=K8S_KIND, tags=check.tags, targets=check.targets, plan=check.plan,
                                   applied_from=check.id)
        except RunError as exc:
            audit.record("run.refused", **who(request), check=check.id, reason=exc.message)
            return reply(422, error=exc.message)
        audit.record("run.apply", **who(request), run=started.id, check=check.id, plan=check.plan, playbook=K8S_KIND,
                     tags=check.tags, targets=check.targets, confirmed=True)
        return reply(redirect=f"/runs/{started.id}", run=run_json(started))

    @app.get("/audit.jsonl")
    async def audit_download(request: Request):
        """The audit log, oldest entry first (the rotated files, then the current one)."""
        require_login(request, api=False)
        return Response(audit.read(), media_type="application/x-ndjson", headers={
            "Content-Disposition": 'attachment; filename="usas-audit.jsonl"'})

    # --- Runs ---------------------------------------------------------------------------------------------

    def secret_values() -> list[str]:
        return list(store.read_secrets().values())

    def start_run(installed: dict[str, Any] | None, *args: Any, **kwargs: Any) -> Run:
        """runner.start, noting the keys the run installs (installed; None notes nothing) just before its playbook
        starts, for run_ended. If it doesn't start, nothing stays noted."""
        noted: list[str] = []

        def note(run: Run) -> None:
            noted.append(run.id)
            pending_keys[run.id] = installed or {}

        try:
            return runner.start(*args, **kwargs, starting=note if installed is not None else None)
        except BaseException:
            for run_id in noted:
                pending_keys.pop(run_id, None)
            raise

    async def key_binding() -> tuple[str, str, str]:
        """What the keys a run installs depend on besides the downloads: the saved inventory, the UI's key, and
        everything else that decides which servers set their own key settings (group_vars/, host_vars/). The
        folders' fingerprint is worked out in a thread; the saved inventory and the UI's key are read after it,
        so a Save made meanwhile still shows, and nothing is awaited between them and the caller's check."""
        folders = await asyncio.to_thread(own_keys_check.fingerprint)
        return runner.settings_digest(), keys.public_key() or "", folders

    def run_keys(config: Config, reuse: bool) -> dict[str, Any]:
        """What a key-writing run would install (key_set), with the warnings that need a tick in "These are my keys"
        before a real run: the GitHub account has no keys, the keys differ from those the servers got at their
        last run from the web UI, some servers never had keys from it, or some set their own key settings. blocked:
        they couldn't be downloaded, or there are none at all and no server sets its own (no_keys). If it couldn't
        be checked which servers set their own (own_unchecked), a real run needs the tick, and isn't blocked for
        having no keys here: some may have their own. If the inventory's settings for every server differ from the
        Defaults page's (all_settings: the variables, never their values), every server has its own."""
        found = key_set(config, reuse)
        data = found.json()
        checked, all_settings = own_key_settings([str(s["name"]) for s in config.servers], fresh=not reuse)
        own = checked or []
        # No keys here: the playbook stops at its check that there are keys, for every server unless some set
        # their own (they may have keys; the others would stop at that check).
        # Keys set by hand as a template count: the playbooks install what it gives, which can't be known here.
        none_here = not found.error and not found.keys and not found.templated
        if found.error or (none_here and checked == [] and not all_settings):
            # The playbook would stop: at the same download, or at its check that there are keys to install.
            data.update(warnings={"no_github_keys": False, "changed": None, "unknown": None, "own_settings": None,
                                  "own_unchecked": False, "all_settings": None, "none_for_others": False,
                                  "templated": None},
                        confirm=False, blocked=True, no_keys=none_here)
            return data
        current = set(found.fingerprints)
        known = server_keys()
        changed, unknown, added, removed = [], [], set(), set()
        for server in config.servers:
            name = str(server["name"])
            if name in own or none_here or all_settings or found.templated:
                continue  # with keys set as a template, which keys a server had can't be compared
            record = known.get(name)
            if record is None:
                unknown.append(name)
                continue
            had = {str(f) for f in record["fingerprints"]}
            if had != current:
                changed.append(name)
                added |= current - had
                removed |= had - current
        warnings = {
            "no_github_keys": bool(found.github_user) and found.downloaded == 0 and not none_here,
            "changed": {"servers": changed, "added": sorted(added), "removed": sorted(removed)} if changed else None,
            "unknown": unknown or None,
            "own_settings": own or None,
            "own_unchecked": checked is None,  # ansible-inventory couldn't tell which servers set their own
            "all_settings": all_settings or None,  # every server's key settings differ from the Defaults page's
            # the servers without their own settings would get no keys (with all_settings, every server has its own)
            "none_for_others": none_here and not all_settings,
            "templated": found.templated or None,  # keys set by hand as a template: shown as written
        }
        # The tick covers the keys and which servers they apply to: a change to either since the page showed them
        # refuses the run (keys_refused) and shows the new warnings.
        applies = json.dumps([data["digest"], own, all_settings, checked is None])
        data.update(warnings=warnings, confirm=any(warnings.values()), blocked=False, no_keys=False,
                    digest=hashlib.sha256(applies.encode()).hexdigest()[:32])
        return data

    def keys_refused(data: dict[str, Any], form) -> str:
        """Why a real key-writing run can't start with these keys, or "" if it can."""
        if data["no_keys"]:
            return ("There are no SSH keys to install, and the run would stop at its check that there are: enter a "
                    "GitHub user or extra keys on the Defaults page, or authorize the web UI's own key there.")
        if data["blocked"]:
            return (f"The SSH keys couldn't be downloaded: {data['error']} The run would stop at the same download: "
                    "try again in a moment.")
        if not data["confirm"]:
            return ""
        if form.get("keys_confirm") is None:
            return "Check the SSH keys this run installs, and tick “These are my keys” to start it."
        if str(form.get("keys_digest", "")) != data["digest"]:
            return ("The SSH keys, or the servers they apply to, changed since the page showed them: check them and "
                    "tick “These are my keys” again.")
        return ""

    @app.get("/api/run")
    async def run_data(request: Request):
        require_login(request)
        config = store.load()
        # Try again asks for a fresh download (?keys=fresh); a plain load may show one of a moment ago.
        found = await asyncio.to_thread(run_keys, config, request.query_params.get("keys") != "fresh")
        return reply(playbooks=[{"key": k, "playbook": p, "description": d, "extra": list(x),
                                 "writes_keys": k in KEY_RUNS}
                                for k, (p, d, x) in PLAYBOOKS.items() if k not in GATED],
                     keys=found,
                     kubernetes={"clusters": k8s_runs(config),
                                 "actions": [{"key": k, "label": label} for k, label in K8S_ACTIONS.items()]},
                     names=sorted(store.host_names()), steps=readiness(config),
                     current_run=run_json(runner.current()),
                     iso_plan=nodes.iso_plan(plan, config, str(setting(config, "pve_iso_storage")), store.cluster(),
                                             schema.os_images, lambda s: server_os(config, s)))

    @app.post("/api/run")
    async def run(request: Request):
        require_login(request)
        form = await checked_form(request)
        action = str(form.get("playbook", ""))
        try:
            if action not in PLAYBOOKS:
                raise RunError("Choose what to run.")
            if action in GATED:
                raise RunError("A Kubernetes run starts from the Kubernetes clusters part of this page, as a check.")
            if runner.current() is not None:
                raise RunError("Another run is still going. Wait for it to finish or stop it.")
            parse_limit(str(form.get("limit", "")), store.host_names())  # its errors before the keys'
            if not settings.inventory_file.exists():
                raise RunError("Save the settings first: there is no inventory yet.")
        except RunError as exc:
            return reply(422, error=exc.message)
        check = form.get("check") is not None
        installed, confirmed = None, False
        if action in KEY_RUNS and not check:
            # Downloaded again, as the playbook will: the keys checked are the keys the run installs. Settings saved
            # meanwhile (another GitHub user, keys URL, extra keys, the UI's key) refuse it: the run would install
            # other keys than those checked. Nothing is awaited between this check and the start.
            bound = await key_binding()
            found = await asyncio.to_thread(run_keys, store.load(), False)
            if await key_binding() != bound:
                return reply(409, error="The settings changed while the SSH keys were downloaded: check the keys "
                                        "this run installs now, then start it again.",
                             keys=await asyncio.to_thread(run_keys, store.load(), True))
            problem = keys_refused(found, form)
            if problem:
                return reply(409, error=problem, keys=found)
            confirmed = found["confirm"]
            if action in RECORDED_KEY_RUNS:
                installed = {"fingerprints": sorted({k["fingerprint"] for k in found["keys"]}),
                             "github_user": found["github_user"], "url": found["url"],
                             "skip": found["warnings"]["own_settings"] or [],
                             "unchecked": found["warnings"]["own_unchecked"],
                             "all_settings": bool(found["warnings"]["all_settings"])}
        try:
            started = start_run(installed, action, check, form.get("diff") is not None, str(form.get("limit", "")),
                                store.host_names(), secret_values())
        except RunError as exc:
            return reply(422, error=exc.message)
        if confirmed:
            audit.record("keys.confirmed", **who(request), run=started.id, playbook=action)
        return reply(redirect=f"/runs/{started.id}", run=run_json(started))

    @app.get("/api/runs")
    async def runs_data(request: Request):
        require_login(request)
        return reply(runs=[run_json(r) for r in runner.history()])

    @app.get("/api/runs/{run_id}")
    async def run_detail(request: Request, run_id: str):
        require_login(request)
        run = runner.get(run_id)
        if run is None:
            return reply(404, error="There is no such run.", redirect="/runs")
        path = runner.log_path(run.id)
        log = path.read_bytes() if path.exists() else b""
        return reply(run=run_json(run), log=log.decode("utf-8", "replace"), offset=len(log),
                     hosts=runner.hosts(run.id, secret_values()), apply=apply_json(run))

    @app.get("/api/runs/{run_id}/hosts")
    async def run_hosts(request: Request, run_id: str):
        """The per-host results so far (the run's page asks again while the run goes)."""
        require_login(request)
        run = runner.get(run_id)
        if run is None:
            return reply(404, error="There is no such run.")
        return reply(hosts=runner.hosts(run.id, secret_values()), done=run.done)

    def get_run(run_id: str):
        run = runner.get(run_id)
        if run is None:
            raise Redirect("/runs")
        return run

    @app.get("/runs/{run_id}/log")
    async def run_log(request: Request, run_id: str):
        require_login(request, api=False)
        run = get_run(run_id)
        return FileResponse(runner.log_path(run.id), media_type="text/plain; charset=utf-8",
                            filename=f"run-{run.id}.log")

    @app.get("/runs/{run_id}/stream")
    async def run_stream(request: Request, run_id: str, offset: int = 0):
        require_login(request, api=False)
        run = get_run(run_id)
        last = request.headers.get("last-event-id")
        start = int(last) if last and last.isdigit() else max(0, offset)
        path = runner.log_path(run.id)

        async def events():
            position = start
            buffer = b""
            while True:
                with path.open("rb") as fh:
                    fh.seek(position)
                    chunk = fh.read(64 * 1024)
                if chunk:
                    buffer += chunk
                    position += len(chunk)
                    *lines, buffer = buffer.split(b"\n")
                    for line in lines:
                        yield f"data: {line.decode('utf-8', 'replace').replace(chr(13), '')}\n\n"
                    yield f"id: {position - len(buffer)}\n\n"
                    continue
                current = runner.get(run.id)
                if current is None or current.done:
                    if buffer:
                        yield f"data: {buffer.decode('utf-8', 'replace').replace(chr(13), '')}\n\n"
                    yield f"event: end\ndata: {current.status if current else 'gone'}\n\n"
                    return
                if await request.is_disconnected():
                    return
                await asyncio.sleep(0.5)

        return StreamingResponse(events(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})

    @app.post("/api/runs/{run_id}/stop")
    async def run_stop(request: Request, run_id: str):
        require_login(request)
        await checked_form(request)
        if runner.stop(run_id):
            return reply(kind="warning", message="Stopping the run (like Ctrl-C). A provisioning run stopped now "
                                                 "can leave the seed ISO on the node; see "
                                                 "docs/installing.md#troubleshooting.")
        return reply(message="The run isn't running any more.")

    # --- Updates: the page, the settings and the schedules -------------------------------------------------

    def updates_hosts() -> dict[str, Any]:
        try:
            data = json.loads(updates_state.read_text())
        except (OSError, ValueError):
            return {}
        hosts = data.get("hosts") if isinstance(data, dict) else None
        return hosts if isinstance(hosts, dict) else {}

    def schedule_json(s: scheduler.Schedule, now: float) -> dict[str, Any]:
        window = scheduler.last_window(s, now)
        return {"id": s.id, "name": s.name, "kind": s.kind, "kind_label": scheduler.KINDS.get(s.kind, s.kind),
                "days": s.days, "start": s.start, "minutes": s.minutes, "timezone": s.timezone,
                "targets": [{k: t.get(k) for k in ("vmid", "name", "address")} for t in s.targets],
                "options": s.options, "created": s.created, "made_from": s.made_from,
                "next": scheduler.next_start(s, now), "open": bool(window and window[0] <= now < window[1]),
                "last_window": s.last_window, "last_outcome": s.last_outcome, "last_time": s.last_time or None,
                "last_run": s.last_run}

    def schedule_plan(s: scheduler.Schedule) -> vmplan.Plan:
        """A schedule's plan, made again from the cluster's listing and the keys pinned now: a VM whose key isn't
        pinned any more, or that is gone, refuses the whole run. Blocks (the scheduler's thread)."""
        config = store.load()
        try:
            api = pve_api(config)
        except RemoteProblem as exc:
            raise vmplan.PlanProblem({"selection": exc.message}) from None
        if api is None:
            raise vmplan.PlanProblem({"selection": "The Proxmox API isn't set up."})
        network = vms.subnet(config.values.get("net_gateway"), setting(config, "net_prefix"))
        rows = {row["vmid"]: row for row in lister.list(api, vm_servers(config), network)["vms"]}
        selected = [int(t["vmid"]) for t in s.targets]
        form = {}
        for t in s.targets:
            if not t.get("static"):
                prefix = f"vm-{int(t['vmid'])}-"
                form.update({prefix + "address": str(t.get("address") or ""), prefix + "user": str(t.get("user") or ""),
                             prefix + "port": "" if t.get("port") is None else str(t["port"])})
        pins = {alias: [k.fingerprint for k in found] for alias, found in keys.pins().items()}
        return vmplan.build(rows, selected, form, servers=plan_servers(config), pins=pins,
                            aliases={vmid: alias_of(vmid) for vmid in selected}, formats=plan_formats(),
                            settings=plan_settings(config), tags=[], preset=vmplan.UPDATES, playbook=vmplan.UPDATES,
                            options={**s.options, "updates_ignore_window": "false"})

    def fire_schedule(s: scheduler.Schedule) -> tuple[str, str]:
        """Starts a schedule's check run (an apply schedule's update follows it in continue_schedule)."""
        try:
            plan = schedule_plan(s)
            started = runner.start("updates", True, False, plan.limit, store.host_names(), secret_values(),
                                   kind="updates", inventory=plan.inventory, targets=plan.summary(), plan=plan.digest,
                                   extra_vars=plan.options, schedule=s.id)
        except (vmplan.PlanProblem, RemoteProblem, RunError) as exc:
            return "", f"Refused: {exc.message}"
        except Exception:  # noqa: BLE001 (the scheduler's thread goes on with the other schedules)
            log.exception("Schedule %s couldn't start", s.id)
            return "", "Refused: the web UI couldn't make the plan (see its log)."
        if s.kind == "apply":
            pending_applies[started.id] = s.id
            return started.id, f"Check run {started.id} started; the update follows if it passes."
        return started.id, f"Check run {started.id} started."

    def continue_schedule(check: Run, schedule_id: str) -> None:
        """After an apply schedule's check: installs with the same plan if the check passed, found nothing
        surprising, and the window is still open; otherwise says why not."""
        s = next((x for x in schedules.load() if x.id == schedule_id), None)
        if s is None:
            return
        problems = ([f"the check run {check.status}"] if check.status != "succeeded"
                    else scheduler.surprises((runner.hosts(check.id) or {}).get("updates")))
        window = scheduler.last_window(s, time.time())
        if not (window and time.time() < window[1]):
            problems.append("its window closed")
        started = None
        if not problems:
            try:
                inventory = runner.path(check.id, ".inventory.yml").read_text()
                started = runner.start("updates", False, False, check.limit, store.host_names(), secret_values(),
                                       kind="updates", inventory=inventory, targets=check.targets, plan=check.plan,
                                       applied_from=check.id, extra_vars=check.options, schedule=s.id)
            except (OSError, RunError) as exc:
                problems.append(getattr(exc, "message", str(exc)))
        if started is None:
            outcome = f"Not installed: {'; '.join(problems)}."
            audit.record("schedule.aborted", schedule=s.id, name=s.name, check=check.id, reasons=problems)
            schedules.update(s.id, last_outcome=outcome)
            return
        audit.record("schedule.apply", schedule=s.id, name=s.name, check=check.id, run=started.id,
                     targets=check.targets, options=check.options)
        schedules.update(s.id, last_outcome=f"The check passed: updating in run {started.id}.", last_run=started.id)

    sched = scheduler.Scheduler(schedules, fire_schedule, lambda: runner.current() is not None, audit.record)
    app.state.scheduler = sched
    if background and settings.scheduler:
        sched.start()

    @app.get("/api/updates")
    async def updates_data(request: Request):
        require_login(request)
        config = store.load()
        now = time.time()
        return reply(hosts=updates_hosts(), schedules=[schedule_json(s, now) for s in schedules.load()],
                     scheduler=settings.scheduler, days=list(scheduler.DAYS), kinds=scheduler.KINDS,
                     minutes=[scheduler.MIN_MINUTES, scheduler.MAX_MINUTES],
                     timezone=str(setting(config, "timezone")), timezones=timezones,
                     **section_json("updates", config))

    @app.post("/api/updates")
    async def updates_settings(request: Request):
        require_login(request)
        form = await checked_form(request)
        config = store.load()
        problems = apply_section("updates", form, config)
        if problems:
            return reply(422, errors=problems.errors)
        store.save(config)
        return reply(message="Saved the updates settings.")

    def schedule_source_problem(check: Run | None) -> str:
        """Why a run can't become a schedule, or "" if it can: a passing VMs page updates check from the last
        30 minutes, with no setting saved since."""
        if check is None or check.kind != "updates" or not check.check or check.applied_from:
            return "Only an updates check run started from the VMs page can become a schedule."
        if check.status != "succeeded":
            return "The check run didn't succeed: fix what failed and run the check again."
        if time.time() - (check.finished or 0) > CHECK_TTL:
            return "The check run is more than 30 minutes old: run the check again."
        if check.settings != runner.settings_digest():
            return "Settings were saved since the check run: run the check again."
        return ""

    @app.post("/api/updates/schedules")
    async def updates_schedules(request: Request):
        """Makes a schedule from a passing updates check run (after the password again), or deletes one."""
        session = require_login(request)
        form = await checked_form(request)
        action = str(form.get("action", ""))
        if action == "delete":
            gone = schedules.remove(str(form.get("id", "")))
            if gone is None:
                return reply(404, error="There is no such schedule.")
            audit.record("schedule.deleted", **who(request), schedule=gone.id, name=gone.name)
            log.info("Updates schedule %s deleted from %s", gone.name, client(request))
            return reply(message=f"Deleted the schedule {gone.name}.")
        if action != "create":
            raise Forbidden()
        check = runner.get(str(form.get("run_id", "")))
        problem = schedule_source_problem(check)
        if problem:
            return reply(422, error=problem)
        try:
            values = scheduler.parse({k: str(v) for k, v in form.items() if isinstance(v, str)}, set(timezones))
        except scheduler.ScheduleProblem as exc:
            return reply(422, errors=exc.errors)
        # A schedule runs without anyone there: making one needs the password, as a status token does.
        wait = auth.wait_seconds(client(request))
        if wait:
            return reply(429, error=f"Too many failed attempts. Try again in {wait} seconds.")
        if not auth.verify_password(str(form.get("schedule_current", ""))):
            auth.record_failure(client(request))
            return reply(422, errors={"schedule_current": "The current password is wrong."})
        options = {k: v for k, v in check.options.items() if k != "updates_ignore_window"}
        try:
            made = schedules.add(values, check.targets, options, session_fingerprint(session.sid), check.id,
                                 time.time())
        except scheduler.ScheduleProblem as exc:
            return reply(422, errors=exc.errors)
        audit.record("schedule.created", **who(request), schedule=made.id, name=made.name, kind=made.kind,
                     days=made.days, start=made.start, minutes=made.minutes, timezone=made.timezone,
                     check=check.id, targets=made.targets, options=made.options)
        log.info("Updates schedule %s (%s) created from %s", made.name, made.kind, client(request))
        return reply(message=f"Saved the schedule {made.name}.", redirect="/updates")

    return app
