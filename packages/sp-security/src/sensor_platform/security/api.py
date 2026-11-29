"""Shared read-only routes for an explicitly authorized host."""

from collections.abc import Callable
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from .audit import AuditEvent, AuditStore
from .contracts import Credential, Inventory, PolicyDescription, Principal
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
            "credential_count": sum(1 for _ in inventory.credentials()),
            "principal_count": sum(1 for _ in inventory.principals()),
        }

    @router.get("/principals")
    def principals(limit: Annotated[int, Query(ge=1, le=500)] = 200) -> list[Principal]:
        return sorted(inventory.principals(), key=lambda item: item.id)[:limit]

    @router.get("/credentials")
    def credentials(limit: Annotated[int, Query(ge=1, le=500)] = 200) -> list[Credential]:
        return sorted(inventory.credentials(), key=lambda item: item.id)[:limit]

    @router.get("/credentials/{credential_id}")
    def credential(credential_id: str):
        for record in inventory.credentials():
            if record.id == credential_id:
                return {**record.model_dump(), **collector.store.get(record.id)}
        raise HTTPException(404, "credential not found")

    @router.get("/policies")
    def policies() -> list[PolicyDescription]:
        return list(inventory.policies())

    @router.get("/audit")
    def audit_events(limit: Annotated[int, Query(ge=1, le=500)] = 200) -> list[AuditEvent]:
        return audit.recent(limit)

    return router
