#!/usr/bin/env python3
"""Fuzz target: a Kubernetes node's firewall rules (roles/kubernetes_node).

Properties, for any cluster members, addresses, API sources and existing firewall rules:
- with addresses and sources the role's patterns accept, a member's rules open only the flannel port and the
  kubelet's 10250/tcp to the other members, and on a server also 6443/tcp to the other members and the API sources
  and etcd's 2379:2380/tcp to the other servers; never anything from the member itself, an agent never 6443 or etcd;
  from the pod network, the kubelet's port on every member and the API's on a server, nothing else;
- the cluster's rules are IPv4 only: every source is an IPv4 address or network, "any" in the API sources becomes
  0.0.0.0/0, and every rule renders as an ipv4 rich rule;
- every rule renders as a firewalld rich rule the role's own parser reads back, with nothing in it but the address,
  port and protocol;
- the role's rules as UFW and firewalld list them are never stale; a rule with the role's comment (UFW) or on a k3s
  port (firewalld) that the cluster doesn't need is, exactly once; a rule with another comment (UFW), on another port
  (firewalld), or one firewall_allow adds, never is. The same holds for a rule from an IPv6 address or network (the
  cluster's own rules are IPv4, but firewall_allow may add one): firewalld's is an ipv6 rich rule the role's parser
  reads back.
- the IPv6 copy (::/0, in UFW's user6.rules) of a rule from anywhere with the role's comment, as an earlier run's
  "any" left it, is always stale, exactly once, and removed on its own ("from ::/0") while the cluster still wants
  the IPv4 rule; one with another comment never is.
"""

import ipaddress
import sys

import atheris

with atheris.instrument_imports():
    import roles

K8S = roles.filter_plugin("kubernetes_node", "kubernetes_node")
VARS = roles.role_vars("kubernetes_node")
FIREWALL = roles.role_vars("firewall")
PORTS = ["8472", "51820"]


def address(fdp):
    if fdp.ConsumeIntInRange(0, 5):
        return ".".join(str(fdp.ConsumeIntInRange(0, 260)) for _ in range(4))
    return roles.from_alphabet(fdp, "0123456789./ \"'\nany", 18)


def ufw_line(rule):
    if rule["from"] in ("any", "0.0.0.0/0", "::/0"):
        return f"ufw allow {rule['port']}/{rule['proto']} comment '{rule['comment']}'"
    return f"ufw allow from {rule['from']} to any port {rule['port']} proto {rule['proto']} comment '{rule['comment']}'"


def one_input(data):
    fdp = atheris.FuzzedDataProvider(data)
    members = [{"host": f"h{i}", "role": fdp.PickValueInList(["server", "agent"]), "address": address(fdp)}
               for i in range(fdp.ConsumeIntInRange(0, 6))]
    sources = ["any" if fdp.ConsumeIntInRange(0, 3) == 0 else address(fdp) for _ in range(fdp.ConsumeIntInRange(0, 3))]
    me = fdp.PickValueInList([m["host"] for m in members] + ["nobody"])
    port = fdp.PickValueInList(PORTS)
    comment = "usas-k8s " + roles.from_alphabet(fdp, "abz09-", 8)
    if not all(roles.matches(VARS["k8s_node_ipv4_pattern"], m["address"]) for m in members):
        return
    if not all(roles.matches(VARS["k8s_node_source_pattern"], s) for s in sources):
        return
    if len({m["address"] for m in members}) != len(members):
        return

    pods = VARS["k8s_node_pod_cidr"]
    rules = K8S.k8s_firewall_rules(members, me, sources, port, comment, pods)
    sources = ["0.0.0.0/0" if s == "any" else s for s in sources]
    for r in rules:
        assert roles.matches(VARS["k8s_node_source_pattern"], r["from"]) and r["from"] != "any", r
        assert 'family="ipv4" source address=' in K8S.k8s_firewalld_rule(r), r
    mine = next((m for m in members if m["host"] == me), None)
    server = mine is not None and mine["role"] == "server"
    others = {m["address"]: m["role"] for m in members if m["host"] != me}
    for r in rules:
        assert r["comment"] == comment, r
        if r["from"] == pods and r["from"] not in sources:
            assert mine is not None and (r["port"], r["proto"]) in (
                {("10250", "tcp"), ("6443", "tcp")} if server else {("10250", "tcp")}), (r, members, me)
        elif r["from"] in others and not (r["port"] == "6443" and r["from"] in sources):
            allowed = {(port, "udp"), ("10250", "tcp")}
            if server:
                allowed.add(("6443", "tcp"))
                if others[r["from"]] == "server":
                    allowed.add(("2379:2380", "tcp"))
            assert (r["port"], r["proto"]) in allowed, (r, members, me)
        else:
            assert server and (r["port"], r["proto"]) == ("6443", "tcp") and r["from"] in sources, (r, members, me)
        assert mine is None or r["from"] != mine["address"] or r["from"] in sources, (r, me)
    assert len({(r["port"], r["proto"], r["from"]) for r in rules}) == len(rules), rules
    assert ({"port": "10250", "proto": "tcp", "from": pods, "comment": comment} in rules) == (mine is not None), rules
    if pods not in sources:
        assert ({"port": "6443", "proto": "tcp", "from": pods, "comment": comment} in rules) == server, rules
    for a, role in others.items():
        assert {"port": port, "proto": "udp", "from": a, "comment": comment} in rules, (a, rules)
        assert ({"port": "2379:2380", "proto": "tcp", "from": a, "comment": comment} in rules) == \
            (server and role == "server"), (a, rules)

    rich = [K8S.k8s_firewalld_rule(r) for r in rules]
    for text, r in zip(rich, rules, strict=True):
        found = K8S._RICH_RULE.match(text)
        assert found, text
        assert (found["from"] or "any", found["port"], found["proto"]) == (r["from"], r["port"].replace(":", "-"),
                                                                            r["proto"]), (text, r)

    # What an earlier run may have left: a rule the cluster no longer needs, one with another comment, one on a
    # port the role doesn't own (UFW: with another comment, since the role owns every rule with its own), and the
    # owner's firewall_allow rule on the kubelet's port.
    gone = {"port": fdp.PickValueInList(PORTS + ["10250", "6443", "2379:2380"]), "proto": "tcp",
            "from": address(fdp), "comment": comment}
    gone["proto"] = "udp" if gone["port"] in PORTS else "tcp"
    if fdp.ConsumeIntInRange(0, 3) == 0:
        network = fdp.ConsumeBool()
        try:  # an address, or a network (with its host bits cleared, as a source is written)
            gone["from"] = (str(ipaddress.IPv6Network(f"{roles.ipv6(fdp)}/{fdp.ConsumeIntInRange(16, 128)}",
                                                      strict=False)) if network
                            else str(ipaddress.IPv6Address(roles.ipv6(fdp))))
        except ValueError:
            return
        # The role only ever gets sources this pattern accepts (firewall_allow's are checked against it); ipaddress
        # takes more, such as a zone with a line break, which would split the made-up UFW line in two.
        if not roles.matches(FIREWALL["firewall_source_pattern"], gone["from"]):
            return
        text = K8S.k8s_firewalld_rule(gone)
        found = K8S._RICH_RULE.match(text)
        assert found and found["from"] == gone["from"] and 'family="ipv6"' in text, text
    elif not roles.matches(VARS["k8s_node_ipv4_pattern"], gone["from"]):
        return
    needed = any((r["port"], r["proto"], r["from"]) == (gone["port"], gone["proto"], gone["from"]) for r in rules)
    theirs = dict(gone, comment="kubelet-scraper")
    other_port = dict(gone, port="22", proto="tcp")
    ssh = dict(other_port, comment="ssh")
    lines = [ufw_line(r) for r in rules] + [ufw_line(gone), ufw_line(theirs), ufw_line(ssh)]
    stale = K8S.k8s_ufw_stale(lines, rules, comment, [])
    assert len(stale) == (0 if needed else 1), (stale, gone, rules)
    if stale:
        assert stale[0] == ["delete", "allow", "from", gone["from"], "to", "any", "port", gone["port"], "proto",
                            gone["proto"]], stale

    # An earlier run's "any" on a k3s port: in `ufw show added` as "ufw allow <port>/<proto>", with an IPv6 copy in
    # user6.rules; the IPv6 copies of rules with another comment (another cluster's, SSH's) stay.
    old = {"port": fdp.PickValueInList(PORTS + ["10250", "6443", "2379:2380"]), "from": "any", "comment": comment}
    old["proto"] = "udp" if old["port"] in PORTS else "tcp"
    wants_v4 = any((r["port"], r["proto"], r["from"]) == (old["port"], old["proto"], "0.0.0.0/0") for r in rules)
    tuple6 = f"### tuple ### allow {old['proto']} {old['port']} ::/0 any ::/0 in comment="
    other6 = "### tuple ### allow tcp 22 ::/0 any ::/0 in comment="
    rules6 = [other6 + "ssh".encode().hex(), tuple6 + comment.encode().hex(), other6 + (comment + "x").encode().hex()]
    lines = [ufw_line(r) for r in rules] + [ufw_line(old)]
    stale = K8S.k8s_ufw_stale(lines, rules, comment, rules6)
    v6_only = ["delete", "allow", "from", "::/0", "to", "any", "port", old["port"], "proto", old["proto"]]
    both = ["delete", "allow", f"{old['port']}/{old['proto']}"]
    assert stale == ([v6_only] if wants_v4 else [both]), (stale, old, rules)

    keep = [K8S.k8s_firewalld_rule(theirs)] if fdp.ConsumeBool() else []
    current = rich + [K8S.k8s_firewalld_rule(gone), K8S.k8s_firewalld_rule(other_port)] + keep
    stale = K8S.k8s_firewalld_stale(current, rules, VARS["k8s_node_owned_ports"], keep)
    expected = [] if needed else [K8S.k8s_firewalld_rule(gone)]
    if keep and keep[0] == K8S.k8s_firewalld_rule(gone):
        expected = []
    assert sorted(set(stale)) == sorted(set(expected)), (stale, expected)


if __name__ == "__main__":
    atheris.Setup(sys.argv, one_input)
    atheris.Fuzz()
