"""The Proxmox connection test against stand-in HTTP responses, and the SSH keys download against a stand-in
keys server."""

import datetime
import io
import ipaddress
import socket
import ssl
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
import requests
from certifi import where as certifi_where
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from usas_web import remote
from usas_web.remote import KeyFetcher, RemoteProblem, authorized_keys, key_lines, keys_url
from usas_web.remote import download_keys as DOWNLOAD  # the real one: conftest stands in for it
from usas_web.remote import test_proxmox as check_proxmox

from .test_vms import RELEASES

KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"
OTHER = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA0qgVgtR4QH+3yCHmqV+jYlcGGDXNLnKEg5ggnd8WCn"
THIRD = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEXvN4hTFWhqcLvuKq0xEuTCHUoOfNUzvN0MXnXT1uSb"
UI = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIP5w0Lr6ZTVnLk2k4ZM3mfyaR8i5Qq2yGqjg7hD8Jr6c"
GITHUB = "https://github.com/{{ github_user }}.keys"


class Response:
    def __init__(self, status=200, data=None, body=b""):
        self.status_code = status
        self._data = data
        self.raw = io.BytesIO(body)
        self.raw.read = lambda n, decode_content=True, _r=self.raw.read: _r(n)

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(response=self)


def fake_get(responses, calls=None):
    def get(url, **kw):
        if calls is not None:
            calls.append((url, kw))
        result = responses[url.rsplit("/", 1)[-1]]
        if isinstance(result, Exception):
            raise result
        return result
    return get


def run(monkeypatch, responses, validate=True, ca=None, calls=None):
    monkeypatch.setattr(remote.requests, "get", fake_get(responses, calls))
    return check_proxmox("pve", 8006, "ansible@pve", "automation", "s3cret", validate, ca)


def test_proxmox_ok(monkeypatch, tmp_path):
    calls = []
    ca = tmp_path / "ca.pem"
    ca.write_text("x")
    result = run(monkeypatch, {"version": Response(data={"data": {"version": "9.1.1"}}),
                               "nodes": Response(data={"data": [{"node": "pve-2"}, {"node": "pve-1"}]})},
                 ca=ca, calls=calls)
    assert result.version == "9.1.1" and result.nodes == ["pve-1", "pve-2"]
    url, kw = calls[0]
    assert url == "https://pve:8006/api2/json/version"
    assert kw["headers"]["Authorization"] == "PVEAPIToken=ansible@pve!automation=s3cret"
    assert kw["verify"] == str(ca)
    run(monkeypatch, {"version": Response(data={"data": {}}), "nodes": Response(data={"data": []})},
        validate=False, calls=calls)
    assert calls[-1][1]["verify"] is False


@pytest.mark.parametrize("responses,message", [
    ({"version": Response(401)}, "refused the token"),
    ({"version": Response(500)}, "HTTP 500"),
    ({"version": requests.exceptions.SSLError()}, "couldn't be verified"),
    ({"version": requests.exceptions.ConnectionError()}, "Couldn't connect"),
    ({"version": requests.exceptions.Timeout()}, "didn't answer"),
    ({"version": Response(data={"data": {}}), "nodes": Response(data={"nope": 1})}, "doesn't look like"),
    ({"version": Response(data=None), "nodes": Response(data={"data": []})}, "doesn't look like"),
])
def test_proxmox_problems(monkeypatch, responses, message):
    with pytest.raises(RemoteProblem, match=message):
        run(monkeypatch, responses)


def test_keys_url():
    assert keys_url("https://github.com/{{ github_user }}.keys", "octocat") == "https://github.com/octocat.keys"


def test_key_lines_filter_like_the_role():
    body = (f"{KEY}\n\n  {KEY} with comment  \r\nnot-a-key AAAA\n# ssh-rsa commented\n"
            "sk-ssh-ed25519@openssh.com AAAA x\n")
    assert key_lines(body) == [KEY, f"{KEY} with comment", "sk-ssh-ed25519@openssh.com AAAA x"]


# --- The keys download, against a stand-in keys server (HTTP and HTTPS on 127.0.0.1) ---------------------------


class KeysHandler(BaseHTTPRequestHandler):
    """/<name>.keys answers with keys, /hop/<n> redirects n times (over HTTPS), /to-http redirects to plain HTTP,
    /relative redirects to /octocat.keys, /status/<code> answers with code, /slow waits, /big is too large, and
    /drip-body and /drip-headers send one byte at a time (the body, or a header line)."""

    tls_port = 0
    plain_port = 0
    seen: list[str] = []

    def log_message(self, *args):  # quiet
        pass

    def answer(self, code, body=b"", location=""):
        self.send_response(code)
        if location:
            self.send_header("Location", location)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def drip(self, data):
        try:
            for i in range(len(data)):
                self.wfile.write(data[i:i + 1])
                time.sleep(0.02)  # each byte well within any read timeout
        except OSError:  # the client shut the connection
            pass

    def do_GET(self):  # noqa: N802 (http.server naming)
        KeysHandler.seen.append(self.path)
        path = self.path
        if path == "/octocat.keys":
            self.answer(200, f"{KEY} laptop\nnot a key\n{OTHER} desk\n".encode())
        elif path == "/empty.keys":
            self.answer(200)
        elif path.startswith("/hop/"):
            left = int(path.rsplit("/", 1)[1])
            target = "/octocat.keys" if left <= 1 else f"/hop/{left - 1}"
            self.answer(302, location=f"https://127.0.0.1:{self.tls_port}{target}")
        elif path == "/to-http":
            self.answer(301, location=f"http://127.0.0.1:{self.plain_port}/octocat.keys")
        elif path == "/relative":
            self.answer(307, location="/octocat.keys")
        elif path.startswith("/status/"):
            self.answer(int(path.rsplit("/", 1)[1]), b"no")
        elif path == "/slow":
            time.sleep(1.5)
            self.answer(200, KEY.encode())
        elif path == "/big":
            self.answer(200, b"x" * (remote.MAX_KEYS_BYTES + 10))
        elif path == "/drip-body":
            self.send_response(200)
            self.send_header("Content-Length", "2000")
            self.end_headers()
            self.drip(b"s" * 2000)
        elif path == "/drip-headers":
            self.wfile.write(b"HTTP/1.1 200 OK\r\nX-Slow: ")
            self.drip(b"s" * 2000)
        else:
            self.answer(404)


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):  # a client that gave up (the timeout test)
        pass


def _certificate(directory):
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(key, hashes.SHA256()))
    cert_path, key_path = directory / "cert.pem", directory / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                           serialization.NoEncryption()))
    return cert_path, key_path


@pytest.fixture(scope="module")
def stand_in(tmp_path_factory):
    """The stand-in keys server: its plain and TLS base URLs, and the CA file that trusts its certificate."""
    cert, key = _certificate(tmp_path_factory.mktemp("keys-tls"))
    plain = QuietServer(("127.0.0.1", 0), KeysHandler)
    tls = QuietServer(("127.0.0.1", 0), KeysHandler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.load_cert_chain(cert, key)
    tls.socket = context.wrap_socket(tls.socket, server_side=True)
    KeysHandler.plain_port, KeysHandler.tls_port = plain.server_address[1], tls.server_address[1]
    for server in (plain, tls):
        threading.Thread(target=server.serve_forever, daemon=True).start()
    yield {"http": f"http://127.0.0.1:{plain.server_address[1]}", "https": f"https://127.0.0.1:{tls.server_address[1]}",
           "ca": str(cert)}
    for server in (plain, tls):
        server.shutdown()
        server.server_close()


@pytest.fixture
def keys_site(stand_in, monkeypatch):
    """The real download (conftest stands in for it everywhere else), trusting the stand-in's certificate."""
    monkeypatch.setattr(remote, "download_keys", DOWNLOAD)
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", stand_in["ca"])
    KeysHandler.seen = []
    return stand_in


def test_download_over_http_and_https(keys_site):
    # A mirror on your own network may answer over plain http.
    for base in (keys_site["http"], keys_site["https"]):
        assert key_lines(DOWNLOAD(f"{base}/octocat.keys")) == [f"{KEY} laptop", f"{OTHER} desk"]


def test_download_follows_https_redirects_up_to_three(keys_site):
    assert key_lines(DOWNLOAD(f"{keys_site['https']}/hop/3"))[0] == f"{KEY} laptop"
    assert KeysHandler.seen == ["/hop/3", "/hop/2", "/hop/1", "/octocat.keys"]
    assert key_lines(DOWNLOAD(f"{keys_site['https']}/relative"))[0] == f"{KEY} laptop"
    KeysHandler.seen = []
    with pytest.raises(RemoteProblem, match="redirects more than 3 times"):
        DOWNLOAD(f"{keys_site['https']}/hop/4")
    assert KeysHandler.seen == ["/hop/4", "/hop/3", "/hop/2", "/hop/1"]  # the fourth redirect isn't followed


def test_download_doesnt_follow_a_redirect_to_http(keys_site):
    KeysHandler.seen = []
    with pytest.raises(RemoteProblem, match="isn't https://"):
        DOWNLOAD(f"{keys_site['https']}/to-http")
    assert KeysHandler.seen == ["/to-http"]


@pytest.mark.parametrize("path,message", [
    ("/status/403", "refused the download \\(HTTP 403\\).*too many requests"),
    ("/status/429", "too many requests” \\(HTTP 429\\)"),
    ("/status/404", "has no keys file there \\(HTTP 404\\)"),
    ("/status/500", "answered with HTTP 500"),
    ("/big", "too large"),
])
def test_download_problems(keys_site, path, message):
    with pytest.raises(RemoteProblem, match=message):
        DOWNLOAD(f"{keys_site['http']}{path}")


def test_download_timeout_and_no_connection(keys_site, monkeypatch):
    monkeypatch.setattr(remote, "KEYS_TIMEOUT", 0.3)
    with pytest.raises(RemoteProblem, match="didn't answer within 0.3 seconds"):
        DOWNLOAD(f"{keys_site['http']}/slow")
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    with pytest.raises(RemoteProblem, match="Couldn't connect to 127.0.0.1"):
        DOWNLOAD(f"http://127.0.0.1:{port}/octocat.keys")


@pytest.mark.parametrize("scheme", ["http", "https"])
@pytest.mark.parametrize("path", ["/drip-body", "/drip-headers"])
def test_a_server_that_drips_is_cut_off_at_the_deadline(keys_site, monkeypatch, scheme, path):
    # Each byte comes well within a read timeout, so only a deadline for the whole download stops it, and what
    # came before it is never taken for the keys file.
    monkeypatch.setattr(remote, "KEYS_TIMEOUT", 0.5)
    started = time.monotonic()
    with pytest.raises(RemoteProblem, match="didn't (answer|send the keys) within 0.5 seconds"):
        DOWNLOAD(f"{keys_site[scheme]}{path}")
    assert time.monotonic() - started < 0.5 + 0.4


def test_download_checks_the_certificate(keys_site, monkeypatch):
    monkeypatch.delenv("REQUESTS_CA_BUNDLE")
    monkeypatch.setenv("REQUESTS_CA_BUNDLE", certifi_where())
    with pytest.raises(RemoteProblem, match="TLS certificate of 127.0.0.1 couldn't be verified"):
        DOWNLOAD(f"{keys_site['https']}/octocat.keys")


@pytest.mark.parametrize("url,shown", [
    ("https://github.com/octocat.keys", "https://github.com/octocat.keys"),
    ("https://user:pass@keys.example.lan:8443/a/b.keys?token=x#y", "https://keys.example.lan:8443/a/b.keys"),
    ("http://[2001:db8::1]/k.keys?x", "http://[2001:db8::1]/k.keys"),
    ("not a url", ""),
])
def test_the_keys_url_is_shown_without_credentials(url, shown):
    assert remote.shown_url(url) == shown


def test_download_needs_http():
    with pytest.raises(RemoteProblem, match="https://"):
        DOWNLOAD("file:///etc/passwd")


def test_github_404_names_the_user(monkeypatch):
    class Gone:
        status_code = 404
        headers: dict = {}

        def close(self):
            pass

    monkeypatch.setattr(remote.requests.Session, "get", lambda self, url, **kw: Gone())
    with pytest.raises(RemoteProblem, match="No such GitHub user"):
        DOWNLOAD("https://github.com/nobody-at-all.keys")


# --- The keys a run would install, and when a download is reused --------------------------------------------


def test_reuse_only_a_good_download_for_a_minute(monkeypatch):
    calls, answers = [], ["first", "second", RemoteProblem("down"), "fourth"]

    def download(url):
        calls.append(url)
        answer = answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setattr(remote, "download_keys", download)
    clock = Clock()
    fetcher = KeyFetcher(clock)
    assert fetcher.body("https://k/a.keys", reuse=True) == "first"
    clock.now += 59
    assert fetcher.body("https://k/a.keys", reuse=True) == "first" and len(calls) == 1  # shown again: reused
    assert fetcher.body("https://k/a.keys", reuse=False) == "second" and len(calls) == 2  # Preview, a run: never
    with pytest.raises(RemoteProblem):
        fetcher.body("https://k/a.keys", reuse=False)
    # A failed download replaces the good one before it, and is shown again for 10 seconds (a reload doesn't ask a
    # server that refuses again), but never to start a run or to try again.
    with pytest.raises(RemoteProblem, match="down"):
        fetcher.body("https://k/a.keys", reuse=True)
    assert len(calls) == 3
    clock.now += 11
    assert fetcher.body("https://k/a.keys", reuse=True) == "fourth" and len(calls) == 4
    clock.now += 61
    answers.append("fifth")
    assert fetcher.body("https://k/a.keys", reuse=True) == "fifth"  # older than a minute: downloaded again
    answers.extend([RemoteProblem("down again"), "seventh"])
    with pytest.raises(RemoteProblem):
        fetcher.body("https://k/a.keys", reuse=False)
    assert fetcher.body("https://k/a.keys", reuse=False) == "seventh"  # Try again, a run: downloaded again


def keyset(monkeypatch, body, user="octocat", template=GITHUB, extra=(), ui=""):
    urls = []
    monkeypatch.setattr(remote, "download_keys", lambda url: urls.append(url) or body)
    return authorized_keys(KeyFetcher(), user, template, list(extra), ui), urls


def test_authorized_keys_like_the_playbook(monkeypatch):
    found, urls = keyset(monkeypatch, f"{KEY} on-github\n{OTHER}\n", extra=[f"{KEY} laptop", THIRD],
                         ui=f"{UI} ubuntu-server-auto-setup-webui")
    assert urls == ["https://github.com/octocat.keys"]
    # Each key once by type and key material; the later entry wins, so the extra key's comment is kept, in the
    # place the first one had.
    assert [(k["comment"], k["source"]) for k in found.keys] == [
        ("laptop", "extra"), ("", "github"), ("ubuntu-server-auto-setup-webui", "ui"), ("", "extra")]
    assert found.downloaded == 2 and found.sources == ["github", "ui", "extra"] and not found.error
    assert found.fingerprints == sorted(k["fingerprint"] for k in found.keys)
    data = found.json()
    assert data["digest"] == found.digest and len(data["digest"]) == 32 and data["url"] == urls[0]


def test_authorized_keys_without_a_github_user_downloads_nothing(monkeypatch):
    found, urls = keyset(monkeypatch, KEY, user="", extra=[OTHER])
    assert urls == [] and found.url == "" and found.downloaded is None
    assert [k["source"] for k in found.keys] == ["extra"]


def test_authorized_keys_extra_keys_when_github_has_none(monkeypatch):
    found, _ = keyset(monkeypatch, "", extra=[OTHER])
    assert found.downloaded == 0 and [k["source"] for k in found.keys] == ["extra"]


def test_authorized_keys_another_keys_url(monkeypatch):
    found, urls = keyset(monkeypatch, KEY, template="http://mirror.example.lan/keys/{{ github_user }}")
    assert urls == ["http://mirror.example.lan/keys/octocat"] and found.sources == ["url"]


def test_authorized_keys_that_cant_be_downloaded(monkeypatch):
    def down(url):
        raise RemoteProblem("github.com answered with HTTP 500.")

    monkeypatch.setattr(remote, "download_keys", down)
    found = authorized_keys(KeyFetcher(), "octocat", GITHUB, [OTHER])
    assert found.keys == [] and found.error == "github.com answered with HTTP 500." and found.downloaded is None


def test_proxmox_node_status_and_cluster_name(monkeypatch):
    nodes = Response(data={"data": [{"node": "pve-2", "status": "offline"}, {"node": "pve-1", "status": "online"}]})
    cluster = Response(data={"data": [{"type": "cluster", "name": "homelab"}, {"type": "node", "name": "pve-1"}]})
    result = run(monkeypatch, {"version": Response(data={"data": {"version": "9.1.1"}}), "nodes": nodes,
                               "status": cluster})
    assert result.nodes == ["pve-1", "pve-2"]
    assert result.status == {"pve-1": "online", "pve-2": "offline"}
    assert result.cluster == "homelab"


@pytest.mark.parametrize("status", [Response(status=403), Response(data={"data": [{"type": "node"}]}),
                                    Response(data=None), requests.exceptions.Timeout()])
def test_proxmox_cluster_name_is_optional(monkeypatch, status):
    # A single node has no cluster entry, and a token without Sys.Audit can't read /cluster/status at all.
    result = run(monkeypatch, {"version": Response(data={"data": {"version": "9.1.1"}}),
                               "nodes": Response(data={"data": [{"node": "pve"}]}), "status": status})
    assert result.nodes == ["pve"] and result.status == {"pve": "unknown"} and result.cluster == ""


def test_proxmox_iso_storages(monkeypatch):
    storages = Response(data={"data": [
        {"storage": "local", "type": "dir", "content": "iso,vztmpl,backup"},
        {"storage": "synology-nfs", "type": "nfs", "content": "images,iso,import", "shared": 1},
        {"storage": "local-import", "type": "dir", "content": "import"},  # Import content without ISO images
        {"storage": "local-lvm", "type": "lvmthin", "content": "images,rootdir"},
        {"storage": "isolated", "type": "dir", "content": "backup"},  # "iso" only as a whole entry counts
    ]})
    result = run(monkeypatch, {"version": Response(data={"data": {"version": "9.1.1"}}),
                               "nodes": Response(data={"data": [{"node": "pve"}]}), "storage": storages})
    assert result.iso_storages == {"local": "dir", "synology-nfs": "nfs, shared"}
    assert result.import_storages == ["synology-nfs"]


def test_proxmox_iso_storages_are_optional(monkeypatch):
    # Without Datastore.Audit the token can't list storages; the field stays free text.
    result = run(monkeypatch, {"version": Response(data={"data": {"version": "9.1.1"}}),
                               "nodes": Response(data={"data": [{"node": "pve"}]}), "storage": Response(status=403)})
    assert result.iso_storages == {} and result.import_storages is None


# --- The VMs page: the API client and the lister ---------------------------------------------------------

API = remote.PveApi("pve", 8006, "ansible@pve", "automation", "s3cret", verify="/ca.pem", timeout=7)


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def pve(routes, calls=None, lock=None):
    """A fake requests.get for the Proxmox API: routes maps a path (after /api2/json) to data, a Response,
    an exception, or a function of the call's keyword arguments."""
    def get(url, **kw):
        path = url.split("/api2/json", 1)[1]
        if calls is not None:
            calls.append((path, kw))
        result = routes.get(path, Response(500, {"data": None, "message": f"no route {path}"}))
        if callable(result) and not isinstance(result, Response):
            result = result(**kw)
        if isinstance(result, Exception):
            raise result
        return result if isinstance(result, Response) else Response(data={"data": result})
    return get


def test_pve_api_get(monkeypatch):
    calls = []
    monkeypatch.setattr(remote.requests, "get", pve({"/version": {"version": "9.1.1"}}, calls))
    assert API.get("/version") == {"version": "9.1.1"}
    path, kw = calls[0]
    assert kw["headers"]["Authorization"] == "PVEAPIToken=ansible@pve!automation=s3cret"
    assert kw["verify"] == "/ca.pem" and kw["timeout"] == 7
    API.get("/version", timeout=5)
    assert calls[-1][1]["timeout"] == 5
    assert "s3cret" not in repr(API) and "s3cret" not in API.identity


@pytest.mark.parametrize("result,message,status", [
    (Response(401), "refused the token", 401),
    (Response(403, {"data": None, "message": "Permission check failed\n"}), "Permission check failed", 403),
    (Response(500), "HTTP 500", 500),
    (Response(500, {"data": None, "message": "QEMU guest agent is not running\n"}), "agent is not running", 500),
    (requests.exceptions.SSLError(), "couldn't be verified", 0),
    (requests.exceptions.ConnectTimeout(), "didn't answer within 7 seconds", 0),
    (requests.exceptions.ConnectionError(), "Couldn't connect to pve:8006", 0),
    (Response(data={"nope": 1}), "doesn't look like", 0),
])
def test_pve_api_problems(monkeypatch, result, message, status):
    monkeypatch.setattr(remote.requests, "get", pve({"/x": result}))
    with pytest.raises(remote.PveError, match=message) as caught:
        API.get("/x")
    assert caught.value.status == status


def iface(name, *addresses):
    return {"name": name, "ip-addresses": [{"ip-address": a, "ip-address-type": "ipv4"} for a in addresses]}


def agent(result):
    return {"result": result}


NOT_RUNNING = Response(500, {"data": None, "message": "QEMU guest agent is not running\n"})


def cluster(**extra):
    resources = [
        {"vmid": 101, "name": "web", "node": "n1", "type": "qemu", "status": "running", "maxcpu": 2},
        {"vmid": 102, "name": "db", "node": "n1", "type": "qemu", "status": "running"},
        {"vmid": 103, "name": "old", "node": "n1", "type": "qemu", "status": "stopped"},
        {"vmid": 104, "name": "tpl", "node": "n1", "type": "qemu", "status": "stopped", "template": 1},
        {"vmid": 200, "name": "ct", "node": "n1", "type": "lxc", "status": "running"},
        {"vmid": 105, "name": "plain", "node": "n1", "type": "qemu", "status": "running", "tags": "ubuntu;ansible"},
    ]
    routes = {
        "/version": {"version": "9.1.1"},
        "/cluster/resources?type=vm": resources,
        "/nodes/n1/qemu/101/config": {"agent": "1", "ostype": "l26",
                                      "description": "Installed by ubuntu-server-auto-setup (Ubuntu 26.04.1)"},
        "/nodes/n1/qemu/101/agent/network-get-interfaces": agent([iface("lo", "127.0.0.1"),
                                                                   iface("eth1", "192.168.5.1"),
                                                                   iface("eth0", "10.0.0.11")]),
        "/nodes/n1/qemu/101/agent/get-osinfo": agent({"id": "ubuntu", "version-id": "26.04",
                                                      "pretty-name": "Ubuntu 26.04 LTS"}),
        "/nodes/n1/qemu/101/agent/get-host-name": agent({"host-name": "web"}),
        "/nodes/n1/qemu/102/config": {"agent": "1"},
        "/nodes/n1/qemu/102/agent/network-get-interfaces": NOT_RUNNING,
        "/nodes/n1/qemu/103/config": {"agent": "1", "ipconfig0": "ip=10.0.0.13/24"},
        "/nodes/n1/qemu/105/config": {"ostype": "l26", "ipconfig0": "ip=10.0.0.15/24"},
    }
    routes.update(extra)
    return routes


def by_id(data):
    return {row["vmid"]: row for row in data["vms"]}


def test_lister_lists_and_classifies(monkeypatch):
    calls = []
    monkeypatch.setattr(remote.requests, "get", pve(cluster(), calls))
    data = remote.VmLister(releases=RELEASES).list(API, {103: {"name": "old-01", "ansible_host": "10.0.0.33"}},
                                  remote.v.subnet("10.0.0.1", 24))
    assert data["version"] == "9.1.1" and data["complete"] and data["forbidden"] == 0
    rows = by_id(data)
    assert list(rows) == [101, 102, 103, 104, 105, 200]
    web = rows[101]
    assert (web["agent"], web["ip"], web["ip_source"], web["addresses"]) == \
        ("ok", "10.0.0.11", "agent", ["10.0.0.11", "192.168.5.1"])
    assert (web["os"], web["hostname"], web["support"], web["ours"], web["name_ok"]) == \
        ("Ubuntu 26.04 LTS", "web", "supported", True, True)
    assert (rows[102]["agent"], rows[102]["ip"], rows[102]["support"]) == ("not-running", "", "unknown")
    # A stopped VM: no agent calls; the inventory's address wins over cloud-init's.
    assert (rows[103]["agent"], rows[103]["ip"], rows[103]["ip_source"], rows[103]["inventory_name"]) == \
        ("stopped", "10.0.0.33", "inventory", "old-01")
    assert (rows[104]["agent"], rows[104]["support"]) == ("none", "unsupported")
    assert (rows[105]["agent"], rows[105]["ip"], rows[105]["ip_source"], rows[105]["ours"]) == \
        ("off", "10.0.0.15", "ipconfig0", True)
    assert (rows[200]["agent"], rows[200]["support"]) == ("none", "unsupported")
    paths = [p for p, _ in calls]
    assert not any("/104/" in p or "/200/" in p or "/103/agent" in p or "/105/agent" in p for p in paths)
    assert all(kw["timeout"] == remote.VmLister.AGENT_TIMEOUT for p, kw in calls if "/agent/" in p)


def test_lister_caches(monkeypatch):
    calls = []
    monkeypatch.setattr(remote.requests, "get", pve(cluster(), calls))
    clock = Clock()
    lister = remote.VmLister(clock, releases=RELEASES)
    lister.list(API, {})
    first = len(calls)
    lister.list(API, {})
    assert len(calls) == first  # everything is cached

    def count(fragment):
        return sum(1 for p, _ in calls[first:] if fragment in p)

    clock.now += 11  # the cluster's resources, not the configs or the agents
    lister.list(API, {})
    assert count("/cluster/resources") == 1 and count("/config") == 0 and count("/agent/") == 0
    clock.now += 50  # 61 s: the addresses again; the agent that wasn't running is still remembered
    lister.list(API, {})
    assert count("network-get-interfaces") == 1 and count("/102/agent") == 0 and count("get-osinfo") == 0
    clock.now += 60  # 121 s: the agent that wasn't running is asked again
    lister.list(API, {})
    assert count("/102/agent") == 1
    clock.now += 600  # the configs and OS info
    lister.list(API, {})
    assert count("/101/config") == 1 and count("get-osinfo") == 1 and count("/version") == 1
    # Another token or host: the caches start over.
    before = len(calls)
    lister.list(remote.PveApi("pve", 8006, "ansible@pve", "other", "s3cret2"), {})
    assert any(p == "/cluster/resources?type=vm" for p, _ in calls[before:])


def test_lister_states(monkeypatch):
    forbidden = Response(403, {"data": None, "message": "Permission check failed (/vms/101, VM.GuestAgent.Audit)"})
    routes = cluster(**{"/nodes/n1/qemu/101/agent/network-get-interfaces": forbidden,
                        "/nodes/n1/qemu/102/agent/network-get-interfaces": requests.exceptions.ReadTimeout(),
                        "/nodes/n1/qemu/105/config": Response(500)})
    monkeypatch.setattr(remote.requests, "get", pve(routes))
    data = remote.VmLister(releases=RELEASES).list(API, {})
    rows = by_id(data)
    assert (rows[101]["agent"], rows[102]["agent"], rows[105]["agent"]) == ("forbidden", "timeout", "unknown")
    assert data["forbidden"] == 1


def test_lister_keeps_the_last_config_when_it_cant_be_read(monkeypatch):
    clock = Clock()
    lister = remote.VmLister(clock, releases=RELEASES)
    monkeypatch.setattr(remote.requests, "get", pve(cluster()))
    lister.list(API, {})
    monkeypatch.setattr(remote.requests, "get", pve(cluster(**{"/nodes/n1/qemu/105/config": Response(500)})))
    clock.now += 301
    assert by_id(lister.list(API, {}))[105]["ip"] == "10.0.0.15"


def test_lister_without_the_cluster(monkeypatch):
    monkeypatch.setattr(remote.requests, "get", pve(cluster(**{"/cluster/resources?type=vm": Response(401),
                                                               "/version": Response(401)})))
    with pytest.raises(remote.PveError, match="refused the token"):
        remote.VmLister(releases=RELEASES).list(API, {})


def test_lister_waits_only_so_long_and_fills_in_later(monkeypatch):
    release = threading.Event()
    running, most = [0], [0]
    lock = threading.Lock()

    def slow(**kw):
        with lock:
            running[0] += 1
            most[0] = max(most[0], running[0])
        release.wait(5)
        with lock:
            running[0] -= 1
        return Response(data={"data": {"result": [iface("eth0", "10.0.0.50")]}})

    resources = [{"vmid": 300 + i, "name": f"vm{i}", "node": "n1", "type": "qemu", "status": "running"}
                 for i in range(8)]
    routes = {"/version": {"version": "8.4.1"}, "/cluster/resources?type=vm": resources}
    for i in range(8):
        routes[f"/nodes/n1/qemu/{300 + i}/config"] = {"agent": "1"}
        routes[f"/nodes/n1/qemu/{300 + i}/agent/network-get-interfaces"] = slow
        routes[f"/nodes/n1/qemu/{300 + i}/agent/get-osinfo"] = {"result": {"id": "ubuntu", "version-id": "24.04"}}
        routes[f"/nodes/n1/qemu/{300 + i}/agent/get-host-name"] = {"result": {"host-name": f"vm{i}"}}
    monkeypatch.setattr(remote.requests, "get", pve(routes))
    lister = remote.VmLister(releases=RELEASES)
    data = lister.list(API, {}, budget=0.3)
    assert not data["complete"] and {r["agent"] for r in data["vms"]} == {"pending"}
    data = lister.list(API, {}, budget=0.1)  # a second listing doesn't ask again for what is on its way
    assert most[0] == remote.VmLister.WORKERS  # never more than 4 at once
    release.set()
    deadline = time.time() + 5
    while time.time() < deadline and not data["complete"]:
        data = lister.list(API, {}, budget=1)
    assert data["complete"] and {r["ip"] for r in data["vms"]} == {"10.0.0.50"}
    assert {r["support"] for r in data["vms"]} == {"supported"}
