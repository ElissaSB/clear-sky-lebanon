# Source profiling

Written by `python -m src.transform.profile` on 2026-11-29 15:13 UTC, from the raw files in `data/raw/`, before cleaning.

## Source 1: Earth Search (Sentinel-2 L2A items)

| check | result |
|---|---|
| pages | 9 |
| features saved (re-reads included) | 739 |
| distinct item ids | 739 |
| repeated reads of an id | 0 |
| features without an id | 0 |
| items missing a required field | 0 |
| items with cloud cover outside 0-100 | 0 |
| items with no-data % outside 0-100 | 0 |
| items 95 % or more empty | 2 |
| items indexed before they were acquired | 0 |
| items with a missing or invalid footprint | 0 |
| first acquisition | 2026-05-19 08:30:24.818000+00:00 |
| last acquisition | 2026-11-20 08:31:01.431000+00:00 |
| first created | 2026-05-19 13:44:28.978000+00:00 |
| last created | 2026-11-21 10:58:59.553000+00:00 |
| platform sentinel-2a | 240 |
| platform sentinel-2b | 247 |
| platform sentinel-2c | 252 |
| tile MGRS-36SXB | 57 |
| tile MGRS-36SXC | 58 |
| tile MGRS-36SXD | 57 |
| tile MGRS-36SYB | 112 |
| tile MGRS-36SYC | 59 |
| tile MGRS-36SYD | 56 |
| tile MGRS-37SBS | 112 |
| tile MGRS-37SBT | 114 |
| tile MGRS-37SBU | 114 |
| cloud cover [0, 10) | 462 |
| cloud cover [10, 20) | 103 |
| cloud cover [20, 30) | 49 |
| cloud cover [30, 50) | 53 |
| cloud cover [50, 80) | 41 |
| cloud cover [80, 95) | 20 |
| cloud cover [95, 100) | 11 |
| cloud cover min | 0.0 |
| cloud cover p25 | 0.046 |
| cloud cover median | 4.296 |
| cloud cover p75 | 19.008 |
| cloud cover max | 99.997 |
| no-data % [0, 10) | 464 |
| no-data % [10, 20) | 35 |
| no-data % [20, 30) | 1 |
| no-data % [30, 50) | 58 |
| no-data % [50, 80) | 62 |
| no-data % [80, 95) | 117 |
| no-data % [95, 100) | 2 |
| no-data % min | 0.0 |
| no-data % p25 | 0.0 |
| no-data % median | 0.069 |
| no-data % p75 | 38.941 |
| no-data % max | 98.934 |

| column | type | missing | distinct | min | max |
|---|---|---|---|---|---|
| id | str | 0 | 739 | S2A_36SXB_20260526_0_L2A | S2C_37SBU_20261120_0_L2A |
| datetime | str | 0 | 739 | 2026-05-19T08:30:24.818000Z | 2026-11-20T08:31:01.431000Z |
| created | str | 0 | 739 | 2026-05-19T13:44:28.978Z | 2026-11-21T10:58:59.553Z |
| updated | str | 0 | 739 | 2026-05-19T13:44:28.978Z | 2026-11-21T10:58:59.553Z |
| s2:generation_time | str | 0 | 117 | 2026-05-19T12:20:54.000000Z | 2026-11-20T11:53:04.000000Z |
| platform | str | 0 | 3 | sentinel-2a | sentinel-2c |
| grid:code | str | 0 | 9 | MGRS-36SXB | MGRS-37SBU |
| eo:cloud_cover | float | 0 | 735 | 0.0 | 99.996555 |
| s2:nodata_pixel_percentage | float | 0 | 415 | 0.0 | 98.934096 |

## Source 2: Open-Meteo (hourly cloud cover)

| check | result |
|---|---|
| responses | 7 |
| hourly rows saved (re-reads included) | 35712 |
| distinct governorate-hours | 35712 |
| repeated reads of a governorate-hour | 0 |
| governorates | 8 |
| rows with no cloud cover value | 0 |
| rows with cloud cover outside 0-100 | 0 |
| rows with cloud cover exactly 0 | 10632 |
| rows with an invalid time | 0 |
| first hour | 2026-05-19 00:00:00+00:00 |
| last hour | 2026-11-20 23:00:00+00:00 |
| cloud cover [0, 10) | 13041 |
| cloud cover [10, 20) | 1681 |
| cloud cover [20, 30) | 2180 |
| cloud cover [30, 50) | 6588 |
| cloud cover [50, 80) | 7575 |
| cloud cover [80, 95) | 2084 |
| cloud cover [95, 100) | 2563 |
| cloud cover min | 0.0 |
| cloud cover p25 | 0.0 |
| cloud cover median | 33.0 |
| cloud cover p75 | 60.0 |
| cloud cover max | 100.0 |

| column | type | missing | distinct | min | max |
|---|---|---|---|---|---|
| adm1_pcode | str | 0 | 8 | LB1 | LB8 |
| time | str | 0 | 4464 | 2026-05-19T00:00 | 2026-11-20T23:00 |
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
| empty geometries | 0 |
| rows whose adm1_pcode repeats an earlier row | 0 |
| distinct adm1_pcode | 8 |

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
| empty geometries | 0 |
| rows whose adm2_pcode repeats an earlier row | 0 |
| distinct adm2_pcode | 26 |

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
| empty geometries | 0 |
| rows whose adm3_pcode repeats an earlier row | 16 |
| distinct adm3_pcode | 1611 |
| placeholder polygons (code 0 or name 'Conflict') | 17 |
| distinct adm2_pcode (districts) | 27 |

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

## After staging

### earth_search

| check | result |
|---|---|
| rows | 739 |
| distinct id | 739 |
| items quarantined by an item test | 0 |
| missing id | 0 |
| missing acquired | 0 |
| missing created | 0 |
| missing updated | 0 |
| missing generation_time | 0 |
| missing platform | 0 |
| missing tile | 0 |
| missing cloud_cover | 0 |
| missing nodata_pct | 0 |
| missing footprint_wkt | 0 |
| missing raw_file | 0 |
| first acquisition | 2026-05-19 11:30:24.818000+03:00 |
| last acquisition | 2026-11-20 10:31:01.431000+02:00 |
| cloud cover [0, 10) | 462 |
| cloud cover [10, 20) | 103 |
| cloud cover [20, 30) | 49 |
| cloud cover [30, 50) | 53 |
| cloud cover [50, 80) | 41 |
| cloud cover [80, 95) | 20 |
| cloud cover [95, 100) | 11 |
| cloud cover min | 0.0 |
| cloud cover p25 | 0.046 |
| cloud cover median | 4.296 |
| cloud cover p75 | 19.008 |
| cloud cover max | 99.997 |

### open_meteo

| check | result |
|---|---|
| rows | 35712 |
| distinct governorate-hours | 35712 |
| missing cloud_cover (not published) | 0 |
| rows quarantined | 0 |
| governorates | 8 |
| first hour | 2026-05-19 03:00:00+03:00 |
| last hour | 2026-11-21 01:00:00+02:00 |

### hdx lbn_admin3

| check | result |
|---|---|
| rows | 1627 |
| real cadastres | 1610 |
| placeholders (quarantined) | 17 |
| districts referenced | 27 |
