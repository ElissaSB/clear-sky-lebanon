# Verification

How the project is checked, and the results on the real data of the observation window (19 May to 20 November 2026).

## How to reproduce

```bash
pytest -q                                                   # unit and integration tests, no internet
python run_pipeline.py --start 2026-05-19 --end 2026-11-20  # live backfill of the window
python run_pipeline.py                                      # live incremental run (watermark - 2 days)
python scripts/verify_project.py                            # raw manifest, row accounting, tests, star schema, audit
python scripts/methodology.py                               # approved rule vs daily union; no-data threshold
python scripts/check_dashboard.py                           # every dashboard callback compared with SQL
python scripts/browser_check.py --shots shots               # real browser, 4 screen sizes (needs Playwright)
```

The **Verify** workflow (Actions > Verify > Run workflow) runs the same steps from a fresh clone on Linux, on the live
sources, rebuilds the warehouse twice from the saved raw files and compares both rebuilds with each other and with the live
warehouse; on macOS it runs the README commands and checks that the dashboard answers on port 8050. Every step runs with
`pipefail`, so a failing command fails the workflow. The evidence is uploaded as the `verify-evidence` artifact.

## Live evidence and offline evidence

| Evidence | Where it comes from |
|---|---|
| Live | requests to Earth Search, Open-Meteo and HDX during the backfill and the incremental runs (`logs/pipeline.log`, `data/raw/manifest.jsonl`) |
| Offline | `python run_pipeline.py --offline`: the warehouse rebuilt from the raw files saved by a live run, with no network |

**Live runs on GitHub Actions (Verify, 30 November 2026, on `main`):**
[run 46483437902](https://github.com/ElissaSB/clear-sky-lebanon/actions/runs/46483437902) passed on Linux and macOS. The
backfill read 739 items; the first incremental run 778 (39 acquired after the window, kept in staging only), the second
11 (created on or after the watermark minus 2 days). The live warehouse and two offline rebuilds of its raw files were
identical in every table; the audit passed 21 of 21 checks; the dashboard and browser checks, MongoDB (778 documents
after two loads) and the README commands on macOS all passed.

The results below come from an offline rebuild of the raw files of the live backfill of 29 November 2026 (739 Earth Search
items, 7 Open-Meteo responses, the HDX zip). The live runs of the Verify workflow on the same day produced the same star
schema (186 dates, 26 districts, 512 images, 4,071 fact rows) and the same answers.

## Results

| Check | Result |
|---|---|
| Unit and integration tests | 69 passed |
| Raw manifest | every listed file exists and matches its SHA-256 |
| Source rows | 739 Earth Search items (no repeated id); 35,712 Open-Meteo governorate-hours; 1,627 HDX polygons |
| Item accounting | 739 items = 512 images in the star schema + 2 almost empty (no-data >= 95 %) + 225 touching no Lebanese district + 0 acquired outside the window; 0 failed an item test |
| Boundary accounting | 1,627 polygons = 1,610 real cadastres + 17 placeholders in quarantine |
| Join 1 (items x districts) | 737 items x 26 districts: 4,131 intersecting pairs - 60 border slivers = 4,071 rows; 0 duplicate keys; 1,493 district-days, one representative row each |
| Join 2 (weather, nearest UTC hour) | 4,071 rows in, 4,071 out; 4,071 matched, 0 unmatched, 0 lost, 0 added; weather key unique |
| Weather rows | 35,712 rows, 0 quarantined, 0 conflicting repeats |
| Data tests | 66 of 66 passed (44 stop, 15 quarantine, 7 warn) plus 5 info counts |
| Star schema | `dim_date` 186 days, `dim_district` 26, `dim_image` 512, `fact_image_district` 4,071; keys and relationships tested in the load transaction |
| Fact table | rebuilt from staging with the pipeline's own functions and filters: same 4,071 image-district keys and the same values in all 12 analytical columns |
| Audit (`verify_project.py`) | 19 of 19 checks passed |
| Idempotence | two offline rebuilds of the same raw files give identical row counts, content hashes and answers |
| Dashboard callbacks | 2,866 callback calls (every month x district x cloud limit, clicks, reset, record flow); every KPI, map value, ranking bar, district page, delay figure and record count equals SQL |
| Browser test | 1280x720, 1366x768, 1440x900, 1920x1080: no console error, no horizontal overflow; usable district-days grow with the cloud limit (954 / 1,135 / 1,212 / 1,334 at 10 / 20 / 30 / 50 %) |

Items acquired after the window are counted separately: with the window ending on 10 November instead, the same raw files
give 739 = 482 images + 217 left out by rules + 40 acquired outside the window, and the audit passes 19 of 19.

## Answer (approved rule)

- 1,135 usable district-days of 1,456 covered (968 in the complete months June to October).
- Average usable days per district: May* 2.77, June 8.65, July 8.27, August 8.00, September 8.77, October 3.54, November* 3.65
  (* partial month).
- Bcharre has the most usable days (48 of 56 covered); Aley, Baabda, Beirut, Chouf, El Meten, Jezzine, Saida and West Bekaa
  have the fewest (42 each).
- Catalogue delay (512 images, one value per item): median 5.5 h, 90th percentile 27.2 h, 77.9 % within 24 h, 2 images
  over 72 h. 10 passes are split into two items (`_0` / `_1`); keeping only the first item of each pass (502 images) gives
  the same median, 5.5 h.
- Satellite vs weather (1,456 covered district-days, clear = cloud <= 20 %): agreement 45.0 %, Pearson r 0.53, 0 days
  without weather.

## Method checks

- **Approved rule vs daily union** (same 1,493 district-days): 1,135 usable under the approved rule, 1,101 under the union
  method; 46 days differ (40 usable only under the approved rule, because a cloudier second tile raises the area-weighted
  cloud above 20 %; 6 only under the union). Spearman correlation of the two district rankings: 0.40; 20 districts change
  rank, because the totals are close (42 to 48).
- **No-data threshold:** 90 % leaves out 60 items, 95 % (used) 2, 99 % none; the usable district-days stay 1,135 in all three.

The full source profile is in [PROFILING.md](PROFILING.md).
