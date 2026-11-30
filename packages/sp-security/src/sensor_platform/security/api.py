"""Shared read-only routes for an explicitly authorized host."""

from collections.abc import Callable, Iterable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from .audit import AuditStore
from .contracts import Inventory
from .pagination import Snapshots
from .usage import UsageCollector, source_summary


def security_router(
    inventory: Inventory, authorize: Callable, collector: UsageCollector, audit: AuditStore,
    identity: Callable[[], dict] | None = None, telemetry: Callable[[], Iterable] | None = None,
    prefix: str = "/api/v1/security",
) -> APIRouter:
    def disable_cache(response: Response) -> None:
        response.headers["Cache-Control"] = "no-store"

    router = APIRouter(
        prefix=prefix,
        dependencies=[Depends(authorize), Depends(disable_cache)],
    )

    def described_identity() -> dict:
        if identity is None:
            return {
                "contract_version": 1, "configuration_status": "legacy",
                "domain": None, "service_id": None, "participants": [],
                "correlation": "unverified",
            }
        return identity()

    @router.get("/overview")
    def overview():
        return {
            **described_identity(),
            **collector.coverage(),
            "credential_count": sum(1 for _ in inventory.credentials()),
            "principal_count": sum(1 for _ in inventory.principals()),
        }

    @router.get("/policy-revision")
    def policy_revision():
        return inventory.policy_revision()

    @router.get("/principals/{principal_id}")
    def principal(principal_id: str):
        for record in inventory.principals():
            if record.id == principal_id:
                return {
                    **record.model_dump(),
                    "role_bindings": [
                        row for row in inventory.bindings() if row["principal_id"] == principal_id
                    ],
                }
        raise HTTPException(404, "principal not found")

    def usage_for(record):
        if record.generation is not None and record.epoch is not None:
            return collector.store.get_generation(record.id, record.generation, record.epoch)
        return collector.store.get(record.id)

    @router.get("/credentials/{credential_id}")
    def credential(credential_id: str):
        for record in inventory.credentials():
            if record.id == credential_id:
                usage = usage_for(record)
                coverage = collector.coverage()
                collection_status = coverage["collection_status"]
                if record.status == "absent":
                    state = "absent"
                elif record.status == "disabled":
                    state = "disabled"
                elif usage["last_success"] is not None:
                    state = "recorded"
                elif record.tracking == "unavailable" or collection_status in {
                    "collector relay unavailable", "storage unavailable",
                }:
                    state = "unavailable"
                elif collection_status != "collecting":
                    state = "partial"
                else:
                    state = "not_observed"
                return {
                    **record.model_dump(), **usage, "usage_state": state,
                    **source_summary(usage),
                }
        raise HTTPException(404, "credential not found")

    def credential_rows():
        for record in inventory.credentials():
            usage = usage_for(record)
            yield {**record.model_dump(), **source_summary(usage)}

    snapshots = Snapshots()

    def register_list(name, rows):
        @router.get(f"/{name}", name=f"security_{name}")
        def list_page(
            page: Annotated[int, Query(ge=1)] = 1,
            page_size: Annotated[int, Query(ge=1, le=500)] = 50,
            order: Literal["newest", "oldest"] = "newest",
            snapshot_id: Annotated[str | None, Query(max_length=36)] = None,
        ) -> dict:
            return snapshots.page(name, rows, page, page_size, order, snapshot_id)

    for name, rows in (
        ("principals", inventory.principals),
        ("credentials", credential_rows),
        ("roles", inventory.roles),
        ("role-bindings", inventory.bindings),
        ("policies", inventory.policies),
        ("access-conditions", inventory.conditions),
        ("audit", audit.iter_recent),
        ("telemetry", telemetry or (lambda: ())),
    ):
        register_list(name, rows)

    return router
