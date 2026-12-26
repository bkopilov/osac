from pathlib import Path

import yaml


ROLE_ROOT = (
    Path(__file__).resolve().parents[2]
    / "collections"
    / "ansible_collections"
    / "osac"
    / "templates"
    / "roles"
    / "nico_fnn_underlay"
)
PLAYBOOK = (
    ROLE_ROOT.parents[5]
    / "playbook_osac_configure_nico_fnn_underlay.yml"
)


def _tasks() -> list[dict]:
    return yaml.safe_load((ROLE_ROOT / "tasks" / "main.yaml").read_text(encoding="utf-8"))


def test_underlay_playbook_uses_the_provider_admin_role() -> None:
    play = yaml.safe_load(PLAYBOOK.read_text(encoding="utf-8"))[0]

    assert play["hosts"] == "nico_dpus"
    assert play["become"] is True
    assert play["tasks"][0]["ansible.builtin.include_role"]["name"] == (
        "osac.templates.nico_fnn_underlay"
    )


def test_underlay_requires_a_unique_complete_dpu_identity() -> None:
    tasks = {task["name"]: task for task in _tasks()}
    identity = tasks["Validate the local DPU underlay identity"]["ansible.builtin.assert"]["that"]
    uniqueness = tasks["Validate that DPU underlay identities are unique"]

    assert "nico_fnn_underlay_asn | int >= 1" in identity
    assert "nico_fnn_underlay_asn | int <= 4294967295" in identity
    assert "nico_fnn_underlay_router_id | ansible.utils.ipaddr('address') == nico_fnn_underlay_router_id" in identity
    assert "nico_fnn_underlay_vtep_source == nico_fnn_underlay_loopback_ipv4" in identity
    assert "nico_fnn_underlay_neighbor_interface in ansible_interfaces" in identity
    assert uniqueness["run_once"] is True
    assert uniqueness["ansible.builtin.assert"]["that"] == [
        "nico_fnn_underlay_asn_values | length == nico_fnn_underlay_asn_values | unique | length",
        "nico_fnn_underlay_router_id_values | length == nico_fnn_underlay_router_id_values | unique | length",
        "nico_fnn_underlay_loopback_values | length == nico_fnn_underlay_loopback_values | unique | length",
    ]


def test_underlay_configures_loopback_and_ebgp_unnumbered_evpn() -> None:
    tasks = {task["name"]: task for task in _tasks()}
    netplan = tasks["Configure the DPU loopback and leaf-facing link-local interface"]
    install_frr = tasks["Validate and install the DPU FRR underlay configuration"]
    addresses = (ROLE_ROOT / "templates" / "addresses.yaml.j2").read_text(encoding="utf-8")
    frr = (ROLE_ROOT / "templates" / "frr.conf.j2").read_text(encoding="utf-8")

    assert netplan["ansible.builtin.template"]["src"] == "addresses.yaml.j2"
    assert netplan["ansible.builtin.template"]["dest"] == "{{ nico_fnn_underlay_netplan_path }}"
    assert "{{ nico_fnn_underlay_loopback_ipv4 }}/32" in addresses
    assert "no bgp ebgp-requires-policy" in frr
    assert "neighbor fabric interface {{ nico_fnn_underlay_neighbor_interface }}" in frr
    assert "neighbor fabric remote-as external" in frr
    assert "address-family l2vpn evpn" in frr
    assert install_frr["ansible.builtin.template"]["validate"] == (
        "{{ nico_fnn_underlay_validate_command }} %s"
    )
