# NICo FNN DPU underlay

This provider-admin role configures one DPU/HBN as a third-party BGP EVPN VTEP.
It is not part of tenant VirtualNetwork, Subnet, or BareMetalInstance
provisioning. Run it after NICo Site and DPU discovery and before tenants use
`consumer: nico`.

Each host in the `nico_dpus` inventory group requires:

- `nico_fnn_underlay_asn`: unique local ASN from the provider ASN pool
- `nico_fnn_underlay_router_id`: unique IPv4 router-id
- `nico_fnn_underlay_loopback_ipv4`: unique loopback/VTEP IPv4 address
- `nico_fnn_underlay_vtep_source`: defaults to the loopback/VTEP address
- `nico_fnn_underlay_neighbor_interface`: DPU port facing the routed leaf

The peering uses FRR eBGP unnumbered on the configured interface and activates
the `l2vpn evpn` address family. With IPv6 link-local peering, no explicit
neighbor IPv4 address is configured. The role manages the loopback address and
link-local neighbor interface with Netplan when
`nico_fnn_underlay_manage_addresses` is true; disable it when NICo or the DPU
base image owns address configuration. NICo/HBN uses the loopback as the VXLAN
source when it programs tenant L3VNIs; the underlay role does not create those
tenant VXLAN interfaces.

Run the provider-admin playbook before tenant provisioning:

```shell
ansible-playbook playbook_osac_configure_nico_fnn_underlay.yml \
  -i <dpu-inventory> --limit nico_dpus
```

The fabric administrator must independently configure the corresponding leaf
ports for routed eBGP unnumbered EVPN peering and accept the DPU as a
third-party VTEP.
