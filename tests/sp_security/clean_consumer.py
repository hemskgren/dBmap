"""Exercise the installed SP wheel in a neutral ASGI host with disposable storage."""

import asyncio
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi import FastAPI, HTTPException, Request
from httpx import ASGITransport, AsyncClient
from sensor_platform.security.api import security_router
from sensor_platform.security.audit import AuditStore
from sensor_platform.security.contracts import Credential, Inventory, Principal
from sensor_platform.security.instrumentation import (
    TrackUsage,
    authorize_credential,
    note_audit,
)
from sensor_platform.security.usage import UsageCollector, UsageStore
from sqlalchemy import create_engine


async def main() -> None:
    principal = Principal(id="person-1", kind="human", label="Operator", status="active")
    credential = Credential(
        id="credential-1",
        principal_id=principal.id,
        purpose="administration",
        method="bearer",
        direction="inbound",
        status="active",
        tracking="available",
    )
    inventory = Inventory(lambda: [principal], lambda: [credential], tuple)

    def authorize(request: Request) -> None:
        if request.headers.get("x-reference-role") != "operator":
            raise HTTPException(403)
        authorize_credential(request, credential.id)

    with TemporaryDirectory(prefix="sp-security-reference-") as directory:
        engine = create_engine(f"sqlite:///{Path(directory) / 'reference.db'}")
        store = UsageStore(engine)
        store.migrate()
        audit = AuditStore(engine)
        audit.migrate()
        collector = UsageCollector(store, audit=audit)
        app = FastAPI()

        @app.get("/reference/denied")
        def denied() -> None:
            note_audit(operation="operation.other", reason="credential_missing", mechanism="bearer")
            raise HTTPException(401)

        app.include_router(security_router(inventory, authorize, collector, audit))
        app.add_middleware(TrackUsage, collector=collector, trusted_peers=frozenset())
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://reference") as client:
            path = f"/api/v1/security/credentials/{credential.id}"
            assert (await client.get(path)).status_code == 403
            view = await client.get(path, headers={"x-reference-role": "operator"})
            assert view.status_code == 200
            assert view.headers["cache-control"] == "no-store"
            assert view.json()["created_at"] is None
            assert view.json()["last_success"] is None
            assert (await client.get("/reference/denied")).status_code == 401
        collector.flush_ready()
        assert store.get(credential.id)["last_success"] is not None
        denial = next(row for row in audit.iter_recent(10) if row.reason == "credential_missing")
        assert denial.principal_id is None
        assert denial.context == "recorded"
        engine.dispose()


if __name__ == "__main__":
    asyncio.run(main())
