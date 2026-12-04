"""Offline tests (no network): python -m unittest test_app"""
import unittest
from unittest import mock

import app as appmod
import lookups


class Resp:
    def __init__(self, payload, status=200):
        self.status_code, self._p = status, payload

    def json(self):
        return self._p


def fake_get(url, timeout=None, params=None, **kw):
    params = params or {}
    if url.endswith("/v2/libraries/minuteman"):
        return Resp({"name": "Minuteman Library Network"})
    if url.endswith("/v2/libraries/nope"):
        return Resp({}, 404)
    if "thunder.api.overdrive.com" in url:
        q = params["query"]
        if q.startswith("The Women"):
            return Resp({"items": [
                {"id": 1, "title": "The Women", "type": {"id": "ebook"}, "creators": [{"name": "Kristin Hannah"}], "isAvailable": True},
                {"id": 2, "title": "The Women", "type": {"id": "audiobook"}, "creators": [{"name": "Kristin Hannah"}],
                 "isAvailable": False, "holdsCount": 120, "ownedCopies": 30, "estimatedWaitDays": 56}]})
        if q.startswith("Project Hail Mary"):
            return Resp({"items": [{"id": 3, "title": "Project Hail Mary", "type": {"id": "audiobook"},
                                    "creators": [{"name": "Andy Weir"}], "isAvailable": True}]})
        return Resp({"items": []})
    if "api.audible.com" in url:
        assert "rating" in params["response_groups"] and "product_desc" in params["response_groups"]
        return Resp({"products": [{
            "asin": "B1", "title": params["title"], "language": "english",
            "authors": [{"name": params["author"]}],
            "rating": {"overall_distribution": {"display_average_rating": "4.8", "num_ratings": 61000},
                       "performance_distribution": {"display_average_rating": "4.9"}}}]})
    raise AssertionError(url)


def fake_post(url, timeout=None, json=None, **kw):
    q = json["variables"]["criteria"]["q"]
    hits = [{"id": 9, "title": "Project Hail Mary", "artistName": "Andy Weir", "kind": {"name": "AUDIOBOOK"}}] \
        if q.startswith("Project Hail Mary") else []
    return Resp({"data": {"search": {"found": len(hits), "hits": hits}}})


class Lookups(unittest.TestCase):
    def setUp(self):
        lookups._cache.clear()
        p1 = mock.patch.object(lookups._session, "get", side_effect=fake_get)
        p2 = mock.patch.object(lookups._session, "post", side_effect=fake_post)
        p3 = mock.patch.object(lookups, "_throttle")
        self.get = p1.start(); p2.start(); p3.start()
        self.addCleanup(mock.patch.stopall)

    def test_libby_hold_ignores_ebook(self):
        r = lookups.libby("minuteman", "The Women", "Kristin Hannah")
        self.assertEqual((r["status"], r["holds"], r["wait_days"]), ("hold", 120, 56))

    def test_libby_available_and_cached(self):
        lookups.libby("minuteman", "Project Hail Mary", "Andy Weir")
        n = self.get.call_count
        r = lookups.libby("minuteman", "Project Hail Mary", "Andy Weir")
        self.assertEqual(r["status"], "available")
        self.assertEqual(self.get.call_count, n)  # second call came from cache

    def test_hoopla(self):
        self.assertEqual(lookups.hoopla("Project Hail Mary", "Andy Weir")["status"], "available")
        self.assertEqual(lookups.hoopla("The Women", "Kristin Hannah")["status"], "not_found")

    def test_audible_rating(self):
        a = lookups.audible("The Women", "Kristin Hannah")
        self.assertEqual((a["rating"], a["rating_count"], a["narration_rating"]), ("4.8", 61000, "4.9"))

    def test_library_info(self):
        self.assertEqual(lookups.library_info("minuteman")["name"], "Minuteman Library Network")
        self.assertIsNone(lookups.library_info("nope"))
        self.assertIsNone(lookups.library_info("../etc"))


class Api(unittest.TestCase):
    def setUp(self):
        lookups._cache.clear()
        appmod._usage.clear()
        mock.patch.object(lookups._session, "get", side_effect=fake_get).start()
        mock.patch.object(lookups._session, "post", side_effect=fake_post).start()
        mock.patch.object(lookups, "_throttle").start()
        self.addCleanup(mock.patch.stopall)
        self.c = appmod.app.test_client()

    def test_check(self):
        r = self.c.post("/api/check", json={"libraries": ["minuteman"], "books": [
            {"id": "1", "title": "Project Hail Mary", "author": "Andy Weir"},
            {"id": "2", "title": "The Women", "author": "Kristin Hannah"}]})
        self.assertEqual(r.status_code, 200)
        res = {x["id"]: x for x in r.get_json()["results"]}
        self.assertEqual(res["1"]["libby"][0]["status"], "available")
        self.assertEqual(res["1"]["hoopla"]["status"], "available")
        self.assertEqual(res["2"]["libby"][0]["status"], "hold")
        self.assertEqual(res["2"]["audible"]["rating"], "4.8")

    def test_validation(self):
        self.assertEqual(self.c.post("/api/check", json={"books": []}).status_code, 400)
        many = [{"id": str(i), "title": "X", "author": "Y"} for i in range(11)]
        self.assertEqual(self.c.post("/api/check", json={"books": many}).status_code, 400)

    def test_rate_limit(self):
        with mock.patch.object(appmod, "HOURLY_LIMIT", 3):
            body = {"libraries": [], "books": [{"id": "1", "title": "Project Hail Mary", "author": "Andy Weir"}] * 2}
            self.assertEqual(self.c.post("/api/check", json=body).status_code, 200)
            self.assertEqual(self.c.post("/api/check", json=body).status_code, 429)

    def test_transfer(self):
        body = {"books": [{"id": "1", "title": "Project Hail Mary", "author": "Andy Weir", "notes": "secret"}],
                "settings": {"libraries": [{"key": "minuteman", "name": "Minuteman"}, {"key": "../bad"}],
                             "catalog": "westwood.minlib.net"}}
        r = self.c.post("/api/transfer", json=body, base_url="https://example.onrender.com",
                        headers={"X-Forwarded-Proto": "https"})
        self.assertEqual(r.status_code, 200)
        j = r.get_json()
        self.assertRegex(j["code"], r"^[A-Z2-9]{6}$")
        self.assertTrue(j["url"].startswith("https://example.onrender.com/#import="))
        self.assertIn("<svg", j["qr_svg"])
        got = self.c.get(f"/api/transfer/{j['code'].lower()}").get_json()
        self.assertEqual(got["books"][0]["title"], "Project Hail Mary")
        self.assertNotIn("notes", got["books"][0])                      # only known fields kept
        self.assertEqual([l["key"] for l in got["settings"]["libraries"]], ["minuteman"])
        self.assertEqual(self.c.get("/api/transfer/ZZZZZZ").status_code, 404)
        with mock.patch.object(appmod.time, "time", return_value=appmod.time.time() + 31 * 60):
            self.assertEqual(self.c.get(f"/api/transfer/{j['code']}").status_code, 404)  # expired

    def test_static_only_whitelisted(self):
        self.assertEqual(self.c.get("/").status_code, 200)
        self.assertEqual(self.c.get("/manifest.webmanifest").status_code, 200)
        self.assertEqual(self.c.get("/app.py").status_code, 404)
        self.assertEqual(self.c.get("/lookups.py").status_code, 404)


if __name__ == "__main__":
    unittest.main()
