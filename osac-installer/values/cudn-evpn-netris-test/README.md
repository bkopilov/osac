# CUDN EVPN/Netris VMaaS + BMaaS E2E profile

This is the explicit opt-in installer profile for the Phase 1 IPv4 CUDN EVPN
environment used with VMaaS and BMaaS. VMs and bare-metal instances use the
same EVPN/Netris NetworkClass and can therefore be attached to the same VPC.
It is intentionally separate from the base chart and all normal profiles.

The profile provides:

- the normal VMaaS infrastructure and OSAC instance values;
- BMaaS with the Metal3 backend enabled for bare-metal inventory;
- `netris` as the fabric manager and `cudn_evpn` as the k8s manager via the
  operator's nested `networkManagers` registration map;
- a default `NetworkClass` with `fabricManager: netris` and
  `k8sManager: cudn_evpn`;
- the standard Netris AAP instance-group configuration needed by the EVPN
  fabric and network fulfillment jobs.

Before installing, the target OpenShift cluster must already have the Phase 1
EVPN/BGP/VTEP prerequisites, the EVPN `FRRConfiguration`, the `cudn_evpn`
implementation, and the Metal3 BareMetalHost inventory needed by BMaaS. This
profile only registers and selects the managers; it does not install the FRR
operator, create the `FRRConfiguration`, provision the external fabric, or
implement the manager.

Netris passwords, SSH keys, and site-specific values must be supplied through
a private values file. From `osac-installer/`:

```bash
make install PLATFORM=openshift PROFILE=cudn-evpn-netris-test NS=osac \
  INSTANCE_VALUES_EXTRA="-f cudn-evpn-netris-test-secrets.local.yaml"
```

## NICo AAP credentials

This profile registers the NICo FNN manager, but the installer does not create
the NICo AAP credential. After installation, create an AAP credential that
injects a trusted CA bundle and the following environment into the NICo job
templates:

```text
SSL_CERT_FILE={{ tower.filename }}
NICO_BMAAS_API_URL=<NICo REST API URL>
NICO_BMAAS_TOKEN_URL=<OIDC token endpoint>
NICO_BMAAS_TENANT_ORG=<NICo tenant organization>
NICO_BMAAS_PROVIDER_ORG=<NICo provider organization>
NICO_BMAAS_TENANT_ID=<NICo tenant UUID>
NICO_BMAAS_OSAC_TENANT_ID=<OSAC tenant ID>
NICO_BMAAS_NETWORK_VIRTUALIZATION_TYPE=FNN
NICO_BMAAS_FNN_FABRIC_MANAGED=true
NICO_BMAAS_SITE_ID=<approved NICo Site UUID>
NICO_BMAAS_TENANT_SUPERNET=<tenant IPv4 supernet>
NICO_BMAAS_ROUTING_PROFILE=<site routing profile>
NICO_BMAAS_TENANT_CLIENT_ID=<OIDC client ID>
NICO_BMAAS_PROVIDER_CLIENT_ID=<OIDC client ID>
NICO_BMAAS_TENANT_CLIENT_SECRET={{ client_secret }}
NICO_BMAAS_PROVIDER_CLIENT_SECRET={{ client_secret }}
```

Use separately scoped tenant and provider identities when your NICo realm
provides them; the two client IDs and secrets do not need to be identical.
Associate the credential with the create/delete VirtualNetwork, Subnet,
SecurityGroup, and BareMetalInstance job templates.

`scripts/dev-full/configure-nico-fnn-pilot.py` shows the AAP credential-type and
injector shape, but it is written for the NICo-as-fabric-manager pilot. Do not
use it unchanged for this combined Netris + NICo profile; configure the
credential against this profile's `netris` fabric manager and `nico` FNN member.

The Makefile profile selection is the installation wiring for this profile;
the standard CI workflows continue to use their existing profiles.
