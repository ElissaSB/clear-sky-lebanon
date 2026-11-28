"""Source 1: Sentinel-2 L2A items over Lebanon from the Earth Search STAC API (incremental).

Incremental logic (approved proposal):
- the watermark is the latest `created` time (when Earth Search indexed an item) we have already loaded;
- each run asks for items with created >= watermark - 2 days (overlap window: items indexed late or
  re-indexed are read again; the staging table upserts by id, so nothing is duplicated);
- the first run has no watermark and backfills a date range (six months, or one month for the pilot);
- the new watermark is saved by run_pipeline.py only after the items are loaded into the database,
  so a run that fails half way is simply read again next time.
Earth Search ignores CQL2 filters silently, so the filter uses the STAC "query" extension.
"""
import json
import logging
from datetime import datetime, timedelta, timezone

from src.config import (BACKFILL_MONTHS, COLLECTION, EARTH_SEARCH_URL, LEBANON_BBOX, MAX_PAGES, OVERLAP_DAYS,
                        PAGE_SIZE, RAW, STATE)
from src.extract import manifest
from src.web import make_session, pause

log = logging.getLogger(__name__)
WATERMARK_FILE = STATE / "earth_search_watermark.json"


def read_watermark():
    if WATERMARK_FILE.exists():
        return json.loads(WATERMARK_FILE.read_text())["created"]
    return None


def save_watermark(created_iso, run_id):
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = WATERMARK_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"created": created_iso, "run_id": run_id,
                               "saved_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}))
    tmp.replace(WATERMARK_FILE)   # atomic: a crash never leaves a half-written watermark


def parse_time(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def to_iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_request(start=None, end=None, watermark=None, now=None):
    """The search body. Pilot/backfill: acquisition dates start..end. Incremental: created >= watermark - overlap."""
    now = now or datetime.now(timezone.utc)
    body = {"collections": [COLLECTION], "bbox": LEBANON_BBOX, "limit": PAGE_SIZE,
            "sortby": [{"field": "properties.created", "direction": "asc"}]}
    if start and end:
        body["datetime"] = f"{start}T00:00:00Z/{end}T23:59:59Z"
    else:
        window_start = now - timedelta(days=31 * BACKFILL_MONTHS)
        body["datetime"] = f"{to_iso(window_start)}/{to_iso(now)}"
        if watermark:
            since = parse_time(watermark) - timedelta(days=OVERLAP_DAYS)
            body["query"] = {"created": {"gte": to_iso(since)}}
    return body


def next_request(data, body):
    """Return (url, body) for the next page, or None on the last page."""
    links = [link for link in data.get("links", []) if link.get("rel") == "next"]
    if not links or not data.get("features"):
        return None
    link = links[0]
    next_body = {**body, **link.get("body", {})} if link.get("merge") else link.get("body", body)
    return link["href"], next_body


def extract(run_id, start=None, end=None, session=None):
    """Download every page of the search and save each page untouched.

    Returns the number of items and pages and the latest `created` seen (the next watermark).
    """
    session = session or make_session()
    watermark = None if (start and end) else read_watermark()
    body = build_request(start, end, watermark)
    log.info("Earth Search request: datetime=%s watermark=%s query=%s", body["datetime"], watermark,
             json.dumps(body.get("query")))

    out_dir = RAW / "earth_search" / run_id
    out_dir.mkdir(parents=True, exist_ok=True)
    url, page, n_items, max_created = EARTH_SEARCH_URL, 0, 0, watermark
    request_body = body
    while True:
        r = session.post(url, json=request_body, timeout=60)
        r.raise_for_status()
        data = r.json()
        page += 1
        path = out_dir / f"page_{page:03d}.json"
        path.write_text(json.dumps(data))
        manifest.record("earth_search", url, path, len(data.get("features", [])), run_id)
        for item in data.get("features", []):
            created = item["properties"].get("created")
            if created and (max_created is None or parse_time(created) > parse_time(max_created)):
                max_created = created
        n_items += len(data.get("features", []))
        nxt = next_request(data, body)
        if nxt is None:
            break
        if page >= MAX_PAGES:           # the API keeps sending a next link: stop instead of looping forever
            raise RuntimeError(f"Earth Search: more than {MAX_PAGES} pages, stopping (the paging may be broken)")
        url, request_body = nxt
        pause()

    log.info("Earth Search: %d items in %d pages (numberMatched=%s)", n_items, page, data.get("numberMatched"))
    return {"items": n_items, "pages": page, "watermark": max_created, "incremental": not (start and end)}
