# Network Backend Configuration

The network backend controls how hosted clusters get their networking
infrastructure (server clusters, NAT, DNS, MetalLB). Configure it under
`global.networking` in your environment values file. Helm derives operator
manager ConfigMaps, AAP instance-group environment variables, and the default
NetworkClass from that single block.

For general AAP configuration see [AAP Configuration](aap-configuration.md).

## Fabric vs Kubernetes managers

`fabricManager` and `k8sManager` are the facade inputs. They match the operator /
NetworkClass manager names and select the AAP backend:

| `fabricManager` | `k8sManager` | Derived AAP backend | Status |
|-----------------|--------------|---------------------|--------|
| `netris` | `""` | `netris` / `netris.steps` | Supported |
| `agentless_net` | `""` | `agentless_net` / `agentless_net.steps` | VirtualNetwork namespace plus Subnet VLAN, gateway, and DHCP |
| `""` | `k8s_only` | `agentless_net` / `agentless_net.steps` | Supported (default) |
| `""` | `""` | Must set managers via `global.networking.networkClass` or expert overrides | Expert only |
| `cudn_net` | `""` | `ci` / `ci.steps` (explicit AAP override) | Virtual-BMH CaaS only |
| `vlan` | * | — | Reserved; Helm render fails |

Setting both managers non-empty fails during render. The removed
`provider` / `overlay` keys also fail with a migration message.

## What Helm derives

When `global.networking.fabricManager` is `netris`, Helm automatically:

- Enables `operator.networkManagers.fabricManagers.netris`
- Sets `NETWORK_CLASS`, `NETWORK_STEPS_COLLECTION`, and shared `NETRIS_*` fields on
  both AAP instance groups when they are enabled (no manual duplication)
- Sets `NETRIS_VALIDATE_CERTS` on both AAP instance groups from
  `global.networking.netris.validateCerts`
- Points the generated NetworkClass at `fabricManager: netris`

When `fabricManager` is empty and `k8sManager` is `k8s_only`, Helm enables
`operator.networkManagers.k8sManagers.k8s_only`, sets the agentless AAP backend,
and points the NetworkClass at `k8sManager: k8s_only`.

When `fabricManager` is `agentless_net`, Helm enables the AgentlessNet fabric
manager, selects the AgentlessNet AAP collection, and points the NetworkClass
at `fabricManager: agentless_net`. VirtualNetwork create/delete provisions a
UID-keyed Linux namespace, `/31` transit uplink, and namespace forwarding
baseline on the single configured network node. Subnet create/delete adds a
Cumulus VLAN to configured trunks, creates a namespace gateway interface, and
reconciles one supervised DHCP service per VirtualNetwork. SecurityGroup,
ExternalIPPool, ExternalIP, ExternalIPAttachment, NATGateway, workload
attachment, and external routing remain unsupported. This is separate
from the default `k8s_only` profile, which provisions Kubernetes-native
networking.

For virtual-BMH CaaS, `values/caas-ci/instance.yaml` selects `cudn_net`, no
k8s manager, explicitly registers the existing operator CUDN fabric-manager
ConfigMap, and retains `global.expertOverrides.aap: true` with
`NETWORK_CLASS=ci` / `NETWORK_STEPS_COLLECTION=ci.steps`. Rendering fails if
CaaS/BMaaS is disabled, the default NetworkClass conflicts, the CUDN manager
is not registered, the operator is disabled, or the operator lacks the two
enabled AAP groups and matching `ci.steps` keys.

The CUDN operator manager handles VN/Subnet overlay provisioning on OpenShift. The `ci.steps` cluster roles still wait for
operator-bound Agents and read Agent IPs for external-access ingress DNS. They
have not been disabled or replaced: verify these steps in fresh full-install CI
before choosing any new ingress address source. This path does not claim
physical fabric provisioning by Netris.

The facade does **not** enable the AAP instance groups themselves. Set both
`aap.instanceGroups.clusterFulfillment.enabled` and
`aap.instanceGroups.networkFulfillment.enabled` to `true` for Netris-backed
provisioning. Cluster fulfillment receives `NETWORK_CLASS` /
`NETWORK_STEPS_COLLECTION` plus cluster-specific Netris fields; network
fulfillment receives the shared Netris connection fields only.

The generated Netris connection fields are installation-owned. Do not set
`NETRIS_CONTROLLER_URL`, `NETRIS_VALIDATE_CERTS`, or `NETRIS_CA_PATH` in the
low-level `aap.instanceGroups.*.config` or `secret` maps; Helm rejects those
keys and their supported aliases. Managed execution pods export all three
canonical names explicitly and reject protected `extra_vars` before a Netris
request. Keep ordinary launch variables enabled for OSAC resource payloads.

### NICo FNN credentials

When `global.networking.fabricManager=netris` and
`global.networking.fnnMember=nico`, the installer registers the NICo manager
but does not create its AAP credential. An administrator must create an AAP
credential that injects a trusted CA bundle and the `NICO_BMAAS_*` environment
used by `nico.steps`. At minimum, configure the API and token URLs, tenant and
provider organizations and OAuth clients, the NICo tenant and OSAC tenant IDs,
the approved Site UUID, tenant supernet, routing profile, FNN mode, and
`NICO_BMAAS_FNN_FABRIC_MANAGED=true`. Keep OAuth client secrets in the AAP
credential; never place them in installer values or repository files.

Associate that credential with every NICo-backed VirtualNetwork, Subnet,
SecurityGroup, and BareMetalInstance job template. The development pilot script
can illustrate the AAP injector, but it targets NICo as the fabric manager; a
combined Netris + NICo deployment needs the same credential contract with the
Netris fabric manager selected by the NetworkClass.

### Manual NICo VPC VNIs

Every new OSAC FNN VPC sends an explicit VNI. Both the import and export
overrides include a literal `0:<VNI>` alongside the named profile's other
targets. The NICo tenant client needs read access to the Site routing profile.

1. Reserve manual VNIs in the NICo pool for the chosen profile. For a new
   site, merge [the example TOML](../scripts/nico-fnn/manual-vni.toml) into
   the complete `nico-api.siteConfig.nicoApiSiteConfig` string in your NICo
   deployment and apply it with the site's usual Helm release. Replace the
   corresponding pool sections, preserving unrelated settings. Set
   `auto_assign = false` on every VPC range. The example reserves 39 and 40
   for external VPCs and 100 and 101 for internal VPCs. Ends are exclusive.
   Leave the infrastructure pool `pools.vni` unchanged.
2. On an existing NICo site, have the site operator verify the actual pool
   reservations and migrate automatic entries before reusing them. Updating
   site TOML alone does not change previously initialized database rows.
   OSAC never rewrites the NICo database or reallocates existing VPCs.
3. Select the source of the VNI according to the NetworkClass.
   * With Netris as fabric manager and `fnnMember: nico`, reserve
     the Netris L3 VNI range in the appropriate manual NICo pool. The
     Subnet uses the parent VirtualNetwork's `l3Vni` and fails if it is
     missing. A standalone mapping cannot override it.
   * With NICo as fabric manager, inject `NICO_BMAAS_VNI_BY_CIDR` from the
     provider AAP credential. Map each approved VirtualNetwork CIDR, including
     the default network, to a distinct integer from 1 to 16777215 in the
     reserved pool. Use the same assignments on redeploy. Existing VPCs
     without a mapping remain readable. An unmapped new network fails
     before OSAC sends a create request.

For the NICo-only dev-full pilot, export the map before
`install-nico-fabric-pilot` or `redeploy-nico-pilot`. The installer checks the
default network and injects the map into the pilot credential.

```bash
export NICO_BMAAS_VNI_BY_CIDR='{"10.182.0.0/24":39,"10.182.1.0/24":40}'
```

### Single-DPU bare-metal provisioning

In the combined profile, create the VM Subnet first, then create the
bare-metal Subnets before starting VMs. The existing CUDN EVPN API guard
rejects additional Subnets once the first Subnet contains a VM. The oldest
eligible Subnet uses Netris and CUDN EVPN. Additional Subnets automatically use the
NetworkClass FNN member for bare metal. A Subnet with the existing
`osac.openshift.io/skip-k8s-manager: "true"` annotation goes directly to
NICo even if it is first. Existing fabric prefixes retain their manager.
With NICo as the sole fabric manager, every Subnet uses NICo.

Create an ordinary Subnet and reference it in the BareMetalInstance network
attachment. Each NICo FNN host has one DPU. The OSAC interface name identifies
the offering's port. NICo chooses the DPU on the allocated host. The instance
request contains exactly one physical interface using the Subnet's NICo prefix.

```json
{"interfaces": [{"vpcPrefixId": "<NICo VPC prefix ID>", "isPhysical": true}]}
```

### Install a numbered BGP underlay on Machine-a-Tron

This optional provider step runs on the MAT host before tenant provisioning.
Use a trusted checkout with Python 3, PyYAML, iproute2 and systemd. Each DPU
needs a running `frr@<name>.service` with zebra and bgpd, a matching FRR
pathspace, and `NetworkNamespacePath=/run/netns/<namespace>`. Bring up the
bridge and attach its uplink first. Configure the opposite /31 and reciprocal
ASNs on the fabric leaf, with IPv4 unicast and EVPN enabled.

Copy [the two-DPU example](../scripts/nico-fnn/underlay.example.yaml) and
replace the documentation addresses with the provider's link and VTEP
assignments. Each `routerId` must match its /32 `loopback` and MAT VTEP.
Use one file per host. From the repository root on that host, run the
following commands with the absolute path to your edited YAML.

```bash
sudo make -C osac-installer check-nico-fnn-underlay UNDERLAY_YAML=/etc/mat/underlay.yaml
sudo make -C osac-installer install-nico-fnn-underlay UNDERLAY_YAML=/etc/mat/underlay.yaml
for dpu in dpu1 dpu2; do
  sudo vtysh -N "$dpu" -c 'show bgp ipv4 unicast summary'
  sudo vtysh -N "$dpu" -c 'show bgp l2vpn evpn summary'
done
```

Both targets validate all entries, namespace bindings, uplinks, existing
peers and FRR syntax before any writes. Installation adds the addresses and
an FRR fragment at `/etc/frr/<name>/osac-underlay.conf`. An
`osac-underlay.conf` drop-in for each FRR unit restores them at service start.
The installer leaves matching peers under their current management and
refuses conflicting configurations. It never restarts FRR or saves the full
running configuration. A runtime failure can leave some DPUs configured.
Inspect the reported DPU before retrying.

The new peer trusts inbound routes from the provider leaf. IPv4 export is
limited to the local VTEP and EVPN export to locally originated paths.
Confirm both summaries show an established peer with numeric prefix counts.
FNN manages tenant VRFs and route targets separately when a DPU is assigned.
After attachment, check the tenant VRF's VNI and both `0:<VNI>` targets in
`vtysh -N <name> -c 'show running-config'`.

## Netris example

```yaml
global:
  networking:
    fabricManager: netris
    k8sManager: ""
    netris:
      controllerUrl: "https://redhat-ctl.netris.io"
      validateCerts: true
      # Optional customer-created ConfigMap in the AAP namespace.
      # It must contain the PEM chain under the fixed bundle.pem key.
      caBundle:
        configMap: "customer-netris-ca"
      credentials:
        username: "netris"
        externalSecret: true
      siteId: "5"
      tenantId: "1"
      tenantName: "Admin"

aap:
  instanceGroups:
    clusterFulfillment:
      enabled: true
    networkFulfillment:
      enabled: true
```

When Netris is selected, the schema requires `controllerUrl` (HTTPS), credentials,
`siteId`, `tenantId`, and `tenantName`. Credentials may contain either a direct
password or `externalSecret: true` when the `netris-credentials` Secret is
managed outside Helm.

TLS certificate verification defaults to `true`. Set
`global.networking.netris.validateCerts: false` only for a trusted,
non-production Netris endpoint using a self-signed certificate.

### Netris HTTPS trust

For a Netris controller signed by a private or customer CA, create the CA
ConfigMap in the AAP namespace before installing OSAC:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: customer-netris-ca
immutable: true
data:
  bundle.pem: |
    -----BEGIN CERTIFICATE-----
    ...
    -----END CERTIFICATE-----
```

Set `global.networking.netris.caBundle.configMap` to that ConfigMap name and
keep `global.networking.netris.validateCerts: true`. The installer does not
create the ConfigMap and never receives the PEM contents. It passes the name
to AAP config-as-code, which mounts `bundle.pem` read-only at
`/etc/netris/ca/bundle.pem` in OSAC-managed Netris execution pods and sets
`NETRIS_CA_PATH` for the Ansible requests. The ConfigMap must be in the same
namespace as AAP and is required at pod start; a missing object or key causes
the job pod to fail with `FailedMount`.

The Enclave Wizard exposes the ConfigMap name through the installer schema as
an optional text value. It does not upload or store certificate material.
HTTP is suitable only for an isolated test profile; production Netris
configuration uses HTTPS and certificate validation.

To rotate the CA, create a new immutable ConfigMap, update the Helm value to
the new name, and reconcile the release. Verify a new job pod mounts the new
bundle and completes a Netris operation before deleting the old ConfigMap.
For rollback, restore the previous ConfigMap name while it remains available,
reconcile, and verify a new job pod before cleanup.

## AgentlessNet VirtualNetwork and Subnet baseline

```yaml
global:
  networking:
    fabricManager: agentless_net
    k8sManager: ""
```

Use `fabricManager: agentless_net` and `k8sManager: ""` to select the
AgentlessNet fabric manager. The `values/agentless-net-stub.yaml` installer overlay
sets this profile and clears AAP expert overrides so the selected backend
reaches the fulfillment instance group. AgentlessNet jobs read serialized
YAML/JSON in `AGENTLESS_NET_VN_INVENTORY` from the existing
`network-fulfillment-ig` ConfigMap. It describes exactly one authoritative host
under `all.children.net_nodes.hosts`, with `ansible_host`, `ansible_user`, and
an optional `ansible_port`. Subnet jobs also require one or more Cumulus hosts
under `all.children.switches.hosts`, each with `ansible_host`, `ansible_user`,
and a nonempty `trunk_ports` list. `ansible_network_os` defaults to `cumulus`;
an explicitly different platform is rejected. `ansible_port` is optional and
defaults to 22. Physical trunk ports and SSH access remain administrator-owned
inventory.
VirtualNetwork-only jobs may omit the switch group. The networking worker
already imports this ConfigMap and its Secret through `envFrom`; no additional
volume or Helm schema values are needed.
Configure SSH access through an AAP machine
credential or the `AGENTLESS_NET_SSH_PRIVATE_KEY` value supplied by the
`network-fulfillment-ig` Secret. Credentials are not stored in the inventory.

VirtualNetwork create/delete establishes the namespace, `/31` transit link, and
forwarding baseline. Subnet create/delete reserves a stable VLAN ID in the same
SQLite database as its parent, adds the VLAN to each configured switch trunk,
creates a namespace gateway interface, and updates the per-VirtualNetwork DHCP
service. Before a new reservation, the role reads `bridge -j vlan show` from
every configured switch and `nv show system global reserved vlan --output
json`. It excludes active memberships (including ranges and PVIDs), the NVUE
internal reserved range, the reported L3-VNI range, and all SQLite allocations,
then selects the lowest free VLAN in 1–4094. Retries reuse the saved VLAN even
when it appears in switch discovery. Discovery and validation complete before
reservation or switch changes. The managed node must provide `iproute2`,
`dnsmasq`, `ss`, and either running systemd or a reachable dedicated Supervisor
daemon. The role derives the service manager on the managed node and reuses the
manager identified by an existing VN-owned service file. Conflicting owned
service files fail closed; no DHCP manager selector is configured in the
instance-group ConfigMap. Tenant VirtualNetwork and Subnet create commands and
API inputs remain unchanged; VLAN bounds and DHCP-manager selection are
internal provider details.

The provider keeps the merged VirtualNetwork `/31` transit link and SQLite
state format; it does not implement the accepted design's separate `/30` pool
or JSON state. Existing SQLite VLAN assignments remain stable, including IDs
from the former 100–199 range. The legacy CaaS JSON allocator and its VLAN pool
and transit-address calculations remain unchanged. Switch discovery protects
against already configured foreign VLANs, but it cannot atomically coordinate
with an independently running legacy allocator; use one authoritative unified
allocator per fabric. The Subnet role never assigns host access ports.
SecurityGroups, NAT/BGP/external access, workload attachment, tenant defaults,
and failover are outside this backend slice. Manager replacement requires
draining and replacing resources; switching the backend of an existing
VirtualNetwork is unsupported.

Use the existing `aap.instanceGroups.networkFulfillment.config` mapping to
supply `AGENTLESS_NET_VN_INVENTORY`; see the
[inventory shape](../../osac-aap/README.md#networking). Keep credentials in the
existing Secret or AAP machine credential. The VN and Subnet paths retain `/31`
transit links from the parent CR CIDR and SQLite state, as described above.

## Expert overrides

Set `global.expertOverrides.aap`, `global.expertOverrides.networkClass`, or
`global.expertOverrides.networkManagers` to keep the corresponding low-level
values authoritative instead of the facade:

| Override | Low-level block |
|----------|-----------------|
| `expertOverrides.aap` | `aap.instanceGroups.clusterFulfillment` / `networkFulfillment` |
| `expertOverrides.networkClass` | legacy top-level `networkClass` (disabled by default) |
| `expertOverrides.networkManagers` | `operator.networkManagers` |

Normal deployments should leave these overrides `false` and configure
`global.networking` only.

## Advanced / manual configuration

Prefer the facade above. When not using it, set variables on
`aap.instanceGroups` directly and set `global.expertOverrides.aap: true`.

### Derived AAP backends

| `NETWORK_CLASS` | `NETWORK_STEPS_COLLECTION` | Description |
|-----------------|---------------------------|-------------|
| `netris` | `netris.steps` | Netris controller API |
| `agentless_net` | `agentless_net.steps` | Agentless network backend (no physical fabric) |
| (empty) | (empty) | No AAP network backend selected |

### ConfigMap variables

The installation-owned controller URL, certificate-validation mode, and CA
path are not expert-overridable here. Configure them with
`global.networking.netris`.

| Variable | Description |
|----------|-------------|
| `NETRIS_USERNAME` | Netris API username |
| `NETRIS_SITE_ID` | Netris site ID (integer) |
| `NETRIS_TENANT_ID` | Netris tenant ID (integer) |
| `NETRIS_TENANT_NAME` | Netris tenant name |
| `NETRIS_MGMT_VPC_ID` | Management VPC ID |
| `NETRIS_MGMT_VPC_NAME` | Management VPC name |
| `NETRIS_RESOURCE_CLASS_MAP` | JSON dict mapping resource classes to config (see below) |
| `SERVER_SSH_BASTION_HOST` | Bastion hostname/IP for SSH to bare-metal servers |
| `SERVER_SSH_BASTION_USER` | Bastion SSH username |
| `SERVER_SSH_USER` | Server SSH username |
| `SERVER_MGMT_ROUTE_DESTINATION` | Management route destination CIDR |
| `SERVER_MGMT_ROUTE_GATEWAY` | Management route gateway IP |

### Secret variables

Values must be plaintext — Helm base64-encodes them when rendering the
Kubernetes Secret. Do not pre-encode them.

| Variable | Description |
|----------|-------------|
| `NETRIS_PASSWORD` | Netris API password |

Prefer `global.networking.netris.credentials.externalSecret: true` with the
fixed `netris-credentials` Secret when the password is managed outside Helm.

### SSH keys

SSH private keys must be added directly to the `cluster-fulfillment-ig`
Kubernetes Secret:

| Key | Description |
|-----|-------------|
| `SERVER_SSH_KEY` | Private key for SSH to bare-metal servers |
| `SERVER_SSH_BASTION_KEY` | Private key for SSH to the bastion host |

### `NETRIS_RESOURCE_CLASS_MAP` format

```json
{
  "fc430": {
    "server_cluster_template_id": 89,
    "mgmt_interface": "ens4",
    "vpc_interfaces": ["ens13"]
  }
}
```

Each key is a resource class name. `server_cluster_template_id` is the Netris
server cluster template ID, `mgmt_interface` is the management NIC name, and
`vpc_interfaces` lists the data-plane NIC names.

### Expert Helm example

```yaml
global:
  expertOverrides:
    aap: true

aap:
  instanceGroups:
    clusterFulfillment:
      enabled: true
      config:
        NETWORK_CLASS: "netris"
        NETWORK_STEPS_COLLECTION: "netris.steps"
        NETRIS_USERNAME: "netris"
        NETRIS_SITE_ID: "5"
        NETRIS_TENANT_ID: "1"
        NETRIS_TENANT_NAME: "Admin"
        NETRIS_MGMT_VPC_ID: "4"
        NETRIS_MGMT_VPC_NAME: "RH-Infra"
        NETRIS_RESOURCE_CLASS_MAP: '{"fc430": {"server_cluster_template_id": 89, "mgmt_interface": "ens4", "vpc_interfaces": ["ens13"]}}'
      secret:
        NETRIS_PASSWORD: "<netris-password>"
    networkFulfillment:
      enabled: true
      config:
        NETRIS_USERNAME: "netris"
        NETRIS_SITE_ID: "5"
        NETRIS_TENANT_ID: "1"
        NETRIS_TENANT_NAME: "Admin"
      secret:
        NETRIS_PASSWORD: "<netris-password>"
```

Only non-empty values are rendered into the ConfigMap. Keep secrets in a
gitignored `.local.yaml` file or pass them with
`--set-string aap.instanceGroups.clusterFulfillment.secret.NETRIS_PASSWORD=...`.
