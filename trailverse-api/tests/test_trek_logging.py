import os
import sys
import tempfile
import unittest
from unittest.mock import AsyncMock, patch

from fastapi.testclient import TestClient

api_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if api_dir not in sys.path:
    sys.path.insert(0, api_dir)

import main  # noqa: E402


STRAVA_GPX_KALSUBAI = b"""<?xml version="1.0" encoding="UTF-8"?>
<gpx creator="StravaGPX" version="1.1" xmlns="http://www.topografix.com/GPX/1/1">
  <trk>
    <name>Morning Hike near Kalsubai</name>
    <trkseg>
      <trkpt lat="19.6010" lon="73.7090"><ele>1100.0</ele><time>2026-10-18T06:00:00Z</time></trkpt>
      <trkpt lat="19.6020" lon="73.7100"><ele>1400.0</ele><time>2026-10-18T06:30:00Z</time></trkpt>
      <trkpt lat="19.6012" lon="73.7092"><ele>1646.0</ele><time>2026-10-18T07:10:00Z</time></trkpt>
    </trkseg>
  </trk>
</gpx>
"""

PRIVATE_GLOBAL_GPX = b"""<?xml version="1.0" encoding="UTF-8"?>
<gpx creator="Garmin" version="1.1" xmlns="http://www.topografix.com/GPX/1/1">
  <trk>
    <name>Kilimanjaro Machame Summit Push</name>
    <trkseg>
      <trkpt lat="-3.0760" lon="37.3500"><ele>4600.0</ele><time>2026-11-01T00:00:00Z</time></trkpt>
      <trkpt lat="-3.0720" lon="37.3530"><ele>5200.0</ele><time>2026-11-01T02:00:00Z</time></trkpt>
      <trkpt lat="-3.0674" lon="37.3556"><ele>5895.0</ele><time>2026-11-01T04:30:00Z</time></trkpt>
    </trkseg>
  </trk>
</gpx>
"""


class FakeResult:
    def __init__(self, data=None):
        self.data = data or []


class InMemoryQuery:
    def __init__(self, db_store: dict, table_name: str):
        self.db_store = db_store
        self.table_name = table_name
        self._op = "select"
        self._payload = None
        self._filters = []
        self._limit = None

    def select(self, *args, **kwargs):
        self._op = "select"
        return self

    def insert(self, payload):
        self._op = "insert"
        self._payload = payload
        return self

    def update(self, payload):
        self._op = "update"
        self._payload = payload
        return self

    def eq(self, col, val):
        self._filters.append(("eq", col, val))
        return self

    def ilike(self, col, val):
        self._filters.append(("ilike", col, val))
        return self

    def or_(self, *args, **kwargs):
        return self

    def order(self, *args, **kwargs):
        return self

    def limit(self, n):
        self._limit = n
        return self

    def _matches(self, row: dict) -> bool:
        for op, col, val in self._filters:
            rv = row.get(col)
            if op == "eq" and rv != val:
                return False
            if op == "ilike" and str(rv or "").lower() != str(val or "").lower():
                return False
        return True

    def execute(self):
        rows = self.db_store[self.table_name]
        if self._op == "select":
            matched = []
            for r in rows:
                if self._matches(r):
                    copy_r = dict(r)
                    # Simulate simple foreign-key join for user_treks -> treks
                    if self.table_name == "user_treks":
                        trek = next((t for t in self.db_store["treks"] if t["id"] == r.get("trek_id")), None)
                        copy_r["treks"] = trek
                    matched.append(copy_r)
            if self._limit is not None:
                matched = matched[: self._limit]
            return FakeResult(matched)

        if self._op == "insert":
            new_row = dict(self._payload)
            new_row.setdefault("id", f"{self.table_name}-{len(rows) + 1}")
            rows.append(new_row)
            return FakeResult([new_row])

        if self._op == "update":
            updated = []
            for r in rows:
                if self._matches(r):
                    r.update(self._payload)
                    updated.append(dict(r))
            return FakeResult(updated)

        return FakeResult([])


class InMemorySupabase:
    def __init__(self, initial_data=None):
        self.db_store = initial_data or {
            "users": [],
            "treks": [],
            "user_treks": [],
            "user_badges": [],
        }

    def table(self, table_name: str):
        return InMemoryQuery(self.db_store, table_name)


class TestTrekLoggingAndGPX(unittest.TestCase):
    def setUp(self):
        self.tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
        self.tmp_db.close()
        self.orig_db_path = main.EXPENSES_DB_PATH
        self.orig_supabase = main.supabase

        main.EXPENSES_DB_PATH = self.tmp_db.name
        main.init_expenses_db()

        self.fake_db = InMemorySupabase({
            "users": [
                {
                    "id": "u-1",
                    "name": "Varada",
                    "username": "varada",
                    "city": "Pune",
                    "bio": "",
                    "trail_score": 0,
                    "rank": "Beginner",
                    "photo": None,
                    "created_at": "2026-01-01T00:00:00Z",
                }
            ],
            "treks": [
                {
                    "id": "t-kalsubai",
                    "name": "Kalsubai",
                    "difficulty": "Hard",
                    "distance_km": 6.6,
                    "location": "Bhandardara, Maharashtra",
                    "elevation_m": 1646,
                    "lat": 19.6012,
                    "lon": 73.7092,
                    "state": "Maharashtra",
                }
            ],
            "user_treks": [],
            "user_badges": [],
        })
        main.supabase = self.fake_db
        main._search_cache.clear()
        self.client = TestClient(main.app)

    def tearDown(self):
        main.EXPENSES_DB_PATH = self.orig_db_path
        main.supabase = self.orig_supabase
        main._search_cache.clear()
        if os.path.exists(self.tmp_db.name):
            os.unlink(self.tmp_db.name)

    def test_analyze_gpx_matches_curated_trek_and_rejects_bad_file(self):
        # Reject non-.gpx extension
        bad_resp = self.client.post(
            "/treks/gpx/analyze",
            files={"file": ("notes.txt", b"hello", "text/plain")},
        )
        self.assertEqual(bad_resp.status_code, 400)

        # Valid GPX matching Kalsubai by name & coordinates
        resp = self.client.post(
            "/treks/gpx/analyze",
            files={"file": ("kalsubai.gpx", STRAVA_GPX_KALSUBAI, "application/gpx+xml")},
            data={"username": "varada"},
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        body = resp.json()
        self.assertIsNotNone(body["matched_trek"])
        self.assertEqual(body["suggested_name"], "Kalsubai")
        self.assertFalse(body["already_logged"])
        self.assertEqual(body["analysis"]["max_elevation_m"], 1646)
        self.assertGreater(body["analysis"]["points_earned"], 0)
        self.assertIsNotNone(body["personalized_risk"])

    def test_private_gpx_trek_logged_privately_with_scaled_points_and_duplicate_guard(self):
        # Step 1: Analyze private global GPX (Kilimanjaro not in curated DB)
        with patch("main._reverse_geocode_summit", new=AsyncMock(return_value=("Kilimanjaro", "Kilimanjaro, Tanzania", "Kilimanjaro"))):
            analyze_resp = self.client.post(
                "/treks/gpx/analyze",
                files={"file": ("kili.gpx", PRIVATE_GLOBAL_GPX, "application/gpx+xml")},
                data={"username": "varada"},
            )
        self.assertEqual(analyze_resp.status_code, 200, analyze_resp.text)
        analysis = analyze_resp.json()["analysis"]
        self.assertIsNone(analyze_resp.json()["matched_trek"])
        self.assertEqual(analysis["max_elevation_m"], 5895)

        # Step 2: Log private GPX trek (with high-altitude & gain bonuses)
        log_payload = {
            "username": "varada",
            "trek_name": analysis["name"],
            "date": analysis["date"],
            "duration_mins": analysis["moving_mins"],
            "moving_mins": analysis["moving_mins"],
            "distance_km": 48.0,  # Multi-day full trek override / custom entry
            "elevation_m": analysis["max_elevation_m"],
            "elevation_gain_m": analysis["elevation_gain_m"],
            "difficulty": analysis["difficulty"],
            "location": "Kilimanjaro, Tanzania",
            "state": "Kilimanjaro",
            "review": "Incredible summit night!",
            "lat": analysis["summit_coord"]["lat"],
            "lon": analysis["summit_coord"]["lon"],
            "log_source": "gpx",
            "gpx_hash": analysis["gpx_hash"],
            "track_preview": analysis["track_preview"],
        }
        log_resp = self.client.post("/treks/log", json=log_payload)
        self.assertEqual(log_resp.status_code, 200, log_resp.text)
        log_data = log_resp.json()

        self.assertTrue(log_data["is_private_trail"])
        self.assertEqual(log_data["log_source"], "gpx")
        # 30 base + 30 (>=4500m) + 25 (>=30km) + 5 (>=800m gain) = 90 pts
        self.assertEqual(log_data["points_earned"], 90)
        self.assertEqual(log_data["new_trail_score"], 90)

        # Public curated treks catalog MUST remain untouched (private to user's profile only)
        self.assertEqual(len(self.fake_db.db_store["treks"]), 1)
        public_treks_resp = self.client.get("/treks")
        self.assertEqual(len(public_treks_resp.json()), 1)

        # User's own profile & dashboard MUST include the private GPX trek
        profile_resp = self.client.get("/users/varada")
        self.assertEqual(profile_resp.status_code, 200)
        history = profile_resp.json()["trek_history"]
        self.assertEqual(len(history), 1)
        self.assertTrue(history[0]["is_private_trail"])
        self.assertEqual(history[0]["treks"]["name"], "Kilimanjaro Machame Summit Push")
        self.assertEqual(history[0]["treks"]["distance_km"], 48.0)

        # Duplicate GPX upload MUST be blocked with 409 Conflict
        dup_resp = self.client.post("/treks/log", json=log_payload)
        self.assertEqual(dup_resp.status_code, 409)

    def test_manual_private_trek_and_curated_trek_logging(self):
        # Manual log for custom private trail
        manual_private = self.client.post(
            "/treks/log",
            json={
                "username": "varada",
                "trek_name": "Kedarkantha Winter Trek",
                "date": "2026-11-12",
                "duration_mins": 420,
                "distance_km": 20.0,
                "elevation_m": 3810,
                "location": "Sankri, Uttarakhand",
                "state": "Uttarakhand",
                "review": "Snowy ridge climb",
                "log_source": "manual",
            },
        )
        self.assertEqual(manual_private.status_code, 200, manual_private.text)
        mp_data = manual_private.json()
        self.assertTrue(mp_data["is_private_trail"])
        self.assertEqual(mp_data["difficulty"], "Hard")
        # 30 base + 20 (>=3000m) + 15 (>=15km) = 65 pts
        self.assertEqual(mp_data["points_earned"], 65)

        # Manual log for curated Kalsubai trek
        curated_resp = self.client.post(
            "/treks/log",
            json={
                "username": "varada",
                "trek_name": "Kalsubai",
                "date": "2026-11-15",
                "duration_mins": 210,
                "review": "Classic Sahyadri climb",
                "log_source": "manual",
            },
        )
        self.assertEqual(curated_resp.status_code, 200, curated_resp.text)
        c_data = curated_resp.json()
        self.assertFalse(c_data["is_private_trail"])
        # 30 base + 10 (>=1500m Kalsubai 1646m) = 40 pts -> total 65 + 40 = 105
        self.assertEqual(c_data["points_earned"], 40)
        self.assertEqual(c_data["new_trail_score"], 105)
        self.assertEqual(len(self.fake_db.db_store["user_treks"]), 1)


if __name__ == "__main__":
    unittest.main()
