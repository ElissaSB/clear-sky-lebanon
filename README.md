# Clear Sky Lebanon

**Question.** Which of Lebanon's 26 districts get the most usable Sentinel-2 images each month over the last six months,
and how many hours after the satellite passes does a new image appear in the Earth Search catalogue?

- The images of one date **cover** a district when their footprints together cover at least 50 % of its area
  (areas in metres, UTM zone 36N, EPSG:32636).
- A covered district-day is **usable** when its cloud cover is at most 20 %.
- A district counts **once per acquisition date**. Items that are 95 % or more empty (`s2:nodata_pixel_percentage`) are left out.

Team: Elissa Sbeity and Sara El Habhab. DSC 620 Data Engineering, LAU, Dr. Ahmad Audi.

![Dashboard, Overview page, real six-month warehouse](docs/screenshots/01_overview.jpg)

## Sources

| Source | Type | Access | Terms |
|---|---|---|---|
| [Element 84 Earth Search](https://earth-search.aws.element84.com/v1), Sentinel-2 L2A | API (STAC, JSON) | POST `/search`, paginated with `next` links | Copernicus Sentinel data: free, with attribution |
| [Open-Meteo Historical Forecast API](https://open-meteo.com/en/docs/historical-forecast-api) | API (JSON) | GET hourly `cloud_cover`, UTC, one point per governorate | CC BY 4.0, non-commercial |
| [HDX Lebanon administrative boundaries (COD-AB)](https://data.humdata.org/dataset/cod-ab-lbn) | File (zipped shapefile) | HDX API `package_show`, then download | CC BY-IGO |

No source needs a key, so there is no `.env` to fill in for the pipeline. (`.env` is only read for an optional MongoDB address.)

## How to run (MacBook, from a fresh copy)

1. **Get the code.** The repository is private: use GitHub Desktop, *File > Clone repository > clear-sky-lebanon*.
   It signs in through the browser and puts the folder in `~/Documents/GitHub/clear-sky-lebanon`.
2. **Python 3.12** from [python.org](https://www.python.org/downloads/) (the pinned packages have no wheels for 3.14 yet).
3. In **Terminal**:

```bash
cd ~/Documents/GitHub/clear-sky-lebanon
python3.12 -m venv .venv                 # a private Python for this project
source .venv/bin/activate                # (.venv) appears at the start of the line
python -m pip install --upgrade pip
pip install -r requirements.txt

pytest -q                                                   # 24 tests, no internet needed
python run_pipeline.py --start 2026-10-01 --end 2026-10-31  # one month end to end first (about 1 minute)
python run_pipeline.py                                      # then the last six months; later runs are incremental
python scripts/verify_project.py                            # row counts, data tests, star schema, watermark, audit
python scripts/check_dashboard.py                           # calls every dashboard callback on your warehouse
python dashboard/app.py                                     # open http://127.0.0.1:8050 (Ctrl+C stops it)
```

Next time: `cd ~/Documents/GitHub/clear-sky-lebanon && source .venv/bin/activate`, then the command you need.
Everything the pipeline downloads or builds goes to `data/` (not committed); the log is `logs/pipeline.log`.
`python -m src.results` prints the result tables. `python -m src.load.mongo` runs the MongoDB extension (needs a MongoDB server).

These exact commands are run on a macOS runner by the **Verify** workflow (Actions > Verify > Run workflow).

## Architecture

![Architecture](docs/diagrams/architecture.png)

| Folder | What it does |
|---|---|
| `src/extract/` | Downloads the three sources and saves every response untouched in `data/raw/`, with a line in `data/raw/manifest.jsonl` (URL, time, records, SHA-256). Earth Search is incremental: watermark on `created`, re-reads the last two days. Open-Meteo is asked only for complete past UTC days. |
| `src/transform/districts.py` | Builds the 26 districts from the cadastres (17 placeholder polygons quarantined), in UTM 36N, and links each district to its governorate spatially. |
| `src/transform/staging.py` | Turns the raw files into typed tables. |
| `src/transform/joins.py` | Join 1: images x districts (coverage of the union of footprints, in metres; one representative row per district and date; overlapping tiles counted once in the day's cloud cover). Join 2: district -> governorate -> Open-Meteo cloud cover at the nearest UTC hour. |
| `src/quality/` | Data tests with three outcomes: stop, quarantine (to the `quarantine` table) and warn. |
| `src/load/database.py` | DuckDB: staging tables with upserts, `quarantine`, `run_log`, and the star schema rebuilt on every run (idempotent). |
| `src/results.py` | The answers as tables, and the observation window (which months are complete). |
| `src/load/mongo.py` | Bonus: raw Earth Search JSON in MongoDB (one document per item) and an aggregation: usable dates per tile and month. |
| `dashboard/` | Dash app (`app.py`, style in `assets/style.css`), reads only the warehouse. |
| `scripts/` | `verify_project.py` (checks and audit), `check_dashboard.py` (every callback with every filter value). |
| `.github/workflows/` | `ci.yml`: tests and a small real run on every push. `daily.yml`: the pipeline every day. `mongo.yml`: the MongoDB extension. `verify.yml`: the full verification, Linux and macOS. |

## Star schema

![Star schema](docs/diagrams/star_schema.png)

Grain of `fact_image_district`: one Sentinel-2 item x one district it overlaps. Each row has the item's coverage of the
district, the day's coverage and cloud cover (all items of that date together), the Open-Meteo cloud cover, and two
flags: `is_day_representative` (one row per district and date, used for counting) and `is_usable_day`.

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

## Documents

`docs/Clear_Sky_Lebanon_Report.pdf` (report), `docs/Clear_Sky_Lebanon_Slides.pdf` (presentation),
`docs/PRESENTATION_PLAN.md` (timing and demo script), `docs/VERIFICATION.md` (real-data checks, 20 Nov 2026),
`docs/CONTRIBUTIONS.md` (who did what, and the use of AI assistants).

## Credits

Contains modified Copernicus Sentinel data 2026, from Element 84 Earth Search. Boundaries: OCHA / CDR, via HDX (CC BY-IGO).
Weather: Open-Meteo.com (CC BY 4.0).
