"""Disposable Hub process for audit acceptance. Not a product entry point.

The host mounts this file into a Local or Regional image and selects the phase
with AUDIT_PHASE. Production queue sizes and row caps stay as shipped. The
background flush interval is held so this process can fill the queue and then
flush in order. The package default remains 10 seconds.
"""

import json
import os
import resource
import sqlite3
import ssl
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path

import uvicorn
from app import api
from app.sp_security import security

PHASE = os.environ["AUDIT_PHASE"]
PROFILE = os.environ["PROFILE"]
GENERATION = os.environ["AUDIT_GENERATION"]
DATABASE = Path(os.environ["AUDIT_DATABASE"])
CERT = os.environ["AUDIT_CERT"]
KEY = os.environ["AUDIT_KEY"]
RESULT = Path(os.environ["AUDIT_RESULT"])
STATE = DATABASE.with_name("accept-state.json")
WINDOW_COUNT = 1406
SOURCES = 32


def _patch_policy() -> None:
    if PROFILE == "local":
        api.policy.evaluate = lambda data: data["subject"]["role"] in {"admin", "viewer"}
    else:
        api._policy_decision = lambda principal, *_args: principal.role == "admin"


def _watch_files(stop: threading.Event, peak: dict[str, int]) -> None:
    names = {
        str(DATABASE): "database",
        f"{DATABASE}-journal": "journal",
        f"{DATABASE}-wal": "wal",
    }
    while not stop.is_set():
        for path, key in names.items():
            try:
                peak[key] = max(peak[key], os.path.getsize(path))
            except OSError:
                pass
        stop.wait(0.001)


def _rss_kb() -> int:
    with open("/proc/self/status", encoding="ascii") as handle:
        for line in handle:
            if line.startswith("VmRSS:"):
                return int(line.split()[1])
    return 0


def _hwm_kb() -> int:
    with open("/proc/self/status", encoding="ascii") as handle:
        for line in handle:
            if line.startswith("VmHWM:"):
                return int(line.split()[1])
    return 0


def _cpu_seconds() -> float:
    used = resource.getrusage(resource.RUSAGE_SELF)
    return used.ru_utime + used.ru_stime


def _connect() -> sqlite3.Connection:
    connection = sqlite3.connect(DATABASE)
    connection.row_factory = sqlite3.Row
    return connection


def _journal_mode() -> str:
    with _connect() as connection:
        return connection.execute("PRAGMA journal_mode").fetchone()[0]


def _counts() -> dict[str, int]:
    denial = "kind IN ('authentication', 'authorization') AND outcome = 'denied'"
    with _connect() as connection:
        columns = {row[1] for row in connection.execute("PRAGMA table_info(sp_security_audit)")}
        denial_rows, denial_attempts = connection.execute(
            f"SELECT COUNT(*), COALESCE(SUM(count), 0) FROM sp_security_audit WHERE {denial}"
        ).fetchone()
        protected_rows = connection.execute(
            f"SELECT COUNT(*) FROM sp_security_audit WHERE NOT ({denial})"
        ).fetchone()[0]
        if "context" in columns:
            legacy_rows = connection.execute(
                "SELECT COUNT(*) FROM sp_security_audit WHERE context = 'legacy' OR context IS NULL"
            ).fetchone()[0]
        else:
            legacy_rows = connection.execute("SELECT COUNT(*) FROM sp_security_audit").fetchone()[0]
        usage_rows = connection.execute("SELECT COUNT(*) FROM sp_security_usage").fetchone()[0]
        if "source_state" in columns:
            suppressed = connection.execute(
                "SELECT COALESCE(SUM(count), 0) FROM sp_security_audit WHERE source_state = 'suppressed'"
            ).fetchone()[0]
        else:
            suppressed = 0
    return {
        "denial_rows": denial_rows,
        "denial_attempts": denial_attempts,
        "protected_rows": protected_rows,
        "legacy_rows": legacy_rows,
        "usage_rows": usage_rows,
        "suppressed_attempts": suppressed,
    }


def _seed(peak: dict[str, int]) -> None:
    from sensor_platform.security.audit import SOURCE_LIMIT, AuditEvent

    if SOURCES != SOURCE_LIMIT:
        raise RuntimeError("seed must use the production source cap")
    security.collector.store.migrate()
    security.audit.migrate()
    now = datetime.now(UTC)
    opened = now - timedelta(minutes=10 * WINDOW_COUNT)
    events = []
    for index in range(WINDOW_COUNT):
        moment = opened + timedelta(minutes=10 * index)
        for source in range(SOURCES):
            events.append(AuditEvent(
                occurred_at=moment, first_seen=moment, kind="authentication", outcome="denied",
                protocol="https", mechanism="bearer", operation="hub.api",
                reason="credential_unrecognized", source=f"198.51.{source // 250}.{source % 250}",
                source_state="recorded", context="recorded", service_id="acceptance",
            ))
    for index in range(30):
        moment = now - timedelta(seconds=30 + index)
        events.append(AuditEvent(
            occurred_at=moment, first_seen=moment, kind="credential", outcome="success",
            protocol="https", mechanism="bearer", operation="credential.rotate",
            reason="credential_rotated", source_state="unavailable", context="recorded",
            principal_id=f"operator-{index}", credential_id=f"credential-{index}",
            service_id="acceptance",
        ))
        events.append(AuditEvent(
            occurred_at=moment, first_seen=moment, kind="policy", outcome="unavailable",
            protocol="https", operation="policy.evaluate", reason="policy_unavailable",
            source_state="unavailable", context="recorded", principal_id="local-admin",
            service_id="acceptance",
        ))
    started = time.perf_counter()
    security.audit.append(events, now)
    with _connect() as connection:
        connection.execute(
            """
            INSERT INTO sp_security_audit
                (occurred_at, kind, outcome, credential_id, principal_id, count)
            VALUES (?, 'authentication', 'denied', NULL, NULL, 7)
            """,
            ((now - timedelta(days=1)).isoformat(),),
        )
        connection.commit()
    peak["seed_seconds"] = round(time.perf_counter() - started, 3)
    peak["seed_events"] = len(events)


def _ssl_context() -> ssl.SSLContext:
    context = ssl.create_default_context(cafile=CERT)
    return context


def _request(path: str, *, token: str | None = None, body: bytes | None = None, forwarded: str | None = None):
    headers = {}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if body is not None:
        headers["Content-Type"] = "application/json"
    if forwarded:
        headers["X-Forwarded-For"] = forwarded
    method = "POST" if body is not None else "GET"
    request = urllib.request.Request(f"https://127.0.0.1:8443{path}", data=body, headers=headers, method=method)
    started = time.perf_counter()
    status = 0
    try:
        with urllib.request.urlopen(request, context=_ssl_context(), timeout=10) as response:
            status = response.status
            response.read()
    except urllib.error.HTTPError as error:
        status = error.code
        error.read()
    return status, (time.perf_counter() - started) * 1000


def _login() -> str:
    body = json.dumps({
        "username": os.environ["REGIONAL_BOOTSTRAP_ADMIN_USERNAME"],
        "password": os.environ["REGIONAL_BOOTSTRAP_ADMIN_PASSWORD"],
    }).encode()
    request = urllib.request.Request(
        "https://127.0.0.1:8443/api/v1/auth/login", data=body,
        headers={"Content-Type": "application/json"}, method="POST",
    )
    with urllib.request.urlopen(request, context=_ssl_context(), timeout=10) as response:
        payload = json.load(response)
    return payload["access_token"]


def _token() -> str:
    if PROFILE == "local":
        return os.environ["DBMAP_ADMIN_TOKEN"]
    return _login()


def _wait_ready() -> None:
    for _ in range(100):
        try:
            status, _elapsed = _request("/health")
        except (urllib.error.URLError, TimeoutError, OSError):
            status = 0
        if status == 200:
            return
        time.sleep(0.05)
    raise RuntimeError("Hub did not accept health checks")


def _percentile(values: list[float], percent: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, round((percent / 100) * (len(ordered) - 1)))
    return ordered[index]


def _run_mix(token: str) -> dict:
    samples: list[float] = []
    statuses: dict[int, int] = {}
    lock = threading.Lock()

    def one(item: tuple[int, str]) -> None:
        index, kind = item
        if kind == "success":
            status, elapsed = _request("/api/v1/session", token=token)
        else:
            status, elapsed = _request(
                "/api/v1/session", forwarded=f"203.0.113.{index % 200}",
            )
        with lock:
            samples.append(elapsed)
            statuses[status] = statuses.get(status, 0) + 1

    started = time.perf_counter()
    cpu_before = _cpu_seconds()
    rss_before = _rss_kb()
    work = [("success",)] * 200 + [("denial",)] * 2000
    numbered = [(index, kind[0]) for index, kind in enumerate(work)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        list(pool.map(one, ((index, kind) for index, kind in numbered)))
    elapsed = time.perf_counter() - started
    return {
        "requests": len(samples),
        "seconds": round(elapsed, 3),
        "requests_per_second": round(len(samples) / elapsed, 2),
        "p50_ms": round(_percentile(samples, 50), 2),
        "p95_ms": round(_percentile(samples, 95), 2),
        "statuses": {str(key): value for key, value in sorted(statuses.items())},
        "cpu_seconds": round(_cpu_seconds() - cpu_before, 3),
        "rss_before_kb": rss_before,
        "rss_after_kb": _rss_kb(),
    }


def _fill_denials() -> None:
    from sensor_platform.security.usage import Failure

    for _ in range(5000):
        security.collector.submit(Failure(401))


def _submit_protected() -> None:
    from sensor_platform.security.audit import AuditEvent
    from sensor_platform.security.usage import PolicyGap

    now = datetime.now(UTC)
    try:
        security.collector.submit(PolicyGap(occurred_at=now, principal_id="local-admin"))
    except TypeError:
        security.collector.submit(PolicyGap())
    try:
        event = AuditEvent(
            occurred_at=now, first_seen=now, kind="credential", outcome="success",
            protocol="https", mechanism="bearer", operation="credential.rotate",
            reason="credential_rotated", source_state="unavailable", context="recorded",
            principal_id="acceptance-operator", credential_id="acceptance-credential",
            service_id="acceptance",
        )
    except TypeError:
        event = AuditEvent(
            occurred_at=now, kind="credential_rotated", outcome="success",
            principal_id="acceptance-operator", credential_id="acceptance-credential",
        )
    security.collector.submit(event)


def _queue_report() -> dict:
    collector = security.collector
    denial = getattr(collector, "denial", None)
    protected = getattr(collector, "protected", None)
    return {
        "usage_depth": collector.queue.qsize(),
        "denial_depth": _depth(denial),
        "protected_depth": _depth(protected),
        "relay_depth": _depth(getattr(collector, "relay", None)),
        "denial_relay_depth": _depth(getattr(collector, "denial_relay", None)),
        "protected_relay_depth": _depth(getattr(collector, "protected_relay", None)),
        "dropped": collector.dropped,
        "denial_dropped": getattr(collector, "denial_dropped", None),
        "protected_dropped": getattr(collector, "protected_dropped", None),
        "worker_dropped": getattr(collector, "worker_dropped", None),
        "loss_observed": collector.loss_observed,
    }


def _depth(queue) -> int | None:
    return None if queue is None else queue.qsize()


def _queues_clear() -> bool:
    collector = security.collector
    queues = [
        collector.queue,
        getattr(collector, "denial", None),
        getattr(collector, "protected", None),
        getattr(collector, "relay", None),
        getattr(collector, "denial_relay", None),
        getattr(collector, "protected_relay", None),
    ]
    held = getattr(collector, "held", ())
    return all(queue is None or queue.empty() for queue in queues) and not held


def _flush() -> None:
    ready = getattr(security.collector, "flush_ready", None)
    if ready is not None:
        for _ in range(8):
            ready()
            if _queues_clear():
                return
        return
    from sensor_platform.security.usage import UsageCollector

    time.sleep(0.5)
    UsageCollector.stop(security.collector, wait=True)
    UsageCollector.start(security.collector)


def _serve() -> None:
    _patch_policy()
    security.collector.interval = 3600
    config = uvicorn.Config(
        "app.main:app", host="127.0.0.1", port=8443, proxy_headers=False,
        ssl_certfile=CERT, ssl_keyfile=KEY, log_level="warning",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="acceptance-hub")
    thread.start()
    try:
        _wait_ready()
        yield_result = _exercise()
    finally:
        server.should_exit = True
        thread.join(timeout=10)
    RESULT.write_text(json.dumps(yield_result, sort_keys=True))


def _exercise() -> dict:
    token = _token()
    authenticated, _elapsed = _request("/api/v1/session", token=token)
    anonymous, _elapsed = _request("/api/v1/session")
    if authenticated != 200 or anonymous != 401:
        raise RuntimeError(f"authentication {authenticated}/{anonymous}")
    report = {
        "phase": PHASE,
        "profile": PROFILE,
        "generation": GENERATION,
        "journal_mode": _journal_mode(),
        "authentication": {"success": authenticated, "anonymous": anonymous},
    }
    if PHASE == "cap":
        mix = _run_mix(token)
        _flush()
        after = _counts()
        report.update({
            "workload": mix,
            "rows_after": after,
            "rss_hwm_kb": _hwm_kb(),
            "database_bytes": DATABASE.stat().st_size,
            "preserved_principal": _principal_rows("operator-0"),
        })
        report["credential_rows"] = _kind_rows("credential")
        report["policy_attempts"] = _attempt_rows("policy")
        if after["denial_rows"] > 45_000 or after["protected_rows"] > 5_000:
            raise RuntimeError(f"retention caps exceeded: {after}")
        if report["credential_rows"] < 30 or report["policy_attempts"] < 30:
            raise RuntimeError(f"protected audit rows were not kept: {after}")
        if report["preserved_principal"] < 1 or after["legacy_rows"] < 1:
            raise RuntimeError("legacy or lifecycle row was not retained")
        STATE.write_text(json.dumps(after, sort_keys=True))
        return report
    if PHASE == "workload":
        before = _counts()
        mix = _run_mix(token)
        saturated_started = time.perf_counter()
        _fill_denials()
        saturated = _queue_report()
        _submit_protected()
        with_protected = _queue_report()
        usage_status, usage_ms = _request("/api/v1/session", token=token)
        _flush()
        from sensor_platform.security.usage import Failure

        for _ in range(100):
            security.collector.submit(Failure(401))
        _flush()
        after = _counts()
        report.update({
            "workload": mix,
            "queue_when_denials_filled": saturated,
            "queue_with_protected": with_protected,
            "burst_submit_seconds": round(time.perf_counter() - saturated_started, 3),
            "usage_after_burst": {"status": usage_status, "latency_ms": round(usage_ms, 2)},
            "rows_before": before,
            "rows_after": after,
            "rss_hwm_kb": _hwm_kb(),
            "database_bytes": DATABASE.stat().st_size,
            "preserved_principal": _principal_rows("operator-0"),
        })
        STATE.write_text(json.dumps(after, sort_keys=True))
    else:
        before = json.loads(STATE.read_text()) if STATE.exists() else None
        _flush()
        after = _counts()
        report["rows_before"] = before
        report["rows_after"] = after
        report["legacy_null_context"] = _connect().execute(
            "SELECT COUNT(*) FROM sp_security_audit WHERE context IS NULL"
        ).fetchone()[0]
        report["legacy_marked"] = _connect().execute(
            "SELECT COUNT(*) FROM sp_security_audit WHERE context = 'legacy'"
        ).fetchone()[0]
        report["preserved_usage"] = _connect().execute(
            "SELECT COUNT(*) FROM sp_security_usage WHERE last_success IS NOT NULL"
        ).fetchone()[0]
        report["preserved_principal"] = _principal_rows("operator-0")
        if GENERATION == "old":
            if before and after["denial_attempts"] <= before["denial_attempts"]:
                raise RuntimeError("previous image did not add an audit write")
            if report["preserved_usage"] < 1:
                raise RuntimeError("previous image did not record credential usage")
            if report["preserved_principal"] < 1:
                raise RuntimeError("previous image removed a protected audit row")
        if GENERATION == "new":
            if report["legacy_marked"] < 1 or report["legacy_null_context"] != 0:
                raise RuntimeError("forward upgrade did not retain the legacy audit row")
            if report["preserved_usage"] < 1 or report["preserved_principal"] < 1:
                raise RuntimeError("forward upgrade lost usage or a protected audit row")
    return report


def _kind_rows(kind: str) -> int:
    with _connect() as connection:
        return connection.execute(
            "SELECT COUNT(*) FROM sp_security_audit WHERE kind = ?", (kind,),
        ).fetchone()[0]


def _attempt_rows(kind: str) -> int:
    with _connect() as connection:
        return connection.execute(
            "SELECT COALESCE(SUM(count), 0) FROM sp_security_audit WHERE kind = ?", (kind,),
        ).fetchone()[0]


def _principal_rows(principal: str) -> int:
    with _connect() as connection:
        return connection.execute(
            "SELECT COUNT(*) FROM sp_security_audit WHERE principal_id = ?", (principal,),
        ).fetchone()[0]


def main() -> None:
    from app.main import app

    assert app is not None
    peak = {"database": 0, "journal": 0, "wal": 0}
    stop = threading.Event()
    watcher = threading.Thread(target=_watch_files, args=(stop, peak), daemon=True)
    watcher.start()
    try:
        if PHASE == "cap":
            _seed(peak)
        _serve()
        written = json.loads(RESULT.read_text())
        written["peak_bytes"] = {
            "database": peak["database"],
            "journal": peak["journal"],
            "wal": peak["wal"],
        }
        if "seed_seconds" in peak:
            written["seed_seconds"] = peak["seed_seconds"]
            written["seed_events"] = peak["seed_events"]
        RESULT.write_text(json.dumps(written, sort_keys=True))
    finally:
        stop.set()


if __name__ == "__main__":
    main()
