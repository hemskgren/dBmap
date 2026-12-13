#!/usr/bin/env python3
"""Publish Local device state to the Regional Hub using authenticated HTTPS."""

import argparse
import json
import os
import re
import ssl
import time
from collections import Counter
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote, unquote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener
from uuid import uuid4

from hub_summary import HubApiError, api_get
from lib.hub_cli import (
    HubCliError,
    add_hub_connection_arguments,
    fetch_device_items,
    load_project_env,
    require_installation_role,
    validate_hub_connection,
)

INSTALLATION_FIELDS = (
    "latitude", "longitude", "floor", "height_m", "height_accuracy_m",
    "mount_type", "environment", "orientation_deg",
)
AVAILABILITY_WINDOWS = ("24h", "7d", "30d")


class NoRedirect(HTTPRedirectHandler):
    """Keep Hub credentials on the configured HTTPS origin."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class RegionalClient:
    def __init__(self, url, ca, credential, *, local=False):
        self.url = url
        self.local = local
        self.headers = {"Authorization": f"Bearer {credential}"}
        self._outbound_report = None
        if not local and (path := os.getenv("SP_SECURITY_OUTBOUND_SOCKET")):
            try:
                from sensor_platform.security.outbound import submit_outbound
            except ImportError:
                pass
            else:
                self._outbound_report = lambda: submit_outbound(path, credential)
        self.opener = build_opener(
            HTTPSHandler(context=ssl.create_default_context(cafile=ca)),
            NoRedirect(),
        )

    def request(self, path, body=None):
        headers = self.headers.copy()
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = Request(self.url + path, data=body, headers=headers)
        attempts = 3 if body is not None else 1
        for attempt in range(attempts):
            try:
                with self.opener.open(request, timeout=30) as response:
                    result = json.load(response)
                report = getattr(self, "_outbound_report", None)
                if report is not None:
                    report()
                return result
            except HTTPError as exc:
                status = exc.code
                if status in (502, 503, 504) and attempt + 1 < attempts:
                    time.sleep(attempt + 1)
                    continue
                if getattr(self, "local", False):
                    try:
                        detail = json.load(exc).get("detail")
                    except (OSError, ValueError, AttributeError):
                        detail = ""
                    if isinstance(detail, str) and re.fullmatch(
                        r"Identity conflict for (user|group) [0-9a-f-]{36}", detail
                    ):
                        raise HubApiError(f"Local owner import HTTP {status}: {detail}") from None
                    raise HubApiError(
                        f"Local owner import HTTP {status}: check Local administrator access and Regional identity configuration"
                    ) from None
                advice = {
                    401: "check the enrolled Hub ID and REGIONAL_HUB_TOKEN",
                    404: "check the Regional URL and deploy the revision-read endpoint",
                    409: "another publisher changed the revision; rerun to read current state",
                    422: "the batch contains values outside the Regional sync schema",
                }.get(status, "check the Regional gateway and Hub logs")
                raise HubApiError(f"Regional sync HTTP {status}: {advice}") from None
            except (OSError, HTTPException, ValueError) as exc:
                reason = getattr(exc, "reason", exc)
                if isinstance(reason, ssl.SSLCertVerificationError):
                    raise HubApiError(
                        "Regional TLS verification failed; check the URL, certificate, and CA file"
                    ) from None
                if attempt + 1 < attempts:
                    time.sleep(attempt + 1)
                    continue
                raise HubApiError(
                    "Regional response unavailable or invalid; rerun to reconcile acknowledged state"
                ) from None
        raise AssertionError("request retry loop exhausted")


def read_sync_collection(client, path, id_field, *, parameters=None, regional_hub_id=None, ownership_scope=None):
    existing = {}
    query = {"page_size": 500, "order": "oldest", "page": 1, **(parameters or {})}
    expected_total = None
    while True:
        envelope = client.request(f"{path}?{urlencode(query)}")
        if regional_hub_id is not None and envelope.get("regional_hub_id") != regional_hub_id:
            raise HubApiError("Configured endpoint does not match the Local Hub's Regional identity")
        if ownership_scope is not None:
            version = envelope.get("ownership_snapshot")
            if not version or envelope.get("hub_id") != ownership_scope["hub_id"]:
                raise HubApiError("Regional ownership inventory is missing its Hub or consistency marker")
            if ownership_scope.setdefault("snapshot", version) != version:
                raise HubApiError("Regional ownership inventory changed during the read; rerun")
        pagination = envelope["pagination"]
        total = pagination["total_count"]
        if expected_total is not None and total != expected_total:
            raise HubApiError("Regional sync inventory total changed during paging; rerun")
        expected_total = total
        if pagination.get("page", query["page"]) != query["page"]:
            raise HubApiError("Regional sync inventory returned the wrong page")
        if "snapshot_id" in query and pagination.get("snapshot_id") != query["snapshot_id"]:
            raise HubApiError("Regional sync inventory snapshot changed during paging; rerun")
        for item in envelope["items"]:
            key = item[id_field]
            if key in existing:
                raise HubApiError("Regional sync inventory contains duplicate identities")
            existing[key] = item
        if query["page"] >= pagination["total_pages"]:
            if len(existing) != pagination["total_count"]:
                raise HubApiError("Regional sync inventory changed during paging; rerun")
            return existing
        if pagination["snapshot_id"] is None:
            raise HubApiError("Regional sync inventory omitted its pagination snapshot")
        query.setdefault("snapshot_id", pagination["snapshot_id"])
        query["page"] += 1


def read_source_state(client, path, regional_hub_id=None):
    return read_sync_collection(
        client, path, "local_device_id", regional_hub_id=regional_hub_id,
    )


def sync_owners(client, local, hub_path, regional_hub_id, dry_run, *, clean=False):
    if not regional_hub_id:
        raise HubApiError("Local Hub has no configured Regional Hub identity")
    hub_id = unquote(hub_path.rsplit("/", 1)[-1])
    scope = {"hub_id": hub_id}
    owners = []
    for owner_type in ("user", "group"):
        identities = read_sync_collection(
            client, f"{hub_path}/owners", "identity_id",
            parameters={"owner_type": owner_type, "include_history": "true"},
            regional_hub_id=regional_hub_id, ownership_scope=scope,
        )
        owners.extend(identities.values())
    assignments = read_sync_collection(
        client, f"{hub_path}/ownership", "local_device_id",
        regional_hub_id=regional_hub_id, ownership_scope=scope,
    )
    available_owners = {(owner["identity_type"], owner["identity_id"]) for owner in owners}
    required_owners = {
        (row["owner_type"], row["owner_id"])
        for device in assignments.values() for row in device["assignments"]
    }
    if required_owners - available_owners:
        raise HubApiError("Regional ownership inventory did not include every referenced identity")
    payload = {
        "regional_hub_id": regional_hub_id, "dry_run": dry_run, "items": owners,
    }
    if clean:
        payload["clean"] = True
    result = local.request("/api/v1/identity-sync/owners", json.dumps(payload).encode())
    if clean:
        for item in result["retained"]:
            print(f"Retained {item['identity_type']} {item['identity_id']}: {', '.join(item['reasons'])}")
        for item in result["removals"]:
            print(f"{'Would remove' if dry_run else 'Removed'} {item['identity_type']} {item['identity_id']}")
        print(f"{len(result['removals'])} {'eligible for removal' if dry_run else 'removed'}, {len(result['retained'])} retained")
        return 0
    print(
        f"{'Dry run: ' if dry_run else ''}{len(owners)} owner identities, "
        f"{result['created']} new, {result['updated']} changed, {result['unchanged']} unchanged"
    )
    assignment_payload = {
        "hub_id": hub_id, "regional_hub_id": regional_hub_id, "dry_run": dry_run,
        "items": list(assignments.values()),
    }
    if dry_run:
        assignment_payload["planned_identities"] = owners
    try:
        applied = local.request("/api/v1/identity-sync/assignments", json.dumps(assignment_payload).encode())
    except HubApiError as exc:
        raise HubApiError(f"Identity phase finished; assignment phase could not be confirmed. Rerun safely. {exc}") from None
    if len(applied["items"]) != len(assignments) or {
        item["local_device_id"] for item in applied["items"]
    } != set(assignments):
        raise HubApiError("Local did not account for every device assignment; rerun safely")
    for item in applied["items"]:
        if item["result"] == "conflict":
            print(f"{item['local_device_id']}: {item['reason']}")
    conflicts = f", {applied['conflicts']} conflicts" if applied["conflicts"] else ""
    print(
        f"{'Dry run: ' if dry_run else ''}{len(assignments)} device assignments, "
        f"{applied['changed']} changed, {applied['unchanged']} unchanged{conflicts}"
    )
    return 1 if applied["conflicts"] else 0


def project_device(node):
    local_id = node["device_id"]
    if not isinstance(local_id, str) or not 1 <= len(local_id) <= 64:
        raise HubApiError("Local API returned a device ID outside the Regional sync contract")
    if node["node_type"] not in ("ear", "output"):
        raise HubApiError(f"{local_id}: device family is unsupported by the Regional sync contract")
    seen = node.get("last_seen_at")
    if seen:
        seen = datetime.fromisoformat(seen).astimezone(UTC).isoformat()
    monitoring = node.get("monitoring") or {}
    health = (monitoring.get("health") or {}).get("state")
    observed = monitoring.get("availability") or {}
    availability = observed.get("current_state")
    if availability not in ("available", "degraded", "unavailable"):
        availability = "unobserved"
    windows = observed.get("windows") or {}
    summaries = {}
    for name in AVAILABILITY_WINDOWS:
        if name not in windows:
            continue
        summary = {
            field: windows[name][field] for field in ("percent", "state_summary", "score_ready")
        }
        excluded = windows[name].get("excluded_seconds")
        if isinstance(excluded, int) and not isinstance(excluded, bool):
            summary["excluded_seconds"] = excluded
        reason = windows[name].get("reason")
        if isinstance(reason, str) and reason:
            summary["reason"] = reason
        explanation = windows[name].get("explanation")
        if isinstance(explanation, str) and explanation:
            summary["explanation"] = explanation
        summaries[name] = summary
    installation = node.get("installation")
    return {
        "local_device_id": local_id,
        "management_source": node.get("management_source", "local"),
        "regional_hub_id": node.get("regional_hub_id"),
        "display_name": node.get("display_name") or local_id,
        "node_type": node["node_type"],
        "local_status": node["status"] if seen else "unknown",
        "health": health or "unknown",
        "availability": availability,
        "availability_windows": summaries or None,
        "lifecycle_state": node["lifecycle_state"],
        "provisioning_state": node["provisioning_state"],
        "firmware_version": (node.get("reported") or {}).get("firmware_version") or None,
        "last_seen_at": seen,
        "installation": {
            field: installation[field]
            for field in INSTALLATION_FIELDS if installation.get(field) is not None
        } if installation is not None else None,
    }


def plan_devices(projections, baseline):
    now = datetime.now(UTC).isoformat()
    updates, confirmations = [], []
    for projection in projections:
        key = projection["local_device_id"]
        previous = baseline.get(key)
        if previous and all(previous[field] == value for field, value in projection.items()):
            confirmations.append({
                "local_device_id": key,
                "source_revision": previous["source_revision"],
                "confirmed_at": now,
            })
        else:
            updates.append({
                **projection,
                "source_revision": previous["source_revision"] + 1 if previous else 1,
                "source_updated_at": now,
            })
    return updates, confirmations


def publish_batches(client, path, updates, confirmations):
    batch_count = max(1, (max(len(updates), len(confirmations)) + 499) // 500)
    counts = Counter()
    for batch in range(batch_count):
        begin = batch * 500
        devices = updates[begin:begin + 500]
        unchanged = confirmations[begin:begin + 500]
        ids = {item["local_device_id"] for item in devices + unchanged}
        batch_id = str(uuid4())
        body = {
            "protocol_version": 1,
            "batch_id": batch_id,
            "devices": devices,
            "confirmations": unchanged,
        }
        try:
            response = client.request(path, json.dumps(body).encode())
            if response["batch_id"] != batch_id:
                raise HubApiError("Regional returned a different batch ID")
            results = response["results"]
            if results == [{"batch_id": batch_id, "result": "duplicate"}]:
                counts["replayed_batches"] += 1
                current = read_source_state(client, path)
                for item in devices + unchanged:
                    key = item["local_device_id"]
                    observed = current.get(key, {})
                    if any(
                        observed.get(field) != value for field, value in item.items()
                        if field not in ("source_updated_at", "confirmed_at")
                    ):
                        raise HubApiError(f"Replayed batch could not verify the revision of {key}")
                results = [
                    {"local_device_id": item["local_device_id"], "result": outcome}
                    for entries, outcome in ((devices, "updated"), (unchanged, "confirmed"))
                    for item in entries
                ]
            if len(results) != len(ids) or {item["local_device_id"] for item in results} != ids:
                raise HubApiError("Regional response did not account for every device in the batch")
            counts.update(item["result"] for item in results)
        except HubApiError as exc:
            raise HubApiError(
                f"Batch {batch + 1}/{batch_count} ({batch_id}): {exc}. "
                f"{batch} prior batches returned successfully; rerun to reconcile."
            ) from None
    return counts


def main():
    load_project_env()
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    for command, help_text in (
        ("devices", "Publish Regional-managed Local devices."),
        ("owner", "Import Regional owner identities assigned to this Local Hub."),
    ):
        subparser = commands.add_parser(command, help=help_text, description=help_text)
        add_hub_connection_arguments(subparser)
        subparser.add_argument("--regional-url", default=os.getenv("REGIONAL_HUB_URL"))
        subparser.add_argument("--regional-ca", default=os.getenv(
            "DBMAP_REGIONAL_CA_FILE", "deployments/regional/shared/trust/ca.crt",
        ))
        if command == "owner":
            subparser.add_argument("--clean", action="store_true", help="Remove unreferenced Regional identities.")
        subparser.add_argument("--dry-run", action="store_true", help="Preview without changing either Hub.")
    args = parser.parse_args()
    if not args.command:
        parser.print_help()
        return 0
    if not args.regional_url:
        parser.error("set REGIONAL_HUB_URL or pass --regional-url")
    regional_url = urlsplit(args.regional_url)
    if (regional_url.scheme != "https" or not regional_url.hostname or regional_url.username
            or regional_url.password or regional_url.query or regional_url.fragment):
        parser.error("--regional-url must be an HTTPS base URL without credentials, a query, or a fragment")
    credential = os.getenv("REGIONAL_HUB_TOKEN")
    if not credential:
        parser.error("set REGIONAL_HUB_TOKEN to this Local Hub's existing credential")
    if not Path(args.regional_ca).is_file():
        parser.error("--regional-ca must point to the Regional CA certificate")
    require_installation_role(parser, "local", feature="Local Hub synchronization")
    local_url, local_token = validate_hub_connection(args, parser)
    try:
        status = api_get(local_url, args.ca, local_token, "/api/v1/hub/status")
        hub_id = status["hub_id"]
        regional_hub_id = status.get("regional_hub_id")
        hub_path = f"/api/v1/local-hubs/{quote(hub_id, safe='')}"
        client = RegionalClient(args.regional_url.rstrip("/"), args.regional_ca, credential)
        if args.command == "owner":
            return sync_owners(
                client, RegionalClient(local_url, args.ca, local_token, local=True),
                hub_path, regional_hub_id, args.dry_run, clean=args.clean,
            )
        path = f"{hub_path}/sync"
        baseline = read_source_state(client, path, regional_hub_id)
        # Read details after the revision baseline to preserve revision ordering.
        nodes = fetch_device_items(lambda path: api_get(local_url, args.ca, local_token, path))
        ids = [item["device_id"] for item in nodes if item.get("management_source") == "regional"]
        if len(set(ids)) != len(ids):
            raise HubApiError("Local API returned duplicate device identities")
        projections = []
        for node_id in ids:
            detail = api_get(local_url, args.ca, local_token, f"/api/v1/devices/{quote(node_id, safe='')}")
            if detail["device_id"] != node_id:
                raise HubApiError("Local API returned a different device than requested")
            if detail.get("management_source") != "regional":
                continue
            if not regional_hub_id or detail.get("regional_hub_id") != regional_hub_id:
                raise HubApiError(f"{node_id}: management source belongs to a different Regional Hub")
            projections.append(project_device(detail))
        updates, confirmations = plan_devices(projections, baseline)
        new = sum(item["source_revision"] == 1 for item in updates)
        print(
            f"{hub_id}: {len(projections)} Regional-managed devices of {len(nodes)} Local devices, {new} new, "
            f"{len(updates) - new} changed, {len(confirmations)} unchanged",
            flush=True,
        )
        if args.dry_run:
            print("Dry run: no data published.")
            return 0
        if not projections:
            print("No Regional-managed devices to publish.")
            return 0
        counts = publish_batches(client, path, updates, confirmations)
        print("Regional results: " + (", ".join(
            f"{key}={value}" for key, value in sorted(counts.items())
        ) or "no devices"))
        if set(counts) - {"updated", "confirmed", "replayed_batches"}:
            raise HubApiError("Regional declined competing revisions; rerun to reconcile")
        return 0
    except (HubCliError, HubApiError) as exc:
        parser.exit(1, f"Sync failed: {exc}\n")
    except (KeyError, TypeError, ValueError, OSError):
        parser.exit(1, "Sync failed: invalid API response or TLS configuration. Check both Hub APIs and CA files.\n")


if __name__ == "__main__":
    raise SystemExit(main())
