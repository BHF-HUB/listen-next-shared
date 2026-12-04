"""Audiobook lookups: Libby (OverDrive), Hoopla and Audible ratings.

Only a book's title and author are ever used. Results are cached in memory so
several friends checking the same book share one lookup.
"""
import html
import re
import threading
import time
import unicodedata
from urllib.parse import quote

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

# ── HTTP ──────────────────────────────────────────────────────────────
UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
      "Chrome/126.0 Safari/537.36 ListenNext/1.0")
_session = requests.Session()
_session.mount("https://", HTTPAdapter(max_retries=Retry(
    total=2, backoff_factor=1, status_forcelist=(429, 500, 502, 503, 504),
    allowed_methods=("GET", "POST")), pool_maxsize=20))
_session.headers["User-Agent"] = UA

_host_lock = {}
_host_last = {}
_locks_guard = threading.Lock()


def _throttle(host, gap):
    """Never call one host more often than every `gap` seconds (thread-safe)."""
    with _locks_guard:
        lock = _host_lock.setdefault(host, threading.Lock())
    with lock:
        wait = _host_last.get(host, 0) + gap - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        _host_last[host] = time.monotonic()


def _get(url, host, gap=0.25, **kw):
    _throttle(host, gap)
    return _session.get(url, timeout=20, **kw)


def _post(url, host, gap=0.3, **kw):
    _throttle(host, gap)
    return _session.post(url, timeout=20, **kw)


# ── Cache ─────────────────────────────────────────────────────────────
_cache = {}
_cache_lock = threading.Lock()
MAX_CACHE = 20000


def cached(key, ttl, fn):
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    value = fn()
    with _cache_lock:
        if len(_cache) > MAX_CACHE:
            _cache.clear()
        _cache[key] = (now, value)
    return value


# ── Title / author matching ───────────────────────────────────────────
_SERIES = re.compile(r"\s*\([^()]*#\s*[\d.]+[^()]*\)\s*$")
_PAREN = re.compile(r"\s*\([^()]*\)\s*$")
_SUBTITLE = re.compile(r"\s*[:—–]\s.*$|\s*:\s*.*$")
_NON_ALNUM = re.compile(r"[^a-z0-9 ]+")
_ARTICLES = re.compile(r"^(the|a|an) ")
_NOISE = re.compile(r"\b(unabridged|abridged|a novel|audiobook|audio edition|dramatized)\b")


def _ascii(s):
    s = unicodedata.normalize("NFKD", html.unescape(s or ""))
    return "".join(c for c in s if not unicodedata.combining(c))


def strip_series(title):
    return _SERIES.sub("", title or "").strip()


def main_title(title):
    t = _PAREN.sub("", strip_series(title))
    return _SUBTITLE.sub("", t).strip()


def norm_title(title):
    t = _ascii(main_title(title)).lower().replace("&", " and ")
    t = " ".join(_NOISE.sub(" ", _NON_ALNUM.sub(" ", t)).split())
    return _ARTICLES.sub("", t)


def author_last(name):
    n = re.sub(r"\b(jr|sr|ii|iii|phd|md)\b\.?", "", _ascii(name).lower())
    parts = _NON_ALNUM.sub(" ", n).split()
    return parts[-1] if parts else ""


def titles_match(a, b):
    na, nb = norm_title(a), norm_title(b)
    if not na or not nb:
        return False
    if na == nb:
        return True
    short, long_ = sorted((na, nb), key=len)
    return len(short) >= 8 and long_.startswith(short)


def authors_match(wanted, names):
    w = author_last(wanted)
    return not w or any(author_last(n) == w for n in names if n)


def _queries(title, author):
    return list(dict.fromkeys([f"{main_title(title)} {author_last(author)}".strip(),
                               main_title(title)]))


# ── Libby / OverDrive ─────────────────────────────────────────────────
THUNDER = "https://thunder.api.overdrive.com/v2/libraries/{key}"
LIBRARY_KEY = re.compile(r"^[a-z0-9-]{2,40}$")


def library_info(key):
    if not LIBRARY_KEY.match(key or ""):
        return None

    def fetch():
        r = _get(THUNDER.format(key=key), "overdrive")
        if r.status_code != 200:
            return None
        j = r.json()
        return {"key": key, "name": j.get("name") or key}
    return cached(("lib", key), 24 * 3600, fetch)


def _libby_item(key, title, author):
    for q in _queries(title, author):
        r = _get(THUNDER.format(key=key) + "/media", "overdrive",
                 params={"query": q, "format": "audiobook-overdrive", "perPage": 24})
        if r.status_code != 200:
            raise RuntimeError(f"Libby HTTP {r.status_code}")
        for item in r.json().get("items") or []:
            kind = (item.get("type") or {}).get("id", "")
            if kind and kind != "audiobook":
                continue
            names = [c.get("name", "") for c in item.get("creators") or []]
            names.append(item.get("firstCreatorName", ""))
            if titles_match(title, item.get("title", "")) and authors_match(author, names):
                return item
    return None


def libby(key, title, author):
    def fetch():
        item = _libby_item(key, title, author)
        if item is None:
            return {"library": key, "status": "not_owned",
                    "search_url": f"https://libbyapp.com/search/{key}/search/query-"
                                  f"{quote(main_title(title))}/page-1"}
        if item.get("availabilityType") == "always":
            status = "always"
        else:
            status = "available" if item.get("isAvailable") else "hold"
        return {
            "library": key, "status": status,
            "url": f"https://libbyapp.com/library/{key}/everything/page-1/{item.get('id')}",
            "owned": item.get("ownedCopies"), "holds": item.get("holdsCount"),
            "wait_days": item.get("estimatedWaitDays"),
        }
    try:
        # Availability changes through the day: keep it fresh-ish
        return cached(("libby", key, norm_title(title), author_last(author)), 30 * 60, fetch)
    except Exception as e:
        return {"library": key, "status": "error", "note": str(e)[:120]}


# ── Hoopla ────────────────────────────────────────────────────────────
HOOPLA = "https://patron-api-gateway.hoopladigital.com/graphql"
HOOPLA_HEADERS = {
    "Content-Type": "application/json", "Accept": "application/json",
    "Origin": "https://www.hoopladigital.com", "Referer": "https://www.hoopladigital.com/",
    "apollographql-client-name": "hoopla-www", "app": "WWW", "device-version": "web",
}
HOOPLA_QUERIES = [
    """query FilterSearch($criteria: SearchCriteria!) {
         search(criteria: $criteria) { found hits { id title artistName kind { name } } } }""",
    """query FilterSearch($criteria: SearchCriteria!) {
         search(criteria: $criteria) { found hits { id title kind { name } } } }""",
]


def _hoopla_hits(q):
    last = None
    for query in HOOPLA_QUERIES:
        r = _post(HOOPLA, "hoopla", headers=HOOPLA_HEADERS, json={
            "operationName": "FilterSearch", "query": query,
            "variables": {"criteria": {"q": q, "availability": "ALL_TITLES",
                                       "pagination": {"page": 1, "pageSize": 24}}}})
        if r.status_code != 200:
            last = f"HTTP {r.status_code}"
            continue
        body = r.json()
        if body.get("errors"):
            last = body["errors"][0].get("message", "error")
            continue
        return ((body.get("data") or {}).get("search") or {}).get("hits") or []
    raise RuntimeError(f"Hoopla search failed: {last}")


def hoopla(title, author):
    link = ("https://www.hoopladigital.com/search?q="
            + quote(f"{main_title(title)} {author_last(author)}") + "&scope=everything&type=direct")

    def fetch():
        for q in _queries(title, author):
            for hit in _hoopla_hits(q):
                if ((hit.get("kind") or {}).get("name") or "").upper() != "AUDIOBOOK":
                    continue
                artist = hit.get("artistName")
                if titles_match(title, hit.get("title", "")) and (
                        artist is None or authors_match(author, [artist])):
                    return {"status": "available",
                            "url": f"https://www.hoopladigital.com/title/{hit.get('id')}"}
        return {"status": "not_found", "search_url": link}
    try:
        return cached(("hoopla", norm_title(title), author_last(author)), 3 * 24 * 3600, fetch)
    except Exception as e:
        return {"status": "unknown", "search_url": link, "note": str(e)[:120]}


# ── Audible ratings ───────────────────────────────────────────────────
AUDIBLE = "https://api.audible.com/1.0/catalog/products"


def audible(title, author):
    def fetch():
        r = _get(AUDIBLE, "audible", params={
            "title": main_title(title), "author": author, "num_results": 10,
            "products_sort_by": "Relevance",
            "response_groups": "contributors,product_attrs,product_desc,rating"})
        if r.status_code != 200:
            raise RuntimeError(f"Audible HTTP {r.status_code}")
        matches = [p for p in r.json().get("products") or []
                   if titles_match(title, p.get("title", ""))
                   and authors_match(author, [a.get("name", "") for a in p.get("authors") or []])]
        if not matches:
            return None
        matches.sort(key=lambda p: (p.get("language") or "english").lower() != "english")
        p = matches[0]
        rating = p.get("rating") or {}
        overall = rating.get("overall_distribution") or {}
        perf = rating.get("performance_distribution") or {}
        return {
            "rating": overall.get("display_average_rating") or overall.get("average_rating"),
            "rating_count": overall.get("num_ratings"),
            "narration_rating": perf.get("display_average_rating") or perf.get("average_rating"),
            "runtime_min": p.get("runtime_length_min"),
            "narrators": [n.get("name") for n in p.get("narrators") or []][:3],
        }
    try:
        return cached(("audible", norm_title(title), author_last(author)), 3 * 24 * 3600, fetch)
    except Exception:
        return None
