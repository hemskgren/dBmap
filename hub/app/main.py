import os
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException
from sensor_platform.security.instrumentation import note_audit
from sensor_platform.security.source import CaptureOriginalPeer
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.api import Principal, require_policy, router
from app.config import settings
from app.db import SessionLocal, get_db, init_db
from app.device_monitor import start_monitor_thread as start_device_monitor_thread
from app.logging_config import configure_logging
from app.mqtt_listener import start_mqtt_thread
from app.mqtt_security import ensure_broker_security
from app.mqtt_telemetry import active_broker, start_mqtt_telemetry
from app.regional_environment import start_weather_worker
from app.service import monitoring_api, reconcile_broker_lifecycle
from app.sp_security import inventory, local_outbound, security


def require_security_admin(
    principal: Principal = Depends(require_policy("security.read", "security")),
) -> None:
    if principal.role != "admin":
        note_audit(operation="hub.api", reason="not_authorized", mechanism="bearer")
        raise HTTPException(403, "administrator required")

configure_logging()


def _validate_security_settings() -> None:
    required_secrets = {
        "DBMAP_ADMIN_TOKEN": settings.admin_token,
        "DBMAP_VIEWER_TOKEN": settings.viewer_token,
        "DBMAP_MQTT_PASSWORD": settings.mqtt_password,
        "DBMAP_MQTT_ADMIN_PASSWORD": settings.mqtt_admin_password,
    }
    for name, secret in required_secrets.items():
        if len(secret) < 32:
            raise RuntimeError(
                f"{name} must be a generated secret of at least 32 characters"
            )
    if not settings.public_mqtt_use_tls:
        raise RuntimeError("device MQTT connections must use TLS")


@asynccontextmanager
async def _lifespan(_app: FastAPI):
    # Start after import/create_app so tests can disable Device Monitor first.
    # MQTT may already be running; Device Monitor tolerates MQTT being down.
    start_device_monitor_thread()
    start_weather_worker()
    with security.run(), local_outbound():
        yield


def create_app() -> FastAPI:
    init_db()
    if settings.mqtt_enabled:
        _validate_security_settings()
        start_mqtt_telemetry()
        ensure_broker_security()
        db = SessionLocal()
        try:
            reconcile_broker_lifecycle(db)
        finally:
            db.close()
        start_mqtt_thread()
    app = FastAPI(title="dBmap hub", version="0.1.0", lifespan=_lifespan)
    app.include_router(router)
    app.include_router(monitoring_api.router(
        authorize=require_policy("nodes.read_detail", "nodes"),
        get_db=get_db,
        normalize_id=str.upper,
    ))
    security.mount(app, inventory, require_security_admin, broker=active_broker())
    if os.getenv("SP_SECURITY_CAPTURE_SOCKET_PEER") == "1":
        # Uvicorn's outer proxy rewriting is disabled in this entry point.
        # Preserve the legacy request/log behavior after the socket capture.
        app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="*")
        app.add_middleware(CaptureOriginalPeer)
    return app


app = create_app()
