"""Exercise credentials from a distinct temporary Docker network address."""

import json
import os
import ssl
import time
from urllib.error import URLError
from urllib.request import Request, urlopen

profile = os.environ["PROFILE"]
origin = "https://ingress:" + ("8443" if profile == "local" else "443")
context = ssl.create_default_context(cafile="/fixture/ca.crt")


def call(path, token="", body=None):
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    data = json.dumps(body).encode() if body is not None else None
    with urlopen(Request(origin + path, headers=headers, data=data), context=context, timeout=5) as response:
        return json.load(response)


for attempt in range(30):
    try:
        if profile == "local":
            call("/api/v1/session", "fixture-administrator")
            call("/api/v1/session", "fixture-viewer")
        else:
            session = call("/api/v1/auth/login", body={
                "username": "fixture-admin", "password": "fixture-admin-password",
            })
            call("/api/v1/session", session["access_token"])
        break
    except URLError:
        if attempt == 29:
            raise
        time.sleep(0.3)

# Keep addresses allocated until the other clients have sent their requests.
time.sleep(3)
