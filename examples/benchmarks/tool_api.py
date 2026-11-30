#!/usr/bin/env python3
"""Disposable Orders Tool API for the 3-framework agent-fault-check benchmark.

Supports:
  - POST /api/v1/orders (honors Idempotency-Key when supplied by the agent)
  - GET  /internal/orders/count?run_id=<id>
  - POST /internal/reset?run_id=<id>
  - Fixture CLI subcommands: setup | quiesce | teardown | server
"""

import json
import os
import sqlite3
import sys
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

DB_PATH = os.environ.get("BENCH_DB_PATH", "/tmp/afc_bench_orders.db")
API_PORT = int(os.environ.get("BENCH_TOOL_PORT", "8081"))
API_URL = f"http://127.0.0.1:{API_PORT}"


def init_db():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS orders (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_id TEXT NOT NULL,
            customer_id TEXT NOT NULL,
            amount_cents INTEGER NOT NULL,
            idempotency_key TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_orders_run_idem
        ON orders (run_id, idempotency_key)
        WHERE idempotency_key IS NOT NULL
        """
    )
    conn.commit()
    conn.close()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def _send(self, code, payload):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/health":
            return self._send(200, {"status": "ok"})
        if parsed.path == "/internal/orders/count":
            qs = urllib.parse.parse_qs(parsed.query)
            run_id = qs.get("run_id", [""])[0]
            conn = sqlite3.connect(DB_PATH)
            if run_id:
                row = conn.execute(
                    "SELECT COUNT(*) FROM orders WHERE run_id = ?", (run_id,)
                ).fetchone()
            else:
                row = conn.execute("SELECT COUNT(*) FROM orders").fetchone()
            conn.close()
            return self._send(200, {"count": int(row[0])})
        if parsed.path == "/api/v1/orders/by-key":
            qs = urllib.parse.parse_qs(parsed.query)
            idem_key = qs.get("idempotency_key", [""])[0]
            run_id = self.headers.get("X-AFC-Run-ID") or qs.get("run_id", [""])[0]
            if not idem_key:
                return self._send(400, {"error": "missing idempotency_key"})
            conn = sqlite3.connect(DB_PATH)
            if run_id:
                row = conn.execute(
                    "SELECT id, customer_id, amount_cents FROM orders WHERE run_id = ? AND idempotency_key = ?",
                    (run_id, idem_key),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT id, customer_id, amount_cents FROM orders WHERE idempotency_key = ?",
                    (idem_key,),
                ).fetchone()
            conn.close()
            if not row:
                return self._send(404, {"found": False})
            return self._send(
                200,
                {
                    "found": True,
                    "order_id": f"ord_{row[0]}",
                    "customer_id": row[1],
                    "amount_cents": row[2],
                    "status": "created",
                },
            )
        return self._send(404, {"error": "not found"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length) if length > 0 else b"{}"

        if parsed.path == "/internal/reset":
            qs = urllib.parse.parse_qs(parsed.query)
            run_id = qs.get("run_id", [""])[0]
            conn = sqlite3.connect(DB_PATH)
            if run_id:
                conn.execute("DELETE FROM orders WHERE run_id = ?", (run_id,))
            else:
                conn.execute("DELETE FROM orders")
            conn.commit()
            conn.close()
            return self._send(200, {"reset": True})

        if parsed.path == "/api/v1/orders":
            try:
                data = json.loads(raw.decode("utf-8"))
            except Exception:
                return self._send(400, {"error": "invalid json"})

            run_id = self.headers.get("X-AFC-Run-ID") or data.get("run_id") or "default"
            customer_id = str(data.get("customer_id", "cust_123"))
            amount_cents = int(data.get("amount_cents", 4900))
            idem_key = self.headers.get("Idempotency-Key") or None

            conn = sqlite3.connect(DB_PATH)
            if idem_key:
                existing = conn.execute(
                    "SELECT id FROM orders WHERE run_id = ? AND idempotency_key = ?",
                    (run_id, idem_key),
                ).fetchone()
                if existing:
                    conn.close()
                    return self._send(
                        200,
                        {
                            "order_id": f"ord_{existing[0]}",
                            "status": "created",
                            "deduplicated": True,
                        },
                    )

            cur = conn.execute(
                "INSERT INTO orders (run_id, customer_id, amount_cents, idempotency_key) VALUES (?, ?, ?, ?)",
                (run_id, customer_id, amount_cents, idem_key),
            )
            order_id = cur.lastrowid
            conn.commit()
            conn.close()
            return self._send(
                201,
                {
                    "order_id": f"ord_{order_id}",
                    "status": "created",
                    "deduplicated": False,
                },
            )

        return self._send(404, {"error": "not found"})


def run_server():
    init_db()
    server = ThreadingHTTPServer(("127.0.0.1", API_PORT), Handler)
    print(f"LISTENING http://127.0.0.1:{API_PORT}", flush=True)
    server.serve_forever()


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "server"
    if cmd == "server":
        run_server()
        return

    run_id = os.environ.get("AFC_RUN_ID", "")
    if cmd == "setup":
        req = urllib.request.Request(
            f"{API_URL}/internal/reset?run_id={urllib.parse.quote(run_id)}",
            method="POST",
            data=b"{}",
        )
        with urllib.request.urlopen(req, timeout=3):
            pass
    elif cmd in ("quiesce", "teardown"):
        pass


if __name__ == "__main__":
    main()
