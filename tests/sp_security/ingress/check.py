import http.client
import json
import os
import socket
import sqlite3
import ssl
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

context = ssl.create_default_context(cafile="/fixture/ca.crt")
port = 8443 if os.environ["PROFILE"] == "local" else 443
token = "fixture-administrator"


def call(host, dest, path, forwarded=(), body=None, *, credential_token=None):
    connection = http.client.HTTPSConnection(host, dest, context=context, timeout=3)
    connection.putrequest("POST" if body else "GET", path)
    connection.putheader("Authorization", f"Bearer {credential_token or token}")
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
            session = call("ingress", port, "/api/v1/auth/login", body={
                "username": "fixture-admin", "password": "fixture-admin-password",
            })
            token = session["access_token"]
        rows = call("ingress", port, "/api/v1/security/credentials")["items"]
        break
    except (OSError, AssertionError):
        if attempt == 29:
            raise
        time.sleep(0.3)

mode = os.getenv("SP_SECURITY_TEST_MODE", "enabled")
method = "bearer" if os.environ["PROFILE"] == "local" else "bearer session"
if mode == "faults":
    target = "read access" if os.environ["PROFILE"] == "local" else "sign in"
    historical = next(
        row for row in rows if row["purpose"] == target
        and (os.environ["PROFILE"] == "local" or row["principal_id"] == session["user"]["user_id"])
    )
    historical_path = f"/api/v1/security/credentials/{historical['id']}"
    rotating = call("ingress", port, historical_path)["recent_source_ips"]
    assert len(rotating) == 5, rotating
    print(os.environ["PROFILE"], "five recent addresses retained from eight actual source containers")
matches = [row for row in rows if row["method"] == method]
credential = (
    next(row for row in matches if row["principal_id"] == "local-admin")
    if os.environ["PROFILE"] == "local"
    else max(matches, key=lambda row: row["created_at"])
)
detail = f"/api/v1/security/credentials/{credential['id']}"
call("127.0.0.1", 8443, "/api/v1/session", ("203.0.113.9",))
call("ingress", port, "/api/v1/session", ("203.0.113.8", "2001:db8::8"))
if mode != "disabled":
    time.sleep(1 if mode == "faults" else 11)
addresses = call("127.0.0.1", 8443, detail)["recent_source_ips"]
expected = socket.gethostbyname(socket.gethostname())
actual = {row["address"] for row in addresses}
assert actual == set() if mode == "disabled" else expected in actual and not (
    actual & {"203.0.113.9", "203.0.113.8", "2001:db8::8"}
), addresses
print(os.environ["PROFILE"], "trusted ingress overwrote spoofed duplicate headers; direct spoof ignored")


def resources():
    status = Path("/proc/1/status").read_text()
    rss = next(line for line in status.splitlines() if line.startswith("VmRSS:"))
    stat = Path("/proc/1/stat").read_text().rsplit(")", 1)[1].split()
    cpu = (int(stat[11]) + int(stat[12])) / os.sysconf("SC_CLK_TCK")
    sizes = {}
    for suffix in ("", "-wal", "-journal"):
        try:
            size = Path(f"/fixture-data/sp-test.db{suffix}").stat().st_size
        except FileNotFoundError:
            size = 0
        sizes[suffix or "database"] = size
    return {"rss_kib": int(rss.split()[1]), "cpu_seconds": cpu, **sizes}


def requests_for(seconds, credentials=None, sample=None):
    credentials = credentials or (token,)
    deadline = time.monotonic() + seconds

    def worker(index):
        timings = []
        current = credentials[index % len(credentials)]
        while time.monotonic() < deadline:
            start = time.monotonic()
            call("ingress", port, "/api/v1/session", credential_token=current)
            timings.append((time.monotonic() - start) * 1000)
            time.sleep(0.05)
        return timings

    with ThreadPoolExecutor(8) as pool:
        workers = [pool.submit(worker, index) for index in range(8)]
        while sample is not None and time.monotonic() < deadline and not all(job.done() for job in workers):
            sample()
            time.sleep(0.1)
        return sorted(t for job in workers for t in job.result())


if mode == "faults":
    with ThreadPoolExecutor(1) as load, sqlite3.connect("/fixture-data/sp-test.db") as blocker:
        blocker.execute("BEGIN IMMEDIATE")
        sustained = load.submit(requests_for, 12)
        time.sleep(7)
        unavailable = call("ingress", port, "/api/v1/security/overview")
        assert unavailable["collection_status"] == "storage unavailable", unavailable
        assert unavailable["worker_dropped_since_start"] + unavailable["dropped_since_start"] > 0
        blocker.rollback()
        assert sustained.result()
    recovered = call("ingress", port, "/api/v1/security/overview")
    assert recovered["collection_status"] == "partial coverage", recovered
    assert recovered["last_flush"] > unavailable["last_flush"]
    assert not call("ingress", port, historical_path)["recent_source_ips"]
    assert call("ingress", port, detail)["recent_source_ips"]
    print(os.environ["PROFILE"], "sustained SQLite lock, visible loss, and recovery passed",
          unavailable["dropped_since_start"], unavailable["worker_dropped_since_start"])
    raise SystemExit(0)

duration = int(os.getenv("SP_SECURITY_TEST_DURATION", "30"))
if os.environ["PROFILE"] == "local":
    secondary = "fixture-viewer"
else:
    secondary = call("ingress", port, "/api/v1/auth/login", body={
        "username": "fixture-admin", "password": "fixture-admin-password",
    })["access_token"]

initial = resources()
peak = initial.copy()
samples = []
started = time.monotonic()
next_sample = 0


def sample_resources():
    global next_sample
    current = resources()
    for key, value in current.items():
        peak[key] = max(peak[key], value)
    elapsed = round(time.monotonic() - started, 1)
    if elapsed >= next_sample:
        point = {"elapsed": elapsed, **current}
        samples.append(point)
        print(os.environ["PROFILE"], "sample", json.dumps(point), flush=True)
        next_sample += 60


timings = requests_for(duration, (token, secondary), sample_resources)
final = resources()
sample_resources()
with sqlite3.connect("/fixture-data/sp-test.db") as db:
    journal_mode = db.execute("PRAGMA journal_mode").fetchone()[0]
overview = call("ingress", port, "/api/v1/security/overview")
assert timings and overview["dropped_since_start"] == 0, overview
assert overview.get("worker_dropped_since_start", 0) == 0, overview
if mode != "disabled":
    assert overview["collector_owner"] and overview["collection_status"] == "collecting", overview
    assert not overview["collector_continuity_unknown"], overview
    observed = call("ingress", port, "/api/v1/security/credentials")["items"]
    if os.environ["PROFILE"] == "local":
        active = [row for row in observed if row["principal_id"] in {"local-admin", "local-viewer"}]
    else:
        active = sorted(
            (row for row in observed if row["method"] == "bearer session"),
            key=lambda row: row["created_at"], reverse=True,
        )[:2]
    assert len(active) == 2
    for row in active:
        view = call("ingress", port, f"/api/v1/security/credentials/{row['id']}")
        assert view["last_success"] and 0 < len(view["recent_source_ips"]) <= 5, view
print(os.environ["PROFILE"], json.dumps({
    "seconds": duration,
    "mode": mode,
    "journal_mode": journal_mode,
    "requests_per_second": round(len(timings) / duration, 2),
    "cpu_delta_seconds": round(final["cpu_seconds"] - initial["cpu_seconds"], 3),
    "rss_delta_kib": final["rss_kib"] - initial["rss_kib"],
    "concurrency": 8,
    "credentials": 2,
    "request_count": len(timings),
    "p50_ms": round(timings[len(timings) // 2], 2),
    "p95_ms": round(timings[int(len(timings) * 0.95)], 2),
    "initial": initial,
    "final": final,
    "peak_sample": peak,
    "sample_count": len(samples),
    "collector_status": overview["collection_status"],
    "worker_dropped": overview.get("worker_dropped_since_start", 0),
    "dropped": overview["dropped_since_start"],
}))
