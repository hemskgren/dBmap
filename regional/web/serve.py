import json
import os
import re
import ssl
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer


def map_capability_enabled(raw: str | None = None) -> bool:
    """True only for the exact value ``true``. Unset and anything else are off."""
    value = os.environ.get("SP_MAP_ENABLED", "") if raw is None else raw
    return isinstance(value, str) and value.strip() == "true"


def build_display_config_js() -> bytes:
    enabled = "true" if map_capability_enabled() else "false"
    return (f"window.SP_MAP_ENABLED = {enabled};\n"
            f"window.DBMAP_MAP_TILE_PROVIDER = {json.dumps(os.getenv('DBMAP_MAP_TILE_PROVIDER', ''))};\n"
            f"window.DBMAP_REGIONAL_HUB_ID = {json.dumps(os.getenv('REGIONAL_HUB_ID', ''))};\n"
            f"window.DBMAP_LAN_IP = {json.dumps(os.getenv('DBMAP_LAN_IP', ''))};\n"
            f"window.DBMAP_HTTPS_PORT = {json.dumps(os.getenv('DBMAP_HTTPS_PORT', ''))};\n"
            f"window.DBMAP_INSTALLATION_HOSTNAME = {json.dumps(os.getenv('DBMAP_INSTALLATION_HOSTNAME', ''))};\n"
            "window.DBMAP_MAP_CAPABILITIES = {observations: false, mapObjects: false};\n").encode()


# Chromium often refuses to show tab icons when Cache-Control is no-store.
_ICON_CACHEABLE = re.compile(r"^/(?:favicon\.ico|favicon-\d+x\d+\.png)$")


class Handler(SimpleHTTPRequestHandler):
    def end_headers(self):
        path = self.path.split("?", 1)[0]
        if _ICON_CACHEABLE.fullmatch(path):
            self.send_header("Cache-Control", "public, max-age=86400")
        else:
            self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        super().end_headers()

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok\n")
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


def main():
    server = ThreadingHTTPServer(("0.0.0.0", 8443), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(
        os.environ.get("WEB_CERT_FILE", "/certs/web.crt"),
        os.environ.get("WEB_KEY_FILE", "/certs/web.key"),
    )
    server.socket = context.wrap_socket(server.socket, server_side=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
