import os

import uvicorn
from app import api
from app.main import app

if os.environ["PROFILE"] == "local":
    api.policy.evaluate = lambda data: data["subject"]["role"] == "admin"
else:
    api._policy_decision = lambda principal, *args: principal.role == "admin"

uvicorn.run(
    app, host="0.0.0.0", port=8443, proxy_headers=False,
    ssl_certfile="/fixture/nginx.crt", ssl_keyfile="/fixture/nginx.key",
)
