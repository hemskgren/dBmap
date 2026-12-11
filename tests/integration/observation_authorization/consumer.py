"""Observation process on the fixture broker. Readbacks use the public API."""

import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient


def main(port: int, ca: str) -> None:
    with TemporaryDirectory(prefix="o3-fixture-db-") as directory:
        root = Path(directory)
        config = root / "security.json"
        config.write_text(json.dumps({
            "schema_version": 1, "domain": "fixture",
            "participants": [{"service": "observations", "base_path": "/api/v1/security/observations"}],
            "credentials": [], "bootstrap_principals": [],
        }))
        os.environ.update({
            "SP_SECURITY_CONFIG": str(config), "SP_SECURITY_SERVICE_ID": "observations",
            "SP_SECURITY_DOMAIN": "fixture",
            "DBMAP_DATABASE_URL": f"sqlite:///{root / 'observations.db'}",
            "DBMAP_VIEWER_TOKEN": "fixture-viewer", "DBMAP_MQTT_ENABLED": "true",
            "DBMAP_MQTT_HOST": "localhost", "DBMAP_MQTT_PORT": str(port),
            "DBMAP_MQTT_CA_FILE": ca, "DBMAP_MQTT_PASSWORD": "fixture-device-password",
        })
        from app import policy
        from app.main import create_app

        # Isolate ingestion from the external policy service. Test the real HTTP
        # transport and broker; only the read-only policy decision is a fixture.
        policy.evaluate = lambda payload: payload["action"] == "observations.read"
        with TestClient(create_app()) as client:
            print("ready", flush=True)
            for request in sys.stdin:
                if request.strip() == "stop":
                    return
                response = client.get(
                    "/api/v1/observations", headers={"Authorization": "Bearer fixture-viewer"},
                )
                print(json.dumps(response.json()), flush=True)


if __name__ == "__main__":
    main(int(sys.argv[1]), sys.argv[2])
