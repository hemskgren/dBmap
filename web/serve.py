"""Serve the static dBmap UI over HTTPS inside the Compose network."""

import ipaddress
import json
import os
import re
import ssl
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

DEFAULT_DISPLAY_TIMEZONE = "Europe/Stockholm"
_SAFE_TZ = re.compile(r"^[A-Za-z0-9_/+-]+$")
# Chromium often refuses to show tab icons when Cache-Control is no-store.
_ICON_CACHEABLE = re.compile(
    r"^/(?:favicon\.ico|favicon-\d+x\d+\.png|site\.webmanifest)$"
)


def _is_client_disconnect(exc: BaseException | None) -> bool:
    """A peer that closes mid-response is not a server failure."""
    if isinstance(exc, ConnectionError):
        return True
    if isinstance(exc, (ssl.SSLEOFError, ssl.SSLZeroReturnError)):
        return True
    if isinstance(exc, ssl.SSLError):
        reason = getattr(exc, "reason", "")
        text = reason if isinstance(reason, str) else str(exc)
        lowered = text.lower()
        return "reset" in lowered or "broken pipe" in lowered or "eof" in lowered
    return False


def _logged_client_ip(headers, fallback: str) -> str:
    """Use the client address nginx recorded when it is a single IP."""
    forwarded = ""
    if headers is not None:
        raw = headers.get("X-Forwarded-For") or headers.get("X-Real-IP") or ""
        forwarded = raw.split(",", 1)[0].strip()
    if forwarded:
        try:
            return str(ipaddress.ip_address(forwarded))
        except ValueError:
            return fallback
    return fallback


def map_capability_enabled(raw: str | None = None) -> bool:
    """True only for the exact value ``true``. Unset and anything else are off."""
    value = os.environ.get("SP_MAP_ENABLED", "") if raw is None else raw
    return isinstance(value, str) and value.strip() == "true"


def resolve_display_timezone_env() -> str:
    raw = os.environ.get("DBMAP_DISPLAY_TIMEZONE", DEFAULT_DISPLAY_TIMEZONE)
    if not isinstance(raw, str) or not raw.strip():
        return DEFAULT_DISPLAY_TIMEZONE
    candidate = raw.strip()
    if not _SAFE_TZ.fullmatch(candidate):
        return DEFAULT_DISPLAY_TIMEZONE
    return candidate


def build_display_config_js(timezone_name: str | None = None) -> bytes:
    tz = timezone_name if timezone_name is not None else resolve_display_timezone_env()
    if not _SAFE_TZ.fullmatch(tz):
        tz = DEFAULT_DISPLAY_TIMEZONE
    enabled = "true" if map_capability_enabled() else "false"
    return (
        "window.DBMAP_DISPLAY_TIMEZONE = "
        + json.dumps(tz)
        + ";\n"
        + f"window.SP_MAP_ENABLED = {enabled};\n"
        + f"window.DBMAP_MAP_TILE_PROVIDER = {json.dumps(os.getenv('DBMAP_MAP_TILE_PROVIDER', ''))};\n"
        + "window.DBMAP_MAP_CAPABILITIES = {observations: true, mapObjects: true};\n"
    ).encode("utf-8")


class StaticHandler(SimpleHTTPRequestHandler):
    def address_string(self) -> str:
        return _logged_client_ip(getattr(self, "headers", None), self.client_address[0])

    def end_headers(self) -> None:
        path = self.path.split("?", 1)[0]
        if _ICON_CACHEABLE.fullmatch(path):
            # Tab favicons need a cacheable response; HTML/JS stay no-store.
            self.send_header("Cache-Control", "public, max-age=86400")
        else:
            # UI is rebuilt often during cutovers; never let browsers keep a stale shell.
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def handle(self) -> None:
        try:
            super().handle()
        except Exception as exc:
            if not _is_client_disconnect(exc):
                raise

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/health":
            body = b"ok\n"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/display-config.js":
            body = build_display_config_js()
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        super().do_GET()


class ThreadingHTTPSServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address) -> None:
        if _is_client_disconnect(sys.exception()):
            return
        super().handle_error(request, client_address)


def main() -> None:
    os.chdir(Path(__file__).parent)
    server = ThreadingHTTPSServer(("0.0.0.0", 443), StaticHandler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain("/certs/web.crt", "/certs/web.key")
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
