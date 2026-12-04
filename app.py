"""Listen Next (shared): upload a Goodreads export, see audiobook availability.

The page reads the export file in the visitor's browser and sends only titles
and authors here. Nothing is stored except a short-lived in-memory cache of
lookup results shared by everyone.

Run locally:   pip install -r requirements.txt && python app.py
On Render:     gunicorn app:app   (see render.yaml)
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_from_directory

import lookups

HERE = Path(__file__).resolve().parent
STATIC_FILES = {"index.html", "manifest.webmanifest", "icon.svg", "icon-180.png", "icon-512.png"}
MAX_BOOKS_PER_CALL = 10
MAX_LIBRARIES = 3
HOURLY_LIMIT = int(os.environ.get("HOURLY_BOOK_LIMIT", "1500"))  # per visitor address

app = Flask(__name__)
book_pool = ThreadPoolExecutor(max_workers=6)    # one task per book
lookup_pool = ThreadPoolExecutor(max_workers=18)  # Libby / Hoopla / Audible calls

_usage = {}
_usage_lock = threading.Lock()


def _client_ip():
    fwd = request.headers.get("X-Forwarded-For", "")
    return (fwd.split(",")[0].strip() or request.remote_addr or "?")


def _allow(n):
    """Simple per-address hourly budget, so one visitor can't hammer the services."""
    ip, now = _client_ip(), time.time()
    with _usage_lock:
        start, used = _usage.get(ip, (now, 0))
        if now - start > 3600:
            start, used = now, 0
        if used + n > HOURLY_LIMIT:
            return False
        _usage[ip] = (start, used + n)
        if len(_usage) > 5000:
            _usage.clear()
    return True


@app.after_request
def headers(resp):
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    if request.path == "/" or request.path.endswith(".html"):
        resp.headers["Cache-Control"] = "no-cache"
    return resp


@app.get("/")
def home():
    return send_from_directory(HERE, "index.html")


@app.get("/<path:name>")
def static_file(name):
    if name not in STATIC_FILES or not (HERE / name).exists():
        abort(404)
    return send_from_directory(HERE, name)


@app.get("/healthz")
def healthz():
    return "ok"


@app.get("/api/library")
def library():
    info = lookups.library_info((request.args.get("key") or "").strip().lower())
    if not info:
        return jsonify({"error": "Libby library not found"}), 404
    return jsonify(info)


def _check_book(book, libraries):
    title = str(book.get("title") or "")[:300]
    author = str(book.get("author") or "")[:200]
    futures = {
        "libby": [lookup_pool.submit(lookups.libby, key, title, author) for key in libraries],
        "hoopla": lookup_pool.submit(lookups.hoopla, title, author),
        "audible": lookup_pool.submit(lookups.audible, title, author),
    }
    return {
        "id": str(book.get("id") or "")[:40],
        "libby": [f.result() for f in futures["libby"]],
        "hoopla": futures["hoopla"].result(),
        "audible": futures["audible"].result(),
    }


@app.post("/api/check")
def check():
    body = request.get_json(silent=True) or {}
    books = body.get("books") or []
    libraries = [str(k).strip().lower() for k in (body.get("libraries") or [])][:MAX_LIBRARIES]
    libraries = [k for k in libraries if lookups.LIBRARY_KEY.match(k)]
    if not isinstance(books, list) or not books or len(books) > MAX_BOOKS_PER_CALL:
        return jsonify({"error": f"Send 1–{MAX_BOOKS_PER_CALL} books per request"}), 400
    if not _allow(len(books)):
        return jsonify({"error": "Too many lookups from this address in the last hour. "
                                 "Try again later."}), 429
    results = list(book_pool.map(lambda b: _check_book(b, libraries), books))
    return jsonify({"results": results, "checked_at": int(time.time())})


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), debug=False)
