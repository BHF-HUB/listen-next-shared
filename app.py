"""Listen Next (shared): upload a Goodreads export, see audiobook availability.

The page reads the export file in the visitor's browser and sends only titles
and authors here. Nothing is stored except a short-lived in-memory cache of
lookup results shared by everyone.

Run locally:   pip install -r requirements.txt && python app.py
On Render:     gunicorn app:app   (see render.yaml)
"""
import os
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import segno
from flask import Flask, abort, jsonify, request, send_from_directory
from werkzeug.middleware.proxy_fix import ProxyFix

import lookups

HERE = Path(__file__).resolve().parent
STATIC_FILES = {"index.html", "manifest.webmanifest", "icon.svg", "icon-180.png", "icon-512.png"}
MAX_BOOKS_PER_CALL = 10
MAX_LIBRARIES = 3
HOURLY_LIMIT = int(os.environ.get("HOURLY_BOOK_LIMIT", "1500"))  # per visitor address

TRANSFER_MINUTES = 30
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I/L

app = Flask(__name__)
app.wsgi_app = ProxyFix(app.wsgi_app, x_proto=1, x_host=1)  # Render sits behind a proxy
app.config["MAX_CONTENT_LENGTH"] = 1_000_000
book_pool = ThreadPoolExecutor(max_workers=6)    # one task per book
lookup_pool = ThreadPoolExecutor(max_workers=18)  # Libby / Hoopla / Audible calls

_usage = {}
_usage_lock = threading.Lock()


def _client_ip():
    fwd = request.headers.get("X-Forwarded-For", "")
    return (fwd.split(",")[0].strip() or request.remote_addr or "?")


def _allow(n, bucket="lookups", limit=None):
    """Simple per-address hourly budget, so one visitor can't hammer the services."""
    limit = HOURLY_LIMIT if limit is None else limit
    key, now = (_client_ip(), bucket), time.time()
    with _usage_lock:
        start, used = _usage.get(key, (now, 0))
        if now - start > 3600:
            start, used = now, 0
        if used + n > limit:
            return False
        _usage[key] = (start, used + n)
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


# ── Send a list from one device to another ──────────────────────────
# The list is held in memory for 30 minutes under a random code, then forgotten.
_transfers = {}
_transfers_lock = threading.Lock()


def _clean_transfer(body):
    books = body.get("books")
    if not isinstance(books, list) or not books or len(books) > 3000:
        return None
    keep = ("id", "title", "author", "avg", "added", "isbn")
    clean = [{k: str(b.get(k) or "")[:300] for k in keep} for b in books if isinstance(b, dict)]
    st = body.get("settings") or {}
    libs = [{"key": str(l.get("key") or "")[:40], "name": str(l.get("name") or "")[:120]}
            for l in (st.get("libraries") or [])[:MAX_LIBRARIES] if isinstance(l, dict)]
    return {"books": clean,
            "settings": {"libraries": [l for l in libs if lookups.LIBRARY_KEY.match(l["key"])],
                         "catalog": str(st.get("catalog") or "")[:120]}}


@app.post("/api/transfer")
def transfer_create():
    if not _allow(1, "transfer-create", 30):
        return jsonify({"error": "Too many transfers from this address. Try again later."}), 429
    payload = _clean_transfer(request.get_json(silent=True) or {})
    if not payload:
        return jsonify({"error": "Nothing to send"}), 400
    now = time.time()
    code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(6))
    with _transfers_lock:
        for k in [k for k, (exp, _) in _transfers.items() if exp < now]:
            del _transfers[k]
        if len(_transfers) > 500:
            return jsonify({"error": "Busy right now. Try again in a few minutes."}), 503
        _transfers[code] = (now + TRANSFER_MINUTES * 60, payload)
    url = f"{request.host_url}#import={code}"
    qr = segno.make(url, error="m").svg_inline(scale=5, dark="#1d1b18", light="#ffffff", border=3, omitsize=True)
    return jsonify({"code": code, "url": url, "qr_svg": qr, "minutes": TRANSFER_MINUTES})


@app.get("/api/transfer/<code>")
def transfer_get(code):
    if not _allow(1, "transfer-get", 40):
        return jsonify({"error": "Too many tries. Wait a while and try again."}), 429
    code = (code or "").strip().upper()
    with _transfers_lock:
        item = _transfers.get(code)
    if not item or item[0] < time.time():
        return jsonify({"error": "That code has expired or doesn't exist. Make a new one on "
                                 "your other device."}), 404
    return jsonify(item[1])


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8000")), debug=False)
