"""Source 2: hourly cloud cover from the Open-Meteo Historical Forecast API at the 8 governorate points.

One request per calendar month holds all 8 points (several coordinates in one request).
Times are requested in UTC so they match the Sentinel-2 acquisition times.
"""
import json
import logging
from datetime import datetime, timedelta, timezone

import pandas as pd

from src.config import OPEN_METEO_URL, RAW
from src.extract import manifest
from src.web import make_session, pause

log = logging.getLogger(__name__)


def points_file(path):
    """Return the sidecar path that maps response locations to governorates."""
    return path.with_name(path.stem + ".points.json")


def month_chunks(start, end):
    """Split [start, end] (dates) into calendar-month pieces."""
    chunks, current = [], start
    while current <= end:
        next_month = (current.replace(day=1) + timedelta(days=32)).replace(day=1)
        chunks.append((current, min(end, next_month - timedelta(days=1))))
        current = next_month
    return chunks


def extract(run_id, points, start, end, session=None):
    """Download hourly cloud cover for every point between two dates; save each response untouched."""
    session = session or make_session()
    # Only complete past UTC days are requested, so images acquired today get their weather on the next run.
    end = min(end, datetime.now(timezone.utc).date() - timedelta(days=1))
    out_dir = RAW / "open_meteo" / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    files = []
    for chunk_start, chunk_end in month_chunks(start, end):
        params = {
            "latitude": ",".join(str(v) for v in points["lat"]),
            "longitude": ",".join(str(v) for v in points["lon"]),
            "start_date": chunk_start.isoformat(),
            "end_date": chunk_end.isoformat(),
            "hourly": "cloud_cover",
            "timezone": "UTC",
        }
        r = session.get(OPEN_METEO_URL, params=params, timeout=120)
        r.raise_for_status()
        data = r.json()
        locations = data if isinstance(data, list) else [data]     # several points return a list
        path = out_dir / f"cloud_cover_{chunk_start:%Y-%m}.json"
        path.write_bytes(r.content)                 # the response body exactly as received
        # which governorate each location of the response belongs to (same order as the request); the
        # staging step checks the returned coordinates against these points instead of trusting the order
        points_file(path).write_text(json.dumps({"adm1_pcode": list(points["adm1_pcode"]),
                                                 "lat": [float(v) for v in points["lat"]],
                                                 "lon": [float(v) for v in points["lon"]]}))
        n_rows = sum(len(loc["hourly"]["time"]) for loc in locations)
        manifest.record("open_meteo", r.url, path, n_rows, run_id, params=params, status=r.status_code)
        files.append(path)
        log.info("Open-Meteo %s..%s: %d hourly rows for %d points", chunk_start, chunk_end, n_rows, len(locations))
        pause()
    return files


def date_range_of(items_frame):
    """The acquisition dates the weather must cover."""
    dates = pd.to_datetime(items_frame["acquired"], utc=True).dt.date
    return dates.min(), dates.max()
