"""Reads and writes the inventory and the Vault in the data directory.

The inventory (inventory/hosts.yml) is an ordinary Ansible inventory: the same playbooks can use it from the
command line (with the Vault password file). Every value a user typed is written with the ``!unsafe`` tag, so
Ansible never treats it as a template, whatever it contains; only the few templates the UI itself writes
(such as ``admin_password: "{{ vault_admin_password }}"``) are plain strings, and so is a keys URL with the
``{{ github_user }}`` placeholder, whose pattern lets no other template text through. A value read from the
inventory and kept as it was (a setting no save changed) is written back in the form it was read in: a template
written by hand stays a template, text tagged ``!unsafe`` stays ``!unsafe`` (readings.Plain and readings.ReadUnsafe),
and it stays even at the role default. The variables of all and of each server that the UI has no field for are
written back as they were read (Config.stored, Config.stored_hosts), and so are rules for every server set by hand
(hand_firewall) until a page changes them.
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
OLD_NAMES = {"ufw_ssh_limit": "firewall_ssh_limit", "ufw_ssh_sources": "firewall_ssh_sources"}
# The servers' group, and its name before 0.7.0: an older inventory is read from it and written back as servers.
SERVER_GROUPS = ("servers", "ubuntu_servers")


def hand_firewall(config: "Config") -> str | None:
    """The variable holding the rules for every server set by hand, as read: firewall_allow (or ufw_allow, its name
    before 0.7.0) unless it is the UI's own template, written untagged. A copy tagged !unsafe isn't the UI's: it is
    text the playbooks never fill in."""
    name = next((n for n in ("firewall_allow", "ufw_allow") if n in config.stored), None)
    if name is None:
        return None
    value = config.stored[name]
    return None if isinstance(value, Plain) and UI_FIREWALL_ALLOW.match(value) else name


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
        path = self.settings.inventory_file
        if not path.exists():
            return config
        inventory = load_yaml(path.read_text()) or {}
        top = inventory.get("all", {}) or {}
        all_vars = top.get("vars", {}) or {}
        children = top.get("children", {}) or {}
        config.stored = dict(all_vars)
        for old, new in OLD_NAMES.items():
            if old in all_vars and new not in all_vars:
                all_vars[new] = all_vars[old]
        for name in self.schema.by_name:
            if name in all_vars and not self.schema.by_name[name].vault:
                config.values[name] = all_vars[name]
        # The rules for every server are kept apart from each server's own (see save), under either name. A
        # firewall_allow (or ufw_allow) other than the UI's template was set by hand: those are the rules. Without
        # either, the playbooks read none (the UI's own variables alone are left over and read by nothing).
        combined = hand_firewall(config)
        config.values.pop("firewall_allow", None)
        if combined:
            config.values["firewall_allow"] = all_vars[combined]
        elif any(name in all_vars for name in ("firewall_allow", "ufw_allow")):
            kept = next((name for name in ("webui_firewall_allow", "webui_ufw_allow") if name in all_vars), None)
            config.values["firewall_allow"] = all_vars[kept] if kept else []
        config.authorize_ui_key = all_vars.get("webui_authorize_ui_key", True)
        keys = config.values.get("admin_extra_ssh_keys")
        if keys is None or isinstance(keys, list):
            # The UI's own key is added at every save (if authorized), so the field shows only the others.
            ui_key = self.ui_public_key()
            config.values["admin_extra_ssh_keys"] = [k for k in keys or []
                                                     if not (ui_key and isinstance(k, str) and k.strip() == ui_key)]
        nodes = ((children.get("proxmox_nodes") or {}).get("hosts") or {})
        for name, node in nodes.items():
            address = (node or {}).get("ansible_host", "")
            config.node_addresses[str(name)] = address if isinstance(address, str) else str(address)
        hosts: dict[str, Any] = {}
        for group in SERVER_GROUPS:
            for name, host in ((children.get(group) or {}).get("hosts") or {}).items():
                hosts.setdefault(name, host)
        for name, host in hosts.items():
            host = host or {}
            address = host.get("ansible_host", "")
            server = {"name": str(name), "ansible_host": address if isinstance(address, str) else str(address)}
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
            server["firewall_ports"] = host.get("webui_firewall_allow_host", host.get("webui_ufw_allow_host", []))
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

    def save(self, config: Config) -> None:
        """Writes the whole inventory and the Vault from config."""
        s = self.settings
        all_vars: dict[str, Any] = {}
        for name, f in self.schema.by_name.items():
            if f.vault or name not in config.values:
                continue
            value = config.values[name]
            if name in ("firewall_allow", "admin_extra_ssh_keys"):
                continue
            # A value no save changed is written back as it was read, even at the role default (it may be there to
            # override a value set elsewhere, such as a host's ufw_ssh_limit).
            if name in config.stored and same(value, config.stored[name]):
                all_vars[name] = config.stored[name]
                continue
            # Values changed to the role default are left out, so a new release's default applies; admin_user is
            # always written because the inventory's ansible_user refers to it. A null is written only as read (a
            # field emptied on a page isn't set at all).
            if is_default(value, f.default) and name != "admin_user":
                continue
            if name in TEMPLATE_FIELDS and isinstance(value, str) and re.match(f.ui_pattern or "(?!)", value):
                all_vars[name] = value
            else:
                all_vars[name] = _mark(value)

        extra_keys = config.values.get("admin_extra_ssh_keys")
        stored_keys = config.stored.get("admin_extra_ssh_keys")
        if extra_keys is None or isinstance(extra_keys, list):
            extra_keys = list(extra_keys or [])
            ui_key = self.ui_public_key()
            if ui_key and ui_key_wanted(config):
                extra_keys = [ui_key, *[k for k in extra_keys if k != ui_key]]
            if isinstance(stored_keys, list) and extra_keys == stored_keys:
                all_vars["admin_extra_ssh_keys"] = stored_keys  # the same keys as read (an empty list too)
            elif extra_keys:
                all_vars["admin_extra_ssh_keys"] = _mark(extra_keys)
        else:
            # Set by hand as something other than a list of keys (a template): kept as it was, without the UI's key.
            all_vars["admin_extra_ssh_keys"] = _mark(extra_keys)
        all_vars["webui_authorize_ui_key"] = _mark(config.authorize_ui_key)

        # Secrets come from the Vault, by name (templates, not values).
        all_vars["admin_password"] = "{{ vault_admin_password }}"  # noqa: S105
        all_vars["pve_api_token_id"] = "{{ vault_pve_api_token_id }}"  # noqa: S105
        all_vars["pve_api_token_secret"] = "{{ vault_pve_api_token_secret }}"  # noqa: S105
        for name, vault_name in OPTIONAL_SECRETS.items():
            if config.secret_is_set(vault_name):
                all_vars[name] = "{{ " + vault_name + " }}"
            elif name in config.stored and config.stored[name] != "{{ " + vault_name + " }}":
                all_vars[name] = config.stored[name]  # set by hand (another Vault variable, say): kept as written

        # The UI's own SSH key and known_hosts, for the Proxmox node and the servers.
        all_vars["ansible_ssh_private_key_file"] = str(s.ssh_key)
        all_vars["ansible_ssh_common_args"] = f"-o UserKnownHostsFile={s.known_hosts} -o StrictHostKeyChecking=yes"
        all_vars["provision_known_hosts_file"] = str(s.known_hosts)
        all_vars["ssh_known_hosts_file"] = str(s.known_hosts)

        # Firewall rules for every server plus each server's own: a host's firewall_allow would replace the
        # group's, so the inventory combines them per host. Rules set by hand (a firewall_allow or ufw_allow other
        # than the UI's template) are kept as written, without the servers' own, until they are changed on a page.
        common_rules = config.values.get("firewall_allow")
        hand = hand_firewall(config)
        firewall_kept = hand is not None and same(common_rules, config.stored[hand])
        if not firewall_kept:
            if common_rules is None or isinstance(common_rules, list):
                common_rules = list(common_rules or [])
            if common_rules or any(srv.get("firewall_ports") for srv in config.servers):
                all_vars["webui_firewall_allow"] = _mark(common_rules)
                all_vars["firewall_allow"] = "{{ webui_firewall_allow + (webui_firewall_allow_host | default([])) }}"

        hosts: dict[str, Any] = {}
        for srv in config.servers:
            stored = config.stored_hosts.get(str(srv["name"])) or {}
            host: dict[str, Any] = {}
            # A server on DHCP may have no address here: then the playbooks ask its guest agent.
            _put(host, stored, "ansible_host", srv.get("ansible_host"), bool(srv.get("ansible_host")))
            for var in SERVER_HOST_VARS:
                _put(host, stored, var, srv.get(var),
                     srv.get(var) not in (None, "", []) and not (var == "net_mode" and srv[var] == "static"))
            for var in SERVER_TEXT_VARS:
                _put(host, stored, var, srv.get(var), bool(srv.get(var)))
            for var, value in (srv.get("kept") or {}).items():
                host.setdefault(var, value)  # set by hand, as it was
            # An extra card with the default route replaces the group's gateway on net0; with the cards as they were
            # read, the gateway is as it was too.
            nics = srv.get("vm_extra_nics")
            if isinstance(nics, list) and any(isinstance(nic, dict) and nic.get("gateway") for nic in nics):
                host["net_gateway"] = stored["net_gateway"] if stored.get("net_gateway") == "" else ""
            elif "net_gateway" in stored and same(nics, stored.get("vm_extra_nics")):
                host.setdefault("net_gateway", stored["net_gateway"])
            _put(host, stored, "webui_firewall_allow_host", srv.get("firewall_ports"), bool(srv.get("firewall_ports")))
            # The variables the UI has no column for, set by hand: kept as written.
            for var, value in stored.items():
                if var not in (*SERVER_HOST_VARS, *SERVER_TEXT_VARS, *SERVER_UI_VARS):
                    host.setdefault(var, value)
            hosts[str(srv["name"])] = host  # a host name (checked against the roles' pattern)

        children: dict[str, Any] = {}
        # One host per node with an SSH address, named like the node (a host name, checked against the roles'
        # pattern): build-installer and provisioning reach each node the servers use through it, as pve_ssh_user.
        # pve_ssh_user as it is written: a template read from the inventory and kept stays one (Ansible fills it in
        # for the node as for pve_ssh_user), anything else is !unsafe.
        ssh_user = config.values.get("pve_ssh_user") or self.schema.by_name["pve_ssh_user"].default
        user = _mark(ssh_user if isinstance(ssh_user, str) else str(ssh_user))
        nodes = {name: {"ansible_host": _mark(address), "ansible_user": user}
                 for name, address in sorted(config.node_addresses.items()) if address}
        if nodes:
            children["proxmox_nodes"] = {"hosts": nodes}
        children["servers"] = {
            "vars": {
                "ansible_user": "{{ admin_user }}",
                # Sudo needs it once the first baseline run removes passwordless sudo (the default).
                "ansible_become_password": "{{ vault_admin_password }}",
            },
            "hosts": hosts,
        }
        clusters = self._cluster_groups(config)
        if any(c.under_servers for c in config.clusters):
            children["servers"]["children"] = {f"k8s_{c.name}": clusters[f"k8s_{c.name}"] for c in config.clusters
                                               if c.under_servers}
        children.update({f"k8s_{c.name}": clusters[f"k8s_{c.name}"] for c in config.clusters if not c.under_servers})
        # The variables of all the UI has no field for, set by hand, are kept as written (and old names the UI no
        # longer reads beside the new ones): a template elsewhere may use them.
        managed = {*self.schema.by_name, *UI_VARS, *OPTIONAL_SECRETS,
                   *(old for old, new in OLD_NAMES.items() if new not in config.stored)} - set(FIREWALL_VARS)
        if not firewall_kept and ("firewall_allow" in all_vars
                                  or any(name in config.stored for name in ("firewall_allow", "ufw_allow"))):
            # The UI's rules, or rules set by hand that a page changed. Else the firewall's variables are as read:
            # rules set by hand, or the UI's own variables left over without its template, which nothing reads.
            managed.update(FIREWALL_VARS)
        for name, value in config.stored.items():
            if name not in all_vars and name not in managed:
                all_vars[name] = value
        inventory = {"all": {"vars": all_vars, "children": children}}
        header = (
            "# Written by the ubuntu-server-auto-setup web UI. Changes made here by hand are kept only if\n"
            "# the UI can read them back; secrets are in group_vars/all/vault.yml (Ansible Vault).\n"
        )
        write_private(s.inventory_file, header + dump_yaml(inventory))
        self.write_secrets(config.secrets)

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
