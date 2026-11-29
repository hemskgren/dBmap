import os
from datetime import timedelta
from queue import Queue

import uvicorn
from app import api
from app.main import app

if os.getenv("SP_SECURITY_TEST_MODE") == "disabled":
    from app.sp_security import security

    security.collector.start = lambda: None
    security.collector.stop = lambda: None
    security.collector.submit = lambda _event: None

if os.getenv("SP_SECURITY_TEST_MODE") == "faults":
    from app.sp_security import security
    from sqlalchemy import event

    @event.listens_for(security.engine, "connect")
    def shorten_fixture_lock_wait(connection, _record):
        connection.execute("PRAGMA busy_timeout=100")

    security.engine.dispose()
    security.collector.interval = 0.25
    security.collector.retry_window = 3
    security.collector.store.retention = timedelta(seconds=12)
    security.collector.queue = Queue(maxsize=32)
    security.collector.relay = Queue(maxsize=32)

if os.environ["PROFILE"] == "local":
    api.policy.evaluate = lambda data: (
        data["subject"]["role"] == "admin"
        or (data["subject"]["role"] == "viewer" and data["action"] == "session.read")
    )
else:
    api._policy_decision = lambda principal, *args: principal.role == "admin"

uvicorn.run(
    app, host="0.0.0.0", port=8443, proxy_headers=False,
    ssl_certfile="/fixture/nginx.crt", ssl_keyfile="/fixture/nginx.key",
)
