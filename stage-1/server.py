"""HTTP front of the Exposure service: binds PORT and hands each request to `Service`."""
from __future__ import annotations

import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from service import Service

MAX_BODY = 64 * 1024 * 1024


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
                self._send(422, {"error": {"code": "validation_failed",
                                           "message": "bad Content-Length"}})
                self.close_connection = True
                return
            raw = self.rfile.read(size) if size else b""
            path, _, query = self.path.partition("?")
            try:
                status, payload = service.handle(self.command, path, query, self.headers, raw)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                print(f"internal error on {self.command} {path}: {exc!r}", file=sys.stderr)
                status, payload = 500, {"error": {"code": "internal", "message": "internal"}}
            self._send(status, payload)

        def _send(self, status: int, payload) -> None:
            body = b"" if payload is None else json.dumps(payload).encode()
            self.send_response(status)
            if payload is not None:
                self.send_header("Content-Type", "application/json")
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
