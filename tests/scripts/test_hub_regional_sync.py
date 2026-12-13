import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parents[2] / "scripts"))

import hub_regional_sync as sync


def test_projection_only_publishes_allowlisted_local_data():
    node = {
        "device_id": "EAR-123456",
        "node_type": "ear",
        "status": "offline",
        "lifecycle_state": "active",
        "provisioning_state": "provisioned",
        "last_seen_at": "2026-11-28T11:00:00+01:00",
        "installation": {"latitude": 59.3, "longitude": 18.0, "floor": None},
        "reported": {"firmware_version": "1.2.3", "payload": {"diag": "private"}},
        "owner_display_name": "private",
        "bootstrap_token": "private",
        "monitoring": {
            "health": {"state": "degraded", "last_diag": "private"},
            "availability": {
                "current_state": "unavailable",
                "windows": {
                    "24h": {
                        "percent": 70, "state_summary": "degraded", "score_ready": True,
                        "gaps": ["private"],
                    },
                },
            },
        },
    }
    projection = sync.project_device(node)
    assert projection["display_name"] == node["device_id"]
    assert projection["last_seen_at"] == "2026-11-28T10:00:00+00:00"
    assert projection["firmware_version"] == "1.2.3"
    assert projection["installation"] == {"latitude": 59.3, "longitude": 18.0}
    assert projection["local_status"] == "offline"
    assert projection["health"] == "degraded"
    assert projection["availability"] == "unavailable"
    assert projection["availability_windows"]["24h"]["percent"] == 70
    excluded = sync.project_device({
        **node,
        "lifecycle_state": "deactivated",
        "monitoring": {
            "health": {"state": "unknown"},
            "availability": {
                "current_state": "excluded",
                "windows": {
                    "24h": {
                        "percent": None, "state_summary": "unknown", "score_ready": False,
                        "excluded_seconds": 86400,
                        "reason": "administratively_disabled",
                        "explanation": "This window is administratively disabled and has no availability percentage.",
                    },
                },
            },
        },
    })
    assert excluded["lifecycle_state"] == "deactivated"
    assert excluded["availability"] == "unobserved"
    assert excluded["availability_windows"]["24h"]["excluded_seconds"] == 86400
    assert excluded["availability_windows"]["24h"]["reason"] == "administratively_disabled"
    assert "administratively disabled" in excluded["availability_windows"]["24h"]["explanation"]
    assert "private" not in json.dumps(projection)
    unobserved = sync.project_device({**node, "last_seen_at": None, "monitoring": None})
    assert unobserved["availability"] == "unobserved"
    assert unobserved["local_status"] == "unknown"


def test_plan_uses_regional_revision_and_leaves_absent_devices_alone():
    current = {"local_device_id": "EAR-1", "local_status": "online"}
    baseline = {
        "EAR-1": {**current, "source_revision": 4},
        "EAR-2": {"local_device_id": "EAR-2", "source_revision": 2},
    }
    updates, confirmations = sync.plan_devices([current], baseline)
    assert updates == []
    assert [item["source_revision"] for item in confirmations] == [4]
    changed = {**current, "local_status": "offline"}
    updates, confirmations = sync.plan_devices([changed], baseline)
    assert [(item["local_device_id"], item["source_revision"]) for item in updates] == [("EAR-1", 5)]
    assert confirmations == []


def test_transport_retry_reuses_identical_body(monkeypatch):
    requests = []

    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b'{"results": []}'

    class Opener:
        def open(self, request, **kwargs):
            requests.append(request.data)
            if len(requests) == 1:
                raise TimeoutError
            return Reply()

    client = sync.RegionalClient.__new__(sync.RegionalClient)
    client.url = "https://regional.example"
    client.headers = {}
    client.opener = Opener()
    monkeypatch.setattr(sync.time, "sleep", lambda _: None)
    assert client.request("/api/v1/local-hubs/test/sync", b'{"batch_id":"test"}') == {"results": []}
    assert requests == [b'{"batch_id":"test"}'] * 2


def test_replayed_batch_checks_regional_revision_before_reporting_success():
    class Client:
        def __init__(self, revision):
            self.revision = revision

        def request(self, path, body=None):
            if body:
                batch_id = json.loads(body)["batch_id"]
                return {"batch_id": batch_id, "results": [{"batch_id": batch_id, "result": "duplicate"}]}
            return {
                "pagination": {"total_pages": 1, "total_count": 1},
                "items": [{"local_device_id": "EAR-1", "source_revision": self.revision}],
            }

    confirmation = {"local_device_id": "EAR-1", "source_revision": 2, "confirmed_at": "fixture"}
    counts = sync.publish_batches(Client(2), "/sync", [], [confirmation])
    assert counts == {"confirmed": 1, "replayed_batches": 1}
    try:
        sync.publish_batches(Client(3), "/sync", [], [confirmation])
    except sync.HubApiError as exc:
        assert "could not verify the revision" in str(exc)
    else:
        raise AssertionError("reported success for a replay superseded by another publisher")


def test_command_help_requires_no_configuration_or_network(monkeypatch, capsys):
    import pytest

    monkeypatch.setattr(sync, "api_get", lambda *args: pytest.fail("unexpected network call"))
    monkeypatch.setattr(sys, "argv", ["hub_regional_sync.py"])
    assert sync.main() == 0
    no_arguments = capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["hub_regional_sync.py", "-h"])
    with pytest.raises(SystemExit, match="0"):
        sync.main()
    assert capsys.readouterr().out == no_arguments
    for command in ("devices", "owner"):
        monkeypatch.setattr(sys, "argv", ["hub_regional_sync.py", command, "-h"])
        with pytest.raises(SystemExit, match="0"):
            sync.main()
        assert "--dry-run" in capsys.readouterr().out


def test_devices_dry_run_selects_only_opted_in_nodes(monkeypatch, capsys, tmp_path):
    monkeypatch.setenv("REGIONAL_HUB_URL", "https://regional.example")
    monkeypatch.setenv("REGIONAL_HUB_TOKEN", "test-credential")
    fixture_ca = tmp_path / "regional-ca.crt"
    fixture_ca.touch()
    monkeypatch.setattr(sys, "argv", [
        "hub_regional_sync.py", "devices", "--target", "local-01", "--dry-run",
        "--regional-ca", str(fixture_ca),
    ])
    monkeypatch.setattr(sync, "validate_hub_connection", lambda *args, **_kwargs: ("https://local.example", "local"))
    queried = []

    def local_get(base, ca, token, path):
        queried.append(path)
        return {
            "/api/v1/hub/status": {"hub_id": "local-01", "regional_hub_id": "regional-test"},
            "/api/v1/devices/?page=1&page_size=500&order=oldest": {
                "pagination": {"page": 1, "page_size": 500, "order": "oldest",
                               "total_pages": 1, "total_count": 2, "snapshot_id": 2},
                "items": [
                    {"device_id": "EAR-LOCAL", "management_source": "local"},
                    {"device_id": "EAR-OPTED-IN", "management_source": "regional"},
                ],
            },
            "/api/v1/devices/EAR-OPTED-IN": {
                "device_id": "EAR-OPTED-IN", "node_type": "ear", "status": "offline",
                "lifecycle_state": "active", "provisioning_state": "provisioned",
                "management_source": "regional", "regional_hub_id": "regional-test",
            },
        }[path]

    class Regional:
        def __init__(self, *args):
            pass

        def request(self, path, body=None):
            assert body is None
            return {
                "regional_hub_id": "regional-test",
                "pagination": {"total_pages": 0, "total_count": 0},
                "items": [],
            }

    monkeypatch.setattr(sync, "api_get", local_get)
    monkeypatch.setattr(sync, "RegionalClient", Regional)
    assert sync.main() == 0
    assert queried[-1] == "/api/v1/devices/EAR-OPTED-IN"
    assert "/api/v1/devices/EAR-LOCAL" not in queried
    assert "1 Regional-managed devices of 2 Local devices" in capsys.readouterr().out


def test_owner_dry_run_previews_identities_then_assignments(capsys):
    owners = [
        {"identity_id": kind, "identity_type": kind, "regional_hub_id": "region"}
        for kind in ("user", "group")
    ]
    assignment = {
        "local_device_id": "EAR-006", "assignments": [{"owner_type": "user", "owner_id": "user"}],
    }
    calls = []

    class Regional:
        def request(self, path, body=None):
            assert body is None and path.startswith("/api/v1/local-hubs/local-01/")
            if "/owners?" in path:
                assert "include_history=true" in path
                items = [owners[0] if "owner_type=user" in path else owners[1]]
            else:
                items = [assignment]
            return {
                "hub_id": "local-01", "regional_hub_id": "region", "ownership_snapshot": "fixture",
                "pagination": {"total_pages": 1, "total_count": len(items)},
                "items": items,
            }

    class Local:
        def request(self, path, body):
            calls.append(path)
            payload = json.loads(body)
            assert payload["dry_run"]
            if path.endswith("/owners"):
                assert payload["items"] == owners
                return {"created": 2, "updated": 0, "unchanged": 0}
            assert path.endswith("/assignments")
            assert payload["planned_identities"] == owners
            assert payload["items"] == [assignment]
            return {"changed": 1, "unchanged": 0, "conflicts": 0,
                    "items": [{"local_device_id": "EAR-006", "result": "changed"}]}

    assert sync.sync_owners(Regional(), Local(), "/api/v1/local-hubs/local-01", "region", True) == 0
    assert calls == ["/api/v1/identity-sync/owners", "/api/v1/identity-sync/assignments"]
    report = capsys.readouterr().out
    assert "Dry run: 2 owner identities" in report
    assert "Dry run: 1 device assignments, 1 changed" in report


@pytest.mark.parametrize("incomplete", [False, True])
def test_owner_clean_stops_before_local_request_if_regional_inventory_changes(incomplete):
    class Regional:
        def request(self, path, body=None):
            return {
                "hub_id": "local-01", "regional_hub_id": "region",
                "ownership_snapshot": "second" if "owner_type=group" in path else "first",
                "pagination": {"total_pages": 1, "total_count": int(incomplete)},
                "items": [],
            }

    class Local:
        def request(self, path, body):
            pytest.fail("Inconsistent Regional inventory must prevent Local cleanup")

    with pytest.raises(sync.HubApiError, match="inventory changed"):
        sync.sync_owners(Regional(), Local(), "/api/v1/local-hubs/local-01", "region", True, clean=True)


def test_owner_clean_protects_regional_history_without_applying_assignments(capsys):
    historical = {"identity_type": "user", "identity_id": "former"}
    history = {"local_device_id": "EAR-006", "assignments": [{"owner_type": "user", "owner_id": "former"}]}

    class Regional:
        def request(self, path, body=None):
            if "/ownership?" in path:
                items = [history]
            elif "owner_type=user" in path:
                assert "include_history=true" in path
                items = [historical]
            else:
                items = []
            return {
                "hub_id": "local-01", "regional_hub_id": "region", "ownership_snapshot": "fixture",
                "pagination": {"total_pages": 1, "total_count": len(items)}, "items": items,
            }

    class Local:
        def request(self, path, body):
            assert path == "/api/v1/identity-sync/owners"
            assert json.loads(body) == {
                "regional_hub_id": "region", "dry_run": True, "clean": True, "items": [historical],
            }
            return {"retained": [{**historical, "reasons": ["Required by Regional device ownership"]}], "removals": []}

    assert sync.sync_owners(Regional(), Local(), "/api/v1/local-hubs/local-01", "region", True, clean=True) == 0
    assert "Retained user former" in capsys.readouterr().out
