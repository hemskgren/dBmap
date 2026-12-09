"""Shared read-only routes for an explicitly authorized host."""

from collections.abc import Callable, Iterable
from time import monotonic
from typing import Annotated, Any, Literal
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Response

from .audit import AuditStore
from .contracts import Inventory
from .pagination import Snapshots
from .revision import build_fields
from .usage import UsageCollector, source_summary


def security_router(
    inventory: Inventory, authorize: Callable, collector: UsageCollector, audit: AuditStore,
    identity: Callable[[], dict] | None = None, telemetry: Callable[[], Iterable] | None = None,
    prefix: str = "/api/v1/security", broker: Any | None = None,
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
                **build_fields(),
            }
        return identity()

    @router.get("/overview")
    def overview():
        broker_fields = broker.overview() if broker is not None else {}
        return {
            **described_identity(),
            **collector.coverage(),
            **broker_fields,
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
                broker_fields = {}
                broker_tracking = None
                if broker is not None and broker.covers(record.id):
                    broker_fields = broker.detail(record.id)
                    broker_tracking = broker.broker_tracking()
                if record.status == "absent":
                    state = "absent"
                elif record.status == "disabled":
                    state = "disabled"
                elif usage["last_success"] is not None:
                    state = "recorded"
                elif broker_tracking == "partial":
                    state = "partial"
                elif broker_tracking == "unavailable" or (
                    broker_tracking is None and record.tracking == "unavailable"
                ) or collection_status in {
                    "collector relay unavailable", "storage unavailable",
                }:
                    state = "unavailable"
                elif collection_status != "collecting":
                    state = "partial"
                else:
                    state = "not_observed"
                return {
                    **record.model_dump(), **usage, "usage_state": state,
                    **source_summary(usage), **broker_fields,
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
        ("telemetry", telemetry or (lambda: ())),
    ):
        register_list(name, rows)

    @router.get("/audit", name="security_audit")
    def audit_page(
        page: Annotated[int, Query(ge=1)] = 1,
        page_size: Annotated[int, Query(ge=1, le=500)] = 50,
        order: Literal["newest", "oldest"] = "newest",
        snapshot_id: Annotated[str | None, Query(max_length=36)] = None,
        kind: Annotated[str | None, Query(max_length=32)] = None,
        outcome: Annotated[str | None, Query(max_length=32)] = None,
        protocol: Annotated[str | None, Query(max_length=16)] = None,
        operation: Annotated[str | None, Query(max_length=64)] = None,
        reason: Annotated[str | None, Query(max_length=64)] = None,
        source_state: Annotated[str | None, Query(max_length=32)] = None,
        context: Annotated[str | None, Query(max_length=16)] = None,
        service_id: Annotated[str | None, Query(max_length=128)] = None,
    ) -> dict:
        filters = {
            "kind": kind, "outcome": outcome, "protocol": protocol,
            "operation": operation, "reason": reason, "source_state": source_state,
            "context": context, "service_id": service_id,
        }
        scope = ("audit", page_size, order, tuple(sorted(filters.items())))
        now = monotonic()
        if snapshot_id:
            with snapshots.lock:
                entry = snapshots.entries.get(snapshot_id)
            if entry is None or entry[0] != scope or entry[1] < now:
                raise HTTPException(409, "Security snapshot expired or mismatched; restart at page 1")
            identifiers = entry[2]
        else:
            if page != 1:
                raise HTTPException(422, "snapshot_id is required after page 1")
            try:
                identifiers = audit.matching_ids(filters, order)
            except ValueError as exc:
                raise HTTPException(422, "unsupported audit filter") from exc
            snapshot_id = str(uuid4()) if identifiers else None
            if snapshot_id:
                with snapshots.lock:
                    while len(snapshots.entries) >= 4:
                        snapshots.entries.popitem(last=False)
                    snapshots.entries[snapshot_id] = (scope, now + 120, identifiers)
        total = len(identifiers)
        offset = (page - 1) * page_size
        return {
            "items": audit.fetch(identifiers[offset:offset + page_size]),
            "pagination": {
                "page": page, "page_size": page_size, "order": order,
                "snapshot_id": snapshot_id, "total_count": total,
                "total_pages": (total + page_size - 1) // page_size if page_size else 0,
            },
        }

    return router
