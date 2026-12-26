import subprocess
from pathlib import Path

import yaml


ROLE_TASKS = (
    Path(__file__).resolve().parents[2]
    / "collections"
    / "ansible_collections"
    / "osac"
    / "templates"
    / "roles"
    / "nico"
    / "tasks"
    / "reconcile.yaml"
)


def test_sibling_subnets_are_selected_by_parent_spec() -> None:
    tasks = yaml.safe_load(ROLE_TASKS.read_text(encoding="utf-8"))
    read_task = next(task for task in tasks if task.get("name") == "Read sibling Subnets for overlap validation")
    reconcile_task = next(task for task in tasks if task.get("name") == "Ensure the provider object reaches its requested state")

    assert "label_selectors" not in read_task["kubernetes.core.k8s_info"]
    assert "selectattr('spec.virtualNetwork', 'equalto'" in reconcile_task["nico.steps.fnn_network"]["peer_subnets"]


def test_subnet_inherits_netris_route_target_ownership() -> None:
    tasks = yaml.safe_load(ROLE_TASKS.read_text(encoding="utf-8"))
    reconcile_task = next(task for task in tasks if task.get("name") == "Ensure the provider object reaches its requested state")
    parent_network = reconcile_task["nico.steps.fnn_network"]["parent_network"]

    assert "netrisOwned" in parent_network
    assert "osac.openshift.io/implementation-strategy" in parent_network


def test_role_expressions_select_siblings_and_parent_ownership(tmp_path) -> None:
    tasks = yaml.safe_load(ROLE_TASKS.read_text(encoding="utf-8"))
    reconcile_task = next(task for task in tasks if task.get("name") == "Ensure the provider object reaches its requested state")
    module = reconcile_task["nico.steps.fnn_network"]
    playbook_path = tmp_path / "evaluate-nico-role.yaml"
    parent = {
        "metadata": {
            "annotations": {"osac.openshift.io/implementation-strategy": "netris"},
        },
        "spec": {"ipv4Cidr": "10.182.1.0/24"},
        "status": {"l3Vni": 8192, "routeTarget": "0:8192"},
    }
    playbook_path.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "gather_facts": False,
                    "vars": {
                        "nico_parent": {"resources": [parent]},
                        "nico_live": {"resources": [{"spec": {"virtualNetwork": "vnet-a"}}]},
                        "nico_peer_subnets": {
                            "resources": [
                                {"metadata": {"name": "same"}, "spec": {"virtualNetwork": "vnet-a"}},
                                {"metadata": {"name": "other"}, "spec": {"virtualNetwork": "vnet-b"}},
                            ]
                        },
                    },
                    "tasks": [
                        {
                            "name": "Evaluate sibling selection",
                            "ansible.builtin.set_fact": {"selected_siblings": module["peer_subnets"]},
                        },
                        {
                            "name": "Evaluate parent ownership",
                            "ansible.builtin.set_fact": {"selected_parent": module["parent_network"]},
                        },
                        {
                            "name": "Check evaluated role expressions",
                            "ansible.builtin.assert": {
                                "that": [
                                    "selected_siblings | length == 1",
                                    "selected_siblings[0].metadata.name == 'same'",
                                    "selected_parent.netrisOwned",
                                    "selected_parent.l3Vni == 8192",
                                ]
                            },
                        },
                    ],
                }
            ],
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    result = subprocess.run(
        ["ansible-playbook", "-i", "localhost,", "-c", "local", str(playbook_path)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stdout + result.stderr
