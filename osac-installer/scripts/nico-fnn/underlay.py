"""Provider-side installation of numbered eBGP on MAT FRR pathspaces."""

import argparse
import json
import re
import subprocess
from ipaddress import IPv4Address, IPv4Interface
from pathlib import Path

import yaml


def load_dpus(stream):
    data = yaml.safe_load(stream)
    dpus = data.get("dpus") if isinstance(data, dict) else None
    if not isinstance(dpus, list) or not dpus:
        raise ValueError("expected a nonempty dpus list")
    names, namespaces, addresses = set(), set(), set()
    for d in dpus:
        if not isinstance(d, dict):
            raise ValueError("expected a DPU mapping")
        for field in ("name", "namespace", "interface", "uplink"):
            value = d.get(field)
            if not isinstance(value, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,62}", value):
                raise ValueError(f"invalid or missing DPU {field}")
        name = d["name"]
        if name in names or d["namespace"] in namespaces:
            raise ValueError(f"{name}: duplicate FRR pathspace or namespace")
        names.add(name)
        namespaces.add(d["namespace"])
        for field in ("localAs", "peerAs"):
            asn = d.get(field)
            if type(asn) is not int or not 1 <= asn < 4294967295 or asn in (23456, 65535):
                raise ValueError(f"{name}: invalid {field}")
        if d["localAs"] == d["peerAs"]:
            raise ValueError(f"{name}: eBGP requires distinct ASNs")
        link = IPv4Interface(str(d.get("address")))
        peer = IPv4Address(str(d.get("peer")))
        router = IPv4Address(str(d.get("routerId")))
        if str(link) != d["address"] or link.network.prefixlen != 31 or peer not in link.network or peer == link.ip:
            raise ValueError(f"{name}: expected opposite ends of one IPv4 /31")
        if d.get("loopback") != f"{router}/32" or router in link.network:
            raise ValueError(f"{name}: expected a separate /32 loopback matching routerId")
        for ip in (link.ip, peer, router):
            if ip in addresses or ip.is_unspecified or ip.is_multicast or ip.is_loopback or ip.is_reserved:
                raise ValueError(f"{name}: invalid or duplicate IPv4 address {ip}")
            addresses.add(ip)
    return dpus


def render(d):
    # Define export filters before activating the neighbor. Only the provider
    # leaf is trusted for ingress. Tenant VRFs and RTs belong to FNN.
    return """ip prefix-list OSAC-VTEP seq 5 permit {loopback}
bgp as-path access-list OSAC-LOCAL seq 5 permit ^$
route-map OSAC-FROM-LEAF permit 10
exit
route-map OSAC-TO-LEAF permit 10
 match ip address prefix-list OSAC-VTEP
 match as-path OSAC-LOCAL
exit
route-map OSAC-LOCAL-EVPN permit 10
 match as-path OSAC-LOCAL
exit
router bgp {localAs}
 bgp router-id {routerId}
 neighbor {peer} remote-as {peerAs}
 address-family ipv4 unicast
  network {loopback}
  neighbor {peer} activate
  neighbor {peer} route-map OSAC-FROM-LEAF in
  neighbor {peer} route-map OSAC-TO-LEAF out
 exit-address-family
 address-family l2vpn evpn
  neighbor {peer} activate
  neighbor {peer} route-map OSAC-FROM-LEAF in
  neighbor {peer} route-map OSAC-LOCAL-EVPN out
  advertise-all-vni
 exit-address-family
exit
""".format(**d)


def run(*args, config=None):
    return subprocess.run(args, input=config, text=True, stdout=subprocess.PIPE, check=True).stdout.strip()


def existing_peer(d, running):
    # Only inspect the default BGP instance. A VRF may have its own router ID.
    default = re.search(r"^router bgp (\d+)\n((?:[ \t].*\n)*)", running, re.M)
    if not default:
        return False
    commands = default[2].splitlines()
    router_id = f" bgp router-id {d['routerId']}"
    if int(default[1]) != d["localAs"] or any(
        line.startswith(" bgp router-id ") and line != router_id for line in commands
    ):
        raise ValueError(f"{d['name']}: conflicting default BGP ASN or router ID")
    if not any(line.startswith(" neighbor ") for line in commands):
        return False
    if f" neighbor {d['peer']} remote-as {d['peerAs']}" not in commands:
        raise ValueError(f"{d['name']}: conflicting fabric neighbor")
    evpn = default[2].partition(" address-family l2vpn evpn\n")[2].partition(" exit-address-family")[0]
    if (router_id not in commands or f"  network {d['loopback']}" not in commands or
            f"  neighbor {d['peer']} activate" not in evpn.splitlines() or "  advertise-all-vni" not in evpn.splitlines()):
        raise ValueError(f"{d['name']}: incomplete existing BGP peer")
    return True


def addresses(ip, dev):
    interfaces = json.loads(run(*ip, "-4", "address", "show", "dev", dev))
    return {f"{a['local']}/{a['prefixlen']}" for i in interfaces for a in i["addr_info"]}


def preflight(d, root):
    name, ns, dev = d["name"], d["namespace"], d["interface"]
    unit = f"frr@{name}.service"
    if run("systemctl", "show", "-p", "NetworkNamespacePath", "--value", unit) != f"/run/netns/{ns}":
        raise ValueError(f"{name}: FRR unit does not use namespace {ns}")
    ip = ("ip", "-n", ns, "-j")
    uplink = json.loads(run(*ip, "link", "show", "dev", d["uplink"]))
    if not uplink or uplink[0].get("master") != dev:
        raise ValueError(f"{name}: uplink must be attached to {dev}")
    current = addresses(ip, dev)
    if current - {d["address"]}:
        raise ValueError(f"{name}: conflicting IPv4 address on {dev}")
    config = render(d)
    vtysh = ("vtysh", "-N", name)
    if not {"zebra", "bgpd"}.issubset(run(*vtysh, "-c", "show daemons").split()):
        raise ValueError(f"{name}: zebra and bgpd must be running")
    run(*vtysh, "-C", "-f", "/dev/stdin", config=config)
    running = run(*vtysh, "-c", "show running-config")
    fragment = root / "frr" / name / "osac-underlay.conf"
    dropin = root / "systemd/system" / f"{unit}.d" / "osac-underlay.conf"
    service = f"""[Service]
ExecStartPost=ip address replace {d['loopback']} dev lo
ExecStartPost=ip address replace {d['address']} dev {dev}
ExecStartPost=vtysh -N {name} -f {fragment}
"""
    for path, content in ((fragment, config), (dropin, service)):
        if path.exists() and path.read_text() != content:
            raise ValueError(f"{name}: refusing to replace different settings in {path}")
    if existing_peer(d, running):
        if not current or d["loopback"] not in addresses(ip, "lo"):
            raise ValueError(f"{name}: existing peer is missing its underlay address or loopback")
        print(f"{name}: existing peer matches, leaving configuration untouched")
        return None
    if not fragment.exists() and re.search(r"\bOSAC-(VTEP|LOCAL|FROM-LEAF|TO-LEAF)\b", running):
        raise ValueError(f"{name}: OSAC policy name already in use")
    print(f"{name}: {d['address']} -> {d['peer']} AS {d['peerAs']}, VTEP {d['loopback']}")
    return fragment, config, dropin, service


def provision(stream, apply=False, root=Path("/etc")):
    dpus = load_dpus(stream)
    plans = [preflight(d, root) for d in dpus]
    if not apply:
        print("Preflight passed. No changes made.")
        return
    for d, plan in zip(dpus, plans):
        if plan is None:
            continue
        fragment, config, dropin, service = plan
        for path, content in ((fragment, config), (dropin, service)):
            if not path.exists():
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("x") as output:
                    output.write(content)
        run("systemctl", "daemon-reload")
        for address, dev in ((d["loopback"], "lo"), (d["address"], d["interface"])):
            run("ip", "-n", d["namespace"], "address", "replace", address, "dev", dev)
        run("vtysh", "-N", d["name"], "-f", str(fragment))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("yaml", type=argparse.FileType())
    parser.add_argument("--apply", action="store_true", help="install after all preflight checks pass")
    args = parser.parse_args()
    try:
        provision(args.yaml, args.apply)
    except (ValueError, OSError, subprocess.CalledProcessError, yaml.YAMLError) as exc:
        parser.error(str(exc))
