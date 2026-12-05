#!/usr/bin/env python3
"""Serve the word-arena-2 site plus /api/hidden and /api/lists for LAN sharing."""
from concurrent.futures import ThreadPoolExecutor
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import argparse
import hashlib
import json
import shutil
import subprocess
import threading
from urllib.parse import parse_qs, urlparse

BASE = Path(__file__).resolve().parent
HIDDEN_FILE = BASE / "hidden.json"
LISTS_FILE = BASE / "lists.json"
ORIG_BACKUP_DIR = BASE / "backups" / "original"
TTS_CACHE_DIR = BASE / "tts_cache"

_LOCK = threading.Lock()
_TTS_POOL = ThreadPoolExecutor(max_workers=2)
_TTS_WARMING = set()
_TTS_WARM_LOCK = threading.Lock()


def _read_json_list(path: Path):
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data
    except Exception:
        pass
    return []


def _write_json_atomic(path: Path, data):
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def read_hidden():
    with _LOCK:
        return [str(x) for x in _read_json_list(HIDDEN_FILE)]


def write_hidden(ids):
    with _LOCK:
        _write_json_atomic(HIDDEN_FILE, [str(x) for x in ids])


def read_lists():
    with _LOCK:
        return [x for x in _read_json_list(LISTS_FILE) if isinstance(x, dict)]


def write_lists(lists):
    with _LOCK:
        _write_json_atomic(LISTS_FILE, lists)


def synthesize_tts(text: str):
    clean = " ".join(text.strip().split())[:120]
    if not clean:
        return None
    TTS_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    key = hashlib.sha1(clean.lower().encode("utf-8")).hexdigest()
    target = TTS_CACHE_DIR / f"{key}.m4a"
    if target.exists() and target.stat().st_size > 0:
        return target
    tmp = TTS_CACHE_DIR / f"{key}.{threading.get_ident()}.tmp.m4a"
    try:
        res = subprocess.run(
            ["say", "-v", "Samantha", "-r", "165", "-o", str(tmp), "--data-format=aac", "--", clean],
            capture_output=True,
            timeout=10,
        )
        if res.returncode != 0 or not tmp.exists() or tmp.stat().st_size == 0:
            subprocess.run(
                ["say", "-r", "165", "-o", str(tmp), "--data-format=aac", "--", clean],
                capture_output=True,
                timeout=10,
            )
        if tmp.exists() and tmp.stat().st_size > 0:
            tmp.replace(target)
            return target
    except Exception:
        pass
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except Exception:
                pass
    return None


def _warm_one(word: str, key: str):
    try:
        synthesize_tts(word)
    finally:
        with _TTS_WARM_LOCK:
            _TTS_WARMING.discard(key)


def warm_tts_words(words):
    queued = 0
    for w in words[:200]:
        if not isinstance(w, str):
            continue
        clean = " ".join(w.strip().split())[:120]
        if not clean:
            continue
        key = hashlib.sha1(clean.lower().encode("utf-8")).hexdigest()
        target = TTS_CACHE_DIR / f"{key}.m4a"
        if target.exists() and target.stat().st_size > 0:
            continue
        with _TTS_WARM_LOCK:
            if key in _TTS_WARMING:
                continue
            _TTS_WARMING.add(key)
        _TTS_POOL.submit(_warm_one, clean, key)
        queued += 1
    return queued


def restore_original_data():
    for name, target in [("hidden.json", HIDDEN_FILE), ("lists.json", LISTS_FILE)]:
        src = ORIG_BACKUP_DIR / name
        if src.exists():
            shutil.copy2(src, target)
            print(f"restored {target.name} from {src}")
        else:
            print(f"missing original backup: {src}")


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE), **kwargs)

    def end_headers(self):
        clean_path = self.path.split("?")[0]
        if clean_path == "/api/tts":
            self.send_header("Cache-Control", "public, max-age=604800")
        elif (
            clean_path.startswith("/api/")
            or clean_path in ("/", "/index.html")
            or clean_path.startswith("/assets/index-")
        ):
            self.send_header("Cache-Control", "no-store")
        else:
            self.send_header("Cache-Control", "public, max-age=86400")
        super().end_headers()

    def _send_json(self, status: int, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def do_GET(self):
        parsed = urlparse(self.path)
        clean_path = parsed.path
        if clean_path == "/api/hidden":
            self._send_json(200, read_hidden())
            return
        if clean_path == "/api/lists":
            self._send_json(200, read_lists())
            return
        if clean_path == "/api/tts":
            qs = parse_qs(parsed.query)
            text = (qs.get("text") or [""])[0]
            audio_file = synthesize_tts(text)
            if not audio_file:
                self.send_error(400, "tts failed")
                return
            data = audio_file.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "audio/mp4")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        if clean_path.startswith("/backups") or clean_path.startswith("/tts_cache"):
            self.send_error(404)
            return
        return super().do_GET()

    def do_PUT(self):
        clean_path = self.path.split("?")[0]
        if clean_path == "/api/hidden":
            try:
                data = self._read_json_body()
                if not isinstance(data, list) or any(not isinstance(x, str) for x in data):
                    raise ValueError
                write_hidden(data)
                self._send_json(200, {"ok": True})
            except Exception:
                self.send_error(400, "invalid hidden ids")
            return

        if clean_path == "/api/lists":
            try:
                data = self._read_json_body()
                if not isinstance(data, list) or any(
                    not isinstance(x, dict)
                    or not isinstance(x.get("id"), str)
                    or not isinstance(x.get("name"), str)
                    or not isinstance(x.get("words"), list)
                    for x in data
                ):
                    raise ValueError
                write_lists(data)
                self._send_json(200, {"ok": True})
            except Exception:
                self.send_error(400, "invalid lists payload")
            return

        self.send_error(404)

    def do_POST(self):
        clean_path = self.path.split("?")[0]
        if clean_path == "/api/tts/warm":
            try:
                data = self._read_json_body()
                if not isinstance(data, list):
                    raise ValueError
                queued = warm_tts_words(data)
                self._send_json(200, {"ok": True, "queued": queued})
            except Exception:
                self.send_error(400, "invalid warm payload")
            return
        self.send_error(404)

    def log_message(self, fmt, *args):
        return


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Word Arena LAN server")
    parser.add_argument("--host", default="0.0.0.0", help="Bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=8001, help="Bind port (default: 8001)")
    parser.add_argument(
        "--restore-original",
        action="store_true",
        help="Restore hidden.json and lists.json from backups/original/ and exit",
    )
    args = parser.parse_args()

    if args.restore_original:
        restore_original_data()
        raise SystemExit(0)

    server = ThreadingHTTPServer((args.host, args.port), Handler)
    print(f"serving on http://{args.host}:{args.port}/")
    server.serve_forever()
