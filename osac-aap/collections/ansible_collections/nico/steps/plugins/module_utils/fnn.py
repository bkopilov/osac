"""NICo HTTP client and shared FNN resource identity checks."""

import json
import time
from hashlib import sha256
from ipaddress import ip_network
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from uuid import UUID


class NicoError(Exception):
    pass


class NicoHTTPError(NicoError):
    def __init__(self, status, message):
        super().__init__(f"NICo HTTP {status}: {message}")
        self.status = status


class NicoTransientError(NicoError):
    """A safe-to-retry NICo response, such as a timeout or server error."""


class NicoClient:
    def __init__(self, params):
        self.params = params
        self.tokens = {}
        self.api_url = self.params["api_url"].rstrip("/")
        self.token_url = self.params["token_url"]
        if not self.params["allow_http"]:
            if not self.api_url.startswith("https://") or not self.token_url.startswith("https://"):
                raise NicoError("NICo API and token URLs must use HTTPS")

    @staticmethod
    def _decode(response):
        raw = response.read()
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError as exc:
            raise NicoError("NICo returned invalid JSON") from exc

    def _open(self, request):
        try:
            with urlopen(request, timeout=30) as response:
                return response.status, self._decode(response)
        except HTTPError as exc:
            try:
                body = self._decode(exc)
            except NicoError:
                body = None
            message = body.get("message", "request failed") if isinstance(body, dict) else "request failed"
            raise NicoHTTPError(exc.code, message) from exc
        except (URLError, TimeoutError) as exc:
            raise NicoTransientError("NICo request outcome is uncertain; inspect the Site before retrying") from exc

    def _token(self, scope):
        cached = self.tokens.get(scope)
        if cached and cached[1] > time.monotonic() + 30:
            return cached[0]
        auth = self.params[f"{scope}_auth"]
        grant = auth.get("grant_type", "client_credentials")
        if grant not in ("client_credentials", "password"):
            raise NicoError("unsupported NICo OAuth grant type")
        data = {"grant_type": grant, "client_id": auth.get("client_id", ""),
                "client_secret": auth.get("client_secret", "")}
        if grant == "password":
            data.update(username=auth.get("username", ""), password=auth.get("password", ""))
        if not data["client_id"] or not data["client_secret"]:
            raise NicoError(f"{scope} NICo client credentials are missing")
        request = Request(self.token_url, data=urlencode(data).encode(), method="POST")
        request.add_header("Content-Type", "application/x-www-form-urlencoded")
        if self.params["token_host"]:
            request.add_header("Host", self.params["token_host"])
        try:
            _, response = self._open(request)
        except NicoHTTPError as exc:
            if exc.status >= 500:
                raise NicoTransientError(str(exc)) from exc
            raise
        if not isinstance(response, dict) or not response.get("access_token"):
            raise NicoError(f"{scope} token response has no access token")
        self.tokens[scope] = (response["access_token"], time.monotonic() + int(response.get("expires_in", 300)))
        return response["access_token"]

    def request(self, scope, method, resource, body=None):
        org = self.params[f"{scope}_org"]
        path = f"/v2/org/{quote(org, safe='')}/nico/{resource}"
        data = json.dumps(body).encode() if body is not None else None
        request = Request(self.api_url + path, data=data, method=method)
        request.add_header("Authorization", "Bearer " + self._token(scope))
        request.add_header("Accept", "application/json")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            return self._open(request)
        except NicoHTTPError as exc:
            if exc.status >= 500:
                raise NicoTransientError(str(exc)) from exc
            if exc.status == 401:
                self.tokens.pop(scope, None)
                request.remove_header("Authorization")
                request.add_header("Authorization", "Bearer " + self._token(scope))
                return self._open(request)
            raise


def get_or_none(client, scope, path):
    try:
        return client.request(scope, "GET", path)[1]
    except NicoHTTPError as exc:
        if exc.status == 404:
            return None
        raise


def _stable_vpc_id(tenant_id, virtual_network_id, site_id):
    # NICo accepts a caller-supplied UUIDv4 for VPC create. Derive one from
    # immutable OSAC identity so an ambiguous POST can be inspected by GET.
    digest = sha256((tenant_id + "\x00" + virtual_network_id + "\x00" + site_id).encode()).digest()
    return str(UUID(bytes=digest[:16], version=4))


def _list(client, scope, kind, **filters):
    page = 1
    rows = []
    while True:
        query = urlencode({**filters, "pageNumber": page, "pageSize": 100})
        _, batch = client.request(scope, "GET", kind + "?" + query)
        if not isinstance(batch, list):
            raise NicoError(f"NICo {kind} list has an invalid response")
        rows.extend(batch)
        if len(batch) < 100:
            return rows
        page += 1


def _named_prefixes(client, vpc_id, name):
    rows = _list(client, "tenant", "vpc-prefix", vpcId=vpc_id, query=name)
    return [row for row in rows if row.get("name") == name]


def _wait_ready(client, kind, resource_id, timeout, interval):
    deadline = time.monotonic() + timeout
    while True:
        try:
            obj = get_or_none(client, "tenant", kind + "/" + quote(resource_id, safe=""))
        except NicoTransientError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(interval)
            continue
        if obj is None:
            raise NicoError(f"NICo {kind} {resource_id} disappeared before Ready")
        if obj.get("status") == "Ready":
            return obj
        if obj.get("status") in ("Error", "Deleting"):
            raise NicoError(f"NICo {kind} {resource_id} reached {obj['status']}")
        if time.monotonic() >= deadline:
            raise NicoError(f"NICo {kind} {resource_id} did not reach Ready before timeout")
        time.sleep(interval)


def _wait_absent(client, kind, resource_id, timeout, interval):
    deadline = time.monotonic() + timeout
    path = kind + "/" + quote(resource_id, safe="")
    while True:
        try:
            obj = get_or_none(client, "tenant", path)
        except NicoTransientError:
            if time.monotonic() >= deadline:
                raise
            time.sleep(interval)
            continue
        if obj is None:
            return
        if time.monotonic() >= deadline:
            raise NicoError(f"NICo {kind} {resource_id} has not finished deleting")
        time.sleep(interval)


def _block_cidr(block):
    try:
        return ip_network(f"{block['prefix']}/{block['prefixLength']}", strict=True)
    except (KeyError, ValueError, TypeError) as exc:
        raise NicoError("NICo IP Block has no valid canonical CIDR") from exc


def validate_vn_cidr(cidr, supernet):
    # NICo installs blackhole routes in every VPC VRF only for the ranges in
    # site_fabric_prefixes. Keep every VirtualNetwork inside the tenant
    # supernet that the site reserves for OSAC there.
    try:
        network = ip_network(cidr, strict=True)
        allowed = ip_network(supernet, strict=True)
    except ValueError as exc:
        raise NicoError("OSAC VirtualNetwork CIDR or NICo tenant supernet is not a canonical CIDR") from exc
    if network.version != 4 or allowed.version != 4 or not 8 <= network.prefixlen <= 31:
        raise NicoError("NICo FNN requires an IPv4 VirtualNetwork CIDR with prefix length 8 through 31")
    if not network.subnet_of(allowed):
        raise NicoError(f"OSAC VirtualNetwork CIDR {network} is outside the NICo tenant supernet {allowed}")
    return network


def check_network_overlap(network, uid, created, peers):
    """Reject a VirtualNetwork that overlaps an older NICo VirtualNetwork.

    All VirtualNetworks share the tenant IP Block of the supernet, where NICo
    rejects a second VPC Prefix for the same range. Without this check, two
    overlapping VirtualNetworks would both succeed and only the later Subnet
    would fail. The oldest VirtualNetwork wins, so the result does not depend
    on job order. Failed and deleting VirtualNetworks do not reserve a range.
    """
    for peer in peers:
        metadata = peer.get("metadata") or {}
        if (metadata.get("uid") == uid or metadata.get("deletionTimestamp") or
                (metadata.get("annotations") or {}).get("osac.openshift.io/implementation-strategy") != "nico" or
                (peer.get("status") or {}).get("phase") == "Failed"):
            continue
        try:
            other = ip_network((peer.get("spec") or {}).get("ipv4Cidr", ""), strict=True)
        except ValueError:
            continue
        if other.version == network.version and other.overlaps(network) and \
                (metadata.get("creationTimestamp", ""), metadata.get("uid", "")) < (created, uid):
            # Do not name the other network: it can belong to another tenant.
            raise NicoError(f"VirtualNetwork CIDR {network} overlaps an existing VirtualNetwork")


def check_subnet_overlap(network, uid, created, peers):
    """Reject a Subnet that overlaps an older Subnet in the same parent."""
    for peer in peers:
        metadata = peer.get("metadata") or {}
        peer_spec = peer.get("spec") or {}
        if (metadata.get("uid") == uid or metadata.get("deletionTimestamp") or
                (peer.get("status") or {}).get("phase") == "Failed" or
                not peer_spec.get("virtualNetwork")):
            continue
        try:
            other = ip_network(peer_spec.get("ipv4Cidr", ""), strict=True)
        except ValueError:
            continue
        if other.version == network.version and other.overlaps(network) and \
                (metadata.get("creationTimestamp", ""), metadata.get("uid", "")) < (created, uid):
            raise NicoError("Subnet CIDR overlaps an existing Subnet in this VirtualNetwork")


def find_tenant_block(client, supernet):
    """Return the tenant IP Block that the provider allocated for the supernet."""
    p = client.params
    allowed = ip_network(supernet, strict=True)
    blocks = []
    for block in _list(client, "tenant", "ipblock", siteId=p["site_id"]):
        if block.get("tenantId") != p["tenant_id"] or block.get("siteId") != p["site_id"]:
            continue
        if f"{block.get('prefix')}/{block.get('prefixLength')}" == str(allowed) and block.get("status") == "Ready":
            blocks.append(block)
    if not blocks:
        raise NicoError(f"the NICo tenant has no Ready IP Block for the tenant supernet {allowed}; "
                        "the provider must allocate it")
    if len(blocks) > 1:
        raise NicoError(f"multiple NICo tenant IP Blocks match the tenant supernet {allowed}")
    return blocks[0]["id"]


def normalize_l3_vni(value):
    if type(value) not in (int, str) or (isinstance(value, str) and not value.isdecimal()):
        return None
    try:
        vni = int(value)
    except (TypeError, ValueError):
        return None
    if not 1 <= vni <= 16777215:
        return None
    return vni


def provider_vni(mapping, network, supernet):
    """Resolve a standalone VN from the provider credential, never tenant input."""
    def unique_keys(items):
        result = dict(items)
        if len(result) != len(items):
            raise ValueError
        return result

    try:
        assignments = json.loads(mapping, object_pairs_hook=unique_keys)
        if not isinstance(assignments, dict):
            raise ValueError
        used = set()
        for cidr, vni in assignments.items():
            block = validate_vn_cidr(cidr, supernet)
            if str(block) != cidr or type(vni) is not int or normalize_l3_vni(vni) is None or vni in used:
                raise ValueError
            used.add(vni)
    except (TypeError, ValueError, NicoError) as exc:
        raise NicoError("invalid NICO_BMAAS_VNI_BY_CIDR: expected canonical tenant CIDRs and unique integer VNIs") from exc
    return assignments.get(str(network))


def l3_vni_from_vpc(vpc):
    return normalize_l3_vni(vpc.get("vni"))


def configured_routing_profile_targets(client):
    p = client.params
    path = (
        "site/routing-profile/" + quote(p["routing_profile"], safe="") +
        "?" + urlencode({"siteId": p["site_id"]})
    )
    _, profile = client.request("tenant", "GET", path)
    if not isinstance(profile, dict) or profile.get("name") != p["routing_profile"]:
        raise NicoError("NICo routing profile differs from the configured Site policy")
    config = profile.get("config")
    if config is None:
        config = {}
    elif not isinstance(config, dict):
        raise NicoError("NICo routing profile has no valid configuration")

    targets = {}
    for field in ("routeTargetImports", "routeTargetsOnExports"):
        entries = config.get(field)
        if entries is None:
            entries = []
        if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
            raise NicoError(f"NICo routing profile {field} is invalid")
        targets[field] = [dict(entry) for entry in entries]
    return targets


def route_target_entry(l3_vni):
    return {"asn": 0, "vni": l3_vni}


def expected_routing_profile_overrides(l3_vni, profile_targets=None):
    if profile_targets is None:
        profile_targets = {}
    target = route_target_entry(l3_vni)
    overrides = {}
    for field in ("routeTargetImports", "routeTargetsOnExports"):
        entries = list(profile_targets.get(field) or [])
        matches = sum(route_target_entry_matches(entry, l3_vni) for entry in entries)
        if matches > 1:
            raise NicoError(f"NICo routing profile {field} contains duplicate route-target 0:{l3_vni}")
        if matches == 0:
            entries.append(target)
        overrides[field] = entries
    return overrides


def route_target_entry_matches(entry, l3_vni):
    if not isinstance(entry, dict):
        return False
    asn = entry.get("asn")
    vni = entry.get("vni")
    return (isinstance(asn, int) and not isinstance(asn, bool) and asn == 0 and
            isinstance(vni, int) and not isinstance(vni, bool) and vni == l3_vni and
            entry.get("vniSelf") is not True)


def routing_profile_entries_match(entries, l3_vni):
    if not isinstance(entries, list):
        return False
    matches = 0
    for entry in entries:
        if route_target_entry_matches(entry, l3_vni):
            matches += 1
    return matches == 1


def validate_route_target(value, l3_vni):
    return value == f"0:{l3_vni}"


def validate_vpc_identity(vpc, params, vpc_id, vpc_name, expected_owner):
    labels = vpc.get("labels") or {}
    owner = labels.get("osacVpcOwner")
    owner_matches = owner is None or owner == expected_owner
    if (vpc.get("id") != vpc_id or vpc.get("name") != vpc_name or
            labels.get("osacTenant") != params["osac_tenant_id"] or
            labels.get("osacVirtualNetworkId") != params["osac_virtual_network_id"] or
            not owner_matches or
            vpc.get("tenantId") != params["tenant_id"] or
            vpc.get("siteId") != params["site_id"] or
            vpc.get("networkVirtualizationType") != "FNN"):
        raise NicoError("NICo VPC identity, owner, Site or FNN mode does not match the OSAC VirtualNetwork")
    return vpc


def ensure_vpc(client, *, create, l3_vni=None, enforce_route_targets=False, vpc_owner="virtualNetwork"):
    p = client.params
    vpc_id = _stable_vpc_id(p["osac_tenant_id"], p["osac_virtual_network_id"], p["site_id"])
    vpc_name = "osac-" + p["osac_virtual_network_id"]
    labels = {
        "osacTenant": p["osac_tenant_id"],
        "osacVirtualNetworkId": p["osac_virtual_network_id"],
        "osacVpcOwner": vpc_owner,
    }
    expected_l3_vni = normalize_l3_vni(l3_vni)
    if l3_vni is not None and expected_l3_vni is None:
        raise NicoError("the parent VirtualNetwork L3 VNI is missing or invalid")
    vpc = get_or_none(client, "tenant", "vpc/" + vpc_id)
    if vpc is not None and vpc.get("status") == "Deleting":
        _wait_absent(client, "vpc", vpc_id, p["timeout"], p["poll_interval"])
        vpc = None
    if vpc is None and create:
        if expected_l3_vni is None:
            raise NicoError("NICo VPC creation requires an explicit L3 VNI from the parent or NICO_BMAAS_VNI_BY_CIDR")
        # All new VPCs carry a literal RT. Legacy objects can still be read
        # without overrides when the provider has not configured a mapping.
        enforce_route_targets = True
        profile_targets = configured_routing_profile_targets(client)
        body = {"id": vpc_id, "name": vpc_name, "siteId": p["site_id"],
                "networkVirtualizationType": "FNN", "labels": labels,
                "routingProfile": p["routing_profile"]}
        body["vni"] = expected_l3_vni
        body["routingProfileOverrides"] = expected_routing_profile_overrides(expected_l3_vni, profile_targets)
        try:
            client.request("tenant", "POST", "vpc", body)
        except NicoError as exc:
            vpc = get_or_none(client, "tenant", "vpc/" + vpc_id)
            if vpc is None and create:
                raise NicoError(f"VPC create outcome is uncertain; inspect NICo VPC {vpc_id}: {exc}") from exc
    if not create and vpc is None:
        raise NicoError("parent NICo VPC is absent")
    vpc = _wait_ready(client, "vpc", vpc_id, p["timeout"], p["poll_interval"])
    validate_vpc_identity(vpc, p, vpc_id, vpc_name, vpc_owner)
    if vpc.get("routingProfile") and vpc["routingProfile"] != p["routing_profile"]:
        raise NicoError("NICo VPC routing profile differs from the configured Site policy")
    actual_l3_vni = l3_vni_from_vpc(vpc)
    if actual_l3_vni is None:
        raise NicoError("NICo VPC has no usable L3 VNI")
    if expected_l3_vni is not None and actual_l3_vni != expected_l3_vni:
        raise NicoError("NICo VPC L3 VNI differs from the parent VirtualNetwork")
    if enforce_route_targets:
        expected_overrides = expected_routing_profile_overrides(actual_l3_vni)
        actual_overrides = vpc.get("routingProfileOverrides")
        if not isinstance(actual_overrides, dict):
            raise NicoError("NICo VPC is missing routingProfileOverrides")
        for field in expected_overrides:
            if not routing_profile_entries_match(actual_overrides.get(field), actual_l3_vni):
                raise NicoError(f"NICo VPC {field} does not match route-target 0:{actual_l3_vni}")

    return dict(vpc, l3Vni=actual_l3_vni,
                routeTarget=f"0:{actual_l3_vni}",
                routingProfileOverrides=vpc.get("routingProfileOverrides"))


def validate_subnet_block(client, ip_block_id, vn_cidr):
    p = client.params
    try:
        subnet = ip_network(p["osac_subnet_cidr"], strict=True)
        network = ip_network(vn_cidr, strict=True)
    except ValueError as exc:
        raise NicoError("OSAC Subnet or its VirtualNetwork has an invalid canonical IPv4 CIDR") from exc
    if subnet.version != 4 or not 8 <= subnet.prefixlen <= 31:
        raise NicoError("NICo FNN requires an IPv4 Subnet CIDR with prefix length 8 through 31")
    if network.version != 4 or not subnet.subnet_of(network):
        raise NicoError(f"OSAC Subnet CIDR {subnet} is outside its VirtualNetwork CIDR {network}")
    block = get_or_none(client, "tenant", "ipblock/" + quote(ip_block_id, safe=""))
    if block is None or block.get("status") != "Ready" or block.get("siteId") != p["site_id"] or block.get("tenantId") != p["tenant_id"]:
        raise NicoError("VirtualNetwork NICo IP Block is not a Ready tenant block at the selected Site")
    if not subnet.subnet_of(_block_cidr(block)):
        raise NicoError("OSAC Subnet CIDR is outside the NICo tenant IP Block")

    return subnet


def ensure_prefix(client, vpc_id, ip_block_id, subnet, expected_id=None):
    p = client.params
    prefix_name = "osac-" + p["osac_subnet_id"]
    matches = _named_prefixes(client, vpc_id, prefix_name)
    if len(matches) > 1:
        raise NicoError("multiple NICo VPC Prefixes match the OSAC Subnet")
    if expected_id and (not matches or matches[0].get("id") != expected_id):
        raise NicoError("NICo prefix differs from saved provider identity")
    if len(matches) == 1 and matches[0].get("status") == "Deleting":
        _wait_absent(client, "vpc-prefix", matches[0].get("id"), p["timeout"], p["poll_interval"])
        matches = []
    if not matches:
        body = {"name": prefix_name, "vpcId": vpc_id,
                "ipBlockId": ip_block_id, "prefix": str(subnet)}
        try:
            _, created = client.request("tenant", "POST", "vpc-prefix", body)
            prefix_id = created.get("id") if isinstance(created, dict) else None
        except NicoError as exc:
            matches = _named_prefixes(client, vpc_id, prefix_name)
            if len(matches) != 1:
                raise NicoError(f"VPC Prefix create was not confirmed; inspect {prefix_name}: {exc}") from exc
            prefix_id = matches[0].get("id")
    else:
        prefix_id = matches[0].get("id")
    if not prefix_id:
        raise NicoError("NICo VPC Prefix has no ID; inspect the Site before retrying")
    prefix = _wait_ready(client, "vpc-prefix", prefix_id, p["timeout"], p["poll_interval"])
    if (prefix.get("id") != prefix_id or prefix.get("name") != prefix_name or prefix.get("vpcId") != vpc_id or
            prefix.get("siteId") != p["site_id"] or prefix.get("ipBlockId") != ip_block_id or
            prefix.get("prefix") != str(subnet)):
        raise NicoError("NICo VPC Prefix parent, Site, IP Block or exact CIDR does not match the OSAC Subnet")
    return prefix_id
