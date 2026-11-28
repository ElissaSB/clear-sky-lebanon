# Presentation plan (15 minutes + 5 minutes of questions)

Slides: the PDF submitted with the report. The split below is a suggestion; we both present.

| Slide | Topic | Speaker | Time |
|---|---|---|---|
| 1-2 | Title, question, rules, users | Elissa | 1:30 |
| 3 | Sources and profiling | Elissa | 1:00 |
| 4-5 | Architecture, incremental extraction | Sara | 2:00 |
| 6 | **Live demo 1**: run the pipeline | Sara | 2:00 |
| 7-8 | One data problem and the fix; data tests and row counts | Elissa | 2:00 |
| 9 | Star schema and grain | Sara | 1:00 |
| 10-12 | Results: districts and months, catalogue delay, satellite vs weather | Elissa, Sara | 2:30 |
| 13 | **Live demo 2**: dashboard | Elissa | 2:00 |
| 14-16 | Reliability, limitations, thanks | Sara | 1:00 |

## Before the session (same day)

```bash
cd ~/Documents/GitHub/clear-sky-lebanon
source .venv/bin/activate
python run_pipeline.py              # brings the warehouse up to date (needs internet)
python scripts/check_dashboard.py   # must print "OK: ... callback calls"
```

Open a Terminal window with large font, and a browser tab on http://127.0.0.1:8050.

## Demo 1: the pipeline (2 minutes)

```bash
python run_pipeline.py
tail -n 20 logs/pipeline.log
python scripts/verify_project.py | tail -n 5
```

Point at: the Earth Search request line with `watermark=` and `created >= watermark - 2 days`; the data test lines with
`stop`, `quarantine`, `warn`; the new row in `run_log`.
If the internet fails: show `logs/pipeline.log` from the morning run, it has the same lines.

## Demo 2: the dashboard (2 minutes)

```bash
python dashboard/app.py
```

1. Overview: read the four amber boxes (the answer); point at the * on May and November.
2. Cloud limit 20 % → 50 %: October rises from 3.2 to 5.7 usable days per district. Back to 20 %.
3. Districts: click Baalbek on the map; the ranking shows `#1=` ties; the timeline shows October's cloudy dates.
4. Catalogue delay: tiles 36SXB and 36SXC are about a day slower; the two images over 72 hours.
5. Pipeline health: run log and quarantine, read from the warehouse.

The dashboard works offline once the warehouse exists.

## Questions we should be ready for

- *Why 50 % coverage and 20 % cloud?* The rules in the approved proposal; the cloud limit can be changed in the dashboard.
- *Why is cloud cover an estimate?* `eo:cloud_cover` is one value per 110 km tile; we combine tiles by area, each km² once.
  A per-pixel count would need the SCL band of each image (next step).
- *Why does the weather model disagree?* Different measures, places and heights (section 7 of the report). We do not say either is wrong.
- *What makes the pipeline idempotent?* Upserts in staging, `CREATE OR REPLACE` for the star schema, watermark saved after the load; proved by identical table hashes.
- *Why the two-day overlap?* Items can be indexed late; re-reading two days catches them, and upserts make re-reads harmless.
