"""Source 1: Sentinel-2 L2A items over Lebanon from the Earth Search STAC API (incremental).

Incremental logic (approved proposal):
- the watermark is the latest `created` time (when Earth Search indexed an item) we have already loaded;
- each run asks for items with created >= watermark - 2 days (overlap window: items indexed late or
  re-indexed are read again; the staging table upserts by id, so nothing is duplicated);
- the first run has no watermark and backfills from the start of the observation window (or one period,
  e.g. the pilot month, with --start/--end);
- the new watermark is saved by run_pipeline.py only after the star schema is committed, so a run that
  fails at any step (extraction, staging, tests, loading) is read again from the old watermark next time.
Limitation: `created` is when Earth Search first indexed an item. An item re-processed later under the same
id keeps its `created` time; only a new id (a new processing version, e.g. _1) gets a new one. A changed record
older than the overlap window would therefore not be re-read; the 2-day overlap covers late indexing only.
Earth Search ignores CQL2 filters silently, so the filter uses the STAC "query" extension.
"""
import json
import logging
from datetime import datetime, timedelta, timezone

from src.config import (COLLECTION, EARTH_SEARCH_URL, LEBANON_BBOX, MAX_PAGES, OBSERVATION_START, OVERLAP_DAYS,
                        PAGE_SIZE, RAW, STATE)
from src.extract import manifest
from src.web import make_session, pause

log = logging.getLogger(__name__)
WATERMARK_FILE = STATE / "earth_search_watermark.json"


def read_watermark():
    """The saved watermark, or None when there is none or it was saved for another observation window: the
    items acquired since the start of the current window have then never all been read, so the run reads the
    whole window again (staging upserts by id, so nothing is duplicated)."""
    if not WATERMARK_FILE.exists():
        return None
    saved = json.loads(WATERMARK_FILE.read_text())
    if saved.get("window_start") != OBSERVATION_START:
        log.warning("watermark saved for observation window starting %s, the window starts %s: "
                    "reading the whole window again", saved.get("window_start", "unknown"), OBSERVATION_START)
        return None
    return saved["created"]


def save_watermark(created_iso, run_id):
    STATE.mkdir(parents=True, exist_ok=True)
    tmp = WATERMARK_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"created": created_iso, "run_id": run_id, "window_start": OBSERVATION_START,
                               "saved_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}))
    tmp.replace(WATERMARK_FILE)   # atomic: a crash never leaves a half-written watermark


def parse_time(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def to_iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_request(start=None, end=None, watermark=None, now=None):
    """The search body. Period run: acquisition dates start..end (whole UTC days).
    Backfill / incremental: acquisitions from the start of the observation window until now, and, with a
    watermark, only items with created >= watermark - overlap."""
    now = now or datetime.now(timezone.utc)
    body = {"collections": [COLLECTION], "bbox": LEBANON_BBOX, "limit": PAGE_SIZE,
            "sortby": [{"field": "properties.created", "direction": "asc"}]}
    if start and end:
        body["datetime"] = f"{start}T00:00:00Z/{end}T23:59:59Z"
    else:
        body["datetime"] = f"{OBSERVATION_START}T00:00:00Z/{to_iso(now)}"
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
    url, page, n_items, max_created, first_matched = EARTH_SEARCH_URL, 0, 0, watermark, None
    request_body = body
    while True:
        r = session.post(url, json=request_body, timeout=60)
        r.raise_for_status()
        data = r.json()
        page += 1
        if page == 1:
            first_matched = data.get("numberMatched")
        path = out_dir / f"page_{page:03d}.json"
        path.write_bytes(r.content)                 # the response body exactly as received
        manifest.record("earth_search", url, path, len(data.get("features", [])), run_id,
                        params=request_body, status=r.status_code)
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

    matched = first_matched if first_matched is not None else data.get("numberMatched")
    complete = matched is None or n_items >= int(matched)
    log.info("Earth Search: %d items in %d pages (numberMatched=%s)", n_items, page, matched)
    if not complete:
        # an incomplete answer must not reach staging: the run fails, the warehouse and the watermark stay as they
        # were, and the next run asks again (the pages already saved stay in the raw layer, untouched)
        raise RuntimeError(f"Earth Search: {n_items} items received but {matched} announced; the extraction is "
                           "incomplete, nothing is loaded")
    return {"items": n_items, "pages": page, "watermark": max_created, "incremental": not (start and end),
            "number_matched": matched, "complete": complete}
