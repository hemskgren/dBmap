"""Verify the real peer client, sync CLI bridge and active OPA fingerprint."""

import json
import ssl
import subprocess
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ssl_context = ssl.create_default_context(cafile="/fixture/ca.crt")
local = "https://hub-bootstrap:8443"
regional = "https://hub:8443"


def request(origin, path, token="", body=None):
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    encoded = json.dumps(body).encode() if body is not None else None
    with urlopen(Request(origin + path, data=encoded, headers=headers), context=ssl_context, timeout=10) as response:
        return json.load(response)


for _ in range(30):
    try:
        request(local, "/health")
        session = request(regional, "/api/v1/auth/login", body={
            "username": "fixture-admin", "password": "fixture-admin-password",
        })
        break
    except (URLError, OSError):
        time.sleep(0.3)
else:
    raise AssertionError("peer fixture unavailable")

local_admin = "fixture-administrator-credential-only"
regional_admin = session["access_token"]
for origin, admin in ((local, local_admin), (regional, regional_admin)):
    result = request(origin, "/api/v1/security/policy-revision", admin)
    assert result["policy_description_status"] == "active source matches description", result
    assert result["active_policy_revision"] == result["described_policy_revision"]
    for _ in range(3):
        try:
            request(origin, "/api/v1/security/policy-revision", "fixture-unrecognized")
        except HTTPError as exc:
            assert exc.code == 401
        else:
            raise AssertionError("policy fingerprint visible without an administrator")

baseline = request(regional, "/api/v1/security/credentials", regional_admin)["items"]
peer = next(row for row in baseline if row["purpose"] == "peer synchronization" and row["direction"] == "inbound")
assert peer["created_at"] is None and peer["rotated_at"] is None

subprocess.run([
    "python", "/scripts/hub_regional_sync.py", "devices",
    "--hub-host", "hub-bootstrap", "--hub-port", "8443", "--ca", "/fixture/ca.crt",
    "--regional-url", regional, "--regional-ca", "/fixture/ca.crt",
], check=True)
devices = request(regional, "/api/v1/devices/", regional_admin)["items"]
assert any(row["local_device_id"] == "EAR-TEST" and row["source_revision"] == 1 for row in devices)
assert request(regional, "/api/v1/local-hubs/fixture-peer/connection", regional_admin)["verified"]
time.sleep(11)

for origin, admin in ((local, local_admin), (regional, regional_admin)):
    rows = request(origin, "/api/v1/security/credentials", admin)["items"]
    outbound = next(row for row in rows if row["direction"] == "outbound")
    detail = request(origin, "/api/v1/security/credentials/" + outbound["id"], admin)
    assert detail["last_success"] and not detail["recent_source_ips"], detail
    audit = request(origin, "/api/v1/security/audit", admin)["items"]
    rejected = [row for row in audit if row["kind"] == "authentication" and row["outcome"] == "denied"]
    assert sum(row["count"] for row in rejected) == 3, rejected
    assert all(row["credential_id"] is None for row in rejected)

rotated = request(regional, "/api/v1/local-hubs/fixture-peer/credentials/rotate", regional_admin, {})
assert rotated["api_credential"] != "fixture-peer-token"
time.sleep(11)
rows = request(regional, "/api/v1/security/credentials", regional_admin)["items"]
replacement = next(row for row in rows if row["purpose"] == "peer synchronization" and row["direction"] == "inbound")
assert replacement["id"] != peer["id"]
assert replacement["created_at"] and replacement["rotated_at"] and replacement["created_by"]
print("Live OPA hashes, Local sync CLI bridge, Regional peer client and credential rotation verified")
