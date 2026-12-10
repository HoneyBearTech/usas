"""Reads and writes the inventory and the Vault in the data directory.

The inventory (inventory/hosts.yml) is an ordinary Ansible inventory: the same playbooks can use it from the
command line (with the Vault password file). Every value a user typed is written with the ``!unsafe`` tag, so
Ansible never treats it as a template, whatever it contains; only the few templates the UI itself writes
(such as ``admin_password: "{{ vault_admin_password }}"``) are plain strings, and so is a keys URL with the
``{{ github_user }}`` placeholder, whose pattern lets no other template text through. A value read from the
inventory and kept as it was (a setting no save changed) is written back in the form it was read in: a template
written by hand stays a template, text tagged ``!unsafe`` stays ``!unsafe`` (readings.Plain and readings.ReadUnsafe),
and it stays even at the role default. The variables of all and of each server that the UI has no field for are
written back as they were read (Config.stored, Config.stored_hosts), and so are the groups' own variables and the
groups and hosts the UI doesn't model (Config.stored_children), every firewall variable until a page changes the
rules (hand_firewall, common_rules_read), the references to the Vault until a secret is changed (secret_reference),
and admin_extra_ssh_keys until the keys or the UI's switch change (extra_keys).
The secrets (the admin password, the API token, and the mail relay password, webhook URL and disk passphrase when
set) are in inventory/group_vars/all/vault.yml, encrypted with Ansible Vault, and so are the Kubernetes clusters'
join tokens.

A Kubernetes cluster is the group k8s_<cluster> (a child of servers) with the cluster's settings as its vars and
the children k8s_<cluster>_servers and k8s_<cluster>_agents, whose hosts are the members. Whatever else such a
group holds (a variable the UI has no field for, a value it can't read back, the member groups' own vars, a
member the Servers page doesn't list) was set by hand and is written back as it was. So is a server's spread
group, extra disks or extra network cards that its field can't show (a template, say): the server keeps it until a
value is entered.
"""

import json
import os
import re
import secrets
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from ansible.parsing.vault import VaultLib, VaultSecret

from .config import Settings
from .readings import Plain, ReadUnsafe, Unsafe, templated, ui_switch
from .schema import Invalid, Schema, display_value, parse_value

VAULT_NAMES = ("vault_admin_password", "vault_pve_api_token_id", "vault_pve_api_token_secret",
               "vault_mail_relay_password", "vault_fail2ban_webhook_url", "vault_disk_passphrase")
# A Kubernetes cluster's join tokens (schema.CLUSTER_TOKENS): vault_k8s_token_<cluster> and
# vault_k8s_agent_token_<cluster>.
K8S_TOKEN_NAME = re.compile(r"^vault_k8s_(agent_)?token_[a-z][a-z0-9_]{0,30}\Z")
# A cluster's groups: k8s_<cluster>, and its members' k8s_<cluster>_servers and k8s_<cluster>_agents.
CLUSTER_GROUP = re.compile(r"^k8s_([a-z][a-z0-9-]{0,30})\Z")
MEMBER_GROUPS = {"servers": "server", "agents": "agent"}
# Secrets a server may go without: the inventory refers to them only once they are saved.
# safe-anything:ignore secret.hardcoded-password (the Vault variables' names, not their values)
OPTIONAL_SECRETS = {"mail_relay_password": "vault_mail_relay_password",
                    "fail2ban_webhook_url": "vault_fail2ban_webhook_url",
                    "vm_disk_passphrase": "vault_disk_passphrase"}
SERVER_HOST_VARS = ("pve_vmid", "vm_cores", "vm_memory_mb", "vm_disk_gb", "net_mode", "net_mac", "net6_mode",
                    "net6_address", "vm_extra_nics", "vm_extra_disks")
# Host variables that hold text the user typed (written as !unsafe).
SERVER_TEXT_VARS = ("pve_node", "vm_os", "vm_install_method", "vm_spread_group")
# Host variables whose value, if the field can't show it, is kept as written (a server's "kept").
SERVER_KEPT_VARS = ("vm_spread_group", "vm_extra_disks", "vm_extra_nics")
# Fields written as plain strings, so Ansible fills in their placeholder, when the whole value matches the field's
# pattern (which allows no other template text); any other value is written as !unsafe.
TEMPLATE_FIELDS = ("github_keys_url",)
# The template the UI writes as firewall_allow to add each server's own rules to those for every server (under the
# names before 0.7.0 too): any other firewall_allow was set by hand.
UI_FIREWALL_ALLOW = re.compile(r"\{\{ webui_(firewall|ufw)_allow \+ \(webui_\1_allow_host \| default\(\[\]\)\) \}\}\Z")
# Names an inventory written before 0.7.0 may hold, and the fields they now fill (the playbooks read both until 1.0).
# roles/firewall/defaults reads the new name as the old one (firewall_ssh_limit: "{{ ufw_ssh_limit }}"), so a value
# under the old name in all's vars is written back under that name, changed or not: under the new name it would
# beat a server's own value under the old name. See Store._ssh_name for a changed value.
OLD_NAMES = {"ufw_ssh_limit": "firewall_ssh_limit", "ufw_ssh_sources": "firewall_ssh_sources"}
# The servers' group, and its name before 0.7.0: an older inventory is read from it and written back as servers.
SERVER_GROUPS = ("servers", "ubuntu_servers")


# A value that isn't there (a variable the inventory doesn't set).
MISSING: Any = type("Missing", (), {"__repr__": lambda self: "MISSING"})()


def _firewall_name(stored: dict[str, Any]) -> str | None:
    """The variable of all the firewall role reads its rules from: firewall_allow, else ufw_allow (its default
    reads ufw_allow), or None if all sets neither."""
    return next((n for n in ("firewall_allow", "ufw_allow") if n in stored), None)


def ui_firewall(stored: dict[str, Any]) -> str | None:
    """"firewall" or "ufw" if the rules all's vars give are the UI's own template (under the names before 0.7.0
    for "ufw"), written untagged; else None."""
    name = _firewall_name(stored)
    value = stored.get(name) if name else None
    match = UI_FIREWALL_ALLOW.match(value) if isinstance(value, Plain) else None
    return match.group(1) if match else None


def hand_firewall(config: "Config") -> str | None:
    """The variable holding the rules for every server set by hand, as read: firewall_allow (or ufw_allow, its name
    before 0.7.0) unless it is the UI's own template, written untagged. A copy tagged !unsafe isn't the UI's: it is
    text the playbooks never fill in."""
    name = _firewall_name(config.stored)
    return None if name is None or ui_firewall(config.stored) else name


def common_rules_read(stored: dict[str, Any]) -> Any:
    """The rules for every server as the Hardening page shows them for all's vars as read: those set by hand, the
    UI's own (webui_firewall_allow, or the variable its template reads), or MISSING if all gives no rules."""
    name = _firewall_name(stored)
    if name is None:
        return MISSING
    kind = ui_firewall(stored)
    return stored.get(f"webui_{kind}_allow", []) if kind else stored[name]


def host_rules_name(stored: dict[str, Any], host: dict[str, Any]) -> str:
    """The variable a server's own rules are read from: the one the UI's template reads, else the one the server
    has (webui_ufw_allow_host is the name before 0.7.0)."""
    kind = ui_firewall(stored)
    if kind:
        return f"webui_{kind}_allow_host"
    return next((n for n in ("webui_firewall_allow_host", "webui_ufw_allow_host") if n in host),
                "webui_firewall_allow_host")


def _servers_group_vars(children: dict[str, Any]) -> dict[str, Any]:
    """The servers' group's own vars (under its name before 0.7.0 too, which the new one's override)."""
    found: dict[str, Any] = {}
    for group in reversed(SERVER_GROUPS):
        body = children.get(group)
        if isinstance(body, dict) and isinstance(body.get("vars"), dict):
            found.update(body["vars"])
    return found


def firewall_read(levels: list[dict[str, Any]]) -> tuple[str, Any]:
    """What roles/firewall reads as a server's rules, from the levels of the inventory that set its variables (its
    own, its group's, all's: the first that sets one wins). ("every", own): all's rules for every server, plus the
    server's own that the UI's template adds (none for rules set by hand in all). ("own", rules): rules the host or
    its group set, which hide all's. A template set by hand counts as it is written."""
    def find(name: str) -> tuple[Any, int]:
        return next(((level[name], i) for i, level in enumerate(levels) if name in level), (MISSING, -1))

    every = len(levels) - 1
    value, at = find("firewall_allow")
    if value is MISSING:
        value, at = find("ufw_allow")  # roles/firewall/defaults: firewall_allow: "{{ ufw_allow }}"
    if value is MISSING:
        return ("every", [])
    match = (UI_FIREWALL_ALLOW.match(value) if isinstance(value, str) and not isinstance(value, ReadUnsafe | Unsafe)
             else None)
    if not match:
        return ("every", []) if at == every else ("own", value)
    common, common_at = find(f"webui_{match.group(1)}_allow")
    own, _ = find(f"webui_{match.group(1)}_allow_host")
    own = [] if own is MISSING else own
    return ("every", own) if common_at in (every, -1) else ("own", [common, own])


# Every variable the firewall's rules come from, under either name: all's, a group's or a host's.
FIREWALL_RULE_VARS = ("firewall_allow", "ufw_allow", "webui_firewall_allow", "webui_ufw_allow",
                      "webui_firewall_allow_host", "webui_ufw_allow_host")


def firewall_certain(value: Any) -> bool:
    """Whether firewall_read can tell what a firewall variable gives: not set, the UI's own template, or a list
    without a template in it. A template set by hand may read any variable, under any name."""
    if value is MISSING:
        return True
    if isinstance(value, str) and not isinstance(value, ReadUnsafe | Unsafe):
        return bool(UI_FIREWALL_ALLOW.match(value))
    return isinstance(value, list) and not templated(value)


def _as_read(value: Any) -> Any:
    """A value as Ansible reads it, for comparing one read with one about to be written: each string's text and
    whether it is a template (not !unsafe)."""
    if isinstance(value, dict):
        return {str(k): _as_read(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_as_read(v) for v in value]
    if isinstance(value, str):
        return (str(value), isinstance(value, ReadUnsafe | Unsafe))
    return (_kind(value), value)


def shown_text(value: Any) -> str:
    """An address as the pages show one read from the inventory: text as it is (in its form), nothing for null,
    anything else as text. A save that gets the same text back writes the value as it was read."""
    if value is None or value is MISSING:
        return ""
    return value if isinstance(value, str) else str(value)


def _same_shown(value: Any, stored: Any) -> bool:
    """Whether a page's address is the one read (stored; MISSING if there was none), as the page showed it."""
    if stored is MISSING:
        return False
    return same(value, stored) or (not isinstance(stored, str) and value == shown_text(stored))


def ui_key_wanted(config: "Config") -> bool:
    """Whether a save adds the UI's own key to admin_extra_ssh_keys: authorized (readings.ui_switch), and the keys
    are a list (or not set). Keys set by hand as anything else (a template) are kept as written, without it."""
    keys = config.values.get("admin_extra_ssh_keys")
    return ui_switch(config.authorize_ui_key) and (keys is None or isinstance(keys, list))


def vault_name_known(name: str) -> bool:
    """A name the UI keeps in the Vault: its own secrets and the clusters' join tokens."""
    return name in VAULT_NAMES or bool(K8S_TOKEN_NAME.match(name))


STR_TAG = "tag:yaml.org,2002:str"
# The variables of all the UI writes itself (besides the fields'): any other one in the inventory was set by hand and
# is written back as it was. The firewall's are the UI's only while it writes the rules (see save).
UI_VARS = ("webui_authorize_ui_key", "admin_password", "pve_api_token_id", "pve_api_token_secret",
           "ansible_ssh_private_key_file", "ansible_ssh_common_args", "provision_known_hosts_file",
           "ssh_known_hosts_file")
FIREWALL_VARS = ("firewall_allow", "ufw_allow", "webui_firewall_allow", "webui_ufw_allow")
# A server's host variables the UI writes (besides SERVER_HOST_VARS and SERVER_TEXT_VARS): any other one was set by
# hand and is written back as it was.
SERVER_UI_VARS = ("ansible_host", "net_gateway", "webui_firewall_allow_host", "webui_ufw_allow_host")


class _Dumper(yaml.SafeDumper):
    pass


class _Loader(yaml.SafeLoader):
    pass


def _represent_unsafe(dumper: yaml.SafeDumper, data: Unsafe) -> yaml.ScalarNode:
    """!unsafe, except for new text (typed in a form, built by the web UI) that would load as another type. Ansible
    types an !unsafe scalar as if it had no quotes, so !unsafe '123456' loads as an int ('0123' as 83, 'true' as a
    bool, 'null' as None). Such text can't hold Jinja, so it is written as a plain quoted string, which loads as the
    string it is. Text read from the inventory as !unsafe (ReadUnsafe) is written back as it was: Ansible reads it as
    before."""
    text = str(data)
    if not isinstance(data, ReadUnsafe) and dumper.resolve(yaml.ScalarNode, text, (True, False)) != STR_TAG:
        return dumper.represent_scalar("tag:yaml.org,2002:str", text, style="'")
    return dumper.represent_scalar("!unsafe", text, style="'")


def _represent_plain(dumper: yaml.SafeDumper, data: Plain) -> yaml.ScalarNode:
    """An untagged string read from the inventory: written untagged again, as it was."""
    return dumper.represent_str(str(data))


_Dumper.add_representer(Unsafe, _represent_unsafe)
_Dumper.add_representer(ReadUnsafe, _represent_unsafe)
_Dumper.add_representer(Plain, _represent_plain)
# Each string keeps the form it was written in (readings.py): !unsafe text as ReadUnsafe, an untagged string as Plain.
_Loader.add_constructor("!unsafe", lambda loader, node: ReadUnsafe(loader.construct_scalar(node)))
_Loader.add_constructor("tag:yaml.org,2002:str", lambda loader, node: Plain(loader.construct_scalar(node)))


def _mark(value: Any) -> Any:
    """Tags every string in a value as unsafe, except one read from the inventory and kept as it was (Plain or
    Unsafe), which keeps its form. Any other string (typed in a form, built by the web UI) becomes !unsafe."""
    if isinstance(value, Plain | Unsafe):
        return value
    if isinstance(value, str):
        return Unsafe(value)
    if isinstance(value, list):
        return [_mark(v) for v in value]
    if isinstance(value, dict):
        return {k: _mark(v) for k, v in value.items()}
    return value


def same(value: Any, stored: Any) -> bool:
    """Whether a value is exactly one read from the inventory: the same type, in each item too, and each string in
    the same form (Plain, ReadUnsafe). Then it is written back as it was read, even at the role default."""
    if _kind(value) != _kind(stored) or type(value) is not type(stored):
        return False
    if isinstance(value, list):
        return len(value) == len(stored) and all(same(v, s) for v, s in zip(value, stored, strict=True))
    if isinstance(value, dict):
        return list(value) == list(stored) and all(same(value[k], stored[k]) for k in value)
    return bool(value == stored)


def _put(variables: dict[str, Any], stored: dict[str, Any], name: str, value: Any, written: bool) -> None:
    """Sets a variable: a value no save changed as it was read (even empty or at the default), else value (!unsafe
    unless read from the inventory) if it is to be written."""
    if name in stored and same(value, stored[name]):
        variables[name] = stored[name]
    elif written:
        variables[name] = _mark(value)


def _kind(value: Any) -> str:
    """A value's YAML type, telling a bool from an int (True == 1 in Python)."""
    for kind, types in (("bool", bool), ("int", int), ("float", float), ("str", str), ("list", list), ("dict", dict)):
        if isinstance(value, types):
            return kind
    return "null" if value is None else type(value).__name__


def is_default(value: Any, default: Any) -> bool:
    """Whether a value is the role default, so the inventory can leave it out: the same value of the same type,
    in each item too (a hand-written 0 for a switch whose default is false is kept). Text marked !unsafe is never
    a template the role default is, and a template the role default is counts only if read as one."""
    if _kind(value) != _kind(default):
        return False
    if isinstance(value, list):
        return len(value) == len(default) and all(is_default(v, d) for v, d in zip(value, default, strict=True))
    if isinstance(value, dict):
        return value.keys() == default.keys() and all(is_default(value[k], default[k]) for k in value)
    if isinstance(value, str) and templated(default) and not isinstance(value, Plain):
        return False
    return bool(value == default)


def dump_yaml(data: Any) -> str:
    return "---\n" + yaml.dump(data, Dumper=_Dumper, sort_keys=False, default_flow_style=False, width=1000)


def load_yaml(text: str) -> Any:
    # safe-anything:ignore code.unsafe-deserialization (_Loader is a SafeLoader subclass)
    return yaml.load(text, Loader=_Loader)  # noqa: S506 (a SafeLoader subclass)


def write_private(path: Path, content: str | bytes) -> None:
    """Writes a file readable by the owner only, replacing the old one in one step."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    data = content.encode() if isinstance(content, str) else content
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@dataclass
class Config:
    """What the forms show and edit."""

    values: dict[str, Any] = field(default_factory=dict)  # variables set in the inventory
    secrets: dict[str, str] = field(default_factory=dict)  # Vault values
    servers: list[dict[str, Any]] = field(default_factory=list)
    node_addresses: dict[str, str] = field(default_factory=dict)  # Proxmox node name -> its SSH address
    # webui_authorize_ui_key as written: a bool, or something set by hand that readings.ui_switch reads.
    authorize_ui_key: Any = True
    # The Kubernetes clusters, in inventory order (Cluster). A server's membership is its k8s_cluster and k8s_role.
    clusters: list["Cluster"] = field(default_factory=list)
    # all's vars as read from the inventory: a value no save changed is written back as it was (even at the role
    # default), and the variables the UI has no field for are kept as written.
    stored: dict[str, Any] = field(default_factory=dict)
    # Each server's host vars as read, by its name (a save that renames a server moves them to the new name):
    # unchanged values stay as read, and the variables the UI has no column for are kept as written.
    stored_hosts: dict[str, dict[str, Any]] = field(default_factory=dict)
    # The groups of all as read (all's children, and all itself): what the UI doesn't model is written back as it
    # was (the servers group's vars, the nodes' other host vars, other groups and children, all's own hosts).
    stored_children: dict[str, Any] = field(default_factory=dict)
    stored_top: dict[str, Any] = field(default_factory=dict)
    cluster_groups: set[str] = field(default_factory=set)  # the k8s_<cluster> groups read as clusters
    stored_secrets: dict[str, str] = field(default_factory=dict)  # the Vault as read: a secret a page changed differs
    # admin_extra_ssh_keys as the Defaults page shows it (without the UI's own key, which ui_key_read was), MISSING if
    # not read: while neither the keys, nor the switch, nor the UI's key change, a save keeps the keys as stored.
    shown_keys: Any = MISSING
    ui_key_read: str = ""
    # The Defaults page's tick box changed from what it showed (Store.ui_switch_shown): the keys follow it.
    ui_switch_changed: bool = False

    def secret_is_set(self, vault_name: str) -> bool:
        return bool(self.secrets.get(vault_name))

    @property
    def default_node(self) -> str:
        return str(self.values.get("pve_node") or "")

    def server_node(self, server: dict[str, Any]) -> str:
        """The node a server's VM goes on: its own pve_node, or the default one."""
        return str(server.get("pve_node") or self.default_node)

    def nodes_in_use(self) -> list[str]:
        """The default node first, then the other nodes the servers name."""
        nodes = [self.default_node] if self.default_node else []
        return nodes + sorted({self.server_node(s) for s in self.servers} - {"", *nodes})

    def node_names(self) -> list[str]:
        """The nodes in use, then the others that have an SSH address saved."""
        used = self.nodes_in_use()
        return used + sorted(set(self.node_addresses) - set(used))


@dataclass
class Cluster:
    """A Kubernetes cluster's group: the settings the Defaults page edits (values) and what it keeps as it was."""

    name: str
    values: dict[str, Any] = field(default_factory=dict)  # the fields' values (schema.CLUSTER_FIELDS)
    # Set by hand, written back as read: other vars of k8s_<cluster> (and fields' values the UI can't read),
    # the vars of the member groups, other children, and members that aren't servers of the Servers page.
    extra_vars: dict[str, Any] = field(default_factory=dict)
    member_vars: dict[str, dict[str, Any]] = field(default_factory=dict)  # "servers"/"agents" -> that group's vars
    other_children: dict[str, Any] = field(default_factory=dict)
    other_members: dict[str, dict[str, Any]] = field(default_factory=dict)  # "servers"/"agents" -> {host: vars}
    member_host_vars: dict[str, Any] = field(default_factory=dict)  # a listed server's vars set in a member group
    under_servers: bool = True  # a child of servers (as the UI writes it), else of all (written by hand)
    stored: dict[str, Any] = field(default_factory=dict)  # the group's vars as read: unchanged values stay as read


class Store:
    def __init__(self, settings: Settings, schema: Schema):
        self.settings = settings
        self.schema = schema

    # --- Vault ---------------------------------------------------------------------------------------------

    def vault_password(self) -> bytes:
        path = self.settings.vault_password_file
        if not path.exists():
            if path != self.settings.data_dir / ".vault-pass":
                raise RuntimeError(f"USAS_VAULT_PASSWORD_FILE {path} doesn't exist")
            write_private(path, secrets.token_urlsafe(32) + "\n")
        password = path.read_bytes().strip()
        if not password:
            raise RuntimeError(f"the Vault password file {path} is empty")
        return password

    def _vault(self) -> VaultLib:
        return VaultLib([("default", VaultSecret(self.vault_password()))])

    def read_secrets(self) -> dict[str, str]:
        path = self.settings.vault_file
        if not path.exists():
            return {}
        data = load_yaml(self._vault().decrypt(path.read_bytes()).decode()) or {}
        return {str(k): str(v) for k, v in data.items() if vault_name_known(str(k)) and v is not None}

    def _secrets_text(self, values: dict[str, str]) -> str:
        names = [*VAULT_NAMES, *sorted(k for k in values if K8S_TOKEN_NAME.match(k))]
        return dump_yaml({k: Unsafe(values[k]) for k in names if values.get(k)})

    def write_secrets(self, values: dict[str, str]) -> None:
        write_private(self.settings.vault_file, self._vault().encrypt(self._secrets_text(values).encode()))

    def repair_secrets(self) -> bool:
        """Writes the Vault again if an earlier version wrote a value Ansible loads as another type (an
        all-digit password as !unsafe '123456' became an int, and the playbooks stopped). True if it did."""
        path = self.settings.vault_file
        if not path.exists():
            return False
        plain = self._vault().decrypt(path.read_bytes()).decode()
        values = self.read_secrets()
        if not values or plain == self._secrets_text(values):
            return False
        self.write_secrets(values)
        return True

    # --- UI-only settings (webui.json) ---------------------------------------------------------------------

    def _ui_settings(self) -> dict[str, Any]:
        path = self.settings.settings_file
        try:
            data = json.loads(path.read_text()) if path.exists() else {}
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def cluster(self) -> dict[str, Any]:
        """The cluster's name and nodes ({"name": ..., "nodes": {name: status}}), its ISO storages and those that
        allow Import content ("import_storages", only if the last connection test could list them), from the last
        connection test."""
        cluster = self._ui_settings().get("cluster") or {}
        nodes = cluster.get("nodes") if isinstance(cluster, dict) else None
        if not isinstance(nodes, dict):
            return {}
        storages = cluster.get("iso_storages")
        result = {"name": str(cluster.get("name") or ""), "nodes": {str(k): str(v) for k, v in nodes.items()},
                  "iso_storages": {str(k): str(v) for k, v in storages.items()} if isinstance(storages, dict) else {}}
        imports = cluster.get("import_storages")
        if isinstance(imports, list):
            result["import_storages"] = [str(i) for i in imports]
        return result

    def node_cpus(self) -> dict[str, dict[str, Any]]:
        """Each node's CPU from the last login test on the SSH page: {node: {"model", "missing"}}, missing being the
        x86-64-v3 flags it lacks."""
        cpus = self._ui_settings().get("node_cpus")
        return {str(node): {"model": str(cpu.get("model") or ""), "missing": [str(f) for f in cpu.get("missing") or []]}
                for node, cpu in (cpus.items() if isinstance(cpus, dict) else ()) if isinstance(cpu, dict)}

    def save_cluster(self, name: str, nodes: dict[str, str], iso_storages: dict[str, str] | None = None,
                     import_storages: list[str] | None = None) -> None:
        data = self._ui_settings()
        data["cluster"] = {"name": name, "nodes": dict(sorted(nodes.items())),
                           "iso_storages": dict(sorted((iso_storages or {}).items()))}
        if import_storages is not None:
            data["cluster"]["import_storages"] = sorted(import_storages)
        write_private(self.settings.settings_file, json.dumps(data, indent=2) + "\n")

    def save_node_cpu(self, node: str, model: str, missing: list[str]) -> None:
        """A node's CPU model and the x86-64-v3 flags it lacks, from the SSH page's login test."""
        data = self._ui_settings()
        cpus = data.get("node_cpus") if isinstance(data.get("node_cpus"), dict) else {}
        cpus[node] = {"model": model, "missing": sorted(missing)}
        data["node_cpus"] = dict(sorted(cpus.items()))
        write_private(self.settings.settings_file, json.dumps(data, indent=2) + "\n")

    # --- Inventory ---------------------------------------------------------------------------------------

    def ui_public_key(self) -> str:
        pub = self.settings.ssh_key.with_suffix(".pub")
        return pub.read_text().strip() if pub.exists() else ""

    def load(self) -> Config:
        config = Config(secrets=self.read_secrets())
        config.stored_secrets = dict(config.secrets)
        path = self.settings.inventory_file
        if not path.exists():
            return config
        inventory = load_yaml(path.read_text()) or {}
        top = inventory.get("all", {}) or {}
        all_vars = top.get("vars", {}) or {}
        children = top.get("children", {}) or {}
        config.stored = dict(all_vars)
        config.stored_top = dict(top) if isinstance(top, dict) else {}
        config.stored_children = dict(children) if isinstance(children, dict) else {}
        for old, new in OLD_NAMES.items():
            if old in all_vars and new not in all_vars:
                all_vars[new] = all_vars[old]
        for name in self.schema.by_name:
            if name in all_vars and not self.schema.by_name[name].vault:
                config.values[name] = all_vars[name]
        # The rules for every server are kept apart from each server's own (see save), under either name. A
        # firewall_allow (or ufw_allow) other than the UI's template was set by hand: those are the rules; the UI's
        # template reads them from its own variable. Without either, the playbooks read none (the UI's own
        # variables alone are left over and read by nothing).
        config.values.pop("firewall_allow", None)
        if (rules := common_rules_read(config.stored)) is not MISSING:
            config.values["firewall_allow"] = rules
        config.authorize_ui_key = all_vars.get("webui_authorize_ui_key", True)
        keys = config.values.get("admin_extra_ssh_keys")
        # The UI's own key as read: one made or uploaded later is a new key (Store.ui_key_kept). Extra keys set as a
        # template count as without it.
        ui_key = config.ui_key_read = self.ui_public_key()
        if keys is None or isinstance(keys, list):
            # The UI's own key is in or out of the keys as read until the switch changes (Store.ui_key_kept), so the
            # field shows only the others.
            config.values["admin_extra_ssh_keys"] = [k for k in keys or []
                                                     if not (ui_key and isinstance(k, str) and k.strip() == ui_key)]
            config.shown_keys = list(config.values["admin_extra_ssh_keys"])
        nodes = ((children.get("proxmox_nodes") or {}).get("hosts") or {})
        for name, node in nodes.items():
            config.node_addresses[str(name)] = shown_text((node or {}).get("ansible_host", ""))
        hosts: dict[str, Any] = {}
        for group in SERVER_GROUPS:
            for name, host in ((children.get(group) or {}).get("hosts") or {}).items():
                hosts.setdefault(name, host)
        for name, host in hosts.items():
            host = host or {}
            server = {"name": str(name), "ansible_host": shown_text(host.get("ansible_host", ""))}
            for var in SERVER_HOST_VARS + SERVER_TEXT_VARS:
                if var not in host:
                    continue
                if var in SERVER_KEPT_VARS and not self._server_readable(var, host[var]):
                    server.setdefault("kept", {})[var] = host[var]
                else:
                    server[var] = host[var]
            # The gateway on the first card that extra cards written by hand may need ("" with a default route of
            # their own), kept with them.
            if "vm_extra_nics" in server.get("kept", {}) and "net_gateway" in host:
                server["kept"]["net_gateway"] = host["net_gateway"]
            server["firewall_ports"] = host.get(host_rules_name(config.stored, host), [])
            config.stored_hosts[str(name)] = dict(host)
            config.servers.append(server)
        self._load_clusters(config, top, children)
        return config

    def _load_clusters(self, config: Config, top: dict[str, Any], children: dict[str, Any]) -> None:
        """The k8s_<cluster> groups under servers (or ubuntu_servers, its name before 0.7.0, or all), and each
        listed server's membership. Those under either server group are written back under servers, as the
        servers are."""
        servers = {s["name"]: s for s in config.servers}
        under_servers: dict[str, Any] = {}
        for server_group in SERVER_GROUPS:
            for group, body in ((children.get(server_group) or {}).get("children") or {}).items():
                under_servers.setdefault(group, body)
        groups = [*under_servers.items(), *((g, b) for g, b in children.items() if g not in under_servers)]
        fields = {f.name: f for f in self.schema.cluster_fields if f.name != "name"}
        for group, body in groups:
            match = CLUSTER_GROUP.match(str(group))
            if not match or any(c.name == match.group(1) for c in config.clusters):
                continue
            body = body if isinstance(body, dict) else {}
            cluster = Cluster(name=match.group(1), under_servers=group in under_servers,
                              stored=dict(body.get("vars") or {}))
            config.cluster_groups.add(str(group))
            for key, value in (body.get("vars") or {}).items():
                f = fields.get(str(key))
                if f is not None and self._readable(f, value):
                    cluster.values[str(key)] = value
                else:
                    cluster.extra_vars[str(key)] = value
            for child, child_body in (body.get("children") or {}).items():
                kind = next((k for k in MEMBER_GROUPS if child == f"k8s_{cluster.name}_{k}"), None)
                if kind is None:
                    cluster.other_children[str(child)] = child_body
                    continue
                child_body = child_body if isinstance(child_body, dict) else {}
                if child_body.get("vars"):
                    cluster.member_vars[kind] = child_body["vars"]
                for host, host_vars in (child_body.get("hosts") or {}).items():
                    server = servers.get(str(host))
                    if server is None or server.get("k8s_cluster"):
                        cluster.other_members.setdefault(kind, {})[str(host)] = host_vars
                        continue
                    server.update(k8s_cluster=cluster.name, k8s_role=MEMBER_GROUPS[kind])
                    if host_vars:
                        cluster.member_host_vars[str(host)] = host_vars
            config.clusters.append(cluster)

    @staticmethod
    def _readable(f: Any, value: Any) -> bool:
        """Whether the form can show a value read from the inventory as it is (else it is kept as written)."""
        if f.kind == "bool":
            return isinstance(value, bool)
        if f.kind == "int":
            return isinstance(value, int) and not isinstance(value, bool)
        if f.kind == "list":
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                return False
            raw = "\n".join(value)
        elif isinstance(value, str):
            raw = value
        else:
            return False
        try:
            parse_value(f, raw)
        except Invalid:
            return False
        return True

    def _server_readable(self, name: str, value: Any) -> bool:
        """Whether a server's field shows a value read from the inventory as it is, so a save writes it back."""
        f = next(c for c in self.schema.server_columns if c.name == name)
        try:
            return parse_value(f, display_value(f, value)) == value
        except (Invalid, TypeError, ValueError):
            return False

    def host_vars_set(self, name: str) -> set[str]:
        """The variables host_vars/<name> next to the inventory sets (a file, .yml or .yaml, or a folder of them),
        which apply over the inventory's. An encrypted or unreadable file counts as setting nothing."""
        folder = self.settings.inventory_file.parent / "host_vars"
        if not name or "/" in name or name.startswith("."):  # a name written by hand that isn't a file's
            return set()
        paths = [folder / f"{name}{suffix}" for suffix in ("", ".yml", ".yaml")]
        if (folder / name).is_dir():
            paths += sorted(p for p in (folder / name).iterdir() if p.suffix in ("", ".yml", ".yaml"))
        found: set[str] = set()
        for path in paths:
            try:
                data = load_yaml(path.read_text(encoding="utf-8")) if path.is_file() else None
            except (OSError, UnicodeDecodeError, yaml.YAMLError):
                continue
            if isinstance(data, dict):
                found.update(str(k) for k in data)
        return found

    def ui_key_kept(self, config: Config) -> bool:
        """Whether a save writes the UI's own key into admin_extra_ssh_keys. As stored, whatever else changes (the
        other keys, the switch set by hand), unless the Defaults page's tick box (or On or Off) changed from what it
        showed (ui_switch_changed), or the key itself is new (made or uploaded on the SSH page): then as the switch
        now says (ui_key_wanted)."""
        if config.ui_switch_changed or self.ui_public_key() != config.ui_key_read:
            return ui_key_wanted(config)
        stored = config.stored.get("admin_extra_ssh_keys", MISSING)
        ui_key = config.ui_key_read
        return bool(ui_key) and isinstance(stored, list) and any(
            isinstance(k, str) and k.strip() == ui_key for k in stored)

    def extra_keys(self, config: Config) -> Any:
        """admin_extra_ssh_keys as a save writes it (MISSING: left out). While neither the keys nor whether the UI's
        own key is in them (ui_key_kept) changed, as stored. Otherwise the keys shown, after the UI's key if it is
        kept; keys set by hand as anything but a list (a template) stay as they are."""
        stored = config.stored.get("admin_extra_ssh_keys", MISSING)
        keys = config.values.get("admin_extra_ssh_keys")
        ui_key = self.ui_public_key()
        kept = self.ui_key_kept(config)
        in_stored = bool(config.ui_key_read) and isinstance(stored, list) and any(
            isinstance(k, str) and k.strip() == config.ui_key_read for k in stored)
        if (config.shown_keys is not MISSING and same(keys, config.shown_keys) and ui_key == config.ui_key_read
                and kept == in_stored):
            return stored
        if keys is not None and not isinstance(keys, list):
            return keys  # set by hand as a template: kept as it was, without the UI's key
        keys = list(keys or [])
        if ui_key and kept:
            keys = [ui_key, *[k for k in keys if k != ui_key]]
        if isinstance(stored, list) and keys == stored:
            return stored  # the same keys as read (an empty list too)
        if not keys:
            return None if stored is None else MISSING  # none: a null as read stays one
        return _mark(keys)

    def ui_key_installed(self, config: Config) -> bool:
        """Whether a run installs the UI's own key: in the keys a save writes (the playbooks install all of
        admin_extra_ssh_keys; webui_authorize_ui_key is the web UI's alone). A null or a template there (which the UI
        can't read) counts as without it."""
        keys, ui_key = self.extra_keys(config), self.ui_public_key()
        return bool(ui_key) and isinstance(keys, list) and any(isinstance(k, str) and k.strip() == ui_key for k in keys)

    def ui_switch_shown(self, config: Config) -> Any:
        """The Defaults page's "Also authorize this UI's SSH key" for the inventory as read: whether the UI's key is
        in admin_extra_ssh_keys, where that tells (the switch true or false, a key, the keys a list, null or not
        set; set as a template, it counts as without it), so ticking it or not is a change the keys follow; else
        the switch as written."""
        switch, ui_key = config.authorize_ui_key, self.ui_public_key()
        keys = config.stored.get("admin_extra_ssh_keys", MISSING)
        if not isinstance(switch, bool) or not ui_key:
            return switch
        return isinstance(keys, list) and any(isinstance(k, str) and k.strip() == ui_key for k in keys)

    def secret_reference(self, config: Config, name: str, vault_name: str) -> Any:
        """The inventory's reference to a secret in the Vault (admin_password: "{{ vault_admin_password }}") as a
        save writes it (MISSING: left out). Set by hand (another variable, or the UI's own while a file next to the
        inventory holds the value) it is kept as written until the secret is changed on its page: saved there, the
        reference is the UI's; removed there, the UI's own reference goes."""
        reference = "{{ " + vault_name + " }}"
        stored = config.stored.get(name, MISSING)
        changed = config.secrets.get(vault_name) != config.stored_secrets.get(vault_name)
        if config.secret_is_set(vault_name) and (changed or stored is MISSING and name not in OPTIONAL_SECRETS):
            return reference
        if changed and stored == reference:
            return MISSING  # removed on its page
        return stored

    def save(self, config: Config) -> None:
        """Writes the whole inventory and the Vault from config."""
        header = (
            "# Written by the ubuntu-server-auto-setup web UI. Changes made here by hand are kept only if\n"
            "# the UI can read them back; secrets are in group_vars/all/vault.yml (Ansible Vault).\n"
        )
        write_private(self.settings.inventory_file, header + dump_yaml(self.inventory(config)))
        self.write_secrets(config.secrets)

    def inventory(self, config: Config) -> dict[str, Any]:
        """The inventory a save writes from config."""
        s = self.settings
        all_vars: dict[str, Any] = {}
        old_name = {new: old for old, new in OLD_NAMES.items()}
        for name, f in self.schema.by_name.items():
            if f.vault or name not in config.values:
                continue
            value = config.values[name]
            if name in ("firewall_allow", "admin_extra_ssh_keys"):
                continue
            # A value read under its name before 0.7.0 stays under it (see OLD_NAMES), and a changed one goes where
            # a server's own still applies (_ssh_name): only a changed one needs to know where else it is set.
            key = name
            if name in old_name:
                key = name if name in config.stored else old_name[name] if old_name[name] in config.stored else name
                if not (key in config.stored and same(value, config.stored[key])):
                    key = self._ssh_name(config, name, old_name[name])
            # A value no save changed is written back as it was read, even at the role default (it may be there to
            # override a value set elsewhere, such as a host's ufw_ssh_limit).
            if key in config.stored and same(value, config.stored[key]):
                all_vars[key] = config.stored[key]
                continue
            # Values changed to the role default are left out, so a new release's default applies; admin_user is
            # always written because the inventory's ansible_user refers to it. A null is written only as read (a
            # field emptied on a page isn't set at all).
            # Under a new name all sets already, a changed value is written even at the default where the old name
            # is set (in all, a group, a host or a file): left out, that value would apply instead.
            pinned = name in old_name and key == name and name in config.stored and (
                old_name[name] in config.stored or self._host_sets(config, old_name[name]))
            if is_default(value, f.default) and name != "admin_user" and not pinned:
                continue
            if name in TEMPLATE_FIELDS and isinstance(value, str) and re.match(f.ui_pattern or "(?!)", value):
                all_vars[key] = value
            else:
                all_vars[key] = _mark(value)
        if "admin_user" not in all_vars:
            # The servers' ansible_user refers to it, and the role default isn't there when Ansible logs in: a first
            # setup that left the field at its default writes the default.
            all_vars["admin_user"] = _mark(self.schema.by_name["admin_user"].default)

        if (extra_keys := self.extra_keys(config)) is not MISSING:
            all_vars["admin_extra_ssh_keys"] = extra_keys if extra_keys is None else _mark(extra_keys)
        all_vars["webui_authorize_ui_key"] = _mark(config.authorize_ui_key)

        # Secrets come from the Vault, by name (templates, not values); a reference set by hand stays (see
        # secret_reference).
        for name, vault_name in (("admin_password", "vault_admin_password"),
                                 ("pve_api_token_id", "vault_pve_api_token_id"),
                                 ("pve_api_token_secret", "vault_pve_api_token_secret"), *OPTIONAL_SECRETS.items()):
            if (reference := self.secret_reference(config, name, vault_name)) is not MISSING:
                all_vars[name] = reference

        # The UI's own SSH key and known_hosts, for the Proxmox node and the servers.
        all_vars["ansible_ssh_private_key_file"] = str(s.ssh_key)
        all_vars["ansible_ssh_common_args"] = f"-o UserKnownHostsFile={s.known_hosts} -o StrictHostKeyChecking=yes"
        all_vars["provision_known_hosts_file"] = str(s.known_hosts)
        all_vars["ssh_known_hosts_file"] = str(s.known_hosts)

        # Firewall rules for every server plus each server's own: a host's firewall_allow would replace the
        # group's, so the inventory combines them per host (the UI's template). What the playbooks read changes only
        # with rules changed on a page: else every firewall variable stays as read, all's and each server's (rules
        # set by hand, the UI's template under either name, leftovers nothing reads). Rules for every server changed
        # on the Hardening page are the UI's from then on, with each server's own; a server's own rules changed on
        # the Servers page start the UI's template only where all has no rules at all (none for every server, as
        # the Hardening page shows).
        common_rules = config.values.get("firewall_allow", MISSING)
        read_rules = common_rules_read(config.stored)
        common_changed = not (same(common_rules, read_rules) if read_rules is not MISSING
                              else common_rules is MISSING)
        hosts_changed = any(self._host_rules_changed(config, srv) for srv in config.servers)
        rewrite = common_changed or (hosts_changed and _firewall_name(config.stored) is None)
        if rewrite:
            rules = [] if common_rules in (MISSING, None) else common_rules
            if rules or any(srv.get("firewall_ports") for srv in config.servers) or _firewall_name(config.stored):
                all_vars["webui_firewall_allow"] = _mark(rules)
                all_vars["firewall_allow"] = "{{ webui_firewall_allow + (webui_firewall_allow_host | default([])) }}"

        hosts: dict[str, Any] = {}
        for srv in config.servers:
            stored = config.stored_hosts.get(str(srv["name"])) or {}
            host: dict[str, Any] = {}
            # A server on DHCP may have no address here: then the playbooks ask its guest agent. An address as read
            # (null or a number too) is written back as it was.
            read_address = stored.get("ansible_host", MISSING)
            if _same_shown(srv.get("ansible_host"), read_address):
                host["ansible_host"] = read_address
            elif srv.get("ansible_host"):
                host["ansible_host"] = _mark(srv["ansible_host"])
            for var in SERVER_HOST_VARS:
                _put(host, stored, var, srv.get(var),
                     srv.get(var) not in (None, "", []) and not (var == "net_mode" and srv[var] == "static"))
            for var in SERVER_TEXT_VARS:
                _put(host, stored, var, srv.get(var), bool(srv.get(var)))
            for var, value in (srv.get("kept") or {}).items():
                host.setdefault(var, value)  # set by hand, as it was
            self._put_gateway(host, stored, srv)
            self._put_host_rules(host, stored, srv, config, rewrite)
            # The variables the UI has no column for, set by hand: kept as written.
            for var, value in stored.items():
                if var not in (*SERVER_HOST_VARS, *SERVER_TEXT_VARS, *SERVER_UI_VARS):
                    host.setdefault(var, value)
            hosts[str(srv["name"])] = host  # a host name (checked against the roles' pattern)

        children: dict[str, Any] = {}
        nodes_group = self._nodes_group(config)
        if nodes_group:
            children["proxmox_nodes"] = nodes_group
        # The servers' group: its vars as read (the UI's two where they aren't set), the servers, the clusters and
        # its other children as read.
        read_groups = [config.stored_children.get(g) for g in reversed(SERVER_GROUPS)]
        read_groups = [g for g in read_groups if isinstance(g, dict)]
        group_vars: dict[str, Any] = {}
        other_children: dict[str, Any] = {}
        for body in read_groups:
            if isinstance(body.get("vars"), dict):
                group_vars.update(body["vars"])
            if isinstance(body.get("children"), dict):
                other_children.update({k: v for k, v in body["children"].items() if k not in config.cluster_groups})
        group_vars.setdefault("ansible_user", "{{ admin_user }}")
        # Sudo needs it once the first baseline run removes passwordless sudo (the default).
        group_vars.setdefault("ansible_become_password", "{{ vault_admin_password }}")
        children["servers"] = {"vars": group_vars, "hosts": hosts}
        clusters = self._cluster_groups(config)
        server_children = {**other_children, **{f"k8s_{c.name}": clusters[f"k8s_{c.name}"] for c in config.clusters
                                                if c.under_servers}}
        if server_children:
            children["servers"]["children"] = server_children
        children.update({f"k8s_{c.name}": clusters[f"k8s_{c.name}"] for c in config.clusters if not c.under_servers})
        # Other groups of all, set by hand: as read.
        for group, body in config.stored_children.items():
            if group not in ("proxmox_nodes", *SERVER_GROUPS) and group not in config.cluster_groups:
                children.setdefault(group, body)
        # The variables of all the UI has no field for, set by hand, are kept as written (and old names the UI no
        # longer reads beside the new ones): a template elsewhere may use them.
        managed = {*self.schema.by_name, *UI_VARS, *OPTIONAL_SECRETS,
                   *(old for old, new in OLD_NAMES.items() if new not in config.stored)} - set(FIREWALL_VARS)
        if rewrite:
            managed.update(FIREWALL_VARS)  # the UI's rules now (else every firewall variable stays as read)
        for name, value in config.stored.items():
            if name not in all_vars and name not in managed:
                all_vars[name] = value
        return {"all": {"vars": all_vars, "children": children,
                        **{k: v for k, v in config.stored_top.items() if k not in ("vars", "children")}}}

    def rules_turned_on(self, config: Config) -> dict[str, Any]:
        """The servers whose own rules a save would change what the playbooks read for, though they weren't changed
        on the page (a server's own rules left over, which nothing read, turned on by the UI's template; its own
        firewall_allow or ufw_allow hidden by all's), with what each reads before and after (firewall_read). Rules for
        every server changed on the Hardening page apply to every server that read all's before: that isn't
        counted."""
        before_group = _servers_group_vars(config.stored_children)
        after = self.inventory(config)["all"]
        after_group = _servers_group_vars(after["children"])
        after_hosts = after["children"]["servers"]["hosts"]
        found: dict[str, Any] = {}
        for srv in config.servers:
            name = str(srv["name"])
            stored = config.stored_hosts.get(name)
            if stored is None or self._host_rules_changed(config, srv):
                continue  # new, or its rules changed on the page: they are what the user saved
            before = [stored, before_group, config.stored]
            now_levels = [after_hosts.get(name) or {}, after_group, after["vars"]]
            was, now = firewall_read(before), firewall_read(now_levels)
            variables = [[_as_read({n: level[n] for n in FIREWALL_RULE_VARS if n in level}) for level in levels]
                         for levels in (before, now_levels)]
            if all(firewall_certain(level.get(n, MISSING)) for level in (*before, *now_levels)
                   for n in FIREWALL_RULE_VARS):
                changed = was != now
            else:
                # A template set by hand (or a value that isn't a list) may read any of them: any firewall variable
                # the server sets, or its group's, set, changed or moved by the save counts as a change. A change of
                # all's alone is the rules for every server, as for any server.
                changed = variables[0][:2] != variables[1][:2] or (
                    bool(variables[0][0] or variables[1][0]) and variables[0] != variables[1])
            if changed:
                found[name] = (was, now)
        return found

    @staticmethod
    def _host_rules_changed(config: Config, srv: dict[str, Any]) -> bool:
        """Whether a server's own rules differ from those read for it (a new server's: whether it has any)."""
        stored = config.stored_hosts.get(str(srv["name"])) or {}
        read = stored.get(host_rules_name(config.stored, stored), MISSING)
        rules = srv.get("firewall_ports")
        return bool(rules) if read is MISSING else not same(rules, read)

    def _put_host_rules(self, host: dict[str, Any], stored: dict[str, Any], srv: dict[str, Any], config: Config,
                        rewrite: bool) -> None:
        """A server's own rules: as read while unchanged (and every leftover with them); changed, under the name
        the rules for every server read them by. The UI's template, written again, reads webui_firewall_allow_host:
        each server's rules move there."""
        name = "webui_firewall_allow_host" if rewrite else host_rules_name(config.stored, stored)
        read = stored.get(host_rules_name(config.stored, stored), MISSING)
        rules = srv.get("firewall_ports")
        if not rewrite:
            for var in ("webui_firewall_allow_host", "webui_ufw_allow_host"):
                if var in stored:
                    host[var] = stored[var]
            if not self._host_rules_changed(config, srv):
                return
            host.pop(name, None)
        if read is not MISSING and same(rules, read):
            host[name] = read
        elif rules:
            host[name] = _mark(rules)

    @staticmethod
    def _put_gateway(host: dict[str, Any], stored: dict[str, Any], srv: dict[str, Any]) -> None:
        """net_gateway on the first card: as read while the extra cards are; an extra card with the default route
        replaces the group's gateway there with "" (as read if it was already)."""
        if "net_gateway" in host:
            return  # kept with extra cards the field can't show
        nics = srv.get("vm_extra_nics")
        read_nics = stored.get("vm_extra_nics", MISSING)
        if same(nics, read_nics) if read_nics is not MISSING else nics in (None, []):
            if "net_gateway" in stored:
                host["net_gateway"] = stored["net_gateway"]  # the cards as read: the gateway too
            return
        if isinstance(nics, list) and any(isinstance(nic, dict) and nic.get("gateway") for nic in nics):
            host["net_gateway"] = stored["net_gateway"] if stored.get("net_gateway") == "" else ""
        elif stored.get("net_gateway", "") != "":
            host["net_gateway"] = stored["net_gateway"]  # set by hand, not the "" an earlier card's route needed

    def ssh_changed(self, config: Config, name: str) -> bool:
        """Whether the SSH limit or sources (name, the field's) differs from what all's vars set (under either name;
        not set: the default)."""
        old = {new: old for old, new in OLD_NAMES.items()}[name]
        read = name if name in config.stored else old if old in config.stored else None
        if read is None:
            return name in config.values and not is_default(config.values[name], self.schema.by_name[name].default)
        return name not in config.values or not same(config.values[name], config.stored[read])

    def ssh_problems(self, config: Config) -> dict[str, str]:
        """Why a changed SSH limit or sources can't be saved, by field: the web UI writes it in all's vars, under
        the name that keeps a server's own value applying (_ssh_name), and can't be sure what the playbooks read
        if either name is set by hand where that write doesn't reach or would hide a server's own (a group's vars
        in hosts.yml or group_vars/; a host's under the old name where all sets the new one, a template too), or in a
        file next to the inventory it can't read."""
        problems: dict[str, str] = {}
        for old, name in OLD_NAMES.items():
            if not self.ssh_changed(config, name):
                continue
            what = "SSH sources" if name.endswith("sources") else "SSH limit"
            names = (name, old)
            places, unreadable = self.vars_places(config)
            groups = [(place, var) for place, level, found in places for var in names if level == "group"
                      and var in found]
            hidden = [(place, old) for place, level, found in places if level == "host" and old in found
                      and self._ssh_name(config, name, old) == name]
            if groups or hidden:
                place, var = (groups or hidden)[0]
                problems[name] = (
                    f"The {what} is also set by hand in {place} ({var}), which the playbooks read instead of the value "
                    f"saved here for the servers it applies to" if groups else
                    f"A server sets its own {what} by hand in {place} under the name before 0.7.0 ({var}), which "
                    f"{name} in all's vars would hide"
                    + (" (it is a template set by hand now, which may read it)" if templated(config.stored[name])
                       else "")) + ". Change it there, or remove it there and save it here."
            elif unreadable:
                problems[name] = (f"{unreadable[0]} can't be read, so the web UI can't tell whether it sets the "
                                  f"{what} ({name} or {old}). Fix or change it there.")
        return problems

    def _ssh_name(self, config: Config, name: str, old: str) -> str:
        """The variable of all a value of the SSH limit or sources is written under (name, or old, its name before
        0.7.0), so every server reads it except one that sets its own (under either name), as before the save. The
        name all sets: name if it does (it already hides old wherever it is set), else old. If all sets neither,
        old where a host sets old (all's name would hide that), else name. A group's own value (where all's
        doesn't reach) is refused before a save (ssh_problems)."""
        if name in config.stored:
            return name
        if old in config.stored or self._host_sets(config, old):
            return old
        return name

    def _host_sets(self, config: Config, var: str) -> bool:
        return any(level == "host" and var in found for _, level, found in self.vars_places(config)[0])

    def vars_places(self, config: Config) -> tuple[list[tuple[str, str, set[str]]], list[str]]:
        """Where the inventory sets variables besides all's vars: (place, "host" or "group", the variables it sets)
        for each host and group in hosts.yml (the servers too) and each file in host_vars/ and group_vars/ next to
        it, as Ansible reads them (a name with .yml, .yaml, .json or no extension, or a folder of them at any depth;
        not the web UI's own Vault); and the places that can't be read (an encrypted file too)."""
        places: list[tuple[str, str, set[str]]] = []
        unreadable: list[str] = []

        def names(value: Any) -> set[str]:
            return {str(k) for k in value} if isinstance(value, dict) else set()

        def walk(group: str, body: Any) -> None:
            if not isinstance(body, dict):
                return
            if isinstance(body.get("vars"), dict) and group != "all":
                places.append((f"hosts.yml (group {group}'s vars)", "group", names(body["vars"])))
            for host, host_vars in (body.get("hosts") or {}).items() if isinstance(body.get("hosts"), dict) else ():
                places.append((f"hosts.yml (host {host} in group {group})", "host", names(host_vars)))
            for child, child_body in ((body.get("children") or {}).items()
                                      if isinstance(body.get("children"), dict) else ()):
                walk(str(child), child_body)

        walk("all", {"hosts": config.stored_top.get("hosts"), "children": config.stored_children})
        base = self.settings.inventory_file.parent
        for kind, level in (("host_vars", "host"), ("group_vars", "group")):
            folder = base / kind
            for path in self._vars_files(folder, unreadable):
                if path == self.settings.vault_file:
                    continue
                place = str(path.relative_to(base))
                try:
                    data = load_yaml(path.read_text(encoding="utf-8"))
                except (OSError, UnicodeDecodeError, yaml.YAMLError):
                    unreadable.append(place)
                    continue
                if data is not None and not isinstance(data, dict):
                    unreadable.append(place)  # an encrypted file, say
                    continue
                places.append((place, level, names(data)))
        return places, unreadable

    @staticmethod
    def _vars_files(folder: Path, unreadable: list[str]) -> list[Path]:
        """The vars files in host_vars/ or group_vars/ as Ansible finds them: named with .yml, .yaml, .json or no
        extension, in the folder or in a folder in it at any depth (hidden ones and backups~ left out). A folder
        that can't be listed goes to unreadable."""
        found: list[Path] = []

        def visit(directory: Path) -> None:
            try:
                entries = sorted(directory.iterdir())
            except OSError:
                unreadable.append(str(directory.relative_to(folder.parent)))
                return
            for entry in entries:
                if entry.name.startswith(".") or entry.name.endswith("~"):
                    continue
                if entry.is_dir():
                    visit(entry)
                elif entry.suffix in ("", ".yml", ".yaml", ".json"):
                    found.append(entry)

        if folder.is_dir():
            visit(folder)
        return found

    def _nodes_group(self, config: Config) -> dict[str, Any]:
        """proxmox_nodes: one host per node with an SSH address, named like the node (a host name, checked against
        the roles' pattern): build-installer and provisioning reach each node the servers use through it, as
        pve_ssh_user. A node's address and user as read stay while unchanged (null too), and so do its other vars
        and the group's own vars and children."""
        read = config.stored_children.get("proxmox_nodes")
        read = read if isinstance(read, dict) else {}
        read_hosts = read.get("hosts") if isinstance(read.get("hosts"), dict) else {}
        # pve_ssh_user as it is written: a template read from the inventory and kept stays one (Ansible fills it in
        # for the node as for pve_ssh_user), anything else is !unsafe.
        ssh_user = config.values.get("pve_ssh_user") or self.schema.by_name["pve_ssh_user"].default
        user = _mark(ssh_user if isinstance(ssh_user, str) else str(ssh_user))
        user_read = config.stored.get("pve_ssh_user", MISSING)
        user_kept = (same(config.values["pve_ssh_user"], user_read) if "pve_ssh_user" in config.values
                     else user_read is MISSING)
        nodes: dict[str, Any] = {}
        for name, address in sorted(config.node_addresses.items()):
            node_read = read_hosts.get(name, MISSING)
            node: dict[str, Any] = dict(node_read) if isinstance(node_read, dict) else {}
            address_read = node.get("ansible_host", MISSING)
            address_kept = node_read is not MISSING and (_same_shown(address, address_read)
                                                         or (not address and address_read is MISSING))
            if address_kept and user_kept:
                nodes[name] = node_read  # as read
                continue
            if not address_kept:
                if not address:
                    continue
                node["ansible_host"] = _mark(address)
            if not (user_kept and "ansible_user" in node):
                node["ansible_user"] = user
            nodes[name] = node
        group = {k: v for k, v in read.items() if k != "hosts"}
        if nodes:
            group["hosts"] = nodes
        return group

    def _cluster_groups(self, config: Config) -> dict[str, Any]:
        """The k8s_<cluster> groups: the fields' values (unsafe, left out at the role default), what was set by
        hand as it was, and the members from the servers' k8s_cluster and k8s_role."""
        defaults = {f.name: f.default for f in self.schema.cluster_fields}
        groups: dict[str, Any] = {}
        for cluster in config.clusters:
            variables: dict[str, Any] = dict(cluster.extra_vars)
            for name, value in cluster.values.items():
                variables.pop(name, None)
                if name in cluster.stored and same(value, cluster.stored[name]):
                    variables[name] = cluster.stored[name]  # as read, even at the role default
                elif value is not None and not is_default(value, defaults.get(name)):
                    variables[name] = _mark(value)
            body: dict[str, Any] = {"vars": variables} if variables else {}
            members: dict[str, Any] = {}
            for kind, role in MEMBER_GROUPS.items():
                hosts = {str(s["name"]): cluster.member_host_vars.get(str(s["name"])) or {} for s in config.servers
                         if s.get("k8s_cluster") == cluster.name and s.get("k8s_role") == role}
                hosts.update(cluster.other_members.get(kind) or {})
                group: dict[str, Any] = {}
                if cluster.member_vars.get(kind):
                    group["vars"] = cluster.member_vars[kind]
                group["hosts"] = hosts
                members[f"k8s_{cluster.name}_{kind}"] = group
            body["children"] = {**members, **cluster.other_children}
            groups[f"k8s_{cluster.name}"] = body
        return groups

    def node_user(self, config: Config) -> str:
        """The user the playbooks and the UI log in to the Proxmox node as (pve_ssh_user, root by default)."""
        return str(config.values.get("pve_ssh_user") or self.schema.by_name["pve_ssh_user"].default)

    def host_names(self) -> set[str]:
        """Every host and group name, for checking --limit."""
        config = self.load()
        names = {"all", "servers", "proxmox_nodes", "ungrouped"}
        names.update(s["name"] for s in config.servers)
        for cluster in config.clusters:
            names.update(f"k8s_{cluster.name}{suffix}" for suffix in ("", "_servers", "_agents"))
        names.update(name for name, address in config.node_addresses.items() if address)
        return names
