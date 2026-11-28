# Clear Sky Lebanon

**Question.** Which of Lebanon's 26 districts get the most usable Sentinel-2 images each month over the last six months,
and how many hours after the satellite passes does a new image appear in the Earth Search catalogue?

- The images of one date **cover** a district when their footprints together cover at least 50 % of its area
  (areas in metres, UTM zone 36N, EPSG:32636).
- A covered district-day is **usable** when its cloud cover is at most 20 %.
- A district counts **once per acquisition date**. Items that are 95 % or more empty (`s2:nodata_pixel_percentage`) are left out
  (and set aside in the quarantine table, with the reason).
- Catalogue delay = `created` (when Earth Search indexed the item) minus the acquisition time, computed once per image.

Team: Elissa Sbeity and Sara El Habhab. DSC 620 Data Engineering, LAU, Dr. Ahmad Audi.

![Dashboard, Overview page, real six-month warehouse](docs/screenshots/01_overview.jpg)

## Sources

| Source | Type | Access | Terms |
|---|---|---|---|
| [Element 84 Earth Search](https://earth-search.aws.element84.com/v1), Sentinel-2 L2A | API (STAC, JSON) | POST `/search`, paginated with `next` links | Copernicus Sentinel data: free, with attribution |
| [Open-Meteo Historical Forecast API](https://open-meteo.com/en/docs/historical-forecast-api) | API (JSON) | GET hourly `cloud_cover`, UTC, one point per governorate | CC BY 4.0, non-commercial |
| [HDX Lebanon administrative boundaries (COD-AB)](https://data.humdata.org/dataset/cod-ab-lbn) | File (zipped shapefile) | HDX API `package_show`, then download | CC BY-IGO |

No source needs a key, so there is no `.env` to fill in for the pipeline. (`.env` is only read for an optional MongoDB address;
`.env.example` shows the one variable, and `.env` is never committed.)

## How to run (from a fresh clone)

1. **Get the code.** In a terminal: `git clone <repository-url>` (the address is under the green *Code* button of the GitHub page),
   then `cd clear-sky-lebanon`. (GitHub Desktop works too: *File > Clone repository*.) The repository is private and shared with
   the instructor; clone it while signed in to GitHub.
2. **Python 3.12** from [python.org](https://www.python.org/downloads/) (the pinned packages have no wheels for 3.14 yet).
   Every workflow of the repository uses 3.12 as well.
3. In a terminal, inside the `clear-sky-lebanon` folder:

```bash
python3.12 -m venv .venv                 # a private Python for this project (Windows: py -3.12 -m venv .venv)
source .venv/bin/activate                # Windows: .venv\Scripts\activate
python -m pip install --upgrade pip
pip install -r requirements.txt

pytest -q                                                   # 37 tests, no internet needed
python run_pipeline.py --start 2026-10-01 --end 2026-10-31  # one month end to end first (about 1 minute)
python run_pipeline.py                                      # then the last six months; later runs are incremental
python scripts/verify_project.py                            # row counts, data tests, star schema, watermark, audit
python scripts/check_dashboard.py                           # calls every dashboard callback on your warehouse
python dashboard/app.py                                     # open http://127.0.0.1:8050 (Ctrl+C stops it)
```

Next time: go to the folder, activate the environment (`source .venv/bin/activate`), then run the command you need.
Everything the pipeline downloads or builds goes to `data/` (not committed); the log is `logs/pipeline.log`.
`python -m src.results` prints the result tables. `python -m src.load.mongo` runs the MongoDB extension (needs a MongoDB server).
Start the dashboard **after** the pipeline: it reads the warehouse once when it starts.

At the end of a run the log shows where every row went. Example, with the numbers of the six-month warehouse of 20 Nov 2026:

```
row accounting, boundaries: 1627 HDX polygons = 1610 real cadastres + 17 placeholders in quarantine
row accounting, staging: 737 items = 511 in the star schema + 226 left out by rules (...), all in quarantine with the reason
star schema: 4069 fact rows, ... usable district-days
```

(The log also prints the item lines: features read = distinct items + older copies collapsed, and distinct items = loaded + quarantined.)

The same commands are run on a macOS runner by the **Verify** workflow (Actions > Verify > Run workflow).

## Architecture

![Architecture](docs/diagrams/architecture.png)

| Folder | What it does |
|---|---|
| `src/extract/` | Downloads the three sources and saves every response untouched in `data/raw/`, with a line in `data/raw/manifest.jsonl` (URL, time, records, SHA-256). Earth Search is incremental: watermark on `created`, re-reads the last two days, stops after 1,000 pages. Open-Meteo is asked only for complete past UTC days. All requests: honest User-Agent with contact addresses, timeouts, retries with backoff on 429 and 5xx, one request per second. |
| `src/transform/districts.py` | Builds the 26 districts from the cadastres (17 placeholder polygons flagged and quarantined), in UTM 36N, and links each district to its governorate spatially. Also builds the staging table of the 1,627 HDX polygons. |
| `src/transform/staging.py` | Turns the raw files into typed tables (rename, cast, newest version of each item, duplicates counted). |
| `src/transform/joins.py` | Join 1: images x districts (coverage of the union of footprints, in metres; one representative row per district and date; overlapping tiles counted once in the day's cloud cover). Join 2: district -> governorate -> Open-Meteo cloud cover at the nearest UTC hour. Both joins are checked (row counts, `validate=`). |
| `src/quality/` | Data tests with three outcomes: stop, quarantine (to the `quarantine` table) and warn. `checks.py` (items, weather, fact, volume), `district_checks.py` (districts, cadastres), `warehouse_checks.py` (SQL tests on the loaded star schema). |
| `src/load/database.py` | DuckDB: staging tables with upserts, `quarantine`, `run_log`, and the star schema rebuilt on every run (idempotent). |
| `src/results.py` | The answers as tables, and the observation window (which months are complete). |
| `src/load/mongo.py` | Bonus: raw Earth Search JSON in MongoDB (one document per item) and an aggregation: usable dates per tile and month. |
| `dashboard/` | Dash app (`app.py`, style in `assets/style.css`), reads only the warehouse. |
| `scripts/` | `verify_project.py` (checks and audit), `check_dashboard.py` (every callback with every filter value). |
| `.github/workflows/` | `ci.yml`: tests and a small real run on every push. `daily.yml`: the pipeline every day, with a run-log export. `mongo.yml`: the MongoDB extension. `verify.yml`: the full verification, Linux and macOS. |

## Data tests, quarantine and row accounting

About 44 data tests run on every pipeline run, each with a severity:

| Severity | What happens | Examples |
|---|---|---|
| `stop` | the pipeline stops, the run is logged as failed, the previous star schema is kept | exactly 26 districts; one weather row per governorate and hour; every fact row has a district, an image and a date; staging did not shrink |
| `quarantine` | the bad rows go to the `quarantine` table with the test and the reason, the rest continues | cloud cover outside 0-100; created before the acquisition; invalid footprint |
| `warn` | written to the log, the run continues | recent images still without weather; a district without any image |

Nothing is deleted silently. Rows that the business rules leave out are set aside too, with their reason:
almost-empty items (`nodata >= 95 %`), items whose footprint touches no district, and the 17 HDX placeholder polygons.
The log prints the row accounting (see above), and `run_log` stores `items_extracted`, `items_loaded`, `quarantined`,
`items_left_out` and `fact_rows` for each run. The star schema is built inside one transaction: if a test on the loaded tables
fails, everything is rolled back.

## Star schema

![Star schema](docs/diagrams/star_schema.png)

Grain of `fact_image_district`: one Sentinel-2 item x one district it overlaps. Each row has the item's coverage of the
district, the day's coverage and cloud cover (all items of that date together), the Open-Meteo cloud cover, and two
flags: `is_day_representative` (one row per district and date, used for counting) and `is_usable_day`.
`dim_date` is a complete calendar from the first to the last acquisition date.

## Dashboard

`dashboard/app.py` reads only the DuckDB warehouse. The cloud limit at the top (20 % = the project rule) changes every page.

| Page | Shows |
|---|---|
| Overview | images, dates, usable district-days, median delay; the answer (best and worst districts and months, complete months only); usable days per month; district x month grid |
| Districts | map and ranking for one month (click the map to choose a district, ties marked `=`), then that district by month and every acquisition date |
| Catalogue delay | median, 90th percentile, share within 24 h, images over 72 h (listed); distribution; delay by month |
| Satellite vs weather | agreement at the cloud limit and both values on covered district-days; missing weather counted separately |
| Pipeline health | run log and quarantine, from the warehouse |

Months that are only partly inside the observation window are marked `*` and kept out of the comparisons.
Screenshots from the real warehouse: `docs/screenshots/`.

## Reliability

- **Idempotent:** a second run gives the same tables (`scripts/verify_project.py --fingerprint` before and after, then `--compare`;
  also a pytest test). Staging tables are upserts, the quarantine is replaced or de-duplicated, the star schema is rebuilt.
- **Incremental:** the watermark is saved only after the items are loaded; each run re-reads the last two days.
- **Quiet failures:** volume tests stop a run that succeeds but leaves the warehouse with much less data; a request loop that never
  ends stops at 1,000 pages.
- **Scheduled:** `daily.yml` runs every day at 04:17 UTC and writes a row to `run_log`; the run log is also exported as a file.

## Documents

`docs/Clear_Sky_Lebanon_Report.pdf` (report), `docs/Clear_Sky_Lebanon_Slides.pdf` (presentation),
`docs/PRESENTATION_PLAN.md` (timing and demo script), `docs/VERIFICATION.md` (what was checked and how),
`docs/CONTRIBUTIONS.md` (who did what, and the use of an AI assistant).

## Credits

Contains modified Copernicus Sentinel data 2026, from Element 84 Earth Search. Boundaries: OCHA / CDR, via HDX (CC BY-IGO).
Weather: Open-Meteo.com (CC BY 4.0).
