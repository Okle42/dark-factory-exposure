"""HTTP front of the Exposure service: binds PORT and hands each request to `Service`."""
from __future__ import annotations

import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from dashboard import PAGE
from service import Service

DASHBOARD = PAGE.encode()

MAX_BODY = 512 * 1024 * 1024        # room for an export of a full 180-day quarter


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256      # up to 50 callers connect at once (spec §2)


def make_handler(service: Service):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            pass

        def _serve(self):
            length = self.headers.get("Content-Length")
            try:
                size = int(length) if length else 0
            except ValueError:
                size = -1
            if size < 0 or size > MAX_BODY:
                self._send(422, b'{"error":{"code":"validation_failed",'
                            b'"message":"bad Content-Length"}}')
                self.close_connection = True
                return
            raw = self.rfile.read(size) if size else b""
            path, _, query = self.path.partition("?")
            if path == "/dashboard" and self.command == "GET":
                self._send(200, DASHBOARD, "text/html; charset=utf-8")
                return
            try:
                status, payload = service.handle(self.command, path, query, self.headers, raw)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                print(f"internal error on {self.command} {path}: {exc!r}", file=sys.stderr)
                status, payload = 500, b'{"error":{"code":"internal","message":"internal"}}'
            self._send(status, payload)

        def _send(self, status: int, payload: bytes | None,
                  kind: str = "application/json") -> None:
            body = payload or b""
            self.send_response(status)
            if payload is not None:
                self.send_header("Content-Type", kind)
                self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            if body:
                self.wfile.write(body)

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _serve

    return Handler


def main() -> None:
    port = int(os.environ.get("PORT", "8080"))
    service = Service(os.environ.get("DATA_DIR", "/data"))
    server = Server(("0.0.0.0", port), make_handler(service))
    print(f"listening on {port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
