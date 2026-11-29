import http.client
import json
import os
import socket
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

context = ssl.create_default_context(cafile="/fixture/ca.crt")
port = 8443 if os.environ["PROFILE"] == "local" else 443
token = "fixture-administrator"


def call(host, dest, path, forwarded=(), body=None):
    connection = http.client.HTTPSConnection(host, dest, context=context, timeout=3)
    connection.putrequest("POST" if body else "GET", path)
    connection.putheader("Authorization", f"Bearer {token}")
    for value in forwarded:
        connection.putheader("X-Forwarded-For", value)
    payload = json.dumps(body).encode() if body else b""
    if payload:
        connection.putheader("Content-Type", "application/json")
        connection.putheader("Content-Length", str(len(payload)))
    connection.endheaders(payload)
    response = connection.getresponse()
    raw = response.read()
    assert response.status == 200, (response.status, raw)
    connection.close()
    return json.loads(raw)


for attempt in range(30):
    try:
        if os.environ["PROFILE"] == "regional":
            token = call("ingress", port, "/api/v1/auth/login", body={
                "username": "fixture-admin", "password": "fixture-admin-password",
            })["access_token"]
        rows = call("ingress", port, "/api/v1/security/credentials")["items"]
        break
    except (OSError, AssertionError):
        if attempt == 29:
            raise
        time.sleep(0.3)

method = "bearer" if os.environ["PROFILE"] == "local" else "bearer session"
credential = next(row for row in rows if row["method"] == method)
detail = f"/api/v1/security/credentials/{credential['id']}"
call("127.0.0.1", 8443, "/api/v1/session", ("203.0.113.9",))
call("ingress", port, "/api/v1/session", ("203.0.113.8", "2001:db8::8"))
time.sleep(11)
addresses = call("127.0.0.1", 8443, detail)["recent_source_ips"]
expected = socket.gethostbyname(socket.gethostname())
assert [row["address"] for row in addresses] == [expected], addresses
print(os.environ["PROFILE"], "trusted ingress overwrote spoofed duplicate headers; direct spoof ignored")


def resources():
    status = Path("/proc/1/status").read_text()
    rss = next(line for line in status.splitlines() if line.startswith("VmRSS:"))
    sizes = {
        suffix or "database": file.stat().st_size if file.exists() else 0
        for suffix in ("", "-wal") if (file := Path(f"/fixture-data/sp-test.db{suffix}"))
    }
    return {"rss_kib": int(rss.split()[1]), **sizes}


def requests_for(seconds):
    deadline = time.monotonic() + seconds

    def worker():
        timings = []
        while time.monotonic() < deadline:
            start = time.monotonic()
            call("ingress", port, "/api/v1/session")
            timings.append((time.monotonic() - start) * 1000)
            time.sleep(0.05)
        return timings

    with ThreadPoolExecutor(8) as pool:
        return sorted(t for values in pool.map(lambda _: worker(), range(8)) for t in values)


initial = resources()
timings = requests_for(30)
overview = call("ingress", port, "/api/v1/security/overview")
assert timings and overview["dropped_since_start"] == 0, overview
print(os.environ["PROFILE"], json.dumps({
    "seconds": 30,
    "concurrency": 8,
    "request_count": len(timings),
    "p50_ms": round(timings[len(timings) // 2], 2),
    "p95_ms": round(timings[int(len(timings) * 0.95)], 2),
    "initial": initial,
    "final": resources(),
    "dropped": overview["dropped_since_start"],
}))
