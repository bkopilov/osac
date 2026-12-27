"""NICo BMI release checks against the Machine GET aggregate health response."""

import importlib.util
from pathlib import Path

import pytest


MODULE_PATH = (
    Path(__file__).resolve().parents[2]
    / "collections/ansible_collections/nico/steps/plugins/modules/bare_metal_instance.py"
)
SPEC = importlib.util.spec_from_file_location("nico_bare_metal_instance_delete", MODULE_PATH)
nico = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(nico)


class FakeClient:
    def __init__(self, machine):
        self.params = {
            "instance_id": "instance-id",
            "machine_id": "machine-id",
            "name": "osac-bmi-uid",
            "bmi_uid": "bmi-uid",
            "tenant_id": "nico-tenant-id",
            "timeout": 0,
            "poll_interval": 1,
        }
        self.machine = machine
        self.calls = []

    def request(self, scope, method, resource, body=None):
        self.calls.append((scope, method, resource))
        if (scope, method, resource) == ("tenant", "GET", "instance/instance-id"):
            raise nico.NicoHTTPError(404, "already deleted")
        if (scope, method, resource) == ("provider", "GET", "machine/machine-id"):
            return 200, self.machine
        raise AssertionError(f"unexpected NICo request: {scope} {method} {resource}")


def ready_machine(alerts):
    return {"status": "Ready", "instanceId": None,
            "health": {"source": "aggregate-host-health", "alerts": alerts}}


@pytest.mark.parametrize("alerts", [[], [{"id": "Informational", "classifications": []}]])
def test_delete_releases_only_from_machine_get_with_clear_aggregate_health(alerts):
    client = FakeClient(ready_machine(alerts))

    result = nico.ensure_absent(client)

    assert result == {"changed": False, "instance_id": "instance-id",
                      "machine_id": "machine-id", "status": "Released"}
    assert client.calls == [
        ("tenant", "GET", "instance/instance-id"),
        ("tenant", "GET", "instance/instance-id"),
        ("provider", "GET", "machine/machine-id"),
    ]


@pytest.mark.parametrize("machine", [
    ready_machine([{"id": "HeartbeatTimeout", "classifications": ["PreventAllocations"]}]),
    {"status": "Initializing", "instanceId": None},
    {"status": "Ready", "instanceId": "another-instance", "health": {"alerts": []}},
])
def test_delete_retains_instance_until_original_machine_is_unassigned_ready_and_clear(machine):
    client = FakeClient(machine)

    with pytest.raises(nico.NicoError, match="cleanup incomplete"):
        nico.ensure_absent(client)


@pytest.mark.parametrize("health", [
    None,
    {},
    {"alerts": None},
    {"alerts": [None]},
    {"alerts": [{"id": "HeartbeatTimeout"}]},
    {"alerts": [{"classifications": "PreventAllocations"}]},
])
def test_delete_fails_closed_when_ready_machine_aggregate_health_is_unusable(health):
    client = FakeClient({"status": "Ready", "instanceId": None, "health": health})

    with pytest.raises(nico.NicoError, match="aggregate health|classifications"):
        nico.ensure_absent(client)


def test_delete_without_machine_releases_once_the_instance_is_gone():
    # A failed create can leave an Instance that NICo never assigned to a Machine.
    client = FakeClient(machine=None)
    client.params["machine_id"] = ""

    result = nico.ensure_absent(client)

    assert result == {"changed": False, "instance_id": "instance-id", "machine_id": "", "status": "Released"}
    assert ("provider", "GET", "machine/") not in client.calls
    assert all(scope == "tenant" for scope, _, _ in client.calls)


def test_transient_delete_polling_errors_are_retried(monkeypatch):
    client = FakeClient(ready_machine([]))
    client.params["timeout"] = 60
    original = client.request
    polls = [0]

    def response(scope, method, resource, body=None):
        if (scope, method, resource) == ("tenant", "GET", "instance/instance-id"):
            polls[0] += 1
            if polls[0] == 1:
                raise nico.NicoTransientError("connection reset")
        if (scope, method, resource) == ("provider", "GET", "machine/machine-id") and polls[0] == 2:
            raise nico.NicoTransientError("connection reset")
        return original(scope, method, resource, body)

    client.request = response
    now = [0.0]
    monkeypatch.setattr(nico.time, "monotonic", lambda: now[0])
    monkeypatch.setattr(nico.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))

    result = nico.ensure_absent(client)

    assert result["status"] == "Released"
    assert polls == [3]


def test_delete_treats_a_lost_delete_response_as_already_deleted():
    client = FakeClient(ready_machine([]))
    instance_gets = [0]

    def request(scope, method, resource, body=None):
        if (scope, method, resource) == ("tenant", "GET", "instance/instance-id"):
            instance_gets[0] += 1
            if instance_gets[0] == 1:
                return 200, {"id": "instance-id", "tenantId": "nico-tenant-id",
                             "machineId": "machine-id", "status": "Ready",
                             "labels": {"osacBmiUid": "bmi-uid"}}
            raise nico.NicoHTTPError(404, "already deleted")
        if (scope, method, resource) == ("tenant", "DELETE", "instance/instance-id"):
            raise nico.NicoHTTPError(404, "delete response was lost")
        if (scope, method, resource) == ("provider", "GET", "machine/machine-id"):
            return 200, ready_machine([])
        raise AssertionError(f"unexpected NICo request: {scope} {method} {resource}")

    client.request = request

    result = nico.ensure_absent(client)

    assert result == {"changed": True, "instance_id": "instance-id",
                      "machine_id": "machine-id", "status": "Released"}


def test_delete_without_the_saved_instance_id_finds_it_by_name_and_label():
    client = FakeClient(ready_machine([]))
    client.params["instance_id"] = ""
    client.params["machine_id"] = ""
    client.params["name"] = "osac-bmi-uid"
    client.params["bmi_uid"] = "bmi-uid"

    def request(scope, method, resource, body=None):
        if (scope, method, resource) == ("tenant", "GET", "instance?name=osac-bmi-uid"):
            return 200, [{"id": "found-instance-id", "tenantId": "nico-tenant-id",
                          "labels": {"osacBmiUid": "bmi-uid"}, "machineId": "found-machine-id"}]
        if (scope, method, resource) == ("tenant", "GET", "instance/found-instance-id"):
            raise nico.NicoHTTPError(404, "already deleted")
        if (scope, method, resource) == ("tenant", "DELETE", "instance/found-instance-id"):
            return 204, None
        if (scope, method, resource) == ("provider", "GET", "machine/found-machine-id"):
            return 200, ready_machine([])
        raise AssertionError(f"unexpected NICo request: {scope} {method} {resource}")

    client.request = request

    result = nico.ensure_absent(client)

    assert result == {"changed": True, "instance_id": "found-instance-id",
                      "machine_id": "found-machine-id", "status": "Released"}


def test_delete_without_the_saved_instance_id_reports_absence():
    client = FakeClient(machine=None)
    client.params["instance_id"] = ""
    client.params["machine_id"] = ""

    def request(scope, method, resource, body=None):
        if (scope, method, resource) == ("tenant", "GET", "instance?name=osac-bmi-uid"):
            return 200, []
        raise AssertionError(f"unexpected NICo request: {scope} {method} {resource}")

    client.request = request

    result = nico.ensure_absent(client)

    assert result == {"changed": False, "instance_id": "", "machine_id": "",
                      "status": "Released"}


def test_delete_requires_a_name_when_the_instance_id_is_missing():
    client = FakeClient(machine=None)
    client.params["instance_id"] = ""
    client.params["name"] = ""

    with pytest.raises(nico.NicoError, match="saved Instance ID or Instance name"):
        nico.ensure_absent(client)
