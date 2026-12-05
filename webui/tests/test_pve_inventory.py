"""The usas_pve inventory plugin reads the certificate setting as the playbooks' modules do, and only sends the
API token to a host name or an address.

The inventory is loaded the way Ansible loads it (so templates and the Vault are filled in) and the plugin's calls
to Proxmox are recorded instead of made: for the API host, where each request would leave (urlopen).
"""

import io
import json
import urllib.request

import pytest
from ansible.errors import AnsibleParserError
from ansible.inventory.manager import InventoryManager
from ansible.module_utils.common.validation import check_type_bool
from ansible.parsing import vault
from ansible.parsing.dataloader import DataLoader
from ansible.plugins.loader import init_plugin_loader, inventory_loader

from .conftest import REPO

ABSENT = object()
SECRETS = [("default", vault.VaultSecret(b"test-vault-password"))]
ON = [True, "true", "TRUE", "yes", "Yes", "on", "ON", "1", "y", "Y", "t", "T", " true ", "\ton\n", 1, 1.0]
OFF = [False, "false", "False", "no", "NO", "off", "Off", "0", "n", "N", "f", "F", " false ", " n\n", 0, 0.0]
REFUSED = ["nope", "enabled", "2", "0.0", "tru e", " ", 2, -1, 0.5, ["false"], [], {"value": False}]
WORDS = "true, yes, on, 1, y or t"
OTHER_WORDS = "false, no, off, 0, n or f"
LABEL = "a" * 63
LONGEST = ".".join([LABEL, LABEL, LABEL, "a" * 61])  # 253 characters
HOSTS = ["pve", "pve.example.com", "pve.example.lan", "PVE-1.Example.COM", "pve.123.example", "10.example.com",
         "0x10.example.com", "0x", "0x.example.com",
         f"{LABEL}.example.com", LONGEST, "127.0.0.1", "192.0.2.10", "[fd00::1]", "[2001:DB8::10]",
         "[::ffff:192.0.2.10]"]
REFUSED_HOSTS = [
    "pve.example.com/x", "pve/x", "user@host", "user@pve.example.com", "host:8006", "pve.example.com:8006",
    "https://pve.example.com", "pve.example.com?x", "pve.example.com#x", "pve%2eexample.com", "pve\\x",
    "pve example", " pve", "pve ", "pve.example.com\n", " ", "pve..example.com", ".pve", "pve.", "pve.example.com.",
    "-pve", "pve-", "pve-.example.com", "pve.-example.com", "pve_1.example.com", "pvé.example.com",
    f"a{LABEL}.example.com", f"{LONGEST}a", "10.0.0.300", "10.0.0", "010.0.0.1", "pve.123", "123",
    "0x7f.0x1", "0x7f000001", "0X7F000001", "0x7f.0.0.0x1",
    "fd00::1", "[fe80::1%eth0]", "[fe80::1%x/y@z]", "[999:999]", "[]", "[pve]", "[192.0.2.10]", "[fd00::1",
    "fd00::1]", "[fd00::1]:8006", "[fd00::1]/x", "[fd00::1]@pve",
]
HOST_FORMS = ("pve.example.com", "IPv4", 'quoted in YAML ("[fd00::1]")')


@pytest.fixture(scope="module", autouse=True)
def _ansible():
    init_plugin_loader()
    inventory_loader.add_directory(str(REPO / "plugins" / "inventory"))


@pytest.fixture(autouse=True)
def _vault(monkeypatch):
    # What ansible-inventory sets up from --vault-password-file, for this test only.
    monkeypatch.setattr(vault.VaultSecretsContext, "_current", vault.VaultSecretsContext(SECRETS))
    monkeypatch.delenv("USAS_PVE_TOKEN_SECRET", raising=False)


def encrypted(text):
    return vault.VaultLib(SECRETS).encrypt(text).decode()


def inline_vault(name, text):
    return f"{name}: !vault |\n" + "".join(f"  {line}\n" for line in encrypted(text).splitlines())


def read(tmp_path, main=ABSENT, cluster=ABSENT, group_vars=None, cluster_vault=None, secrets=SECRETS):
    """Runs the plugin on an inventory with pve_validate_certs: main and a cluster file with validate_certs: cluster.

    Returns whether each of its Proxmox calls would check the certificate; calls is empty when it made none."""
    variables = {"pve_api_host": "127.0.0.1", "pve_api_token_id": "test", "pve_api_token_secret": "x"}
    if main is not ABSENT:
        variables["pve_validate_certs"] = main
    # JSON is YAML: every value arrives with the type it has here.
    (tmp_path / "hosts.yml").write_text(json.dumps({"all": {"vars": variables}}))
    for name, text in (group_vars or {}).items():
        (tmp_path / "group_vars" / "all").mkdir(parents=True, exist_ok=True)
        (tmp_path / "group_vars" / "all" / name).write_text(text)
    config = {"plugin": "usas_pve"}
    if cluster is not ABSENT:
        config["validate_certs"] = cluster
    path = tmp_path / "cluster.usas_pve.yml"
    text = json.dumps(config)
    if cluster_vault is not None:
        text = "plugin: usas_pve\n" + inline_vault("validate_certs", cluster_vault)
    path.write_text(text)

    loader = DataLoader()
    loader.set_vault_secrets(secrets)
    inventory = InventoryManager(loader=loader, sources=[str(tmp_path / "hosts.yml")])._inventory
    plugin = inventory_loader.get("usas_pve")
    calls = []

    def get(api, request, timeout=None):
        calls.append(api["validate"])
        return []

    plugin._get = get
    try:
        plugin.parse(inventory, loader, str(path), cache=False)
    except AnsibleParserError as error:
        assert not calls, "Proxmox was called before the setting was refused"
        return error
    assert calls
    assert all(call is calls[0] for call in calls)
    return calls[0]


def refused(result, where):
    assert isinstance(result, AnsibleParserError), f"not refused: certificate check {result}"
    message = str(result)
    assert where in message and WORDS in message and OTHER_WORDS in message
    return message


@pytest.mark.parametrize("value,check", [(v, True) for v in ON] + [(v, False) for v in OFF])
@pytest.mark.parametrize("source", ["main", "cluster"])
def test_the_words_and_numbers_the_modules_take(tmp_path, source, value, check):
    assert check_type_bool(value) is check
    assert read(tmp_path, **{source: value}) is check


@pytest.mark.parametrize("value", REFUSED)
def test_what_the_modules_refuse_stops_the_main_inventory(tmp_path, value):
    with pytest.raises(TypeError):
        check_type_bool(value)
    refused(read(tmp_path, main=value), "pve_validate_certs in the main inventory")


@pytest.mark.parametrize("value", REFUSED)
def test_what_the_modules_refuse_stops_the_cluster_file(tmp_path, value):
    message = refused(read(tmp_path, main=False, cluster=value), "validate_certs in the cluster file")
    assert str(tmp_path / "cluster.usas_pve.yml") in message
    assert "main inventory" not in message


@pytest.mark.parametrize("value", [None, ""])
def test_null_or_empty_in_the_main_inventory_is_refused(tmp_path, value):
    refused(read(tmp_path, main=value), "pve_validate_certs in the main inventory")


@pytest.mark.parametrize("main,cluster,check", [
    # Left out, empty or null in the cluster file: the main inventory's value, or check.
    *[(main, cluster, check) for cluster in (ABSENT, None, "")
      for main, check in ((ABSENT, True), ("n", False), ("t", True))],
    # Set in the cluster file: it goes first, whatever the main inventory says.
    ("nope", "f", False), (None, True, True), (False, "y", True), (True, " n ", False),
])
def test_which_of_the_two_values_is_read(tmp_path, main, cluster, check):
    assert read(tmp_path, main=main, cluster=cluster) is check


@pytest.mark.parametrize("cluster", [None, ""])
def test_a_refused_main_value_is_still_refused_behind_an_empty_cluster_option(tmp_path, cluster):
    refused(read(tmp_path, main="nope", cluster=cluster), "pve_validate_certs in the main inventory")


@pytest.mark.parametrize("variable,check", [
    ("flag: 'n'", False), ("flag: ' F '", False), ("flag: 0.0", False), ("flag: 'y'", True),
])
def test_a_template_is_filled_in_first(tmp_path, variable, check):
    assert read(tmp_path, main="{{ flag }}", group_vars={"flag.yml": variable + "\n"}) is check


@pytest.mark.parametrize("variable", ["flag: nope", "flag: null", "flag: ''", "flag: [false]"])
def test_a_template_that_gives_a_refused_value(tmp_path, variable):
    refused(read(tmp_path, main="{{ flag }}", group_vars={"flag.yml": variable + "\n"}),
            "pve_validate_certs in the main inventory")


@pytest.mark.parametrize("word,check", [("f", False), ("yes", True)])
def test_a_value_from_the_vault(tmp_path, word, check):
    assert read(tmp_path, main="{{ vault_flag }}",
                group_vars={"vault.yml": encrypted(f"vault_flag: '{word}'\n")}) is check


@pytest.mark.parametrize("word,check", [("n", False), ("on", True)])
def test_an_inline_vault_value_in_group_vars(tmp_path, word, check):
    assert read(tmp_path, group_vars={"flag.yml": inline_vault("pve_validate_certs", word)}) is check


def test_a_refused_value_from_the_vault_is_not_shown(tmp_path):
    result = read(tmp_path, main="{{ vault_flag }}",
                  group_vars={"vault.yml": encrypted("vault_flag: not-to-be-shown\n")})
    assert "not-to-be-shown" not in refused(result, "pve_validate_certs in the main inventory")


@pytest.mark.parametrize("word,main,check", [("on", False, True), ("n", True, False), ("", "n", False),
                                            ("", True, True)])
def test_an_encrypted_value_in_the_cluster_file(tmp_path, word, main, check):
    assert read(tmp_path, main=main, cluster_vault=word) is check


def test_a_refused_encrypted_value_in_the_cluster_file_is_not_shown(tmp_path):
    message = refused(read(tmp_path, cluster_vault="not-to-be-shown"), "validate_certs in the cluster file")
    assert "not-to-be-shown" not in message


def test_an_encrypted_cluster_value_without_the_vault_password(tmp_path, monkeypatch):
    # As ansible-inventory runs without --vault-password-file: no secrets.
    monkeypatch.setattr(vault.VaultSecretsContext, "_current", vault.VaultSecretsContext([]))
    result = read(tmp_path, main=False, cluster_vault="not-to-be-shown", secrets=[])
    assert isinstance(result, AnsibleParserError)
    message = str(result)
    assert "validate_certs in the cluster file" in message and "Vault password" in message
    assert "not-to-be-shown" not in message and "ANSIBLE_VAULT" not in message


def connect(tmp_path, monkeypatch, main=ABSENT, cluster=ABSENT, group_vars=None):
    """Runs the plugin with pve_api_host: main and a cluster file with api_host: cluster.

    Returns the error, if any, and the URL of every request that reached urlopen."""
    variables = {"pve_api_token_id": "test", "pve_api_token_secret": "x"}
    if main is not ABSENT:
        variables["pve_api_host"] = main
    (tmp_path / "hosts.yml").write_text(json.dumps({"all": {"vars": variables}}))
    for name, text in (group_vars or {}).items():
        (tmp_path / "group_vars" / "all").mkdir(parents=True, exist_ok=True)
        (tmp_path / "group_vars" / "all" / name).write_text(text)
    config = {"plugin": "usas_pve"}
    if cluster is not ABSENT:
        config["api_host"] = cluster
    path = tmp_path / "cluster.usas_pve.yml"
    path.write_text(json.dumps(config))

    urls = []

    def urlopen(request, **kwargs):
        urls.append(request.full_url)
        return io.BytesIO(b'{"data": []}')

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    loader = DataLoader()
    loader.set_vault_secrets(SECRETS)
    inventory = InventoryManager(loader=loader, sources=[str(tmp_path / "hosts.yml")])._inventory
    try:
        inventory_loader.get("usas_pve").parse(inventory, loader, str(path), cache=False)
    except AnsibleParserError as error:
        return error, urls
    return None, urls


def sent_to(result, host):
    error, urls = result
    assert error is None, error
    assert urls
    assert all(url.startswith(f"https://{host}:8006/api2/json/") for url in urls), urls


def refused_host(result, where):
    error, urls = result
    assert not urls, "a request was made before the API host was refused"
    assert error is not None, "not refused"
    message = str(error)
    assert where in message and all(form in message for form in HOST_FORMS), message
    return message


@pytest.mark.parametrize("host", HOSTS)
@pytest.mark.parametrize("source", ["main", "cluster"])
def test_where_the_token_is_sent(tmp_path, monkeypatch, source, host):
    sent_to(connect(tmp_path, monkeypatch, **{source: host}), host)


@pytest.mark.parametrize("host", REFUSED_HOSTS)
def test_a_refused_api_host_in_the_main_inventory(tmp_path, monkeypatch, host):
    message = refused_host(connect(tmp_path, monkeypatch, main=host), "pve_api_host in the main inventory")
    assert "cluster file" not in message


@pytest.mark.parametrize("host", [*REFUSED_HOSTS, "{{ pve_host }}"])
def test_a_refused_api_host_in_the_cluster_file(tmp_path, monkeypatch, host):
    result = connect(tmp_path, monkeypatch, main="pve.example.com", cluster=host)
    message = refused_host(result, "api_host in the cluster file")
    assert str(tmp_path / "cluster.usas_pve.yml") in message
    assert "main inventory" not in message


@pytest.mark.parametrize("host", [True, False, 0, 10, 10.5, ["fd00::1"], "{{ 1 == 1 }}"])
def test_a_refused_api_host_that_is_not_a_string(tmp_path, monkeypatch, host):
    refused_host(connect(tmp_path, monkeypatch, main=host), "pve_api_host in the main inventory")


@pytest.mark.parametrize("cluster", [None, ""])
def test_an_empty_api_host_in_the_cluster_file_leaves_the_main_one(tmp_path, monkeypatch, cluster):
    sent_to(connect(tmp_path, monkeypatch, main="pve.example.com", cluster=cluster), "pve.example.com")
    refused_host(connect(tmp_path, monkeypatch, main="pve/x", cluster=cluster), "pve_api_host in the main inventory")


def test_an_encrypted_api_host_in_the_main_inventory(tmp_path, monkeypatch):
    result = connect(tmp_path, monkeypatch, group_vars={"vault.yml": inline_vault("pve_api_host", "pve.example.com")})
    sent_to(result, "pve.example.com")


def test_a_refused_api_host_from_the_vault_is_not_shown(tmp_path, monkeypatch):
    result = connect(tmp_path, monkeypatch, main="{{ vault_host }}",
                     group_vars={"vault.yml": encrypted("vault_host: not-to-be-shown/x\n")})
    assert "not-to-be-shown" not in refused_host(result, "pve_api_host in the main inventory")
