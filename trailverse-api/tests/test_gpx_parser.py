import asyncio
import os
import sys
import unittest
from unittest.mock import AsyncMock, patch

api_dir = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if api_dir not in sys.path:
    sys.path.insert(0, api_dir)

from gpx_parser import (
    GPXValidationError,
    MAX_GPX_BYTES,
    classify_trek_difficulty_and_points,
    compute_elevation_metrics,
    parse_and_analyze_gpx,
    parse_gpx_structure,
)

STRAVA_SAMPLE_GPX = b"""<?xml version="1.0" encoding="UTF-8"?>
<gpx creator="StravaGPX" version="1.1" xmlns="http://www.topografix.com/GPX/1/1">
  <metadata>
    <time>2026-10-15T05:30:00Z</time>
  </metadata>
  <trk>
    <name>Kalsubai Morning Ascent</name>
    <trkseg>
      <trkpt lat="19.6000" lon="73.7000">
        <ele>1100.0</ele>
        <time>2026-10-15T05:30:00Z</time>
      </trkpt>
      <trkpt lat="19.6050" lon="73.7050">
        <ele>1300.0</ele>
        <time>2026-10-15T06:00:00Z</time>
      </trkpt>
      <!-- Simulated stationary break for 15 minutes (900s > MAX_SEGMENT_GAP_SECS) -->
      <trkpt lat="19.6050" lon="73.7050">
        <ele>1301.0</ele>
        <time>2026-10-15T06:15:00Z</time>
      </trkpt>
      <trkpt lat="19.6100" lon="73.7100">
        <ele>1646.0</ele>
        <time>2026-10-15T06:45:00Z</time>
      </trkpt>
    </trkseg>
  </trk>
</gpx>
"""

NO_ELE_NO_TIME_GPX = b"""<?xml version="1.0" encoding="UTF-8"?>
<gpx version="1.1" xmlns="http://www.topografix.com/GPX/1/1">
  <rte>
    <name>Planned Alpine Route</name>
    <rtept lat="31.0" lon="78.1"/>
    <rtept lat="31.02" lon="78.12"/>
    <rtept lat="31.05" lon="78.15"/>
  </rte>
</gpx>
"""


class TestGPXParser(unittest.TestCase):
    def test_valid_strava_gpx_metrics_and_pause_exclusion(self):
        """Parses Strava GPX 1.1: extracts name, date, distance, elevation, moving vs elapsed time."""
        result = asyncio.run(parse_and_analyze_gpx(STRAVA_SAMPLE_GPX, fetch_missing_elevation=False))

        self.assertEqual(result["name"], "Kalsubai Morning Ascent")
        self.assertEqual(result["date"], "2026-10-15")
        self.assertEqual(result["point_count"], 4)
        self.assertEqual(result["max_elevation_m"], 1646)
        self.assertEqual(result["min_elevation_m"], 1100)
        self.assertEqual(result["elevation_gain_m"], 546)
        self.assertEqual(result["elevation_source"], "gpx")
        self.assertGreater(result["distance_km"], 1.0)
        # Elapsed is 75 mins (05:30 -> 06:45), moving excludes the 15-min rest stop -> ~60 mins
        self.assertEqual(result["elapsed_mins"], 75)
        self.assertEqual(result["moving_mins"], 60)
        self.assertEqual(len(result["track_preview"]), 4)
        self.assertEqual(len(result["gpx_hash"]), 64)

    def test_elevation_deadband_suppresses_gps_jitter(self):
        """Minor +/-2m GPS elevation oscillation should NOT accumulate false gain."""
        noisy = [1000.0, 1002.0, 999.0, 1001.5, 999.5, 1002.0, 1100.0]
        metrics = compute_elevation_metrics(noisy, deadband_m=4.0)
        self.assertEqual(metrics["elevation_gain_m"], 100)
        self.assertEqual(metrics["max_elevation_m"], 1100)

    def test_dem_fallback_when_no_ele_or_time(self):
        """Route GPX without <ele> or <time> falls back to Open-Meteo DEM and pace estimation."""
        with patch("gpx_parser.fetch_dem_elevations", new=AsyncMock(return_value=[2100.0, 2600.0, 3200.0])):
            result = asyncio.run(parse_and_analyze_gpx(NO_ELE_NO_TIME_GPX, fetch_missing_elevation=True))

        self.assertEqual(result["name"], "Planned Alpine Route")
        self.assertEqual(result["elevation_source"], "open-meteo-dem")
        self.assertEqual(result["max_elevation_m"], 3200)
        self.assertEqual(result["elevation_gain_m"], 1100)
        self.assertFalse(result["has_timestamps"])
        self.assertGreater(result["moving_mins"], 60)
        self.assertEqual(result["difficulty"], "Hard")

    def test_xxe_doctype_rejected(self):
        """GPX XML containing DOCTYPE or ENTITY declarations must be rejected."""
        malicious = b"""<?xml version="1.0"?>
        <!DOCTYPE foo [ <!ENTITY xxe SYSTEM "file:///etc/passwd"> ]>
        <gpx version="1.1"><trk><name>&xxe;</name></trk></gpx>"""
        with self.assertRaises(GPXValidationError):
            parse_gpx_structure(malicious)

    def test_oversized_or_non_gpx_rejected(self):
        """Non-GPX root, empty files, and >10MB files must raise GPXValidationError."""
        with self.assertRaises(GPXValidationError):
            parse_gpx_structure(b"")
        with self.assertRaises(GPXValidationError):
            parse_gpx_structure(b"<kml><Document/></kml>")
        with self.assertRaises(GPXValidationError):
            parse_gpx_structure(b"x" * (MAX_GPX_BYTES + 1))

    def test_multi_day_high_altitude_rewards_scale(self):
        """High-altitude multi-day treks earn scaled Trail Score bonuses over Easy day hikes."""
        easy_day = classify_trek_difficulty_and_points(distance_km=4.5, max_elevation_m=800, elevation_gain_m=300)
        kili = classify_trek_difficulty_and_points(distance_km=48.0, max_elevation_m=5895, elevation_gain_m=4000)

        self.assertEqual(easy_day["difficulty"], "Easy")
        self.assertEqual(easy_day["points_earned"], 10)

        self.assertEqual(kili["difficulty"], "Hard")
        # 30 base + 30 (>=4500m) + 25 (>=30km) + 10 (>=1500m gain) = 95 pts
        self.assertEqual(kili["points_earned"], 95)
        self.assertGreater(kili["points_earned"], easy_day["points_earned"])


if __name__ == "__main__":
    unittest.main()
