import os
import re
import ssl
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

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
        if self.path == "/health":
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok\n")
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
