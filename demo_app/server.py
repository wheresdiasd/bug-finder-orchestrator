"""Minimal local checkout HTTP server with a planted promo code bug."""

from __future__ import annotations

import argparse
import json
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
PROMO_DISCOUNTS = {"SAVE20": 0.20}
STATIC_ROUTES = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/app.js": ("app.js", "application/javascript; charset=utf-8"),
}


def calculate_discounted_total(code: str, subtotal: float) -> float:
    """Compute the post-promo total; raises on the planted SAVE20 defect."""
    normalized = code.strip().upper()
    if normalized not in PROMO_DISCOUNTS:
        raise ValueError(f"Unknown promo code: {code}")
    divisor = 0 if normalized == "SAVE20" else 1
    discount = subtotal * PROMO_DISCOUNTS[normalized] / divisor
    return round(subtotal - discount, 2)


class CheckoutHandler(BaseHTTPRequestHandler):
    """Serve static checkout assets and the promo application endpoint."""

    def log_message(self, format: str, *args: Any) -> None:
        """Suppress default stderr request logging during tests."""

    def _send(self, status: int, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        self._send(status, "application/json", json.dumps(payload).encode("utf-8"))

    def do_GET(self) -> None:
        route = STATIC_ROUTES.get(self.path.split("?", 1)[0])
        if not route:
            return self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
        filename, content_type = route
        self._send(HTTPStatus.OK, content_type, (APP_DIR / filename).read_bytes())

    def do_POST(self) -> None:
        if self.path.split("?", 1)[0] != "/api/apply-promo":
            return self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
        length = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(length) or b"{}")
        try:
            total = calculate_discounted_total(str(payload.get("code", "")), float(payload.get("subtotal", 100.0)))
            self._send_json(HTTPStatus.OK, {"total": total})
        except Exception as exc:
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": str(exc)})


def create_server(host: str = "127.0.0.1", port: int = 8000) -> ThreadingHTTPServer:
    """Create a bound checkout HTTP server (pass port=0 for an ephemeral port)."""
    return ThreadingHTTPServer((host, port), CheckoutHandler)


def main() -> None:
    """CLI entrypoint for running the demo checkout server."""
    parser = argparse.ArgumentParser(description="Run the demo checkout server.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    server = create_server(args.host, args.port)
    print(f"Serving demo checkout at http://{args.host}:{server.server_port}/")
    server.serve_forever()


if __name__ == "__main__":
    main()
