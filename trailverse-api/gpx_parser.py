"""
gpx_parser.py - Secure, zero-cost GPX 1.0/1.1 parser & telemetry analyzer for TrailVerse.

Supports exports from Strava, Garmin Connect, AllTrails, Wikiloc, and GPS watches.
Features:
  - XXE / DTD entity rejection and upload size limits
  - Per-segment 2D Haversine distance calculation with stationary drift filtering
  - Deadband hysteresis elevation gain/loss filtering (reduces GPS altitude jitter)
  - Free Open-Meteo DEM elevation fallback when GPX lacks <ele> tags
  - Moving time vs. elapsed time calculation (ignores rest stops & paused gaps)
  - Track downsampling for lightweight map preview and SHA-256 deduplication hash
  - Unified difficulty classification & multi-day/high-altitude Trail Score points
"""

from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import math
import re
import xml.etree.ElementTree as ET
from typing import Any

import httpx

MAX_GPX_BYTES = 10 * 1024 * 1024  # 10 MB limit
MIN_STEP_METERS = 1.5             # Ignore tiny GPS jitter steps < 1.5m
ELEVATION_DEADBAND_M = 4.0        # Hysteresis deadband to suppress raw GPS altitude noise
MIN_MOVING_SPEED_MPS = 0.35       # ~1.26 km/h minimum moving speed threshold
MAX_MOVING_SPEED_MPS = 6.0        # ~21.6 km/h cap to ignore accidental car/vehicle transit
MAX_SEGMENT_GAP_SECS = 1800.0     # Cap individual segment gap at 30 mins (ignores long pauses)
MAX_PREVIEW_POINTS = 100          # Max coordinates returned for mini-map preview
OPEN_METEO_ELEVATION_URL = "https://api.open-meteo.com/v1/elevation"

_DTD_PATTERN = re.compile(r"<!\s*(DOCTYPE|ENTITY)\b", re.IGNORECASE)


class GPXValidationError(ValueError):
    """Raised when an uploaded GPX payload is malformed, unsafe, or empty."""


def _local_tag(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def sanitize_text(val: str | None, max_len: int = 160) -> str:
    """Strip control characters, collapse whitespace, and cap string length."""
    if not val:
        return ""
    cleaned = re.sub(r"[\x00-\x1f\x7f]+", " ", str(val))
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned[:max_len]


def haversine_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """Great-circle distance between two WGS84 coordinates in meters."""
    r = 6371000.0
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    dphi = math.radians(lat2 - lat1)
    dlambda = math.radians(lon2 - lon1)
    a = (
        math.sin(dphi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(dlambda / 2.0) ** 2
    )
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _parse_iso_timestamp(ts_str: str | None) -> datetime | None:
    if not ts_str or not isinstance(ts_str, str):
        return None
    s = ts_str.strip()
    if not s:
        return None
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except ValueError:
        return None


def validate_safe_gpx_xml(raw_bytes: bytes) -> ET.Element:
    """Validate byte size, reject DTD/ENTITY declarations, and parse GPX XML root."""
    if not raw_bytes or not raw_bytes.strip():
        raise GPXValidationError("Uploaded GPX file is empty.")
    if len(raw_bytes) > MAX_GPX_BYTES:
        raise GPXValidationError("GPX file exceeds the 10 MB size limit.")

    try:
        xml_text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise GPXValidationError("GPX file must be valid UTF-8 XML.")

    if _DTD_PATTERN.search(xml_text):
        raise GPXValidationError("Unsafe XML DTD/ENTITY declarations are not permitted.")

    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise GPXValidationError(f"Malformed GPX XML: {exc}") from exc

    if _local_tag(root.tag).lower() != "gpx":
        raise GPXValidationError("Root XML element must be <gpx>.")
    return root


def _extract_point_tuple(pt_elem: ET.Element) -> dict[str, Any] | None:
    try:
        lat = float(pt_elem.attrib["lat"])
        lon = float(pt_elem.attrib["lon"])
    except (KeyError, TypeError, ValueError):
        return None

    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None

    ele: float | None = None
    time_dt: datetime | None = None
    for child in pt_elem:
        tag = _local_tag(child.tag).lower()
        if tag == "ele" and child.text:
            try:
                ele_val = float(child.text.strip())
                if -500.0 <= ele_val <= 9000.0:
                    ele = ele_val
            except ValueError:
                pass
        elif tag == "time" and child.text:
            time_dt = _parse_iso_timestamp(child.text)

    return {"lat": lat, "lon": lon, "ele": ele, "time": time_dt}


def compute_elevation_metrics(
    elevations: list[float], deadband_m: float = ELEVATION_DEADBAND_M
) -> dict[str, int]:
    """
    Compute min/max altitude and deadband-filtered elevation gain/loss.
    The hysteresis deadband prevents minor GPS altitude noise (+/-2m) from
    inflating cumulative vertical gain.
    """
    if not elevations:
        return {
            "min_elevation_m": 0,
            "max_elevation_m": 0,
            "elevation_gain_m": 0,
            "elevation_loss_m": 0,
        }

    anchor = elevations[0]
    gain = 0.0
    loss = 0.0
    for e in elevations[1:]:
        diff = e - anchor
        if diff >= deadband_m:
            gain += diff
            anchor = e
        elif diff <= -deadband_m:
            loss += -diff
            anchor = e

    return {
        "min_elevation_m": int(round(min(elevations))),
        "max_elevation_m": int(round(max(elevations))),
        "elevation_gain_m": int(round(gain)),
        "elevation_loss_m": int(round(loss)),
    }


def downsample_track(
    points: list[tuple[float, float]], max_points: int = MAX_PREVIEW_POINTS
) -> list[list[float]]:
    """Uniformly sample track coordinates while preserving start and end points."""
    if not points:
        return []
    if len(points) <= max_points:
        return [[round(lat, 6), round(lon, 6)] for lat, lon in points]

    step = (len(points) - 1) / (max_points - 1)
    sampled = []
    for i in range(max_points):
        idx = int(round(i * step))
        idx = min(max(idx, 0), len(points) - 1)
        lat, lon = points[idx]
        sampled.append([round(lat, 6), round(lon, 6)])
    return sampled


def compute_gpx_hash(
    all_points: list[dict[str, Any]], total_distance_km: float
) -> str:
    """Create deterministic SHA-256 fingerprint for duplicate GPX protection."""
    first = all_points[0]
    last = all_points[-1]
    start_ts = first["time"].isoformat() if first.get("time") else "no-time"
    payload = (
        f"{round(first['lat'], 4)}:{round(first['lon'], 4)}|"
        f"{round(last['lat'], 4)}:{round(last['lon'], 4)}|"
        f"{len(all_points)}|{round(total_distance_km, 2)}|{start_ts}"
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def classify_trek_difficulty_and_points(
    distance_km: float,
    max_elevation_m: float | None = None,
    elevation_gain_m: float | None = None,
    explicit_difficulty: str | None = None,
) -> dict[str, Any]:
    """
    Classify trail difficulty and calculate Trail Score reward consistently
    across both GPX uploads and manual entries.

    Rewards multi-day distance and high-altitude elevation / vertical gain:
      - Base points: Easy=10, Medium=20, Hard=30
      - Altitude bonus: >=4500m (+30), >=3000m (+20), >=1500m (+10)
      - Distance bonus: >=30km (+25), >=15km (+15), >=10km (+5)
      - Vertical gain bonus: >=1500m (+10), >=800m (+5)
    """
    dist = max(0.0, float(distance_km or 0.0))
    elev = float(max_elevation_m or 0.0)
    gain = float(elevation_gain_m or 0.0)

    if explicit_difficulty and explicit_difficulty.capitalize() in (
        "Easy",
        "Medium",
        "Moderate",
        "Hard",
    ):
        norm = explicit_difficulty.capitalize()
        difficulty = "Medium" if norm == "Moderate" else norm
    else:
        if elev >= 3000 or gain >= 1000 or dist >= 15.0:
            difficulty = "Hard"
        elif elev >= 1200 or gain >= 450 or dist >= 8.0:
            difficulty = "Medium"
        else:
            difficulty = "Easy"

    base_points = {"Easy": 10, "Medium": 20, "Hard": 30}.get(difficulty, 10)

    altitude_bonus = 30 if elev >= 4500 else 20 if elev >= 3000 else 10 if elev >= 1500 else 0
    distance_bonus = 25 if dist >= 30.0 else 15 if dist >= 15.0 else 5 if dist >= 10.0 else 0
    gain_bonus = 10 if gain >= 1500 else 5 if gain >= 800 else 0

    total_points = base_points + altitude_bonus + distance_bonus + gain_bonus

    return {
        "difficulty": difficulty,
        "points_earned": total_points,
        "points_breakdown": {
            "base": base_points,
            "altitude_bonus": altitude_bonus,
            "distance_bonus": distance_bonus,
            "gain_bonus": gain_bonus,
        },
    }


async def fetch_dem_elevations(coords: list[tuple[float, float]]) -> list[float] | None:
    """
    Batch-fetch ground elevations (in meters) from free Open-Meteo Elevation API
    when a GPX file omits <ele> tags. Caps at 100 sample coordinates per call.
    """
    if not coords:
        return None

    # Sample up to 100 evenly spaced points
    sample = coords
    if len(coords) > MAX_PREVIEW_POINTS:
        step = (len(coords) - 1) / (MAX_PREVIEW_POINTS - 1)
        sample = [coords[int(round(i * step))] for i in range(MAX_PREVIEW_POINTS)]

    lats = ",".join(f"{lat:.5f}" for lat, _ in sample)
    lons = ",".join(f"{lon:.5f}" for _, lon in sample)

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(
                OPEN_METEO_ELEVATION_URL,
                params={"latitude": lats, "longitude": lons},
            )
        if resp.status_code != 200:
            return None
        elevations = resp.json().get("elevation", [])
        valid = [float(v) for v in elevations if isinstance(v, (int, float))]
        return valid if valid else None
    except Exception:
        return None


def parse_gpx_structure(raw_bytes: bytes) -> dict[str, Any]:
    """
    Synchronously parse GPX XML bytes into cleaned track segments, metadata,
    distance, timing, and elevation arrays (before optional async DEM enrichment).
    """
    root = validate_safe_gpx_xml(raw_bytes)

    metadata_name = ""
    track_names: list[str] = []
    segments: list[list[dict[str, Any]]] = []

    for child in root:
        tag = _local_tag(child.tag).lower()
        if tag == "metadata":
            for meta_child in child:
                if _local_tag(meta_child.tag).lower() == "name" and meta_child.text:
                    metadata_name = sanitize_text(meta_child.text)
        elif tag == "trk":
            for trk_child in child:
                t_tag = _local_tag(trk_child.tag).lower()
                if t_tag == "name" and trk_child.text:
                    track_names.append(sanitize_text(trk_child.text))
                elif t_tag == "trkseg":
                    seg_pts = []
                    for pt_elem in trk_child:
                        if _local_tag(pt_elem.tag).lower() == "trkpt":
                            pt = _extract_point_tuple(pt_elem)
                            if pt:
                                seg_pts.append(pt)
                    if seg_pts:
                        segments.append(seg_pts)
        elif tag == "rte":
            rte_pts = []
            for rte_child in child:
                r_tag = _local_tag(rte_child.tag).lower()
                if r_tag == "name" and rte_child.text and not track_names:
                    track_names.append(sanitize_text(rte_child.text))
                elif r_tag == "rtept":
                    pt = _extract_point_tuple(rte_child)
                    if pt:
                        rte_pts.append(pt)
            if rte_pts:
                segments.append(rte_pts)

    # Fallback to standalone waypoints if no track/route segments exist
    if not segments:
        wpts = []
        for child in root:
            if _local_tag(child.tag).lower() == "wpt":
                pt = _extract_point_tuple(child)
                if pt:
                    wpts.append(pt)
        if len(wpts) >= 2:
            segments.append(wpts)

    all_points = [pt for seg in segments for pt in seg]
    if len(all_points) < 2:
        raise GPXValidationError(
            "GPX file must contain at least 2 valid GPS track/route points."
        )

    # Distance & moving/elapsed duration across segments
    total_distance_m = 0.0
    moving_secs = 0.0
    all_times: list[datetime] = []
    coord_pairs: list[tuple[float, float]] = []
    raw_elevations: list[float] = []

    for seg in segments:
        prev: dict[str, Any] | None = None
        for pt in seg:
            coord_pairs.append((pt["lat"], pt["lon"]))
            if pt["ele"] is not None:
                raw_elevations.append(pt["ele"])
            if pt["time"] is not None:
                all_times.append(pt["time"])

            if prev is not None:
                step_m = haversine_meters(prev["lat"], prev["lon"], pt["lat"], pt["lon"])
                if step_m >= MIN_STEP_METERS:
                    total_distance_m += step_m

                if prev["time"] is not None and pt["time"] is not None:
                    dt = (pt["time"] - prev["time"]).total_seconds()
                    if 0.0 < dt <= MAX_SEGMENT_GAP_SECS:
                        speed_mps = step_m / dt
                        if MIN_MOVING_SPEED_MPS <= speed_mps <= MAX_MOVING_SPEED_MPS:
                            moving_secs += dt

            prev = pt

    distance_km = round(total_distance_m / 1000.0, 2)

    elapsed_mins = 0
    moving_mins = 0
    trek_date = datetime.now(timezone.utc).date().isoformat()
    has_timestamps = len(all_times) >= 2

    if all_times:
        all_times.sort()
        trek_date = all_times[0].date().isoformat()
    if has_timestamps:
        elapsed_secs = max(0.0, (all_times[-1] - all_times[0]).total_seconds())
        elapsed_mins = max(1, int(round(elapsed_secs / 60.0)))
        moving_mins = max(1, int(round(moving_secs / 60.0))) if moving_secs > 0 else elapsed_mins

    # Summit coordinate (highest <ele> point, or midpoint fallback)
    pts_with_ele = [p for p in all_points if p["ele"] is not None]
    if pts_with_ele:
        summit_pt = max(pts_with_ele, key=lambda p: p["ele"])
    else:
        summit_pt = all_points[len(all_points) // 2]

    inferred_name = (track_names[0] if track_names else metadata_name) or ""

    return {
        "name": inferred_name,
        "date": trek_date,
        "has_timestamps": has_timestamps,
        "has_elevation": len(raw_elevations) >= 2,
        "point_count": len(all_points),
        "segment_count": len(segments),
        "distance_km": distance_km,
        "moving_mins": moving_mins,
        "elapsed_mins": elapsed_mins,
        "raw_elevations": raw_elevations,
        "coord_pairs": coord_pairs,
        "start_coord": {"lat": round(all_points[0]["lat"], 6), "lon": round(all_points[0]["lon"], 6)},
        "end_coord": {"lat": round(all_points[-1]["lat"], 6), "lon": round(all_points[-1]["lon"], 6)},
        "summit_coord": {"lat": round(summit_pt["lat"], 6), "lon": round(summit_pt["lon"], 6)},
        "track_preview": downsample_track(coord_pairs),
        "gpx_hash": compute_gpx_hash(all_points, distance_km),
    }


async def parse_and_analyze_gpx(
    raw_bytes: bytes, fetch_missing_elevation: bool = True
) -> dict[str, Any]:
    """
    Full GPX analyzer pipeline:
      1. Parse & validate XML trackpoints
      2. Compute elevation metrics (or batch-fetch DEM elevation from Open-Meteo if absent)
      3. Estimate moving duration if GPX lacks timestamps (~3.5 km/h hiking pace)
      4. Compute gradient, difficulty tier, and Trail Score reward
    """
    parsed = parse_gpx_structure(raw_bytes)
    elevations = parsed["raw_elevations"]
    elevation_source = "gpx"

    if len(elevations) < 2 and fetch_missing_elevation:
        dem = await fetch_dem_elevations(parsed["coord_pairs"])
        if dem and len(dem) >= 2:
            elevations = dem
            elevation_source = "open-meteo-dem"

    elev_metrics = compute_elevation_metrics(elevations)
    distance_km = parsed["distance_km"]

    # If GPX lacks timestamps (e.g., planned GPX route), estimate at ~3.5 km/h hiking pace + climb time
    moving_mins = parsed["moving_mins"]
    elapsed_mins = parsed["elapsed_mins"]
    if not parsed["has_timestamps"]:
        est_hours = (distance_km / 3.5) + (elev_metrics["elevation_gain_m"] / 600.0)
        moving_mins = max(15, int(round(est_hours * 60.0)))
        elapsed_mins = moving_mins

    # Gradient (m/km) using gain over distance when available, falling back to max elevation
    basis_elev = elev_metrics["elevation_gain_m"] or elev_metrics["max_elevation_m"]
    gradient = round(basis_elev / distance_km, 1) if distance_km > 0 else 0.0

    scoring = classify_trek_difficulty_and_points(
        distance_km=distance_km,
        max_elevation_m=elev_metrics["max_elevation_m"],
        elevation_gain_m=elev_metrics["elevation_gain_m"],
    )

    return {
        "name": parsed["name"],
        "date": parsed["date"],
        "has_timestamps": parsed["has_timestamps"],
        "elevation_source": elevation_source,
        "point_count": parsed["point_count"],
        "segment_count": parsed["segment_count"],
        "distance_km": distance_km,
        "moving_mins": moving_mins,
        "elapsed_mins": elapsed_mins,
        "min_elevation_m": elev_metrics["min_elevation_m"],
        "max_elevation_m": elev_metrics["max_elevation_m"],
        "elevation_gain_m": elev_metrics["elevation_gain_m"],
        "elevation_loss_m": elev_metrics["elevation_loss_m"],
        "gradient_m_per_km": gradient,
        "difficulty": scoring["difficulty"],
        "points_earned": scoring["points_earned"],
        "points_breakdown": scoring["points_breakdown"],
        "start_coord": parsed["start_coord"],
        "end_coord": parsed["end_coord"],
        "summit_coord": parsed["summit_coord"],
        "track_preview": parsed["track_preview"],
        "gpx_hash": parsed["gpx_hash"],
    }
