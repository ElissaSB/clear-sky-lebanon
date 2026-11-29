"""Earth Search request, pagination and Open-Meteo request (fake HTTP session, no internet)."""
import json
from datetime import date, datetime, timezone

from src.extract import earth_search, open_meteo


class FakeResponse:
    def __init__(self, payload, url="https://fake"):
        self.payload, self.url, self.status_code = payload, url, 200

    def raise_for_status(self):
        pass

    def json(self):
        return self.payload

    @property
    def content(self):
        return json.dumps(self.payload, separators=(",", ":")).encode()


class FakeSession:
    """Returns the given responses in order and remembers what was asked."""
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json))
        return FakeResponse(self.responses.pop(0), url)

    def get(self, url, params=None, timeout=None):
        self.calls.append((url, params))
        return FakeResponse(self.responses.pop(0), url)


def test_pilot_request_uses_dates_and_no_watermark():
    body = earth_search.build_request("2026-10-01", "2026-10-31")
    assert body["datetime"] == "2026-10-01T00:00:00Z/2026-10-31T23:59:59Z"
    assert "query" not in body and body["limit"] == 100


def test_incremental_request_goes_back_two_days_from_watermark():
    now = datetime(2026, 11, 20, tzinfo=timezone.utc)
    body = earth_search.build_request(watermark="2026-11-18T10:00:00.123Z", now=now)
    assert body["query"] == {"created": {"gte": "2026-11-16T10:00:00Z"}}
    assert body["sortby"][0]["field"] == "properties.created"


def test_next_link_is_followed_and_merged():
    body = {"collections": ["sentinel-2-l2a"], "limit": 100}
    page = {"features": [{}], "links": [{"rel": "next", "href": "https://next", "merge": True, "body": {"next": "abc"}}]}
    assert earth_search.next_request(page, body) == ("https://next", {**body, "next": "abc"})
    assert earth_search.next_request({"features": [], "links": page["links"]}, body) is None


def test_extract_saves_every_page_and_returns_latest_created(data_dir, monkeypatch):
    monkeypatch.setattr(earth_search, "pause", lambda: None)
    page1 = {"features": [{"properties": {"created": "2026-11-01T10:00:00Z"}}],
             "links": [{"rel": "next", "href": "https://p2", "body": {"next": "x"}, "merge": True}]}
    page2 = {"features": [{"properties": {"created": "2026-11-02T09:00:00.5Z"}}], "links": []}
    session = FakeSession([page1, page2])
    result = earth_search.extract("run1", session=session)
    assert result["pages"] == 2 and result["items"] == 2
    assert result["watermark"] == "2026-11-02T09:00:00.5Z"
    assert session.calls[1][1]["next"] == "x"
    pages = sorted((data_dir["RAW"] / "earth_search" / "run1").glob("page_*.json"))
    assert len(pages) == 2
    assert pages[0].read_bytes() == json.dumps(page1, separators=(",", ":")).encode()
    assert not earth_search.WATERMARK_FILE.exists()      # saved by the pipeline only after loading


def test_open_meteo_one_request_per_month_for_all_points(data_dir, monkeypatch):
    monkeypatch.setattr(open_meteo, "pause", lambda: None)
    loc = {"latitude": 33.9, "longitude": 35.5, "hourly": {"time": ["2026-09-30T00:00"], "cloud_cover": [10]}}
    session = FakeSession([[loc, loc], [loc, loc]])
    points = {"adm1_pcode": ["G1", "G2"], "lat": [33.9, 34.4], "lon": [35.5, 35.8]}
    files = open_meteo.extract("run1", points, date(2026, 9, 20), date(2026, 10, 5), session=session)
    assert len(files) == 2 and len(session.calls) == 2
    params = session.calls[0][1]
    assert params["latitude"] == "33.9,34.4" and params["timezone"] == "UTC"
    assert (params["start_date"], params["end_date"]) == ("2026-09-20", "2026-09-30")
    assert files[0].read_bytes() == json.dumps([loc, loc], separators=(",", ":")).encode()
    assert json.loads(open_meteo.points_file(files[0]).read_text()) == points       # codes and requested points
