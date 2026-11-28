# Source profiling

Written by `python -m src.transform.profile` on 2026-11-28 19:53 UTC, from the raw files in `data/raw/`, before cleaning.

## Source 1: Earth Search (Sentinel-2 L2A items)

| check | result |
|---|---|
| pages | 11 |
| features saved (re-reads included) | 743 |
| distinct item ids | 728 |
| repeated reads of an id | 15 |
| items with cloud cover outside 0-100 | 0 |
| items with no-data % outside 0-100 | 0 |
| items 95 % or more empty | 4 |
| items indexed before they were acquired | 0 |
| items with a missing or invalid footprint | 0 |

| column | type | missing | distinct | min | max |
|---|---|---|---|---|---|
| id | str | 0 | 728 | S2A_36SXB_20260605_0_L2A | S2C_37SBU_20261127_1_L2A |
| datetime | str | 0 | 728 | 2026-05-29T08:30:23.206000Z | 2026-11-27T08:21:05.477000Z |
| created | str | 0 | 728 | 2026-05-29T13:47:58.965Z | 2026-11-27T12:28:53.095Z |
| updated | str | 0 | 728 | 2026-05-29T13:47:58.965Z | 2026-11-27T12:28:53.095Z |
| s2:generation_time | str | 0 | 116 | 2026-05-29T12:20:19.000000Z | 2026-11-27T11:02:48.000000Z |
| platform | str | 0 | 3 | sentinel-2a | sentinel-2c |
| grid:code | str | 0 | 9 | MGRS-36SXB | MGRS-37SBU |
| eo:cloud_cover | float | 0 | 724 | 0.0 | 99.996555 |
| s2:nodata_pixel_percentage | float | 0 | 410 | 0.0 | 98.934096 |

## Source 2: Open-Meteo (hourly cloud cover)

| check | result |
|---|---|
| responses | 7 |
| hourly rows saved (re-reads included) | 35136 |
| distinct governorate-hours | 35136 |
| repeated reads of a governorate-hour | 0 |
| rows with no cloud cover value | 0 |
| rows with cloud cover outside 0-100 | 0 |
| rows with cloud cover exactly 0 | 10673 |

| column | type | missing | distinct | min | max |
|---|---|---|---|---|---|
| adm1_pcode | str | 0 | 8 | LB1 | LB8 |
| time | str | 0 | 4392 | 2026-05-29T00:00 | 2026-11-27T23:00 |
| cloud_cover | int | 0 | 101 | 0 | 100 |
| grid_lat | float | 0 | 8 | 33.283474 | 34.577972 |
| grid_lon | float | 0 | 8 | 35.30158 | 36.252636 |

## Source 3: HDX administrative boundaries

### Layer lbn_admin1

| check | result |
|---|---|
| polygons | 8 |
| coordinate system | EPSG:4326 |
| invalid geometries | 0 |
| rows whose adm1_pcode repeats an earlier row | 0 |

| column | type | missing | distinct | min | max |
|---|---|---|---|---|---|
| adm1_name | str | 0 | 8 | Akkar | South |
| adm1_name1 | str | 0 | 8 | البقاع | عكار |
| adm1_name2 | all missing | 8 | 0 |  |  |
| adm1_name3 | all missing | 8 | 0 |  |  |
| adm1_pcode | str | 0 | 8 | LB1 | LB8 |
| adm0_name | str | 0 | 1 | Lebanon | Lebanon |
| adm0_name1 | str | 0 | 1 | لبنان | لبنان |
| adm0_name2 | all missing | 8 | 0 |  |  |
| adm0_name3 | all missing | 8 | 0 |  |  |
| adm0_pcode | str | 0 | 1 | LB | LB |
| valid_on | Timestamp | 0 | 1 | 2024-11-13 00:00:00 | 2024-11-13 00:00:00 |
| valid_to | all missing | 8 | 0 |  |  |
| area_sqkm | float | 0 | 8 | 21.24834651 | 2849.26138834 |
| version | str | 0 | 1 | v02 | v02 |
| lang | str | 0 | 1 | en | en |
| lang1 | str | 0 | 1 | ar | ar |
| lang2 | all missing | 8 | 0 |  |  |
| lang3 | all missing | 8 | 0 |  |  |
| adm1_ref_n | str | 0 | 8 | Akkar | South |
| center_lat | float | 0 | 8 | 33.28326681 | 34.55238563 |
| center_lon | float | 0 | 8 | 35.3038002 | 36.29654991 |

### Layer lbn_admin2

| check | result |
|---|---|
| polygons | 26 |
| coordinate system | EPSG:4326 |
| invalid geometries | 0 |
| rows whose adm2_pcode repeats an earlier row | 0 |

| column | type | missing | distinct | min | max |
|---|---|---|---|---|---|
| adm2_name | str | 0 | 26 | Akkar | Zgharta |
| adm2_name1 | str | 0 | 26 | البترون | مرجعيون |
| adm2_name2 | all missing | 26 | 0 |  |  |
| adm2_name3 | all missing | 26 | 0 |  |  |
| adm2_pcode | str | 0 | 26 | LB11 | LB63 |
| adm1_name | str | 0 | 8 | Akkar | South |
| adm1_name1 | str | 0 | 8 | البقاع | عكار |
| adm1_name2 | all missing | 26 | 0 |  |  |
| adm1_name3 | all missing | 26 | 0 |  |  |
| adm1_pcode | str | 0 | 8 | LB1 | LB8 |
| adm0_name | str | 0 | 1 | Lebanon | Lebanon |
| adm0_name1 | str | 0 | 1 | لبنان | لبنان |
| adm0_name2 | all missing | 26 | 0 |  |  |
| adm0_name3 | all missing | 26 | 0 |  |  |
| adm0_pcode | str | 0 | 1 | LB | LB |
| valid_on | Timestamp | 0 | 1 | 2024-11-13 00:00:00 | 2024-11-13 00:00:00 |
| valid_to | all missing | 26 | 0 |  |  |
| area_sqkm | float | 0 | 26 | 21.24834651 | 2319.97684429 |
| version | str | 0 | 1 | v02 | v02 |
| lang | str | 0 | 1 | en | en |
| lang1 | str | 0 | 1 | ar | ar |
| lang2 | all missing | 26 | 0 |  |  |
| lang3 | all missing | 26 | 0 |  |  |
| adm2_ref_n | str | 0 | 26 | Akkar | Zgharta |
| center_lat | float | 0 | 26 | 33.18325878 | 34.55238563 |
| center_lon | float | 0 | 26 | 35.29010671 | 36.30191048 |

### Layer lbn_admin3

| check | result |
|---|---|
| polygons | 1627 |
| coordinate system | EPSG:4326 |
| invalid geometries | 0 |
| rows whose adm3_pcode repeats an earlier row | 16 |
| placeholder polygons (code 0 or name 'Conflict') | 17 |

| column | type | missing | distinct | min | max |
|---|---|---|---|---|---|
| adm3_name | str | 0 | 1546 | A'ain El-Mir (El Establ) | Zrariyeh |
| adm3_name1 | str | 80 | 1544 | أبو شاش | يونين |
| adm3_name2 | all missing | 1627 | 0 |  |  |
| adm3_name3 | all missing | 1627 | 0 |  |  |
| adm3_pcode | str | 0 | 1611 | 0 | 74181 |
| adm2_name | str | 0 | 27 | Akkar | Zgharta |
| adm2_name1 | str | 17 | 26 | البترون | مرجعيون |
| adm2_name2 | all missing | 1627 | 0 |  |  |
| adm2_name3 | all missing | 1627 | 0 |  |  |
| adm2_pcode | str | 0 | 27 | Conflict | LB63 |
| adm1_name | str | 0 | 9 | Akkar | South |
| adm1_name1 | str | 17 | 8 | البقاع | عكار |
| adm1_name2 | all missing | 1627 | 0 |  |  |
| adm1_name3 | all missing | 1627 | 0 |  |  |
| adm1_pcode | str | 0 | 9 | Conflict | LB8 |
| adm0_name | str | 0 | 1 | Lebanon | Lebanon |
| adm0_name1 | str | 0 | 1 | لبنان | لبنان |
| adm0_name2 | all missing | 1627 | 0 |  |  |
| adm0_name3 | all missing | 1627 | 0 |  |  |
| adm0_pcode | str | 0 | 1 | LB | LB |
| valid_on | Timestamp | 0 | 1 | 2024-11-13 00:00:00 | 2024-11-13 00:00:00 |
| valid_to | all missing | 1627 | 0 |  |  |
| area_sqkm | float | 0 | 1627 | 0.0018687 | 316.89695201 |
| version | str | 0 | 1 | v02 | v02 |
| lang | str | 0 | 1 | en | en |
| lang1 | str | 0 | 1 | ar | ar |
| lang2 | all missing | 1627 | 0 |  |  |
| lang3 | all missing | 1627 | 0 |  |  |
| adm3_ref_n | str | 0 | 1546 | AAbdelli | Zrariyeh |
| center_lat | float | 0 | 1626 | 33.06194944 | 34.67702765 |
| center_lon | float | 0 | 1627 | 35.12259165 | 36.5832163 |
