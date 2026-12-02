"""Filters for a Kubernetes node's firewall: the rules k3s needs between a cluster's members, and the rules a
member still has from an earlier run that the cluster no longer needs (a member that left, a changed address).

A rule is {"port", "proto", "from", "comment"}: port a number or a range "a:b", proto tcp or udp, from an IPv4
address or network. The cluster's own rules are IPv4 only (k3s uses its members' IPv4 addresses): "any" in
k8s_api_sources becomes 0.0.0.0/0, any IPv4 address, so neither firewall opens a k3s port over IPv6. An IPv6 source
comes only from firewall_allow, whose rules a member keeps. tests/fuzz/fuzz_kubernetes_node.py checks the properties
described below.
"""

import re

DOCUMENTATION = """
name: kubernetes_node
short_description: The firewall rules between the members of a k3s cluster
description: See the module docstring and roles/kubernetes_node/tasks/firewall.
"""

# What `ufw show added` prints for a rule this role added: "ufw allow from <addr> to any port <port> proto <proto>
# comment '<comment>'", or "ufw allow <port>/<proto> comment '<comment>'" for one from anywhere.
_UFW_RULE = re.compile(
    r"^ufw allow (?:from (?P<from>\S+) to any port (?P<port>[0-9]+(?::[0-9]+)?) proto (?P<proto>tcp|udp)"
    r"|(?P<any_port>[0-9]+(?::[0-9]+)?)/(?P<any_proto>tcp|udp)) comment '(?P<comment>[^']*)'$"
)
# What `firewall-cmd --list-rich-rules` prints for one: the rich rule k8s_firewalld_rule renders.
# A line of UFW's /etc/ufw/user6.rules for an IPv6 rule from anywhere (::/0) with a comment: `ufw show added` prints
# it as "ufw allow <port>/<proto> ...", the same as the IPv4 rule from 0.0.0.0/0, so only this file tells them apart.
_UFW6_ANY = re.compile(
    r"^### tuple ### allow (?P<proto>tcp|udp) (?P<port>[0-9]+(?::[0-9]+)?) ::/0 any ::/0 in comment=(?P<hex>[0-9a-f]+)$"
)
_RICH_RULE = re.compile(
    r'^rule (?:family="ipv[46]" source address="(?P<from>[^"]+)" )?port port="(?P<port>[0-9]+(?:-[0-9]+)?)"'
    r' protocol="(?P<proto>tcp|udp)" accept$'
)


# What "any" in k8s_api_sources becomes: any IPv4 address. UFW then adds no IPv6 copy, and firewalld gets an ipv4 rule.
_IPV4_ANY = "0.0.0.0/0"


def _text(value):
    return "" if value is None else str(value).strip()


def k8s_node_addresses(members, hostvars):
    """Each member ({"host", "role"}) with its "address": the host's k8s_node_ip, else its ansible_host, else its
    inventory name."""
    found = []
    for m in members:
        host = _text(m.get("host"))
        values = hostvars.get(host, {})
        address = _text(values.get("k8s_node_ip")) or _text(values.get("ansible_host")) or host
        found.append({**m, "address": address})
    return found


def k8s_sysctl_conflicts(wanted, others):
    """The keys of wanted that others (another role's sysctl settings) set to a different value; a key others sets to
    None is left out there, so it's no conflict."""
    return sorted(k for k, v in wanted.items() if others.get(k) is not None and _text(others[k]) != _text(v))


def k8s_firewall_rules(members, me, api_sources, flannel_port, comment, pod_cidr=""):
    """The rules one member needs, from the cluster's members ([{"host", "address", "role"}], role "server" or
    "agent") and this member's host name: the flannel port (udp) and the kubelet's 10250/tcp from every other
    member; on a server also 6443/tcp from every other member and each of api_sources ("any" as 0.0.0.0/0, IPv4
    only), and etcd's 2379:2380/tcp from the other servers. With pod_cidr (the pod network), the kubelet's port
    from it on a member and the API's on a server too. Never from this member itself, never twice, sorted."""
    mine = [m for m in members if _text(m.get("host")) == _text(me)]
    server = bool(mine) and _text(mine[0].get("role")) == "server"
    others = [m for m in members if _text(m.get("host")) != _text(me)]
    wanted = set()
    for m in others:
        address = _text(m.get("address"))
        wanted.add((_text(flannel_port), "udp", address))
        wanted.add(("10250", "tcp", address))
        if server:
            wanted.add(("6443", "tcp", address))
            if _text(m.get("role")) == "server":
                wanted.add(("2379:2380", "tcp", address))
    if server:
        for source in api_sources or []:
            wanted.add(("6443", "tcp", _IPV4_ANY if _text(source) == "any" else _text(source)))
    if mine and _text(pod_cidr):
        wanted.add(("10250", "tcp", _text(pod_cidr)))
        if server:
            wanted.add(("6443", "tcp", _text(pod_cidr)))
    return [{"port": p, "proto": pr, "from": f, "comment": comment} for p, pr, f in sorted(wanted)]


def k8s_ufw_stale(lines, rules, comment, rules6=None):
    """The rules in `ufw show added` (its lines) that carry this role's comment but aren't in rules: each as the
    arguments of the `ufw delete` that removes it, which names the rule as it was added. `ufw show added` prints a
    rule from anywhere, IPv4 (0.0.0.0/0), IPv6 (::/0) or both ("any"), as "ufw allow <port>/<proto>"; rules6, the
    lines of /etc/ufw/user6.rules, says which of those have an IPv6 copy. The cluster's rules are IPv4 only, so an
    IPv6 copy with the role's comment is stale on its own: it is removed ("from ::/0"), and the IPv4 rule stays."""
    wanted = {(_text(r.get("port")), _text(r.get("proto")), _text(r.get("from"))) for r in rules}
    stale = []
    gone = set()
    for line in lines or []:
        found = _UFW_RULE.match(_text(line))
        if not found or found["comment"] != comment:
            continue
        if found["any_port"]:
            if (found["any_port"], found["any_proto"], _IPV4_ANY) not in wanted:
                stale.append(["delete", "allow", f'{found["any_port"]}/{found["any_proto"]}'])
                gone.add((found["any_port"], found["any_proto"]))
        elif (found["port"], found["proto"], found["from"]) not in wanted:
            stale.append(["delete", "allow", "from", found["from"], "to", "any", "port", found["port"],
                          "proto", found["proto"]])
    for line in rules6 or []:
        found = _UFW6_ANY.match(_text(line))
        if not found or (found["port"], found["proto"]) in gone or _unhex(found["hex"]) != comment:
            continue
        stale.append(["delete", "allow", "from", "::/0", "to", "any", "port", found["port"], "proto", found["proto"]])
        gone.add((found["port"], found["proto"]))
    return stale


def _unhex(text):
    """A comment as UFW keeps it in its rules files: the UTF-8 bytes in hex."""
    try:
        return bytes.fromhex(text).decode("utf-8")
    except ValueError:
        return None


def k8s_firewalld_rule(rule):
    """The firewalld rich rule for one rule, as firewall-cmd --list-rich-rules prints it ("any", which only
    firewall_allow has, has no family and no source; the cluster's own "any" is 0.0.0.0/0, an ipv4 rule; a source
    with a colon is IPv6, as roles/firewall writes it)."""
    port = _text(rule.get("port")).replace(":", "-")
    source = _text(rule.get("from"))
    family = "ipv6" if ":" in source else "ipv4"
    head = "rule " if source == "any" else f'rule family="{family}" source address="{source}" '
    return f'{head}port port="{port}" protocol="{_text(rule.get("proto"))}" accept'


def k8s_firewalld_stale(rich_rules, rules, ports, keep):
    """The rich rules in firewall-cmd --list-rich-rules (rich_rules) on one of the cluster's ports (ports, as
    "port/proto" with "a-b" ranges) from a source address that rules don't allow: rich rules carry no comment, so the
    role owns the k3s ports on a member. A rich rule in keep (firewall_allow's) stays. So does nothing else on those
    ports: an ipv6 rule, or one without a family (an earlier run's "any", open over IPv6 too), is removed."""
    wanted = {k8s_firewalld_rule(r) for r in rules} | {_text(k) for k in keep or []}
    owned = {_text(p) for p in ports or []}
    stale = []
    for rich in rich_rules or []:
        rich = _text(rich)
        found = _RICH_RULE.match(rich)
        if not found or f'{found["port"]}/{found["proto"]}' not in owned or rich in wanted:
            continue
        stale.append(rich)
    return stale


class FilterModule:
    def filters(self):
        return {
            "k8s_node_addresses": k8s_node_addresses,
            "k8s_sysctl_conflicts": k8s_sysctl_conflicts,
            "k8s_firewall_rules": k8s_firewall_rules,
            "k8s_ufw_stale": k8s_ufw_stale,
            "k8s_firewalld_rule": k8s_firewalld_rule,
            "k8s_firewalld_stale": k8s_firewalld_stale,
        }
