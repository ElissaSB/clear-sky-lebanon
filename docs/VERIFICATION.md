# Verification on real data

## Run and scope

The updated project was run locally on Windows with Python 3.12 and live Earth Search, HDX and Open-Meteo sources on
28 November 2026. The first run backfilled the six-month observation window; a second incremental run re-read the
watermark overlap. This is a local verification, not a GitHub Actions run.

| Run | Mode | Result | Items read | Fact rows |
|---|---|---|---:|---:|
| `20261128T193215Z` | Initial six-month backfill | Success | 728 distinct | 3,999 |
| `20261128T194321Z` | Incremental, two-day overlap | Success | 15 | 3,999 |

The observation window is 26 May 2026 19:43 UTC to 28 November 2026 19:43 UTC. The acquisition dates present are
29 May to 27 November; May and November are partial months, while June through October are complete.

## Verification results

| Check | Result |
|---|---|
| Offline unit tests | 44 passed |
| Raw manifest | 19 listed source files exist and match their recorded SHA-256 |
| Source rows | 728 distinct Earth Search ids; 35,136 Open-Meteo hourly rows; 1,627 HDX polygons |
| Row accounting | 728 items = 503 images in the star schema + 4 high-no-data items + 221 items outside the 26 districts |
| Boundary accounting | 1,627 polygons = 1,610 real cadastres + 17 placeholders quarantined |
| Data-quality tests | 45 checks on the second run; no stop-severity failures |
| Star schema | 183 dates, 26 districts, 503 images, 3,999 fact rows; zero foreign-key, grain or unique-key violations |
| Join checks | Join 2 preserved all 3,999 Join 1 rows; fact table matched a fresh recomputation from staging |
| Incremental watermark | Latest `created` value matched the saved watermark; second request used the required two-day overlap |
| Idempotence | All eight fingerprinted warehouse tables had identical row counts and SHA-256 fingerprints after the second run |
| Dashboard | 832 callback calls passed across 7 months and 26 districts; 0 district-days were missing weather |
| Verification script | 18 of 18 checks passed |

The two-run idempotence comparison excludes the growing run log and normalizes quarantine bookkeeping fields, as described
by `scripts/verify_project.py --fingerprint` and `--compare`.

## Findings from the verified window

- **Usable district-days:** 1,072 across all observed dates; 961 in the five complete months. A day is usable when the
  combined image footprints cover at least 50% of a district and estimated image cloud cover is no more than 20%.
- **Complete-month averages:** 8.69 usable days per district in June, 8.31 in July, 8.00 in August, 8.77 in September,
  and 3.19 in October. Partial months are excluded from this comparison.
- **Catalogue delay:** among 503 images in the star schema, median delay was 5.5 hours, the 90th percentile was 27.3 hours,
  and 78.3% appeared in the catalogue within 24 hours. Two images were indexed more than 72 hours after acquisition.
- **Satellite and weather comparison:** 1,430 covered district-days had at least 50% coverage and a weather value.
  Their Pearson correlation was 0.561. At a 20% clear/cloudy threshold, counts were 342 clear in both, 730 image-clear
  / model-cloudy, 25 image-cloudy / model-clear, and 333 cloudy in both.
- **Overlapping image footprints:** 1,265 district-days had overlapping items. Counting each part of the district once
  changed two usable-day flags; the mean cloud estimate changed by 0.15 percentage points on overlap days.

## Limitations

Earth Search cloud cover is item-level metadata, not a per-pixel cloud mask. Open-Meteo is a model value at one selected
point per governorate, not a local satellite observation or ground-truth measurement. Therefore, the comparison describes
association and differences between sources; it does not establish that either source is correct. The window also contains
partial first and last months, which are kept separate from complete-month comparisons.

Raw API response bodies are retained under `data/raw/` without reserialization. The Open-Meteo governorate mapping is kept
in `.points.json` sidecars, and the manifest records source, URL, time, record count and SHA-256. These results apply to
the source snapshot above; future API runs may return different records.
