import json
import os
from pathlib import Path

import pytest
from app import policy
from app.config import settings

settings.database_url = "sqlite:///" + str(Path("/tmp/dbmap-observations-test.db"))
settings.admin_token = "test-admin-token-analysis-0001"
settings.viewer_token = "test-viewer-token-analysis-0001"
os.environ["DBMAP_ADMIN_TOKEN"] = settings.admin_token
os.environ["DBMAP_VIEWER_TOKEN"] = settings.viewer_token
os.environ["SP_SECURITY_SERVICE_ID"] = "observations"
os.environ.pop("SP_SECURITY_DOMAIN", None)

_SECURITY_CONFIG = Path("/tmp/dbmap-observations-security.json")
_SECURITY_CONFIG.write_text(
    json.dumps(
        {
            "schema_version": 1,
            "domain": "test-observations",
            "participants": [
                {
                    "service": "observations",
                    "base_path": "/api/v1/security/observations",
                }
            ],
            "credentials": [
                {
                    "id": "observations.admin",
                    "principal_id": "local-admin",
                    "generation": 1,
                    "epoch": "observations-admin-1",
                    "secret_env": "DBMAP_ADMIN_TOKEN",
                    "purpose": "administration",
                    "method": "bearer",
                    "direction": "inbound",
                },
                {
                    "id": "observations.viewer",
                    "principal_id": "local-viewer",
                    "generation": 1,
                    "epoch": "observations-viewer-1",
                    "secret_env": "DBMAP_VIEWER_TOKEN",
                    "purpose": "read-only",
                    "method": "bearer",
                    "direction": "inbound",
                },
            ],
            "bootstrap_principals": [],
        }
    ),
    encoding="utf-8",
)
os.environ["SP_SECURITY_CONFIG"] = str(_SECURITY_CONFIG)


def _test_policy(input_data: dict) -> bool:
    subject = input_data.get("subject", {})
    if not subject.get("authenticated"):
        return False
    if subject.get("role") == "admin":
        return True
    return subject.get("role") == "viewer" and input_data.get("action") in {
        "analysis.scratch.read",
        "observations.read",
        "observations.database.read",
        "observations.reports.read",
        "observations.candidates.read",
        "observations.events.read",
        "observations.tracks.read",
    }


@pytest.fixture(autouse=True)
def use_test_policy(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(policy, "evaluate", _test_policy)


@pytest.fixture(autouse=True)
def reset_database() -> None:
    from app.db import SessionLocal, engine, init_db
    from app.models import Base

    Base.metadata.drop_all(bind=engine)
    init_db()
    SessionLocal().close()
