# Verification on real data

Two independent environments ran the project from the repository on real data:

- **A Linux machine** (run 21:14-21:17 UTC): October 2026, then the six-month backfill, then `scripts/verify_project.py`
  and `scripts/check_dashboard.py`.
- **GitHub Actions, workflow "Verify"**: a fresh clone on Linux (with a MongoDB 7 service) and on macOS 26.7.2,
  Python 3.12.10, following the README. Run #1 (commit de76c01, 20 November) gave the same results as the Linux machine.
  Run #2 (commit 2749c49, 28 November) checks the current code. It reads the six months before the run
  (26 May to 28 November), so its counts differ; the answer for the complete months is the same: 961 usable
  district-days, 35 to 38 per district, monthly averages 8.7, 8.3, 8.0, 8.8 and 3.2.

| Check (project sheet / review item) | Result | Where |
|---|---|---|
| All pytest tests | 24 passed | Linux machine, GitHub Actions Linux and macOS |
| Raw files and manifest | each raw file is the response body as received; every manifest file exists and matches its SHA-256 (26 files, Verify #2) | `verify_project.py` C2 |
| Row counts | raw ids 737 = 737 staging + 0 quarantined; Join 1 = Join 2 = fact = 4,069; fact equals a fresh recomputation from staging | C3 |
| Data tests | 26 tests, stop / quarantine / warn; no stop failure; 1 warning (69 rows waiting for weather); 17 HDX placeholders quarantined | C4 |
| Star schema | foreign keys, grain, one representative row per district and date, unique keys: 0 violations | C5 |
| Idempotence | same period run twice: identical row count and SHA-256 of the sorted content for the 7 data tables (`run_log` left out because it grows; `quarantine` compared as distinct rows without run id and time) | Verify #1 and #2, Linux |
| Incremental + watermark | watermark = latest `created` loaded, saved once the items are in staging; next request `created >= watermark - 2 days`. Verify #1: watermark 2026-11-20T13:22:41Z, 11 items re-read, tables unchanged. Verify #2: watermark 2026-11-27T12:28:53Z, 15 items | C7, Verify |
| MongoDB bonus | raw features upserted into one document per distinct id (Verify #1: 998 into 737; Verify #2: 993 into 728); aggregation by tile and month | Verify, MongoDB workflow |
| Dashboard callbacks | 832 calls with the dashboard's cloud limits (10, 20, 30, 50 %): every month with every district, and every district; no error (Verify #2). Dashboard HTTP 200 on macOS | `check_dashboard.py` |
| CI | tests and a small real run on every push: passed | Actions > CI |
| Daily schedule | 8 scheduled runs (04:17 UTC, 21-28 November 2026), all successful; the MongoDB workflow ran after each | Actions > Daily pipeline |

## Audit of the analysis

- **Overlapping tiles.** 1,288 of 1,493 district-days had overlapping items. Counting each km² once moved the day cloud by
  0.15 points on average (4.56 at most) and changed 2 usable flags (1,103 -> 1,101).
- **Coverage.** Union of footprints in EPSG:32636; union coverage >= largest single item everywhere. Footprint / data area
  ratio median 1.00 (footprints follow valid pixels). The 95 % no-data rule removed 2 items (largest 374 km2, at most 30 % of a district).
- **Duplicates.** 28 tile-dates with more than one item: 19 repeated versions, 9 partial overlaps (`_0`/`_1`).
  18 dates with two satellites. All items of a date are combined before one representative row is flagged.
- **Delays.** 511 images: median 5.5 h, 90th percentile 27.2 h, 78.1 % within 24 h. Tiles 36SXB and 36SXC: median 27.2 h;
  the other six tiles 5.1-5.4 h. Over 72 h: S2B_36SXB_20260728_0_L2A (475.5 h) and S2B_37SBT_20260804_0_L2A (310.4 h),
  ESA processing 3.9 h and 2.3 h, both records created on 17 August 2026. Kept in every statistic.
- **Satellite vs weather.** 1,430 covered district-days with weather: 329 both clear, 746 image clear / model cloudy,
  22 image cloudy / model clear, 333 both cloudy; r = 0.55; model median 42 % on image-clear days.
  26 district-days (20 November) have no weather (NULL, not 0 %; 274 values are exactly 0 %): the extractor requests complete past UTC days only.
- **Window.** 19 May to 20 November 2026: parts of 7 months; May and November partial, June-October complete.
  Usable district-days: 1,101 in all, 961 in complete months.
