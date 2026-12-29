#!/usr/bin/python
"""Create or remove the NICo object owned by one OSAC networking CR."""

import os
import time
from urllib.parse import quote

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.nico.steps.plugins.module_utils.fnn import (
    NicoClient, NicoError, NicoHTTPError, NicoTransientError,
    _named_prefixes, _stable_vpc_id,
    _list,
    check_network_overlap, check_subnet_overlap, ensure_prefix, ensure_vpc, find_tenant_block, get_or_none,
    normalize_l3_vni, provider_vni, validate_route_target, validate_subnet_block, validate_vpc_identity, validate_vn_cidr,
)


DOCUMENTATION = r"""
---
module: fnn_network
short_description: Reconcile the NICo FNN VPC or prefix owned by an OSAC network resource
description:
  - Verifies provider identity and waits for creation or deletion at the configured site.
  - A VirtualNetwork must be inside the tenant supernet and must not overlap
    an older NICo VirtualNetwork. It owns an FNN VPC; its NICo IP Block is the
    tenant block that the provider allocated for the supernet.
  - Standalone VPC creation requires a provider-supplied CIDR to VNI mapping
    in C(NICO_BMAAS_VNI_BY_CIDR). No VPC creation uses automatic allocation.
  - A Subnet must be inside its VirtualNetwork. It owns a VPC Prefix with its
    exact CIDR, cut from that IP Block.
  - A Netris-backed VirtualNetwork publishes a shared L3 VNI. A NICo Subnet
    creates or adopts the NICo VPC with that VNI and import/export RT
    C(0:<VNI>), then creates its Prefix.
options:
  resource:
    description: Current OSAC Kubernetes resource including metadata, spec and status.
    required: true
    type: dict
  kind:
    description: Kind of the owning OSAC resource.
    choices: [VirtualNetwork, Subnet]
    required: true
    type: str
  state:
    description: Desired provider object state.
    choices: [present, absent]
    required: true
    type: str
  parent_network:
    description:
      - NICo identity of the parent VirtualNetwork (its C(status.nico)).
      - Required for a Subnet.
    type: dict
    default: {}
  peer_networks:
    description:
      - VirtualNetwork resources of this OSAC installation, to reject an
        overlapping VirtualNetwork.
    type: list
    elements: dict
    default: []
  peer_subnets:
    description:
      - Subnet resources in the same VirtualNetwork, to reject an overlapping
        Subnet.
    type: list
    elements: dict
    default: []
"""


def remove(client, path, obj):
    if obj is None:
        return
    deadline = time.monotonic() + client.params["timeout"]
    if obj.get("status") != "Deleting":
        while True:
            try:
                client.request("tenant", "DELETE", path)
                break
            except NicoHTTPError as error:
                if error.status != 404:
                    raise
                break
            except NicoTransientError:
                if time.monotonic() >= deadline:
                    raise
                time.sleep(client.params["poll_interval"])
    while True:
        try:
            if get_or_none(client, "tenant", path) is None:
                return
        except NicoTransientError:
            if time.monotonic() >= deadline:
                raise
        if time.monotonic() >= deadline:
            raise NicoError("NICo has not confirmed deletion")
        time.sleep(client.params["poll_interval"])


def has_active_sibling_subnets(params, peer_subnets):
    resource_uid = params["osac_resource_uid"]
    parent = params["osac_virtual_network_id"]
    for peer in peer_subnets or []:
        metadata = peer.get("metadata") or {}
        spec = peer.get("spec") or {}
        if metadata.get("uid") == resource_uid:
            continue
        if metadata.get("deletionTimestamp"):
            continue
        # The shared Netris/CUDN subnet does not own a NICo prefix.
        # Keep unknown siblings until their controller has chosen a manager.
        strategy = (metadata.get("annotations") or {}).get("osac.openshift.io/implementation-strategy")
        if spec.get("virtualNetwork") == parent and strategy in (None, "", "nico"):
            return True
    return False


def list_remaining_prefixes(client, vpc_id):
    deadline = time.monotonic() + client.params["timeout"]
    while True:
        try:
            return _list(client, "tenant", "vpc-prefix", vpcId=vpc_id)
        except NicoTransientError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(client.params["poll_interval"])


def reconcile(client, kind, state, saved, parent=None, peers=None, peer_subnets=None):
    p = client.params
    parent = parent or {}
    vpc_id = _stable_vpc_id(p["osac_tenant_id"], p["osac_virtual_network_id"], p["site_id"])
    identity = {"siteId": p["site_id"], "tenantId": p["tenant_id"], "vpcId": vpc_id}
    if kind == "Subnet":
        identity.update(
            ipBlockId=saved.get("ipBlockId") or find_tenant_block(client, p["tenant_supernet"]),
            observedCidr=p["osac_subnet_cidr"],
        )
        if state == "present" and parent:
            if parent.get("vpcId") and parent["vpcId"] != vpc_id:
                raise NicoError("parent VirtualNetwork VPC differs from the OSAC VirtualNetwork")
            if "ipBlockId" in parent and parent["ipBlockId"] != identity["ipBlockId"]:
                raise NicoError("parent VirtualNetwork IP Block differs from the tenant supernet block")
    for key, value in identity.items():
        if key in saved and saved[key] != value:
            raise NicoError("saved network identity differs from the configured tenant, site or network")

    if kind == "Subnet" and state == "present":
        if not parent.get("observedCidr"):
            raise NicoError("parent VirtualNetwork has no observed CIDR")
        if parent.get("routeTarget") and not validate_route_target(parent["routeTarget"], parent.get("l3Vni")):
            raise NicoError("parent VirtualNetwork route-target does not match its L3 VNI")
        netris_owned = bool(parent.get("netrisOwned"))
        if netris_owned and normalize_l3_vni(parent.get("l3Vni")) is None:
            raise NicoError("the parent VirtualNetwork L3 VNI is missing or invalid")
        subnet = validate_subnet_block(client, identity["ipBlockId"], parent["observedCidr"])
        check_subnet_overlap(subnet, p["osac_resource_uid"], p["osac_resource_created"], peer_subnets or [])
        try:
            vpc = ensure_vpc(
                client,
                create=True,
                l3_vni=parent.get("l3Vni"),
                enforce_route_targets=netris_owned,
                vpc_owner="subnet" if netris_owned else "virtualNetwork",
            )
            identity.update(l3Vni=vpc["l3Vni"], routeTarget=vpc["routeTarget"])
            identity["vpcPrefixId"] = ensure_prefix(client, vpc_id, identity["ipBlockId"], subnet,
                                                    saved.get("vpcPrefixId"))
            return identity
        except NicoError as error:
            try:
                if netris_owned:
                    cleanup_vpc = get_or_none(client, "tenant", "vpc/" + vpc_id)
                    if cleanup_vpc is not None:
                        validate_vpc_identity(cleanup_vpc, p, vpc_id,
                                               "osac-" + p["osac_virtual_network_id"], "subnet")
                        if not list_remaining_prefixes(client, vpc_id) and \
                                not has_active_sibling_subnets(p, peer_subnets or []):
                            remove(client, "vpc/" + vpc_id, cleanup_vpc)
            except NicoError as cleanup_error:
                raise NicoError(f"{error}; NICo VPC cleanup also failed: {cleanup_error}") from cleanup_error
            raise

    if state == "present" and kind == "VirtualNetwork":
        network = validate_vn_cidr(p["osac_virtual_network_cidr"], p["tenant_supernet"])
        check_network_overlap(network, p["osac_resource_uid"], p["osac_resource_created"], peers or [])
        ip_block_id = find_tenant_block(client, p["tenant_supernet"])
        if saved.get("ipBlockId") and saved["ipBlockId"] != ip_block_id:
            raise NicoError("NICo IP Block differs from saved provider identity")
        assigned = provider_vni(p.get("vni_by_cidr", "{}"), network, p["tenant_supernet"])
        if assigned is not None and saved.get("l3Vni") and saved["l3Vni"] != assigned:
            raise NicoError("provider L3 VNI differs from the saved VirtualNetwork")
        vpc = ensure_vpc(client, create=True, l3_vni=assigned, enforce_route_targets=assigned is not None)
        return dict(identity, ipBlockId=ip_block_id, observedCidr=str(network),
                    l3Vni=vpc["l3Vni"], routeTarget=vpc["routeTarget"])

    vpc_path = "vpc/" + vpc_id
    vpc = get_or_none(client, "tenant", vpc_path)
    if vpc is not None:
        expected_vpc_owner = "subnet" if kind == "Subnet" and parent.get("netrisOwned") else "virtualNetwork"
        try:
            validate_vpc_identity(vpc, p, vpc_id, "osac-" + p["osac_virtual_network_id"],
                                  expected_vpc_owner)
        except NicoError as exc:
            raise NicoError("refusing to remove a network with different ownership") from exc
    if kind == "VirtualNetwork":
        remove(client, vpc_path, vpc)
        return {}
    name = "osac-" + p["osac_subnet_id"]
    matches = _named_prefixes(client, vpc_id, name) if vpc else []
    keys = {row["id"] for row in matches}
    if saved.get("vpcPrefixId"):
        keys.add(saved["vpcPrefixId"])
    if len(keys) > 1:
        raise NicoError("ambiguous NICo prefix ownership")
    if keys:
        path = "vpc-prefix/" + quote(keys.pop(), safe="")
        prefix = get_or_none(client, "tenant", path)
        if prefix and (not vpc or prefix.get("name") != name or prefix.get("vpcId") != vpc_id or
                       prefix.get("siteId") != p["site_id"] or prefix.get("ipBlockId") != identity["ipBlockId"]
                       or prefix.get("prefix") != p["osac_subnet_cidr"]):
            raise NicoError("refusing to remove a prefix with different ownership or CIDR")
        remove(client, path, prefix)
    if vpc is None:
        return {}
    remaining_prefixes = list_remaining_prefixes(client, vpc_id)
    if remaining_prefixes is not None and not remaining_prefixes and \
            not has_active_sibling_subnets(p, peer_subnets or []):
        parent_owns_vpc = "netrisOwned" not in parent and \
            (vpc.get("labels") or {}).get("osacVpcOwner") == "virtualNetwork"
        if "netrisOwned" in parent:
            parent_owns_vpc = not bool(parent["netrisOwned"])
        if not parent_owns_vpc:
            remove(client, vpc_path, vpc)
    return {}


def main():
    module = AnsibleModule(argument_spec={
        "resource": {"type": "dict", "required": True},
        "kind": {"type": "str", "choices": ["VirtualNetwork", "Subnet"], "required": True},
        "state": {"type": "str", "choices": ["present", "absent"], "required": True},
        "parent_network": {"type": "dict", "default": {}},
        "peer_networks": {"type": "list", "elements": "dict", "default": []},
        "peer_subnets": {"type": "list", "elements": "dict", "default": []},
    })
    resource = module.params["resource"]
    kind, state = module.params["kind"], module.params["state"]
    try:
        env = {key: os.environ["NICO_BMAAS_" + key.upper()] for key in (
            "api_url", "token_url", "tenant_org", "tenant_id", "osac_tenant_id",
            "site_id", "routing_profile", "tenant_supernet",
        )}
        metadata = resource["metadata"]
        labels = metadata["labels"]
        if metadata["annotations"]["osac.openshift.io/tenant"] != env["osac_tenant_id"]:
            raise NicoError("resource tenant differs from the authorized NICo binding")
        env.update(
            token_host=os.getenv("NICO_BMAAS_TOKEN_HOST", ""), allow_http=False,
            tenant_auth={"client_id": os.environ["NICO_BMAAS_TENANT_CLIENT_ID"],
                         "client_secret": os.environ["NICO_BMAAS_TENANT_CLIENT_SECRET"]},
            timeout=600, poll_interval=5,
        )
        if kind == "Subnet":
            env.update(osac_virtual_network_id=resource["spec"]["virtualNetwork"],
                       osac_subnet_id=labels["osac.openshift.io/subnet-uuid"],
                       osac_subnet_cidr=resource["spec"]["ipv4Cidr"],
                       osac_resource_uid=metadata["uid"],
                       osac_resource_created=metadata["creationTimestamp"])
        else:
            env.update(vni_by_cidr=os.getenv("NICO_BMAAS_VNI_BY_CIDR", "{}"),
                       osac_virtual_network_id=labels["osac.openshift.io/virtualnetwork-uuid"],
                       osac_virtual_network_cidr=resource["spec"]["ipv4Cidr"],
                       osac_resource_uid=metadata["uid"],
                       osac_resource_created=metadata["creationTimestamp"])
        if any(not value for key, value in env.items() if key not in ("allow_http", "token_host")):
            raise NicoError("NICo provider configuration or resource identity is incomplete")
        identity = reconcile(NicoClient(env), kind, state, resource.get("status", {}).get("nico") or {},
                             module.params["parent_network"], module.params["peer_networks"],
                             module.params["peer_subnets"])
        module.exit_json(network=identity)
    except (KeyError, NicoError) as error:
        module.fail_json(msg=str(error))


if __name__ == "__main__":
    main()
