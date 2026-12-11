import os
from contextlib import asynccontextmanager, nullcontext

from fastapi import Depends, FastAPI, HTTPException
from sensor_platform.security.instrumentation import note_audit
from sensor_platform.security.source import CaptureOriginalPeer
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.api import Principal, require_policy, router
from app.config import settings
from app.db import init_db
from app.sp_security import inventory, require_security_identity, security


def require_security_admin(
    principal: Principal = Depends(require_policy("security.read", "security")),
) -> None:
    if principal.role != "admin":
        note_audit(
            operation="observations.api",
            reason="not_authorized",
            mechanism="bearer",
        )
        raise HTTPException(403, "administrator required")


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    transport = nullcontext()
    if settings.mqtt_enabled:
        from app.mqtt_reports import report_subscriber

        transport = report_subscriber()
    with security.run(), transport:
        yield


def create_app() -> FastAPI:
    init_db()
    require_security_identity()
    app = FastAPI(title="dBmap observations", version="0.1.0", lifespan=_lifespan)
    app.include_router(router)
    security.mount(app, inventory, require_security_admin)
    if os.getenv("SP_SECURITY_CAPTURE_SOCKET_PEER") == "1":
        app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="*")
        app.add_middleware(CaptureOriginalPeer)
    return app


app = create_app()
