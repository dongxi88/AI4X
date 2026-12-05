#!/usr/bin/env python3
"""Serve the word-arena-2 site plus a tiny /api/hidden store for LAN use."""
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import json
import os
import re

BASE = Path(__file__).resolve().parent
HIDDEN_FILE = BASE / "hidden.json"


def read_hidden():
    if not HIDDEN_FILE.exists():
        return []
    try:
        data = json.loads(HIDDEN_FILE.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return [str(x) for x in data]
    except Exception:
        pass
    return []


def write_hidden(ids):
    tmp = HIDDEN_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(list(ids), ensure_ascii=False), encoding="utf-8")
    tmp.replace(HIDDEN_FILE)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE), **kwargs)

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        if self.path.split("?")[0] == "/api/hidden":
            body = json.dumps(read_hidden(), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
            return
        return super().do_GET()

    def do_PUT(self):
        if self.path.split("?")[0] != "/api/hidden":
            self.send_error(404)
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length)
            data = json.loads(raw.decode("utf-8"))
            if not isinstance(data, list) or any(not isinstance(x, str) for x in data):
                raise ValueError
            write_hidden(data)
            body = b'{"ok":true}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except Exception:
            self.send_error(400, "invalid hidden ids")
    def log_message(self, fmt, *args):
        return


if __name__ == "__main__":
    host = "192.168.3.162"
    port = 8001
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"serving on http://{host}:{port}/")
    server.serve_forever()
