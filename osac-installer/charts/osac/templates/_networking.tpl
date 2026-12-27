{{/*
Expand global.networking into the effective NetworkClass fields and AAP knobs.

Public API is manager-first:
  fabricManager: "" | netris | agentless_net | cudn_net (CaaS/ci.steps only; vlan reserved)
  k8sManager: "" | k8s_only | cudn_evpn
  fnnMember: "" | nico

Defaults when keys are omitted: fabricManager "" + k8sManager k8s_only (agentless).
Setting fabricManager to netris without an explicit k8sManager leaves k8sManager empty.

Validated combinations:
  - fabricManager=netris + fnnMember=nico + k8sManager=cudn_evpn → shared NetworkClass
  - fabricManager=agentless_net + k8sManager="" → AgentlessNet stub + NetworkClass fabricManager=agentless_net
  - fabricManager=cudn_net + k8sManager="" → CaaS ci.steps + CUDN NetworkClass
  - fabricManager="" + k8sManager=k8s_only → agentless AAP + NetworkClass k8sManager=k8s_only
  - fabricManager="" + k8sManager="" → expert empty profile; networkClass must supply a manager

Rejected combinations:
  - any use of removed keys provider / overlay
  - k8s_only with a non-empty fabricManager
  - fnnMember with anything other than netris + cudn_evpn
  - cudn_evpn with anything other than netris + nico
  - fabricManager netris without a netris config block
  - fabricManager vlan (reserved); cudn_net without CaaS/ci.steps is rejected by validateValues
  - unknown fabricManager / k8sManager values
  - empty profile with no manager on the effective NetworkClass

Returns a dict with:
  fabricManager, k8sManager, aapNetrisEnabled, aapAgentlessEnabled, netris,
  networkClass, aap
*/}}
{{- define "osac.networking.effective" -}}
{{- $networking := ((.Values.global).networking) | default dict -}}

{{- if or (hasKey $networking "provider") (hasKey $networking "overlay") -}}
  {{- fail "global.networking.provider and global.networking.overlay were removed; set fabricManager and k8sManager instead (see docs/network-backend.md)" -}}
{{- end -}}

{{- $fabricManager := $networking.fabricManager | default "" -}}
{{- $k8sManager := "" -}}
{{- if hasKey $networking "k8sManager" -}}
  {{- $k8sManager = $networking.k8sManager | default "" -}}
{{- else if eq $fabricManager "" -}}
  {{- $k8sManager = "k8s_only" -}}
{{- end -}}
{{- $fnnMember := $networking.fnnMember | default "" -}}

{{- $allowedFabric := list "" "netris" "agentless_net" "cudn_net" "nico" -}}
{{- $reservedFabric := list "vlan" -}}
{{- $allowedK8s := list "" "k8s_only" "cudn_evpn" -}}
{{- $allowedFNN := list "" "nico" -}}

{{- if has $fabricManager $reservedFabric -}}
  {{- fail (printf "global.networking.fabricManager %q is reserved and not yet supported" $fabricManager) -}}
{{- end -}}
{{- if not (has $fabricManager $allowedFabric) -}}
  {{- fail (printf "global.networking.fabricManager must be \"\", netris, nico, agentless_net, or cudn_net (got %q)" $fabricManager) -}}
{{- end -}}
{{- if not (has $k8sManager $allowedK8s) -}}
  {{- fail (printf "global.networking.k8sManager must be \"\", k8s_only, or cudn_evpn (got %q)" $k8sManager) -}}
{{- end -}}
{{- if not (has $fnnMember $allowedFNN) -}}
  {{- fail (printf "global.networking.fnnMember must be \"\" or nico (got %q)" $fnnMember) -}}
{{- end -}}
{{- if and (eq $k8sManager "k8s_only") (ne $fabricManager "") -}}
  {{- fail "global.networking.k8sManager=k8s_only requires fabricManager to be empty" -}}
{{- end -}}
{{- if and (ne $fnnMember "") (eq $fabricManager "") -}}
  {{- fail "global.networking.fnnMember requires a non-empty fabricManager" -}}
{{- end -}}
{{- if and (ne $fnnMember "") (eq $fnnMember $fabricManager) -}}
  {{- fail (printf "global.networking cannot use %q as both fabricManager and fnnMember" $fnnMember) -}}
{{- end -}}
{{- if and (ne $fnnMember "") (or (ne $fabricManager "netris") (ne $k8sManager "cudn_evpn")) -}}
  {{- fail "global.networking.fnnMember=nico requires fabricManager=netris and k8sManager=cudn_evpn" -}}
{{- end -}}
{{- if and (eq $k8sManager "cudn_evpn") (or (ne $fabricManager "netris") (ne $fnnMember "nico")) -}}
  {{- fail "global.networking.k8sManager=cudn_evpn requires fabricManager=netris and fnnMember=nico" -}}
{{- end -}}
{{- if and (eq $fabricManager "netris") (not $networking.netris) -}}
  {{- fail "global.networking.fabricManager=netris requires global.networking.netris configuration" -}}
{{- end -}}

{{- $aapNetrisEnabled := eq $fabricManager "netris" -}}
{{- $aapAgentlessEnabled := or (eq $fabricManager "agentless_net") (eq $k8sManager "k8s_only") -}}
{{- $aapNetworkClass := "" -}}
{{- $aapNetworkSteps := "" -}}
{{- if $aapNetrisEnabled -}}
  {{- $aapNetworkClass = "netris" -}}
  {{- $aapNetworkSteps = "netris.steps" -}}
{{- else if eq $fabricManager "nico" -}}
  {{- $aapNetworkClass = "nico" -}}
  {{- $aapNetworkSteps = "nico.steps" -}}
{{- else if eq $fabricManager "agentless_net" -}}
  {{- $aapNetworkClass = "agentless_net" -}}
  {{- $aapNetworkSteps = "agentless_net.steps" -}}
{{- else if eq $fabricManager "cudn_net" -}}
  {{- $aapNetworkClass = "ci" -}}
  {{- $aapNetworkSteps = "ci.steps" -}}
{{- else if $aapAgentlessEnabled -}}
  {{- $aapNetworkSteps = "agentless_net.steps" -}}
{{- end -}}

{{- $defaultTitle := "K8s-only networking" -}}
{{- $defaultDescription := "Provides Kubernetes-native networking without a separate physical fabric." -}}
{{- if eq $fabricManager "netris" -}}
  {{- $defaultTitle = "Netris Network Implementation" -}}
  {{- $defaultDescription = "Provisions networking resources using Netris Controller API." -}}
{{- else if eq $fabricManager "nico" -}}
  {{- $defaultTitle = "NICo FNN" -}}
  {{- $defaultDescription = "Site-local IPv4 VPCs and exact prefixes for NICo bare-metal attachments." -}}
{{- else if eq $fabricManager "agentless_net" -}}
  {{- $defaultTitle = "AgentlessNet VirtualNetwork and Subnet baseline" -}}
  {{- $defaultDescription = "Implements UID-keyed VirtualNetwork namespaces, /31 transit links, Cumulus Subnet VLANs, gateways, and per-VirtualNetwork DHCP. SecurityGroups, NAT, workload attachment, BGP, and external access remain unsupported." -}}
{{- else if eq $fabricManager "cudn_net" -}}
  {{- $defaultTitle = "CUDN Network Implementation" -}}
  {{- $defaultDescription = "CUDN overlay for virtual bare-metal CaaS." -}}
{{- else if and (eq $fabricManager "") (eq $k8sManager "") -}}
  {{- $defaultTitle = "Custom Network Implementation" -}}
  {{- $defaultDescription = "NetworkClass managers are supplied via networkClass overrides." -}}
{{- end -}}

{{- $defaultNetworkClass := dict
  "enabled" true
  "title" $defaultTitle
  "description" $defaultDescription
  "fabricManager" $fabricManager
  "fnnMember" $fnnMember
  "k8sManager" $k8sManager
  "isDefault" true
  "defaults" (dict
    "virtualNetworkIPv4CIDR" "10.200.0.0/16"
    "subnetIPv4CIDR" "10.200.0.0/20"
    "enableNatGateway" false
    "egressRules" (list (dict "protocol" "PROTOCOL_ALL" "ipv4Cidr" "0.0.0.0/0"))
  )
-}}

{{- $networkClassOverride := $networking.networkClass | default dict -}}
{{- $effectiveNetworkClass := mergeOverwrite (deepCopy $defaultNetworkClass) (deepCopy $networkClassOverride) -}}
{{- $effectiveDefaults := mergeOverwrite (deepCopy $defaultNetworkClass.defaults) ($networkClassOverride.defaults | default dict) -}}
{{- $_ := set $effectiveNetworkClass "defaults" $effectiveDefaults -}}

{{- $effectiveFabric := $effectiveNetworkClass.fabricManager | default "" -}}
{{- $effectiveK8s := $effectiveNetworkClass.k8sManager | default "" -}}
{{- $effectiveFNN := $effectiveNetworkClass.fnnMember | default "" -}}
{{- if and (eq $effectiveFabric "") (eq $effectiveK8s "") -}}
  {{- fail "global.networking requires fabricManager, k8sManager, or networkClass overrides that set a manager" -}}
{{- end -}}
{{- if has $effectiveFabric $reservedFabric -}}
  {{- fail (printf "NetworkClass fabricManager %q is reserved and not yet supported" $effectiveFabric) -}}
{{- end -}}
{{- if and (ne $effectiveFabric "") (not (has $effectiveFabric $allowedFabric)) -}}
  {{- fail (printf "NetworkClass fabricManager must be \"\", netris, nico, agentless_net, or cudn_net (got %q)" $effectiveFabric) -}}
{{- end -}}
{{- if and (ne $effectiveK8s "") (not (has $effectiveK8s $allowedK8s)) -}}
  {{- fail (printf "NetworkClass k8sManager must be \"\", k8s_only, or cudn_evpn (got %q)" $effectiveK8s) -}}
{{- end -}}
{{- if and (ne $effectiveFNN "") (not (has $effectiveFNN $allowedFNN)) -}}
  {{- fail (printf "NetworkClass fnnMember must be \"\" or nico (got %q)" $effectiveFNN) -}}
{{- end -}}
{{- if and (ne $effectiveFNN "") (eq $effectiveFabric "") -}}
  {{- fail "NetworkClass fnnMember requires a fabricManager" -}}
{{- end -}}
{{- if and (ne $effectiveFNN "") (eq $effectiveFNN $effectiveFabric) -}}
  {{- fail (printf "NetworkClass cannot use %q as both fabricManager and fnnMember" $effectiveFNN) -}}
{{- end -}}
{{- if and (ne $effectiveFNN "") (or (ne $effectiveFabric "netris") (ne $effectiveK8s "cudn_evpn")) -}}
  {{- fail "NetworkClass fnnMember=nico requires fabricManager=netris and k8sManager=cudn_evpn" -}}
{{- end -}}
{{- if and (eq $effectiveK8s "cudn_evpn") (or (ne $effectiveFabric "netris") (ne $effectiveFNN "nico")) -}}
  {{- fail "NetworkClass k8sManager=cudn_evpn requires fabricManager=netris and fnnMember=nico" -}}
{{- end -}}
{{- if and (ne $fabricManager "") (ne $effectiveFabric $fabricManager) -}}
  {{- fail (printf "global.networking.networkClass.fabricManager must be %s when fabricManager=%s (got %q)" $fabricManager $fabricManager $effectiveFabric) -}}
{{- end -}}
{{- if and (eq $effectiveFabric "cudn_net") (ne $fabricManager "cudn_net") -}}
  {{- fail "networkClass.fabricManager=cudn_net requires global.networking.fabricManager=cudn_net" -}}
{{- end -}}
{{- if and (eq $fabricManager "agentless_net") (ne $effectiveFabric "agentless_net") -}}
  {{- fail (printf "global.networking.networkClass.fabricManager must be agentless_net when fabricManager=agentless_net (got %q)" $effectiveFabric) -}}
{{- end -}}

{{- $netris := $networking.netris | default dict -}}
{{- if and $aapNetrisEnabled (not ($netris.controllerUrl | default "")) -}}
  {{- fail "global.networking.netris.controllerUrl is required when fabricManager=netris" -}}
{{- end -}}

{{- dict
      "fabricManager" $fabricManager
  "fnnMember" $fnnMember
      "k8sManager" $k8sManager
      "aapNetrisEnabled" $aapNetrisEnabled
      "aapAgentlessEnabled" $aapAgentlessEnabled
      "netris" $netris
      "networkClass" $effectiveNetworkClass
      "aap" (dict "networkClass" $aapNetworkClass "networkStepsCollection" $aapNetworkSteps)
    | toYaml -}}
{{- end -}}
