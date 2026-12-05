"""Serve the dashboard and JSON API. Docker starts this file automatically."""
import argparse
from datetime import date, datetime
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import secrets
import signal
import threading
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import psycopg
from src.web import queries, monitoring
from src.web.runtime import PipelineRuntime

ROOT = Path(__file__).resolve().parent
STATES = {"", "EMPTY", "FULL", "OK", "STALE", "OFFLINE", "UNKNOWN", "UNAVAILABLE"}


def json_value(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, Decimal):
        return float(value)
    raise TypeError(type(value).__name__)


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, runtime):
        super().__init__(address, Handler)
        self.runtime = runtime
        self.action_token = secrets.token_urlsafe(32)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, pattern, *args):
        if self.command != "GET" or self.path.startswith("/api/health"):
            logging.info(pattern, *args)

    def send_content(self, code, body, content_type="application/json; charset=utf-8"):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "same-origin")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'")
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def send_json(self, code, payload):
        self.send_content(code, json.dumps(payload, default=json_value, allow_nan=False).encode("utf-8"))

    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urlsplit(self.path)
        params = parse_qs(path.query)
        if path.path == "/api/health":
            self.send_json(200, {"ok": True, "database_ready": self.server.runtime.ready.is_set()})
            return
        if path.path == "/api/ready":
            report = monitoring.readiness(self.server.runtime.ready.is_set())
            self.send_json(200 if report["ready"] else 503, report)
            return
        if path.path in ("/api/monitoring", "/metrics"):
            report = monitoring.snapshot(self.server.runtime)
            if path.path == "/metrics":
                self.send_content(200, monitoring.metrics(report).encode("utf-8"), "text/plain; version=0.0.4; charset=utf-8")
            else:
                self.send_json(200, report)
            return
        if path.path == "/api/status":
            self.send_json(200, {**self.server.runtime.snapshot(), "action_token": self.server.action_token})
            return
        static = {"/": "index.html", "/index.html": "index.html", "/app.js": "app.js", "/style.css": "style.css"}
        if path.path in static:
            file = ROOT / "web" / static[path.path]
            content_type = {"html": "text/html", "js": "text/javascript", "css": "text/css"}[file.suffix[1:]]
            self.send_content(200, file.read_bytes(), content_type + "; charset=utf-8")
            return
        if not path.path.startswith("/api/"):
            self.send_json(404, {"error": "Not found"})
            return
        try:
            if not self.server.runtime.ready.is_set():
                self.send_json(503, {"error": "Database setup is in progress. The dashboard will update automatically."})
                return
            if path.path == "/api/overview":
                result = queries.overview()
            elif path.path == "/api/live":
                state = params.get("state", [""])[0]
                search = params.get("q", [""])[0][:100]
                page = max(0, min(1000, int(params.get("page", ["0"])[0])))
                if state not in STATES:
                    raise ValueError("Unknown station state")
                result = queries.live_board(state, search, page)
            elif path.path == "/api/demand":
                now = datetime.now(ZoneInfo("America/New_York"))
                day = int(params.get("day", [str((now.weekday()+1) % 7)])[0])
                hour = int(params.get("hour", [str(now.hour)])[0])
                if not (0 <= day <= 6 and 0 <= hour <= 23):
                    raise ValueError("Invalid day or hour")
                result = queries.demand(day, hour)
            elif path.path == "/api/loss":
                result = queries.losses()
            elif path.path == "/api/usage":
                result = queries.usage()
            else:
                self.send_json(404, {"error": "Unknown API endpoint"})
                return
            self.send_json(200, result)
        except ValueError as exc:
            self.send_json(400, {"error": str(exc)})
        except psycopg.Error:
            logging.exception("Dashboard database query failed")
            self.send_json(503, {"error": "Data is temporarily unavailable. Check pipeline activity; saved data is preserved."})
        except Exception:
            logging.exception("Dashboard request failed")
            self.send_json(500, {"error": "Could not load this view. Check application logs."})

    def do_POST(self):
        if urlsplit(self.path).path != "/api/actions":
            self.send_json(404, {"error": "Unknown API endpoint"})
            return
        # State-changing requests require the same-origin token; no SQL or shell input is accepted.
        origin = self.headers.get("Origin")
        expected_origin = "http://" + self.headers.get("Host", "")
        token = self.headers.get("X-Action-Token", "")
        if (origin and origin != expected_origin) or not secrets.compare_digest(token, self.server.action_token):
            self.send_json(403, {"error": "Reload this dashboard before using its controls"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096 or self.headers.get_content_type() != "application/json":
                raise ValueError("Send a small JSON action")
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict) or not isinstance(payload.get("action"), str):
                raise ValueError("An action name is required")
            message = self.server.runtime.submit(payload["action"])
            self.send_json(202, {"message": message})
        except (ValueError, json.JSONDecodeError) as exc:
            self.send_json(400, {"error": str(exc)})
        except RuntimeError as exc:
            self.send_json(409, {"error": str(exc)})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default=os.getenv("DASHBOARD_HOST", "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.getenv("DASHBOARD_PORT", "8000")))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    runtime = PipelineRuntime()
    server = DashboardServer((args.host, args.port), runtime)
    runtime.start()

    def stop(*_):
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    logging.info("Dashboard ready at http://%s:%s", args.host, args.port)
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        runtime.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
