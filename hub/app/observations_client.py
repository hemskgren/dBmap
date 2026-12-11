"""Read admission counters and retained-report summaries from Local Observations."""

import json
import logging
import ssl
from functools import lru_cache
from urllib.error import URLError
from urllib.parse import quote
from urllib.request import (
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)

from app.config import settings

log = logging.getLogger(__name__)


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@lru_cache(maxsize=2)
def _client(ca_file: str):
    return build_opener(
        ProxyHandler({}), _NoRedirect(),
        HTTPSHandler(context=ssl.create_default_context(cafile=ca_file)),
    )


def _get(suffix: str) -> dict:
    token = settings.viewer_token
    if not token:
        return {}
    request = Request(
        f"https://observations:8443/api/v1/observations/components/reports/{suffix}",
        headers={"Authorization": f"Bearer {token}"},
    )
    try:
        with _client(settings.observations_ca_file).open(request, timeout=2) as response:
            payload = json.load(response)
            return payload if isinstance(payload, dict) else {}
    except (URLError, OSError, ValueError):
        log.warning("Observation service report statistics unavailable")
        return {}


def summary() -> dict:
    return _get("summary")


def combine_admissions(device_stats: dict, node_id: str) -> dict:
    admission = _get(f"{quote(node_id, safe='')}/admission")
    remote = {window["resolution_seconds"]: window["buckets"] for window in admission.get("aggregations", [])}
    for window in device_stats["aggregations"]:
        buckets = {}
        for row in window["buckets"]:
            if row["device_reported"] is not None:
                buckets[row["start"]] = {**row, "hub_measured": None}
        for row in remote.get(window["resolution_seconds"], []):
            bucket = buckets.setdefault(row["start"], {"start": row["start"], "device_reported": None})
            bucket["hub_measured"] = row["counts"]
        window["buckets"] = [buckets[stamp] for stamp in sorted(buckets)]
    device_stats["hub_measured"] = admission.get("totals")
    started = [value for value in (device_stats["started_at"], admission.get("started_at")) if value]
    updated = [value for value in (device_stats["updated_at"], admission.get("updated_at")) if value]
    device_stats["started_at"] = min(started) if started else None
    device_stats["updated_at"] = max(updated) if updated else None
    return device_stats
