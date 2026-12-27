import subprocess
import os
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

NICO_BMAAS_DELETE_TASKS = (
    Path(__file__).resolve().parents[2]
    / "collections"
    / "ansible_collections"
    / "nico"
    / "steps"
    / "roles"
    / "nico_bmaas"
    / "tasks"
    / "delete.yaml"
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


def test_delete_task_reads_a_missing_nico_instance_id_safely() -> None:
    tasks = yaml.safe_load(NICO_BMAAS_DELETE_TASKS.read_text(encoding="utf-8"))
    module_task = next(
        task for task in tasks if task.get("nico.steps.bare_metal_instance")
    )

    assert module_task["nico.steps.bare_metal_instance"]["instance_id"] == (
        "{{ (bare_metal_instance.status | default({})).get('nicoInstanceID', '') }}"
    )


def test_provider_scope_accepts_the_legacy_ip_block_scope() -> None:
    tasks = yaml.safe_load(ROLE_TASKS.read_text(encoding="utf-8"))
    scope_task = next(
        task for task in tasks if task.get("name") == "Identify the provider scope used for retries and cleanup"
    )
    legacy_scope_task = next(
        task for task in tasks if task.get("name") == "Identify whether the saved provider scope is legacy"
    )
    check_task = next(task for task in tasks if task.get("name") == "Check resource identity and existing scope")
    persist_task = next(
        task for task in tasks if task.get("name") == "Persist provider scope before the first provider write"
    )

    assert "NICO_BMAAS_IP_BLOCK_ID" not in scope_task["ansible.builtin.set_fact"]["nico_scope"]
    assert "nico_legacy_scope" not in scope_task["ansible.builtin.set_fact"]
    assert list(legacy_scope_task["ansible.builtin.set_fact"]) == ["nico_legacy_scope"]
    assert "nico_saved_scope == '' or nico_saved_scope == nico_scope or nico_legacy_scope" in check_task["ansible.builtin.assert"]["that"]
    assert "nico_saved_scope == '' or nico_legacy_scope" in persist_task["when"]


def test_legacy_scope_fact_is_evaluable(tmp_path) -> None:
    tasks = yaml.safe_load(ROLE_TASKS.read_text(encoding="utf-8"))
    scope_task = next(
        task for task in tasks if task.get("name") == "Identify the provider scope used for retries and cleanup"
    )
    legacy_scope_task = next(
        task for task in tasks if task.get("name") == "Identify whether the saved provider scope is legacy"
    )
    playbook_path = tmp_path / "evaluate-nico-scope.yaml"
    playbook_path.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "gather_facts": False,
                    "vars": {
                        "nico_live": {
                            "resources": [
                                {
                                    "metadata": {
                                        "annotations": {
                                            "osac.openshift.io/nico-provider-scope": (
                                                "https://old|org|tenant|site|old-block"
                                            )
                                        }
                                    }
                                }
                            ]
                        }
                    },
                    "tasks": [
                        scope_task,
                        legacy_scope_task,
                        {
                            "name": "Check legacy scope",
                            "ansible.builtin.assert": {"that": ["nico_legacy_scope"]},
                        },
                    ],
                }
            ],
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    environment = os.environ.copy()
    environment.update(
        {
            "NICO_BMAAS_API_URL": "https://old",
            "NICO_BMAAS_TENANT_ORG": "org",
            "NICO_BMAAS_TENANT_ID": "tenant",
            "NICO_BMAAS_SITE_ID": "site",
        }
    )
    result = subprocess.run(
        ["ansible-playbook", "-i", "localhost,", "-c", "local", str(playbook_path)],
        capture_output=True,
        text=True,
        check=False,
        env=environment,
    )

    assert result.returncode == 0, result.stdout + result.stderr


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
