"""FNN realization must use exact OSAC CIDRs and stable ownership."""

import importlib.util
from pathlib import Path
from urllib.parse import parse_qs

import pytest


MODULE_PATH = (
    Path(__file__).resolve().parents[2]
    / "collections/ansible_collections/nico/steps/plugins/modules/bare_metal_instance.py"
)
SPEC = importlib.util.spec_from_file_location("nico_fnn_bmi", MODULE_PATH)
nico = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(nico)


def params(**overrides):
    values = {
        "osac_tenant_id": "tenant1",
        "osac_virtual_network_id": "01a1a8f1-de09-7d30-90ab-53e334041385",
        "osac_subnet_id": "01a1a8f2-22c6-7324-9e28-8e38fd878f3e",
        "osac_subnet_cidr": "10.182.1.16/28",
        "osac_virtual_network_cidr": "10.182.1.0/24",
        "osac_resource_uid": "vn-uid",
        "osac_resource_created": "2026-12-10T10:00:00Z",
        "tenant_supernet": "10.182.0.0/16",
        "site_id": "site-id",
        "ip_block_id": "",
        "tenant_id": "nico-tenant-id",
        "vpc_id": "",
        "vpc_prefix_id": "",
        "subnet_id": "",
        "flat_ipv4_cidr": "",
        "routing_profile": "external",
        "vni_by_cidr": '{"10.182.1.0/24":8192}',
        "timeout": 1,
        "poll_interval": 1,
    }
    values.update(overrides)
    return values


class FakeClient:
    """A NICo Site where the provider allocated the whole tenant supernet to the tenant."""

    def __init__(self, parameters):
        self.params = parameters
        self.vpc = None
        self.prefix = None
        self.prefixes = []
        self.posts = []
        self.deletes = []
        self.routing_profile = {
            "name": "external",
            "config": {
                "routeTargetImports": [{"asn": 64512, "vni": 10100, "vniSelf": False}],
                "routeTargetsOnExports": [{"asn": 64513, "vni": 10200, "vniSelf": False}],
            },
        }
        self.blocks = {
            "site-fabric-root": {"id": "site-fabric-root", "name": "site-fabric-ipv4-10-182-0-0-16",
                                 "status": "Ready", "siteId": "site-id", "tenantId": None,
                                 "prefix": "10.182.0.0", "prefixLength": 16},
            "tenant-block-id": {"id": "tenant-block-id", "name": "site-fabric-ipv4-10-182-0-0-16",
                                "status": "Ready", "siteId": "site-id", "tenantId": "nico-tenant-id",
                                "prefix": "10.182.0.0", "prefixLength": 16},
        }

    def request(self, scope, method, path, body=None):
        assert scope == "tenant"
        if method == "GET" and path.startswith("site/routing-profile/"):
            profile_name, query = path[len("site/routing-profile/"):].split("?", 1)
            assert profile_name == self.params["routing_profile"]
            assert parse_qs(query)["siteId"] == [self.params["site_id"]]
            return 200, self.routing_profile
        if method == "GET" and path.startswith("ipblock?"):
            site = parse_qs(path.split("?", 1)[1])["siteId"][0]
            return 200, [block for block in self.blocks.values() if block["siteId"] == site]
        if method == "GET" and path.startswith("ipblock/"):
            if path.split("/", 1)[1] in self.blocks:
                return 200, self.blocks[path.split("/", 1)[1]]
            raise nico.NicoHTTPError(404, "not found")
        if method == "DELETE":
            self.deletes.append(path.split("/", 1)[0])
            if path.startswith("vpc-prefix/"):
                prefix_id = path.split("/", 1)[1]
                self.prefixes = [prefix for prefix in self.prefixes if prefix["id"] != prefix_id]
                self.prefix = self.prefixes[-1] if self.prefixes else None
            elif path.startswith("vpc/"):
                assert not self.prefixes
                self.vpc = None
            return 204, None
        if method == "GET" and path.startswith("vpc-prefix?"):
            return 200, self.prefixes
        if method == "GET" and path.startswith("vpc-prefix/"):
            prefix_id = path.split("/", 1)[1]
            matches = [prefix for prefix in self.prefixes if prefix["id"] == prefix_id]
            if matches:
                return 200, matches[0]
            raise nico.NicoHTTPError(404, "not found")
        if method == "GET" and path.startswith("vpc/"):
            if self.vpc:
                return 200, self.vpc
            raise nico.NicoHTTPError(404, "not found")
        if method == "POST" and path == "vpc":
            self.posts.append((path, body))
            self.vpc = {
                **body,
                "vni": body["vni"],
                "routingProfileOverrides": (
                    {field: [{**entry, "vniSelf": False} for entry in entries]
                     for field, entries in body["routingProfileOverrides"].items()}
                    if body.get("routingProfileOverrides") is not None else None
                ),
                "tenantId": "nico-tenant-id",
                "status": "Ready",
            }
            return 201, self.vpc
        if method == "POST" and path == "vpc-prefix":
            self.posts.append((path, body))
            self.prefix = {**body, "id": "prefix-id", "siteId": "site-id", "status": "Ready"}
            self.prefixes = [self.prefix]
            return 201, self.prefix
        raise AssertionError((scope, method, path, body))


def manager():
    from ansible_collections.nico.steps.plugins.modules import fnn_network
    return fnn_network


def peer(name, cidr, created, uid=None, phase="Ready", strategy="nico", deleting=False):
    metadata = {"name": name, "uid": uid or name, "creationTimestamp": created,
                "annotations": {"osac.openshift.io/implementation-strategy": strategy}}
    if deleting:
        metadata["deletionTimestamp"] = "2026-12-10T11:00:00Z"
    return {"metadata": metadata, "spec": {"ipv4Cidr": cidr}, "status": {"phase": phase}}


@pytest.mark.parametrize("mapping", [
    '{"10.182.1.0/24":39,"10.182.1.0/24":40}', '{"10.182.1.1/24":39}',
    "{}", "[]", "bad", '{"10.182.2.0/24":39}', '{"10.182.1.0/24":true}',
    '{"10.182.1.0/24":1.2}', '{"10.182.1.0/24":0}', '{"10.182.1.0/24":16777216}',
    '{"10.182.1.0/24":39,"10.182.2.0/24":39}', '{"10.181.0.0/24":39}',
])
def test_no_auto_allocation_when_provider_mapping_is_missing_or_invalid(mapping):
    client = FakeClient(params(vni_by_cidr=mapping))
    with pytest.raises(nico.NicoError, match="NICO_BMAAS_VNI_BY_CIDR"):
        manager().reconcile(client, "VirtualNetwork", "present", {})
    assert not client.posts


def test_standalone_explicit_vni_and_profile_targets():
    client = FakeClient(params(vni_by_cidr='{"10.182.1.0/24":39}'))
    saved = manager().reconcile(client, "VirtualNetwork", "present", {})
    body = client.posts[0][1]
    assert saved["routeTarget"] == "0:39"
    assert body["vni"] == 39
    for field in ("routeTargetImports", "routeTargetsOnExports"):
        assert body["routingProfileOverrides"][field] == [
            *client.routing_profile["config"][field], {"asn": 0, "vni": 39}]
    client.params["vni_by_cidr"] = '{"10.182.1.0/24":40}'
    with pytest.raises(nico.NicoError, match="saved VirtualNetwork"):
        manager().reconcile(client, "VirtualNetwork", "present", saved)
    assert len(client.posts) == 1


def test_netris_parent_takes_precedence_over_standalone_mapping():
    client = FakeClient(params(vni_by_cidr='{"10.182.1.0/24":39}'))
    parent = {"netrisOwned": True, "observedCidr": "10.182.1.0/24",
              "l3Vni": 8192, "routeTarget": "0:8192"}
    subnet = manager().reconcile(client, "Subnet", "present", {}, parent)
    assert client.posts[0][1]["vni"] == 8192
    assert subnet["routeTarget"] == "0:8192"


def test_missing_netris_vni_does_not_use_standalone_mapping_or_cleanup():
    client = FakeClient(params())
    parent = {"netrisOwned": True, "observedCidr": "10.182.1.0/24"}
    with pytest.raises(nico.NicoError, match="L3 VNI"):
        manager().reconcile(client, "Subnet", "present", {}, parent)
    assert not client.posts and not client.deletes


def test_virtual_network_uses_the_tenant_supernet_block():
    client = FakeClient(params())

    vpc = manager().reconcile(client, "VirtualNetwork", "present", {})

    assert [path for path, _ in client.posts] == ["vpc"]
    assert vpc == {"siteId": "site-id", "tenantId": "nico-tenant-id", "vpcId": client.vpc["id"],
                   "ipBlockId": "tenant-block-id", "observedCidr": "10.182.1.0/24",
                   "l3Vni": 8192, "routeTarget": "0:8192"}
    assert manager().reconcile(client, "VirtualNetwork", "present", vpc) == vpc
    assert len(client.posts) == 1


@pytest.mark.parametrize("cidr", ["10.181.5.0/24", "10.182.1.0/7", "10.182.1.1/24", "fd00::/64"])
def test_virtual_network_outside_the_supernet_makes_no_nico_call(cidr):
    client = FakeClient(params(osac_virtual_network_cidr=cidr))
    client.request = None

    with pytest.raises(nico.NicoError, match="supernet|prefix length|canonical"):
        manager().reconcile(client, "VirtualNetwork", "present", {})


def test_virtual_network_needs_the_provider_allocation():
    client = FakeClient(params())
    del client.blocks["tenant-block-id"]

    with pytest.raises(nico.NicoError, match="no Ready IP Block for the tenant supernet 10.182.0.0/16"):
        manager().reconcile(client, "VirtualNetwork", "present", {})
    assert client.posts == []


def test_virtual_network_rejects_ambiguous_tenant_blocks():
    client = FakeClient(params())
    client.blocks["second"] = dict(client.blocks["tenant-block-id"], id="second")

    with pytest.raises(nico.NicoError, match="multiple NICo tenant IP Blocks"):
        manager().reconcile(client, "VirtualNetwork", "present", {})


def test_overlapping_virtual_networks_keep_the_oldest():
    older = peer("older", "10.182.1.0/25", "2026-12-10T09:00:00Z")
    newer = peer("newer", "10.182.1.128/25", "2026-12-10T11:00:00Z")
    client = FakeClient(params())

    with pytest.raises(nico.NicoError, match="overlaps an existing VirtualNetwork$"):
        manager().reconcile(client, "VirtualNetwork", "present", {}, peers=[older, newer])
    assert client.posts == []
    # The same VirtualNetwork wins against a newer one.
    vpc = manager().reconcile(client, "VirtualNetwork", "present", {}, peers=[newer])
    assert vpc["observedCidr"] == "10.182.1.0/24"


def test_same_creation_time_is_ordered_by_uid():
    client = FakeClient(params())
    same_time = "2026-12-10T10:00:00Z"

    with pytest.raises(nico.NicoError, match="overlaps"):
        manager().reconcile(client, "VirtualNetwork", "present", {},
                            peers=[peer("a", "10.182.1.0/24", same_time, uid="a-uid")])
    manager().reconcile(client, "VirtualNetwork", "present", {},
                        peers=[peer("z", "10.182.1.0/24", same_time, uid="z-uid")])


@pytest.mark.parametrize("ignored", [
    peer("failed", "10.182.1.0/24", "2026-12-10T09:00:00Z", phase="Failed"),
    peer("deleting", "10.182.1.0/24", "2026-12-10T09:00:00Z", deleting=True),
    peer("cudn", "10.182.1.0/24", "2026-12-10T09:00:00Z", strategy="cudn_net"),
    peer("self", "10.182.1.0/24", "2026-12-10T09:00:00Z", uid="vn-uid"),
    peer("apart", "10.182.2.0/24", "2026-12-10T09:00:00Z"),
])
def test_virtual_network_ignores_peers_that_reserve_no_range(ignored):
    client = FakeClient(params())

    manager().reconcile(client, "VirtualNetwork", "present", {}, peers=[ignored])
    assert [path for path, _ in client.posts] == ["vpc"]


def test_creates_exact_prefix_once_and_reuses_it():
    client = FakeClient(params())

    vpc = manager().reconcile(client, "VirtualNetwork", "present", {})
    first = manager().reconcile(client, "Subnet", "present", {}, vpc)
    second = manager().reconcile(client, "Subnet", "present", first, vpc)

    assert first == second
    assert (first["vpcId"], first["vpcPrefixId"], first["ipBlockId"]) == (client.vpc["id"], "prefix-id", "tenant-block-id")
    assert [path for path, _ in client.posts] == ["vpc", "vpc-prefix"]
    assert client.posts[0][1]["networkVirtualizationType"] == "FNN"
    assert client.posts[0][1]["labels"] == {
        "osacTenant": "tenant1",
        "osacVirtualNetworkId": client.params["osac_virtual_network_id"],
        "osacVpcOwner": "virtualNetwork"}
    assert client.posts[1][1] == {
        "name": "osac-" + client.params["osac_subnet_id"],
        "vpcId": client.vpc["id"], "ipBlockId": "tenant-block-id", "prefix": "10.182.1.16/28"}


def test_explicit_l3_vni_uses_the_nico_vpc_contract():
    from ansible_collections.nico.steps.plugins.module_utils import fnn

    client = FakeClient(params())

    vpc = fnn.ensure_vpc(client, create=True, l3_vni=8192,
                         enforce_route_targets=True, vpc_owner="subnet")

    assert vpc["l3Vni"] == 8192
    assert vpc["routeTarget"] == "0:8192"
    assert client.posts[0][1]["vni"] == 8192
    assert client.posts[0][1]["routingProfileOverrides"] == {
        "routeTargetImports": [
            {"asn": 64512, "vni": 10100, "vniSelf": False},
            {"asn": 0, "vni": 8192},
        ],
        "routeTargetsOnExports": [
            {"asn": 64513, "vni": 10200, "vniSelf": False},
            {"asn": 0, "vni": 8192},
        ],
    }
    assert client.vpc["routingProfileOverrides"] == {
        "routeTargetImports": [
            {"asn": 64512, "vni": 10100, "vniSelf": False},
            {"asn": 0, "vni": 8192, "vniSelf": False},
        ],
        "routeTargetsOnExports": [
            {"asn": 64513, "vni": 10200, "vniSelf": False},
            {"asn": 0, "vni": 8192, "vniSelf": False},
        ],
    }

    result = fnn.ensure_vpc(client, create=False, l3_vni=8192,
                            enforce_route_targets=True, vpc_owner="subnet")
    assert result["l3Vni"] == 8192

    client.vpc["routingProfileOverrides"]["routeTargetImports"][-1]["vniSelf"] = True
    with pytest.raises(nico.NicoError, match="routeTargetImports does not match"):
        fnn.ensure_vpc(client, create=False, l3_vni=8192,
                       enforce_route_targets=True, vpc_owner="subnet")


def test_explicit_l3_vni_preserves_a_matching_profile_target_without_duplicates():
    from ansible_collections.nico.steps.plugins.module_utils import fnn

    client = FakeClient(params())
    client.routing_profile["config"]["routeTargetImports"] = [
        {"asn": 0, "vni": 8192, "vniSelf": False}
    ]

    overrides = fnn.expected_routing_profile_overrides(
        8192, fnn.configured_routing_profile_targets(client)
    )

    assert overrides["routeTargetImports"] == [
        {"asn": 0, "vni": 8192, "vniSelf": False}
    ]
    assert overrides["routeTargetsOnExports"] == [
        {"asn": 64513, "vni": 10200, "vniSelf": False},
        {"asn": 0, "vni": 8192},
    ]


@pytest.mark.parametrize("matches", [0, 1, 2])
def test_route_target_validation_requires_exactly_one_literal_match(matches):
    from ansible_collections.nico.steps.plugins.module_utils import fnn

    entries = [{"asn": 64512, "vni": 10100, "vniSelf": False}] + [
        {"asn": 0, "vni": 8192, "vniSelf": False}
        for _ in range(matches)
    ]

    assert fnn.routing_profile_entries_match(entries, 8192) is (matches == 1)


def test_nico_only_vpc_does_not_require_routing_profile_overrides():
    from ansible_collections.nico.steps.plugins.module_utils import fnn

    client = FakeClient(params())

    vpc = fnn.ensure_vpc(client, create=True, l3_vni=8192)
    client.vpc.pop("routingProfileOverrides")

    result = fnn.ensure_vpc(client, create=False)

    assert result["l3Vni"] == vpc["l3Vni"]
    assert result["routeTarget"] == f"0:{vpc['l3Vni']}"


def test_nico_only_subnet_accepts_a_parent_vni_without_overrides():
    client = FakeClient(params())
    parent = manager().reconcile(client, "VirtualNetwork", "present", {})
    # Simulate a pre-upgrade VPC. Legacy reads must not force recreation.
    client.vpc["routingProfileOverrides"] = None
    client.params.pop("vni_by_cidr")
    assert manager().reconcile(client, "VirtualNetwork", "present", parent) == parent

    subnet = manager().reconcile(client, "Subnet", "present", {}, parent)

    assert subnet["l3Vni"] == parent["l3Vni"]
    assert subnet["routeTarget"] == parent["routeTarget"]
    assert client.vpc["routingProfileOverrides"] is None


def test_existing_vpc_without_an_owner_label_accepts_new_subnets():
    client = FakeClient(params())
    parent = manager().reconcile(client, "VirtualNetwork", "present", {})
    del client.vpc["labels"]["osacVpcOwner"]

    subnet = manager().reconcile(client, "Subnet", "present", {}, parent)

    assert subnet["vpcId"] == parent["vpcId"]


def test_subnet_outside_its_virtual_network_is_rejected_before_any_create():
    client = FakeClient(params(osac_subnet_cidr="10.182.2.0/28"))
    vpc = manager().reconcile(client, "VirtualNetwork", "present", {})

    with pytest.raises(nico.NicoError, match="outside its VirtualNetwork CIDR 10.182.1.0/24"):
        manager().reconcile(client, "Subnet", "present", {}, vpc)
    assert [path for path, _ in client.posts] == ["vpc"]


def test_subnet_overlap_rejects_an_older_peer_before_prefix_create():
    client = FakeClient(params())
    vpc = manager().reconcile(client, "VirtualNetwork", "present", {})
    older = peer("older", "10.182.1.16/29", "2026-12-10T09:00:00Z")
    older["spec"]["virtualNetwork"] = client.params["osac_virtual_network_id"]

    with pytest.raises(nico.NicoError, match="Subnet CIDR overlaps an existing Subnet"):
        manager().reconcile(client, "Subnet", "present", {}, vpc, peer_subnets=[older])

    assert [path for path, _ in client.posts] == ["vpc"]


def test_netris_owned_overlap_is_rejected_before_vpc_create():
    client = FakeClient(params())
    parent = {
        "observedCidr": "10.182.1.0/24",
        "l3Vni": 8192,
        "routeTarget": "0:8192",
        "netrisOwned": True,
    }
    older = peer("older", "10.182.1.16/29", "2026-12-10T09:00:00Z")
    older["spec"]["virtualNetwork"] = client.params["osac_virtual_network_id"]

    with pytest.raises(nico.NicoError, match="Subnet CIDR overlaps an existing Subnet"):
        manager().reconcile(client, "Subnet", "present", {}, parent, peer_subnets=[older])

    assert client.vpc is None
    assert client.posts == []


def test_netris_owned_failed_prefix_create_removes_an_empty_owned_vpc(monkeypatch):
    client = FakeClient(params())
    parent = {
        "observedCidr": "10.182.1.0/24",
        "l3Vni": 8192,
        "routeTarget": "0:8192",
        "netrisOwned": True,
    }

    def fail_prefix_create(*args, **kwargs):
        raise nico.NicoError("prefix create failed")

    monkeypatch.setattr(manager(), "ensure_prefix", fail_prefix_create)

    with pytest.raises(nico.NicoError, match="prefix create failed"):
        manager().reconcile(client, "Subnet", "present", {}, parent)

    assert client.vpc is None
    assert client.deletes == ["vpc"]


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"vpcId": "another-vpc"}, "parent VirtualNetwork VPC differs"),
        ({"ipBlockId": ""}, "parent VirtualNetwork IP Block differs"),
    ],
)
def test_subnet_rejects_a_parent_from_another_network(change, error):
    client = FakeClient(params())
    vpc = manager().reconcile(client, "VirtualNetwork", "present", {})

    with pytest.raises(nico.NicoError, match=error):
        manager().reconcile(client, "Subnet", "present", {}, dict(vpc, **change))


def test_rejects_vpc_with_different_osac_owner():
    client = FakeClient(params())
    vpc_id = nico._stable_vpc_id("tenant1", client.params["osac_virtual_network_id"], "site-id")
    client.vpc = {
        "id": vpc_id, "name": "osac-" + client.params["osac_virtual_network_id"],
        "labels": {"osacTenant": "someone-else"}, "tenantId": "nico-tenant-id",
        "siteId": "site-id", "networkVirtualizationType": "FNN", "status": "Ready"}
    with pytest.raises(nico.NicoError, match="identity, owner"):
        manager().reconcile(client, "VirtualNetwork", "present", {})
    assert client.posts == []


def test_rejects_a_wrong_vpc_owner_label_but_accepts_a_missing_one():
    client = FakeClient(params())
    manager().reconcile(client, "VirtualNetwork", "present", {})
    client.vpc["labels"]["osacVpcOwner"] = "subnet"

    with pytest.raises(nico.NicoError, match="identity, owner, Site or FNN mode"):
        manager().reconcile(client, "VirtualNetwork", "present", {})

    del client.vpc["labels"]["osacVpcOwner"]
    assert manager().reconcile(client, "VirtualNetwork", "present", {})["vpcId"] == client.vpc["id"]


def test_failed_subnet_cleanup_uses_the_vpc_ownership_check_and_reports_failure():
    client = FakeClient(params())
    manager().reconcile(client, "VirtualNetwork", "present", {})
    client.vpc["labels"]["osacVpcOwner"] = "virtualNetwork"
    parent = {
        "observedCidr": "10.182.1.0/24",
        "l3Vni": 8192,
        "routeTarget": "0:8192",
        "netrisOwned": True,
    }

    with pytest.raises(nico.NicoError, match="NICo VPC cleanup also failed"):
        manager().reconcile(client, "Subnet", "present", {}, parent)

    assert client.vpc is not None
    assert client.deletes == []


def test_failed_subnet_cleanup_keeps_the_vpc_for_an_active_sibling(monkeypatch):
    client = FakeClient(params())
    manager().ensure_vpc(
        client,
        create=True,
        l3_vni=8192,
        enforce_route_targets=True,
        vpc_owner="subnet",
    )
    parent = {
        "observedCidr": "10.182.1.0/24",
        "l3Vni": 8192,
        "routeTarget": "0:8192",
        "netrisOwned": True,
    }
    sibling = peer("sibling", "10.182.1.32/28", "2026-12-10T11:00:00Z", uid="sibling-uid")
    sibling["spec"]["virtualNetwork"] = client.params["osac_virtual_network_id"]

    def fail_prefix_create(*args, **kwargs):
        raise nico.NicoError("prefix create failed")

    monkeypatch.setattr(manager(), "ensure_prefix", fail_prefix_create)
    with pytest.raises(nico.NicoError, match="prefix create failed"):
        manager().reconcile(
            client, "Subnet", "present", {}, parent, peer_subnets=[sibling]
        )

    assert client.vpc is not None
    assert client.deletes == []


def test_subnet_delete_refuses_a_vpc_with_the_wrong_owner():
    client = FakeClient(params())
    manager().reconcile(client, "VirtualNetwork", "present", {})
    client.vpc["labels"]["osacVpcOwner"] = "virtualNetwork"
    parent = {
        "observedCidr": "10.182.1.0/24",
        "l3Vni": 8192,
        "routeTarget": "0:8192",
        "netrisOwned": True,
    }

    with pytest.raises(nico.NicoError, match="refusing to remove a network with different ownership"):
        manager().reconcile(client, "Subnet", "absent", {}, parent)

    assert client.vpc is not None
    assert client.deletes == []


def test_ambiguous_vpc_create_is_recovered_by_stable_id():
    client = FakeClient(params())
    original = client.request

    def uncertain(scope, method, path, body=None):
        if (method, path) == ("POST", "vpc"):
            original(scope, method, path, body)
            raise nico.NicoError("connection closed")
        return original(scope, method, path, body)

    client.request = uncertain
    assert manager().reconcile(client, "VirtualNetwork", "present", {})["vpcId"] == client.vpc["id"]
    assert [path for path, _ in client.posts] == ["vpc"]


def test_rejects_mismatched_existing_prefix():
    client = FakeClient(params())
    vpc = manager().reconcile(client, "VirtualNetwork", "present", {})
    manager().reconcile(client, "Subnet", "present", {}, vpc)
    client.prefix["prefix"] = "10.182.1.32/28"
    with pytest.raises(nico.NicoError, match="exact CIDR"):
        manager().reconcile(client, "Subnet", "present", {}, vpc)
    assert [path for path, _ in client.posts] == ["vpc", "vpc-prefix"]


def test_instance_create_uses_the_fabric_managed_prefix():
    class InstanceClient(FakeClient):
        def request(self, scope, method, path, body=None):
            if (method, path) == ("GET", "instance/type/type-id"):
                return 200, {"siteId": "site-id", "status": "Ready"}
            if (method, path) == ("GET", "operating-system/os-id"):
                return 200, {
                    "id": "os-id", "status": "Ready", "type": "TemplatedIpxe",
                    "ipxeTemplateParameters": [{"value": "nocloud-net;s=${tenant-cloudinit-url}"}],
                    "siteAssociations": [{"site": {"id": "site-id"}, "status": "Synced"}],
                }
            if (method, path) == ("GET", "instance?name=osac-bmi-uid"):
                return 200, []
            if (method, path) == ("POST", "instance"):
                self.posts.append((path, body))
                return 201, {"id": "instance-id"}
            if (method, path) == ("GET", "instance/instance-id"):
                return 200, {
                    "id": "instance-id", "status": "Ready", "tenantId": "nico-tenant-id",
                    "vpcId": self.vpc["id"], "instanceTypeId": "type-id", "machineId": "machine-id",
                    "labels": {"osacBmiUid": "bmi-uid"},
                    "interfaces": [{"vpcPrefixId": "prefix-id", "ipAddresses": ["10.182.1.17"]}],
                }
            return super().request(scope, method, path, body)

    client = InstanceClient(params(
        name="osac-bmi-uid", bmi_uid="bmi-uid", instance_type_id="type-id",
        target_machine_id="", fnn_managed=True, network_virtualization_type="FNN",
        operating_system_id="os-id", user_data="", ssh_public_key="",
        phone_home_enabled=True, instance_id="", machine_id="", create_allowed=True))
    vpc = manager().reconcile(client, "VirtualNetwork", "present", {})
    subnet = manager().reconcile(client, "Subnet", "present", {}, vpc)
    client.params.update(vpc_id=subnet["vpcId"], vpc_prefix_id=subnet["vpcPrefixId"],
                         ip_block_id=vpc["ipBlockId"])
    client.posts.clear()

    result = nico.ensure_present(client)

    assert result["vpc_id"] == client.vpc["id"]
    assert result["vpc_prefix_id"] == "prefix-id"
    assert result["ip_address"] == "10.182.1.17"
    assert [path for path, _ in client.posts] == ["instance"]
    assert client.posts[-1][1]["interfaces"] == [{"isPhysical": True, "vpcPrefixId": "prefix-id"}]

    client.params["ip_block_id"] = "another-block"
    with pytest.raises(nico.NicoError, match="does not match the Ready OSAC Subnet"):
        nico.ensure_present(client)


def test_fabric_manager_owns_each_resource_lifecycle():
    fnn = manager()
    client = FakeClient(params())

    with pytest.raises(nico.NicoError, match="no observed CIDR"):
        fnn.reconcile(client, "Subnet", "present", {}, {})
    assert client.posts == []
    vpc = fnn.reconcile(client, "VirtualNetwork", "present", {})
    assert client.prefix is None
    subnet = fnn.reconcile(client, "Subnet", "present", {}, vpc)
    assert subnet["vpcId"] == vpc["vpcId"]
    assert subnet["observedCidr"] == client.params["osac_subnet_cidr"]
    assert fnn.reconcile(client, "Subnet", "present", subnet, vpc) == subnet
    assert len(client.posts) == 2
    with pytest.raises(nico.NicoError, match="saved network identity"):
        fnn.reconcile(client, "Subnet", "absent", dict(subnet, siteId="another-site"), vpc)
    # The parent can be gone on delete; the saved block still proves ownership.
    fnn.reconcile(client, "Subnet", "absent", subnet, {})
    assert client.vpc is not None
    assert client.deletes == ["vpc-prefix"]
    assert set(client.blocks) == {"site-fabric-root", "tenant-block-id"}


def test_deleting_one_of_multiple_prefixes_keeps_the_vpc():
    client = FakeClient(params())
    vpc = manager().reconcile(client, "VirtualNetwork", "present", {})
    subnet = manager().reconcile(client, "Subnet", "present", {}, vpc)
    client.prefixes.append({
        **client.prefix,
        "id": "other-prefix-id",
        "name": "osac-other-subnet",
        "prefix": "10.182.1.32/28",
    })
    client.prefix = client.prefixes[-1]

    manager().reconcile(client, "Subnet", "absent", subnet, vpc)

    assert client.vpc is not None
    assert [prefix["id"] for prefix in client.prefixes] == ["other-prefix-id"]


def test_deleting_the_last_prefix_removes_the_vpc():
    client = FakeClient(params())
    parent = {
        "observedCidr": "10.182.1.0/24",
        "l3Vni": 8192,
        "routeTarget": "0:8192",
        "netrisOwned": True,
    }
    subnet = manager().reconcile(client, "Subnet", "present", {}, parent)

    manager().reconcile(client, "Subnet", "absent", subnet, parent)

    assert client.vpc is None
    assert client.deletes == ["vpc-prefix", "vpc"]


@pytest.mark.parametrize("strategy,keep_vpc", [("nico", True), ("", True), ("netris", False)])
def test_last_prefix_cleanup_considers_only_potential_nico_siblings(strategy, keep_vpc):
    client = FakeClient(params())
    parent = {
        "observedCidr": "10.182.1.0/24",
        "l3Vni": 8192,
        "routeTarget": "0:8192",
        "netrisOwned": True,
    }
    subnet = manager().reconcile(client, "Subnet", "present", {}, parent)
    sibling = peer("sibling", "10.182.1.32/28", "2026-12-10T11:00:00Z", uid="sibling-uid", strategy=strategy)
    sibling["spec"]["virtualNetwork"] = client.params["osac_virtual_network_id"]

    manager().reconcile(client, "Subnet", "absent", subnet, parent, peer_subnets=[sibling])

    assert (client.vpc is not None) == keep_vpc
    assert client.deletes == (["vpc-prefix"] if keep_vpc else ["vpc-prefix", "vpc"])


def test_subnet_delete_removes_an_empty_vpc_even_without_a_prefix():
    client = FakeClient(params())
    parent = {
        "observedCidr": "10.182.1.0/24",
        "l3Vni": 8192,
        "routeTarget": "0:8192",
        "netrisOwned": True,
    }
    manager().reconcile(client, "Subnet", "present", {}, parent)
    assert client.vpc is not None
    client.prefixes = []
    client.prefix = None

    manager().reconcile(client, "Subnet", "absent", {}, parent)

    assert client.vpc is None
    assert client.deletes == ["vpc"]


def test_subnet_delete_retries_transient_prefix_checks_before_removing_vpc(monkeypatch):
    client = FakeClient(params())
    parent = {
        "observedCidr": "10.182.1.0/24",
        "l3Vni": 8192,
        "routeTarget": "0:8192",
        "netrisOwned": True,
    }
    manager().reconcile(client, "Subnet", "present", {}, parent)
    client.prefixes = []
    client.prefix = None
    original = client.request
    checks = [0]

    def request(scope, method, path, body=None):
        if method == "GET" and path.startswith("vpc-prefix?") and "query=" not in path:
            checks[0] += 1
            if checks[0] == 1:
                raise nico.NicoTransientError("connection reset")
        return original(scope, method, path, body)

    client.request = request
    now = [0.0]
    fnn = manager()
    monkeypatch.setattr(fnn.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(fnn.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))

    fnn.reconcile(client, "Subnet", "absent", {}, parent)

    assert checks == [2]
    assert client.vpc is None


def test_subnet_delete_retries_a_transient_delete_request(monkeypatch):
    client = FakeClient(params())
    parent = {
        "observedCidr": "10.182.1.0/24",
        "l3Vni": 8192,
        "routeTarget": "0:8192",
        "netrisOwned": True,
    }
    subnet = manager().reconcile(client, "Subnet", "present", {}, parent)
    original = client.request
    deletes = [0]

    def request(scope, method, path, body=None):
        if method == "DELETE" and path.startswith("vpc-prefix/"):
            deletes[0] += 1
            if deletes[0] == 1:
                raise nico.NicoTransientError("connection reset")
        return original(scope, method, path, body)

    client.request = request
    now = [0.0]
    fnn = manager()
    monkeypatch.setattr(fnn.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(fnn.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))

    fnn.reconcile(client, "Subnet", "absent", subnet, parent)

    assert deletes == [2]
    assert client.vpc is None
    assert client.deletes == ["vpc-prefix", "vpc"]


def test_deleting_the_last_nico_only_prefix_keeps_the_parent_owned_vpc():
    client = FakeClient(params())
    vpc = manager().reconcile(client, "VirtualNetwork", "present", {})
    subnet = manager().reconcile(client, "Subnet", "present", {}, vpc)

    manager().reconcile(client, "Subnet", "absent", subnet, vpc)

    assert client.vpc is not None
    assert client.deletes == ["vpc-prefix"]


def test_virtual_network_from_an_earlier_release_can_be_deleted():
    client = FakeClient(params())
    vpc = manager().reconcile(client, "VirtualNetwork", "present", {})
    # status.nico written before the VirtualNetwork had a block or CIDR.
    legacy = {key: vpc[key] for key in ("siteId", "tenantId", "vpcId")}
    manager().reconcile(client, "VirtualNetwork", "absent", legacy)
    assert client.vpc is None
