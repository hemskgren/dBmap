"""Shared read-only routes for an explicitly authorized host."""

from collections.abc import Callable
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from .audit import AuditStore
from .contracts import Inventory
from .pagination import Snapshots
from .usage import UsageCollector


def security_router(
    inventory: Inventory, authorize: Callable, collector: UsageCollector, audit: AuditStore,
) -> APIRouter:
    def disable_cache(response: Response) -> None:
        response.headers["Cache-Control"] = "no-store"

    router = APIRouter(
        prefix="/api/v1/security",
        dependencies=[Depends(authorize), Depends(disable_cache)],
    )

    @router.get("/overview")
    def overview():
        collection_status = "tracking unavailable"
        if collector.last_flush:
            collection_status = "partial coverage" if collector.loss_observed else "collecting"
        if collector.storage_unavailable:
            collection_status = "storage unavailable"
        return {
            "collection_status": collection_status,
            "last_flush": collector.last_flush,
            "collection_started_at": collector.started_at,
            "dropped_since_start": collector.dropped,
            "credential_count": sum(1 for _ in inventory.credentials()),
            "principal_count": sum(1 for _ in inventory.principals()),
        }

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

    @router.get("/credentials/{credential_id}")
    def credential(credential_id: str):
        for record in inventory.credentials():
            if record.id == credential_id:
                usage = collector.store.get(record.id)
                latest = next(iter(usage["recent_source_ips"]), {})
                if usage["last_success"] is not None:
                    state = "recorded"
                elif record.tracking == "unavailable" or collector.storage_unavailable:
                    state = "unavailable"
                elif collector.last_flush is None or collector.loss_observed:
                    state = "partial"
                else:
                    state = "not_observed"
                return {
                    **record.model_dump(), **usage, "usage_state": state,
                    "last_observed_source_ip": latest.get("address"),
                    "last_observed_source_ip_at": latest.get("last_used"),
                }
        raise HTTPException(404, "credential not found")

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
        ("credentials", inventory.credentials),
        ("roles", inventory.roles),
        ("role-bindings", inventory.bindings),
        ("policies", inventory.policies),
        ("access-conditions", inventory.conditions),
        ("audit", audit.iter_recent),
    ):
        register_list(name, rows)

    return router
