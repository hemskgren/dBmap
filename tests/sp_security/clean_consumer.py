"""Smoke-test an installed SP Security distribution with a neutral inventory."""

from sensor_platform.security.contracts import Credential, Inventory, Principal


def main() -> None:
    principal = Principal(id="person-1", kind="human", label="Operator", status="active")
    credential = Credential(
        id="credential-1",
        principal_id=principal.id,
        purpose="administration",
        method="bearer",
        direction="inbound",
        status="active",
    )
    inventory = Inventory(lambda: [principal], lambda: [credential], tuple)
    assert next(iter(inventory.credentials())).principal_id == next(iter(inventory.principals())).id
    assert credential.created_at is None
    assert credential.tracking == "unavailable"


if __name__ == "__main__":
    main()
