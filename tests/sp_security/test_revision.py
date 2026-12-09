"""Service identity migration and build revisions."""

import hashlib
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from sensor_platform.security.audit import AuditEvent, AuditStore
from sensor_platform.security.host import SecurityHost
from sensor_platform.security.revision import build_fields
from sensor_platform.security.usage import UsageStore
from sqlalchemy import create_engine, text


def _source_root():
    for parent in Path(__file__).resolve().parents:
        if (parent / "packages/sp-security/fingerprint.py").is_file():
            return parent
    return None


def _store(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'audit.db'}")
    store = AuditStore(engine)
    store.migrate()
    return engine, store


def _event(service_id, moment, count=1):
    return AuditEvent(
        occurred_at=moment, first_seen=moment, kind="authentication", outcome="denied",
        service_id=service_id, protocol="https", mechanism="bearer",
        operation="session.access", reason="credential_rejected", context="recorded",
        count=count,
    )


def test_rename_rewrites_only_the_previous_service_identity(tmp_path):
    moment = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
    engine, store = _store(tmp_path)
    UsageStore(engine).migrate()
    store.append([
        _event("regional", moment),
        _event(None, moment),
        _event("hub", moment.replace(minute=10), count=2),
    ], moment)
    with engine.begin() as db:
        db.execute(text(
            "INSERT INTO sp_security_usage (credential_id, last_success) VALUES ('regional.bootstrap.admin', :at)"
        ), {"at": "2026-12-09T09:00:00Z"})
    assert store.rename_service_id("regional", "hub") == 1
    with engine.connect() as db:
        services = dict(db.execute(text(
            "SELECT coalesce(service_id, '<null>'), count(*) FROM sp_security_audit GROUP BY service_id"
        )).fetchall())
        credential = db.scalar(text("SELECT credential_id FROM sp_security_usage"))
        regional_key = db.scalar(text(
            "SELECT count(*) FROM sp_security_audit WHERE aggregate_key LIKE 'regional' || char(31) || '%'"
        ))
    assert services == {"hub": 2, "<null>": 1}
    assert credential == "regional.bootstrap.admin"
    assert regional_key == 0
    assert store.rename_service_id("regional", "hub") == 0


def test_rename_merges_a_row_that_already_uses_the_current_identity(tmp_path):
    moment = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
    _engine, store = _store(tmp_path)
    store.append([_event("regional", moment, count=2), _event("hub", moment, count=3)], moment)
    assert store.rename_service_id("regional", "hub") == 1
    with store.engine.connect() as db:
        rows = [tuple(row) for row in db.execute(text(
            'SELECT service_id, "count" FROM sp_security_audit ORDER BY id'
        ))]
    assert rows == [("hub", 5)]


def test_rename_rolls_back_when_an_aggregate_key_does_not_match(tmp_path):
    moment = datetime(2026, 12, 9, 9, 0, tzinfo=UTC)
    engine, store = _store(tmp_path)
    UsageStore(engine).migrate()
    store.append([
        _event("regional", moment),
        _event("regional", moment.replace(hour=10)),
        _event(None, moment),
    ], moment)
    with engine.begin() as db:
        db.execute(text(
            "UPDATE sp_security_audit SET aggregate_key = 'foreign' || char(31) || 'tail' "
            "WHERE id = (SELECT max(id) FROM sp_security_audit WHERE service_id = 'regional')"
        ))
        db.execute(text(
            "INSERT INTO sp_security_usage (credential_id, last_success) "
            "VALUES ('regional.bootstrap.admin', :at)"
        ), {"at": "2026-12-09T09:00:00Z"})
    with pytest.raises(ValueError, match="aggregate key"):
        store.rename_service_id("regional", "hub")
    with engine.connect() as db:
        services = dict(db.execute(text(
            "SELECT coalesce(service_id, '<null>'), count(*) FROM sp_security_audit GROUP BY service_id"
        )).fetchall())
        heads = [row[0] for row in db.execute(text(
            "SELECT substr(aggregate_key, 1, instr(aggregate_key, char(31)) - 1) "
            "FROM sp_security_audit WHERE service_id = 'regional' ORDER BY id"
        ))]
        credential = db.scalar(text("SELECT credential_id FROM sp_security_usage"))
    assert services == {"regional": 2, "<null>": 1}
    assert heads == ["regional", "foreign"]
    assert credential == "regional.bootstrap.admin"


def test_content_revision_is_stable_and_ignores_generated_metadata(tmp_path):
    root = _source_root()
    if root is None:
        pytest.skip("content fingerprint is checked from the source checkout")
    sys.path.insert(0, str(root / "packages" / "sp-security"))
    from fingerprint import content_revision

    package = root / "packages/sp-security/src/sensor_platform/security"
    first = content_revision(package)
    second = content_revision(package)
    assert first == second
    assert len(first) == 64
    copied = tmp_path / "security"
    copied.mkdir()
    for path in package.glob("*.py"):
        (copied / path.name).write_bytes(path.read_bytes())
    (copied / "build_info.py").write_text(f'CONTENT_REVISION = "{"0" * 64}"\n', encoding="utf-8")
    assert content_revision(copied) == content_revision(package)


def test_missing_build_metadata_stays_absent(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'host.db'}")
    host = SecurityHost(engine, application_revision="not-a-commit")
    fields = host.public_identity()
    assert fields["contract_version"] == 1
    assert fields["sp_security_web_revision"] is None
    assert fields["application_revision"] is None
    assert build_fields("a" * 40)["application_revision"] == "a" * 40


def test_web_stamp_is_reproducible():
    root = _source_root()
    if root is None:
        pytest.skip("Web stamp is checked from the source checkout")
    source = (root / "packages/sp-security-web/src/security.js").read_text(encoding="utf-8")
    sys.path.insert(0, str(root / "packages" / "sp-security-web"))
    from stamp import stamp

    stamped = stamp(source)
    assert stamp(stamped) == stamped
    declared = stamped.split('SP_SECURITY_WEB_REVISION = "', 1)[1].split('"', 1)[0]
    normalized = source.replace(
        'export const SP_SECURITY_WEB_REVISION = "";',
        'export const SP_SECURITY_WEB_REVISION = "";',
    )
    assert declared == hashlib.sha256(normalized.encode()).hexdigest()
    script = root / "packages/sp-security-web/build.sh"
    first_dir = Path(subprocess.check_output(["mktemp", "-d"], text=True).strip())
    second_dir = Path(subprocess.check_output(["mktemp", "-d"], text=True).strip())
    subprocess.run(["sh", str(script), str(first_dir)], check=True)
    subprocess.run(["sh", str(script), str(second_dir)], check=True)
    assert (first_dir / "security.js").read_bytes() == (second_dir / "security.js").read_bytes()
