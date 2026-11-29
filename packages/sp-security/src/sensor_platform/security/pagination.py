"""Short-lived, bounded snapshots of administrator-visible inventory."""

from collections import OrderedDict
from collections.abc import Callable, Iterable
from threading import Lock
from time import monotonic
from uuid import uuid4

from fastapi import HTTPException

MAX_SNAPSHOT_ROWS = 50_000


class Snapshots:
    def __init__(self):
        self.entries: OrderedDict[str, tuple[tuple, float, list]] = OrderedDict()
        self.lock = Lock()

    def page(
        self, collection: str, rows: Callable[[], Iterable], page: int, page_size: int,
        order: str, snapshot_id: str | None,
    ) -> dict:
        scope = (collection, page_size, order)
        now = monotonic()
        if snapshot_id:
            with self.lock:
                entry = self.entries.get(snapshot_id)
            if entry is None or entry[0] != scope or entry[1] < now:
                raise HTTPException(409, "Security snapshot expired or mismatched; restart at page 1")
            records = entry[2]
        else:
            if page != 1:
                raise HTTPException(422, "snapshot_id is required after page 1")
            records = []
            for record in rows():
                if len(records) == MAX_SNAPSHOT_ROWS:
                    raise HTTPException(503, "Security inventory exceeds snapshot capacity")
                records.append(record)
            if order == "oldest":
                records.reverse()
            snapshot_id = str(uuid4()) if records else None
            if snapshot_id:
                with self.lock:
                    while len(self.entries) >= 4:
                        self.entries.popitem(last=False)
                    self.entries[snapshot_id] = (scope, now + 120, records)
        total = len(records)
        offset = (page - 1) * page_size
        return {
            "items": records[offset:offset + page_size],
            "pagination": {
                "page": page, "page_size": page_size, "order": order,
                "snapshot_id": snapshot_id, "total_count": total,
                "total_pages": (total + page_size - 1) // page_size,
            },
        }
