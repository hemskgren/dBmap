"""Create and verify synthetic records in an isolated prior-image database."""

import hashlib
import os
import sys

from app import models
from app.db import SessionLocal, init_db

profile = os.environ["PROFILE"]
init_db()
with SessionLocal() as db:
    if profile == "local":
        from app.service import node_for_device_api_token

        reference = hashlib.sha256(b"fixture-device-token").hexdigest()
        if sys.argv[1] == "seed":
            regional = os.getenv("SP_SECURITY_TEST_PEERS") == "1"
            db.add(models.Node(
                node_id="EAR-TEST", node_type="ear", provisioning_state="provisioned",
                management_source="regional" if regional else "local",
                regional_hub_id="regional" if regional else None,
            ))
            db.add(models.NodeCredential(
                node_id="EAR-TEST", mqtt_username="fixture-ear", device_api_token_hash=reference,
            ))
            db.add(models.DesiredState(node_id="EAR-TEST", config_version="fixture-config"))
            db.commit()
        assert db.get(models.Node, "EAR-TEST").provisioning_state == "provisioned"
        assert db.get(models.NodeCredential, "EAR-TEST").device_api_token_hash == reference
        assert node_for_device_api_token(db, "fixture-device-token").node_id == "EAR-TEST"
        assert db.get(models.DesiredState, "EAR-TEST").config_version == "fixture-config"
    else:
        from app.security import authenticate_password, bootstrap_accounts

        reference = hashlib.sha256(b"fixture-peer-token").hexdigest()
        if sys.argv[1] == "seed":
            bootstrap_accounts(db)
            db.add(models.LocalHub(
                hub_id="fixture-peer", name="Fixture peer", https_url="https://fixture-peer.test",
                mqtt_host="fixture-peer.test", mqtt_port=8883, api_token_hash=reference,
            ))
            db.commit()
            db.add(models.Device(
                device_id="f0bbbde6-8a14-457e-a3f9-fa02cde55301", hub_id="fixture-peer",
                node_type="ear", display_name="Fixture device", source_revision=4,
            ))
            db.commit()
        assert authenticate_password(db, "fixture-admin", "fixture-admin-password")
        assert db.get(models.LocalHub, "fixture-peer").api_token_hash == reference
        assert db.get(models.Device, "f0bbbde6-8a14-457e-a3f9-fa02cde55301").source_revision == 4
