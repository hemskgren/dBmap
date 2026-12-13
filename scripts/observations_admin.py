#!/usr/bin/env python3
"""Administer Observations data through the authenticated HTTPS API.

clear and prune delete Observation reports only. Event commands delete Events,
membership, and weather references. They do not delete reports, admission
statistics, Map Objects, or supplier identities.
"""

from __future__ import annotations

import argparse
import json
import math
import ssl
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from lib.hub_cli import (
    HubCliError,
    add_hub_connection_arguments,
    format_display_now,
    format_hub_http_error,
    load_project_env,
    print_help_without_arguments,
    require_installation_role,
    validate_hub_connection,
)

DEFAULT_OLDER_THAN_HOURS = 4.0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Administer Observations reports and Events through the HTTPS API.",
    )
    add_hub_connection_arguments(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    observations = commands.add_parser("observations")
    observation_commands = observations.add_subparsers(dest="action", required=True)
    clear = observation_commands.add_parser(
        "clear",
        help="Delete reports. Pass both selectors to clear one Observation.",
    )
    clear.add_argument("--node-id")
    clear.add_argument("--observation-id")
    prune = observation_commands.add_parser(
        "prune",
        help=f"Delete reports older than N hours (default {DEFAULT_OLDER_THAN_HOURS:g}).",
    )
    prune.add_argument("--older-than-hours", type=float, default=DEFAULT_OLDER_THAN_HOURS)
    events = commands.add_parser("events")
    event_commands = events.add_subparsers(dest="action", required=True)
    event_commands.add_parser("clear", help="Delete every Event and its weather references.")
    event_prune = event_commands.add_parser(
        "prune",
        help="Delete Events whose interval has ended before the cutoff. Open intervals stay.",
    )
    event_prune.add_argument("--older-than-hours", type=float, default=DEFAULT_OLDER_THAN_HOURS)
    delete = event_commands.add_parser("delete", help="Delete one Event.")
    delete.add_argument("--event-id", required=True)
    return parser


def _request(base_url: str, ca_file: str, token: str, method: str, path: str) -> dict[str, Any]:
    request = urllib.request.Request(
        f"{base_url}{path}",
        headers={"Authorization": f"Bearer {token}"},
        method=method,
    )
    context = ssl.create_default_context(cafile=ca_file)
    try:
        with urllib.request.urlopen(request, context=context, timeout=60) as response:
            payload = json.load(response)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(format_hub_http_error(exc.code, exc.read(1024), path=path)) from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"could not reach the Observations API: {exc.reason}") from exc
    if not isinstance(payload, dict):
        raise TypeError("Observations API returned an unexpected response")
    return payload


def observation_query(node_id: str | None, observation_id: str | None, older_than_hours: float | None) -> str:
    if (node_id is None) != (observation_id is None):
        raise ValueError("provide both --node-id and --observation-id, or neither")
    if older_than_hours is not None and (not math.isfinite(older_than_hours) or older_than_hours < 0):
        raise ValueError("--older-than-hours must be finite and at least zero")
    query: dict[str, str] = {}
    if node_id is not None and observation_id is not None:
        query["node_id"] = node_id
        query["observation_id"] = observation_id
    if older_than_hours is not None:
        query["older_than_hours"] = str(older_than_hours)
    return "/api/v1/observations" + (f"?{urllib.parse.urlencode(query)}" if query else "")


def main(argv: list[str] | None = None) -> int:
    try:
        load_project_env()
    except (HubCliError, ValueError) as exc:
        print(f"Hub configuration failed: {exc}", file=sys.stderr)
        return 1
    parser = build_parser()
    if print_help_without_arguments(parser):
        return 0
    args = parser.parse_args(argv)
    require_installation_role(parser, "local", feature="Observation administration")
    base_url, token = validate_hub_connection(args, parser)
    try:
        if args.command == "observations" and args.action == "clear":
            path = observation_query(args.node_id, args.observation_id, None)
            result = _request(base_url, args.ca, token, "DELETE", path)
            print(
                f"Cleared observations at {format_display_now()}: "
                f"deleted={result.get('deleted')} remaining={result.get('remaining')}"
            )
        elif args.command == "observations" and args.action == "prune":
            path = observation_query(None, None, args.older_than_hours)
            result = _request(base_url, args.ca, token, "DELETE", path)
            print(
                f"Pruned observations at {format_display_now()}: "
                f"older than {args.older_than_hours:g}h "
                f"deleted={result.get('deleted')} remaining={result.get('remaining')}"
            )
        elif args.command == "events" and args.action == "clear":
            result = _request(base_url, args.ca, token, "DELETE", "/api/v1/events")
            print(
                f"Cleared events at {format_display_now()}: "
                f"deleted={result.get('deleted')} remaining={result.get('remaining')}"
            )
        elif args.command == "events" and args.action == "prune":
            if not math.isfinite(args.older_than_hours) or args.older_than_hours < 0:
                raise ValueError("--older-than-hours must be finite and at least zero")
            query = urllib.parse.urlencode({"older_than_hours": args.older_than_hours})
            result = _request(base_url, args.ca, token, "DELETE", f"/api/v1/events?{query}")
            print(
                f"Pruned events at {format_display_now()}: "
                f"older than {args.older_than_hours:g}h "
                f"deleted={result.get('deleted')} remaining={result.get('remaining')}"
            )
        elif args.command == "events" and args.action == "delete":
            result = _request(
                base_url, args.ca, token, "DELETE",
                f"/api/v1/events/{urllib.parse.quote(args.event_id)}",
            )
            print(
                f"Deleted event {args.event_id} at {format_display_now()}: "
                f"deleted={result.get('deleted')} remaining={result.get('remaining')}"
            )
    except (OSError, RuntimeError, ValueError, json.JSONDecodeError) as exc:
        print(f"Observations administration failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
