#!/usr/bin/env python3
"""Aurum Noir backend. Standard library only.

    python3 server/app.py                 serve on http://127.0.0.1:8000
    python3 server/app.py --port 9000
    python3 server/app.py export          print the waitlist as CSV
"""
import argparse
import csv
import json
import mimetypes
import re
import sqlite3
import sys
import threading
import time
from collections import defaultdict, deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
DB_PATH = ROOT / "data" / "waitlist.db"
CATALOG = json.loads((Path(__file__).parent / "catalog.json").read_text())
EMAIL_RE = re.compile(r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$")
MAX_BODY = 8 * 1024
RATE_LIMIT, RATE_WINDOW = 10, 60  # POSTs per IP per minute

_hits = defaultdict(deque)
_lock = threading.Lock()


def db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.execute(
        "CREATE TABLE IF NOT EXISTS waitlist ("
        "email TEXT PRIMARY KEY, config TEXT NOT NULL, created_at TEXT NOT NULL)"
    )
    return con


def quote(sel):
    """Price a selection from the catalog. Returns None for anything invalid."""
    try:
        c = CATALOG["collections"][sel["collection"]]
        f = CATALOG["finishes"][sel["finish"]]
        s = CATALOG["straps"][sel["strap"]]
    except (KeyError, TypeError):
        return None
    return {
        "currency": CATALOG["currency"],
        "lines": [
            {"label": c["name"], "amount": c["base"]},
            {"label": f["name"], "amount": f["add"]},
            {"label": s["name"], "amount": s["add"]},
        ],
        "total": c["base"] + f["add"] + s["add"],
    }


def rate_limited(ip):
    now = time.monotonic()
    with _lock:
        q = _hits[ip]
        while q and now - q[0] > RATE_WINDOW:
            q.popleft()
        if len(q) >= RATE_LIMIT:
            return True
        q.append(now)
        return False


class Handler(BaseHTTPRequestHandler):
    server_version = "AurumNoir/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def _send(self, status, payload, ctype="application/json", extra=None):
        body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json_body(self):
        try:
            n = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            return None
        if n <= 0 or n > MAX_BODY:
            return None
        try:
            data = json.loads(self.rfile.read(n))
        except (ValueError, UnicodeDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path == "/api/health":
            return self._send(200, {"ok": True})
        if path == "/api/catalog":
            return self._send(200, CATALOG, extra={"Cache-Control": "public, max-age=300"})
        if path.startswith("/api/"):
            return self._send(404, {"error": "Not found"})
        rel = "index.html" if path == "/" else path.lstrip("/")
        target = (WEB / rel).resolve()
        if WEB.resolve() not in target.parents or not target.is_file():
            return self._send(404, {"error": "Not found"})
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        self._send(200, target.read_bytes(), ctype)

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        if path not in ("/api/quote", "/api/waitlist"):
            return self._send(404, {"error": "Not found"})
        if rate_limited(self.client_address[0]):
            return self._send(429, {"error": "Too many requests. Please wait a minute."}, extra={"Retry-After": "60"})
        body = self._json_body()
        if body is None:
            return self._send(400, {"error": "Send a JSON object under 8 KB."})

        if path == "/api/quote":
            q = quote(body)
            return self._send(200, q) if q else self._send(400, {"error": "Unknown collection, finish or strap."})

        email = str(body.get("email", "")).strip().lower()
        if len(email) > 254 or not EMAIL_RE.match(email):
            return self._send(400, {"error": "Please enter a valid email address."})
        config = body.get("config") or {}
        if config and quote(config) is None:
            return self._send(400, {"error": "Unknown configuration."})
        with db() as con:
            cur = con.execute(
                "INSERT OR IGNORE INTO waitlist VALUES (?, ?, ?)",
                (email, json.dumps(config, sort_keys=True), datetime.now(timezone.utc).isoformat(timespec="seconds")),
            )
        self._send(201 if cur.rowcount else 200, {"status": "joined" if cur.rowcount else "already"})


def export_csv():
    w = csv.writer(sys.stdout, lineterminator="\n")
    w.writerow(["email", "config", "created_at"])
    with db() as con:
        w.writerows(con.execute("SELECT email, config, created_at FROM waitlist ORDER BY created_at"))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", nargs="?", choices=["serve", "export"], default="serve")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8000)
    args = ap.parse_args()
    if args.command == "export":
        return export_csv()
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"Aurum Noir on http://{args.host}:{args.port}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
