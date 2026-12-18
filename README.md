# Clear Sky Lebanon

**Question.** Which of Lebanon's 26 districts get the most usable Sentinel-2 images each month over the observation
window, and how many hours after the satellite passes does a new image appear in the Earth Search catalogue?

**Observation window:** acquisitions from 19 May to 20 November 2026 (UTC dates, both included: 186 calendar days, the six
months before the project date). The window is fixed in `src/config.py`, so the answer does not move when the date changes;
later items read by the daily run stay in staging but not in the star schema.

**Approved rule** (proposal):
- an **image covers** a district if its footprint overlaps at least 50 % of the district's area (areas in metres, UTM zone 36N, EPSG:32636);
- an image is **usable** if it covers the district and its cloud cover (`eo:cloud_cover`) is at most 20 % (both limits included);
- a district counts **once per acquisition date**: a district-day is usable if at least one of that day's images is usable,
  whatever the tile, the `_0`/`_1` split or the satellite;
- items that are 95 % or more empty (`s2:nodata_pixel_percentage`) are left out, with the reason, in the quarantine table.

The fact table also keeps an alternative that is **not** the approved rule (columns `*_union`: all of a day's footprints
together, area-weighted cloud); `scripts/methodology.py` compares the two on the same data. Cloud cover is a value for the
whole tile and a footprint is the outline of the item, not an exact map of valid pixels.

**Catalogue delay** = `created` (when Earth Search created the record) minus the acquisition time, once per image. It is the
delay of this catalogue, not proof of the first moment the image could be downloaded anywhere.

Team: Elissa Sbeity and Sara El Habhab. DSC 620 Data Engineering, LAU, Dr. Ahmad Audi.

![Dashboard, Overview page](docs/screenshots/01_overview.png)

## Sources

| Source | Type | Access | Terms |
|---|---|---|---|
| [Element 84 Earth Search](https://earth-search.aws.element84.com/v1), Sentinel-2 L2A | API (STAC, JSON) | POST `/search`, paginated with `next` links | Copernicus Sentinel data: free, with attribution |
| [Open-Meteo Historical Forecast API](https://open-meteo.com/en/docs/historical-forecast-api) | API (JSON) | GET hourly `cloud_cover`, UTC, one point per governorate | CC BY 4.0, non-commercial |
| [HDX Lebanon administrative boundaries (COD-AB)](https://data.humdata.org/dataset/cod-ab-lbn) | File (zipped shapefile) | HDX API `package_show`, then download | CC BY-IGO |

No source needs a key. `.env` is only read for an optional MongoDB address (`.env.example` shows the one variable);
`.env` and `data/` are never committed.

## How to run (from a fresh clone)

1. **Get the code.** `git clone https://github.com/ElissaSB/clear-sky-lebanon.git`, then `cd clear-sky-lebanon`.
   The repository is public, so no GitHub account is needed.
2. **Python 3.12** from [python.org](https://www.python.org/downloads/). Every workflow of the repository uses 3.12.
3. In a terminal, inside the `clear-sky-lebanon` folder (macOS / Linux; Windows notes on the right):

```bash
python3.12 -m venv .venv                 # Windows: py -3.12 -m venv .venv
source .venv/bin/activate                # Windows: .venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt

pytest -q                                                              # 69 tests, no internet needed
CLEAR_SKY_DATA=data_pilot python run_pipeline.py --start 2026-10-01 --end 2026-10-31   # pilot month, own folder
python run_pipeline.py --start 2026-05-19 --end 2026-11-20             # backfill of the observation window
python run_pipeline.py                                                 # incremental (watermark - 2 days)
python run_pipeline.py --offline                                       # rebuild from the saved raw files only
python scripts/verify_project.py                                       # row counts, tests, star schema, watermark, audit
python scripts/methodology.py                                          # approved rule vs union; no-data threshold
python -m src.transform.profile --out profile.md                       # source profile as Markdown
python scripts/check_dashboard.py                                      # every dashboard callback, numbers vs SQL
python dashboard/app.py                                                # open http://127.0.0.1:8050 (Ctrl+C stops it)
```

Next time: go to the folder, activate the environment, then run the command you need. Everything the pipeline downloads or
builds goes to `data/` (or the folder in `CLEAR_SKY_DATA`); the log is `logs/pipeline.log`. Start the dashboard **after**
the pipeline: it reads the warehouse once when it starts.

Optional: `python -m src.results` prints the result tables; `python -m src.load.mongo` runs the MongoDB extension (needs a
MongoDB server, address in `.env`); `pip install playwright && python -m playwright install chromium`, then
`python scripts/browser_check.py --shots shots` tests the dashboard in a real browser and saves screenshots;
`python scripts/final_results.py --evidence evidence` writes the consolidated results.

The **Verify** workflow (Actions > Verify > Run workflow) runs all of this on Linux from a fresh clone, on the live sources,
and the README commands on macOS.

## Architecture

![Architecture](docs/diagrams/architecture.png)

| Folder | What it does |
|---|---|
| `src/extract/` | Downloads the three sources and saves every response body untouched in `data/raw/` (every Earth Search page, every Open-Meteo month, the HDX zip and the HDX dataset metadata), with a line in `data/raw/manifest.jsonl`: source, URL, request parameters, HTTP status, time, record count (per layer for the HDX zip), bytes, SHA-256. Earth Search is incremental: watermark on `created`, re-reads the last two days, stops after 1,000 pages, and fails the run (nothing loaded, watermark kept) if fewer items arrive than the API announced. Open-Meteo is asked only for complete past UTC days. All requests: honest User-Agent with contact addresses, timeouts, retries with exponential backoff on 429 and 5xx, one request per second. |
| `src/transform/profile.py` | Profiles every source in every run: the raw files before cleaning (records, columns, types, missing values, duplicate keys, invalid values, ranges, distributions, invalid geometries) and the staging tables after it. Saved as JSON (`data/processed/profile/`) and in the `source_profile` table. |
| `src/transform/districts.py` | Builds the 26 districts once from the cadastres (placeholder polygons flagged and quarantined), in UTM 36N, and links each district to the governorate that contains most of it (spatially, not by code). Rebuilt only when the HDX zip changes. |
| `src/transform/staging.py` | Turns raw files into typed tables: UTC times, numbers, newest version of each id (deterministic), records without an id or with an unreadable geometry kept separately so they are quarantined one by one. |
| `src/transform/joins.py` | Join 1: images x districts (approved rule, in metres; one representative row per district and date). Join 2: district -> governorate -> Open-Meteo cloud cover at the nearest UTC hour (a half hour rounds up). Both joins report and test their row counts (`join_metrics` table). |
| `src/quality/` | Data tests with the severities stop, quarantine and warn (plus info counts for row accounting): `checks.py` (items, weather rows, joins, fact, volume), `district_checks.py` (districts, cadastres), `warehouse_checks.py` (SQL tests on the loaded star schema). Every result is saved in `quality_results`. |
| `src/load/database.py` | DuckDB: staging tables with upserts, `quarantine`, `run_log`, the evidence tables, and the star schema rebuilt in one transaction on every run. |
| `src/results.py` | The answers as tables. |
| `src/load/mongo.py` | Bonus: raw Earth Search JSON in MongoDB (one document per item, newest version kept) and an aggregation: usable dates per tile and month. |
| `dashboard/` | Dash app (`app.py`, style in `assets/style.css`); reads only the warehouse, no map tiles from the internet. |
| `scripts/` | `verify_project.py` (checks, audit, fingerprints), `methodology.py`, `check_dashboard.py` (every callback vs SQL), `browser_check.py` (real browser, 4 screen sizes, screenshots), `final_results.py` (consolidated results). |
| `.github/workflows/` | `ci.yml`: tests and a small live run on every push. `daily.yml`: the pipeline every day (state kept with the Actions cache). `mongo.yml`: the MongoDB extension after each daily run. `verify.yml`: the full verification, Linux and macOS. `snapshot.yml`: the fixed window on the live sources, data kept as an artifact. Steps run in bash with `pipefail`, so a failing command fails its step even inside a pipe. |

## Data tests, quarantine and row accounting

A run that loads weather executes 66 pass/fail data tests; a run with no new weather to load (an incremental run once the
window's weather is complete) skips the 7 weather-row tests and executes 59. The exact list of each run is in
`quality_results` and on the Pipeline health page; a few info counts are reported but not counted as tests:

| Severity | What happens | Examples |
|---|---|---|
| `stop` | the run stops and is logged as failed, the previous star schema and watermark are kept | exactly 26 districts; valid district polygons in EPSG:32636; join row reconciliation; one weather row per governorate and hour; every image older than 2 days has its weather; every fact row has a district, an image and a date; usable only if covered; staging did not shrink |
| `quarantine` | the bad rows go to the `quarantine` table with the test and the reason, the rest continues | item without id, times or readable footprint; cloud or no-data outside 0-100; unknown platform; created before acquisition; weather row with unknown governorate, invalid time, non-numeric or out-of-range value, location far from its point, or conflicting repeats |
| `warn` | written to the log, the run continues | recent images still without weather; a district without any image |

Nothing is deleted silently. Valid items that the rules leave out are set aside with their reason too (almost empty, or
touching no district), and so are the HDX placeholder polygons. A missing weather value is never read as 0 %: it stays
empty (not published yet, or quarantined) and is left out of the comparison. Every run logs where each row went and stores
`items_extracted`, `items_loaded`, `quarantined`, `items_left_out` and `fact_rows` in `run_log`.

## Star schema

![Star schema](docs/diagrams/star_schema.png)

| Table | Grain |
|---|---|
| `fact_image_district` | one Sentinel-2 item x one district it overlaps (by more than 0.1 % of the district: smaller overlaps are border slivers) |
| `dim_image` | one Sentinel-2 item in the star schema (delay in hours, once per image) |
| `dim_district` | one of the 26 districts, with its governorate |
| `dim_date` | one calendar day of the observation window, days without any image included |

Fact columns: the item's coverage of the district, the day's largest single-image coverage and the cloud cover of the
representative image (approved rule), `is_covered_day`, `is_usable_day`, the union alternative (`*_union`), and the
Open-Meteo cloud cover at the nearest UTC hour. `is_day_representative` marks one row per district and date, used for
counting. Keys and relationships are tested inside the load transaction.

## Dashboard

`dashboard/app.py` reads only the DuckDB warehouse. One filter bar for the analysis pages (hidden on Pipeline health, where no filter applies): month, district, cloud limit
(20 % = approved rule; 10, 30 and 50 % are marked exploratory), reset. A click on the map or the ranking chooses a district.
The header shows the observation window, the latest acquisition in the warehouse and when the data was last refreshed.
The map colour scale starts at 0, so equal colour steps are equal numbers of days.

| Page | Shows |
|---|---|
| Overview | usable district-days and median catalogue delay; the result of the selection in one sentence (leading district, delay), following every filter; map of the 26 districts; ranking; monthly image availability |
| District explorer | the chosen district: usable, covered and acquisition days, rank; calendar of every day of the window; cloud of covered days |
| Catalogue delay | median, 90th percentile, share within 24 h, catalogue items (unique STAC items); distribution; median by month; catalogue items over 72 h |
| Weather comparison | agreement matrix at the cloud limit, both cloud values, missing weather counted separately |
| Pipeline health | latest run, data tests passed, records excluded by rules vs quarantined, watermark; where every record of each source went; tests by step; join row counts; full tables (tests, reasons, joins, profile, run history) folded |

Months only partly inside the window are marked `*`.

**Demo video:** [docs/dashboard_demo.mp4](docs/dashboard_demo.mp4), a 2 min 48 s screen recording of the dashboard on the
real warehouse (no sound): map and ranking, a click on a district, the cloud limit and month filters, then every page.

## Reliability

- **Idempotent:** the same inputs give the same tables. `python run_pipeline.py --offline` rebuilds everything from the saved
  raw files; `scripts/verify_project.py --fingerprint` / `--compare` compare row counts, content hashes and the answers
  (run_log and the evidence tables grow with each run and are left out). Also a pytest test.
- **Incremental:** watermark on `created`, saved atomically and only after the star schema is committed; each run re-reads the
  last two days. A watermark saved for another observation window is not used: the run reads the whole window
  again. An answer with fewer items than Earth Search announced fails the run before staging. A record read again
  with the same `updated` replaces the stored one (newest file wins), the same choice an offline rebuild makes, so staging
  does not depend on the order of the runs. Limitation: `created` is set when an item is first indexed; a record changed later under the same id and
  older than the overlap would not be re-read.
- **Failures:** a failed run is logged, rolls the star schema back and keeps the watermark; the next run reads the same items
  again (tested). Volume tests stop a run that would leave the warehouse with much less data.
- **Scheduled:** `daily.yml` runs every day at 04:17 UTC; the data folder is kept between runners with the Actions cache and
  the run log is exported as a file.

## Documents

`docs/diagrams/` (architecture and star schema), `docs/screenshots/` (dashboard pages, real warehouse),
`docs/PROFILING.md` (source profile), `docs/VERIFICATION.md` (how the project is verified and the results), the report,
the slides and the dashboard demo video (`docs/dashboard_demo.mp4`).

## Credits

Contains modified Copernicus Sentinel data 2026, from Element 84 Earth Search. Boundaries: OCHA / CDR, via HDX (CC BY-IGO).
Weather: Open-Meteo.com (CC BY 4.0).
