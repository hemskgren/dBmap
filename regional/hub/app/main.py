import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from sensor_platform.security.instrumentation import note_audit
from sensor_platform.security.source import CaptureOriginalPeer
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.api import Principal, _require_action, require_user, router
from app.db import SessionLocal, init_db
from app.security import bootstrap_accounts
from app.sp_security import inventory, security


def require_security_admin(principal: Principal = Depends(require_user)) -> None:
    if principal.role != "admin":
        note_audit(operation="regional.api", reason="not_authorized", mechanism="session")
        raise HTTPException(403, "administrator required")
    _require_action(principal, "security.read", {"type": "security"})


@asynccontextmanager
async def lifespan(_app: FastAPI):
    init_db()
    db = SessionLocal()
    try:
        bootstrap_accounts(db, security.bootstrap_principal_ids())
    finally:
        db.close()
    with security.run():
        security.audit.rename_service_id("regional", "hub")
        yield


def create_app() -> FastAPI:
    app = FastAPI(
        title="dBmap Regional Hub API",
        version="v1",
        lifespan=lifespan,
        description="Regional identity, Local Hub registry, and synchronized device registry.",
    )
    app.include_router(router)
    security.mount(app, inventory, require_security_admin)
    if os.getenv("SP_SECURITY_CAPTURE_SOCKET_PEER") == "1":
        # Uvicorn's outer proxy rewriting is disabled in this entry point.
        # Preserve the legacy request/log behavior after the socket capture.
        app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="*")
        app.add_middleware(CaptureOriginalPeer)
    return app


app = create_app()
