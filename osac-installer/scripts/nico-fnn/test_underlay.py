"""Exercise both installer modes without changing the host network."""

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

import underlay


EXAMPLE = Path(__file__).with_name("underlay.example.yaml").read_text()


class UnderlayTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dpus = underlay.load_dpus(EXAMPLE)
        self.running = {}
        self.calls = []
        mocked = patch.object(underlay, "run", self.command)
        mocked.start()
        self.addCleanup(mocked.stop)

    def command(self, *args, config=None):
        self.calls.append(args)
        if args[0] == "systemctl" and "show" in args:
            d = next(d for d in self.dpus if args[-1] == f"frr@{d['name']}.service")
            return "/run/netns/" + d["namespace"]
        if args[0] == "ip" and "link" in args:
            return '[{"master": "br-dpu"}]'
        if args[0] == "ip" and "show" in args:
            d = next(d for d in self.dpus if d["namespace"] == args[2])
            if d["name"] not in self.running:
                return "[]"
            cidr = d["loopback"] if args[-1] == "lo" else d["address"]
            local, prefix = cidr.split("/")
            return json.dumps([{"addr_info": [{"local": local, "prefixlen": int(prefix)}]}])
        if args[0] == "vtysh":
            if args[-1] == "show daemons":
                return "zebra bgpd watchfrr"
            if "-c" in args:
                return self.running.get(args[2], "router bgp 65000 vrf tenant\n bgp router-id 192.0.2.1\nexit")
            if "-C" in args:
                self.assertIn("address-family l2vpn evpn", config)
            else:
                self.running[args[2]] = Path(args[-1]).read_text()
        return ""

    def test_invalid_yaml_never_contacts_routers(self):
        for key, value in (("name", "dpu1"), ("namespace", "mat-dpu"), ("interface", "../x"),
                           ("localAs", 4294967296), ("peerAs", True), ("peerAs", 4200000001),
                           ("routerId", "192.0.2.10"), ("loopback", "192.0.2.12/24"),
                           ("address", "198.51.100.13/30"), ("peer", "198.51.100.13"),
                           ("peer", "198.51.100.10")):
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                dpus = [self.dpus[0], dict(self.dpus[1], **{key: value})]
                underlay.provision(yaml.safe_dump({"dpus": dpus}), True, self.root)
        self.assertFalse(self.calls)

    def test_check_does_not_write(self):
        underlay.provision(EXAMPLE, root=self.root)
        self.assertEqual(sum("-C" in args for args in self.calls), 2)
        self.assertFalse(list(self.root.iterdir()))
        self.assertFalse(self.running)
        self.assertFalse(any("replace" in args or "daemon-reload" in args for args in self.calls))

    def test_bad_second_peer_prevents_first_install(self):
        self.running["dpu2"] = "router bgp 65000\nexit"
        with self.assertRaisesRegex(ValueError, "conflicting"):
            underlay.provision(EXAMPLE, True, self.root)
        self.assertFalse(list(self.root.iterdir()))
        self.assertFalse(any("replace" in args for args in self.calls))

    def test_foreign_namespace_or_uplink_fails_before_writing(self):
        for field, value in (("namespace", "wrong-ns"), ("interface", "other-br")):
            with self.subTest(field=field), self.assertRaises(ValueError):
                dpus = [self.dpus[0], dict(self.dpus[1], **{field: value})]
                underlay.provision(yaml.safe_dump({"dpus": dpus}), True, self.root)
        self.assertFalse(list(self.root.iterdir()))

    def test_frr_rejects_second_config(self):
        def fail(*args, **kwargs):
            if "-C" in args and "dpu2" in args:
                raise subprocess.CalledProcessError(2, args)
            return self.command(*args, **kwargs)

        with patch.object(underlay, "run", fail), self.assertRaises(subprocess.CalledProcessError):
            underlay.provision(EXAMPLE, True, self.root)
        self.assertFalse(list(self.root.iterdir()))

    def test_install_and_repeat_preserve_tenant_configuration(self):
        underlay.provision(EXAMPLE, True, self.root)
        for d in self.dpus:
            name = d["name"]
            config = self.running[name]
            self.assertIn(f"router bgp {d['localAs']}\n bgp router-id {d['routerId']}", config)
            self.assertIn(f"neighbor {d['peer']} remote-as {d['peerAs']}", config)
            self.assertIn(f"network {d['loopback']}", config)
            self.assertIn("match as-path OSAC-LOCAL", config)
            self.assertNotIn("vrf", config)
            self.assertIn(("ip", "-n", d["namespace"], "address", "replace",
                           d["address"], "dev", d["interface"]), self.calls)
            service = self.root / "systemd/system" / f"frr@{name}.service.d/osac-underlay.conf"
            self.assertIn(f"ExecStartPost=vtysh -N {name} -f", service.read_text())
            self.running[name] = config.replace("OSAC-FROM-LEAF", "MAT-EVPN-IN") + "vrf vpc_39\n vni 39\nexit-vrf"
        previous = self.running.copy()
        self.calls.clear()
        underlay.provision(EXAMPLE, True, self.root)
        self.assertEqual(self.running, previous)
        self.assertFalse(any("replace" in args or "daemon-reload" in args for args in self.calls))


if __name__ == "__main__":
    unittest.main()
