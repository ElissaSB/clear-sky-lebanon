"""Clear Sky Lebanon dashboard: python dashboard/app.py, then open http://127.0.0.1:8050

Reads only the DuckDB warehouse built by run_pipeline.py (read only, once at start: restart after a new run)
and the district outlines saved by the pipeline. No internet is needed (no map tiles are loaded).
Styling: dashboard/assets/style.css (Dash loads it automatically).

Global filters (top bar, kept when changing page): month, district, cloud limit (20 % = approved rule;
10, 30, 50 % are exploratory), reset.
Pages: Overview | District explorer | Catalogue delay | Weather comparison | Pipeline health.
Callbacks:
    map click / ranking click / reset          -> filters
    month + district + cloud limit             -> overview numbers, map, ranking, monthly bars
    district + month + cloud limit             -> district explorer
    month + district                           -> catalogue delay
    month + district + cloud limit             -> weather comparison
    page                                       -> which filters apply (shown under the filter bar)
"""
import json
import math
import sys
from pathlib import Path

import duckdb
import pandas as pd
import plotly.graph_objects as go
from dash import Dash, Input, Output, State, ctx, dash_table, dcc, html, no_update

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.config import CLOUD_CHOICES, MAX_CLOUD, MAX_NODATA, MIN_COVERAGE, PROCESSED, WAREHOUSE  # noqa: E402
from src.extract.earth_search import WATERMARK_FILE  # noqa: E402
from src.results import month_status, observation_window  # noqa: E402

CREDIT = ("Contains modified Copernicus Sentinel data 2026 (Element 84 Earth Search) · "
          "Weather: Open-Meteo.com, CC BY 4.0 · Boundaries: OCHA / CDR via HDX, CC BY-IGO")

# Colours. One teal ramp for amounts (light -> dark, same on map, ranking and calendar); amber marks the
# chosen district; grey = partial month or no data. Status colours (green / amber / red) are only used for
# test results, always with a label.
RAMP = ["#edf6f5", "#cfe7e4", "#a7d3cf", "#78b9b6", "#4c9d9e", "#2f8086", "#1f646c", "#164a52"]
TEAL, NAVY, ACCENT, GREY, NO_DATA = "#2f8086", "#13283f", "#c97b1c", "#c8d1db", "#e6eaee"
INK, INK_2, MUTED, GRID = "#13283f", "#46586c", "#7b8a9b", "#edf0f3"
GOOD, WARN, BAD = "#2e7d5b", "#a8650f", "#b3412e"
FONT = "Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
ALL = "all"


# ---------------------------------------------------------------- data (warehouse only)
def _df(con, sql, params=None):
    try:
        return con.execute(sql, params or []).df()
    except duckdb.CatalogException:          # a table that an older warehouse does not have yet
        return pd.DataFrame()


def _one(con, sql, params=None, default=0):
    try:
        row = con.execute(sql, params or []).fetchone()
        return row if row is not None else default
    except duckdb.CatalogException:          # a table that this warehouse does not have
        return default


def load():
    with duckdb.connect(str(WAREHOUSE), read_only=True) as con:
        con.execute("SET TimeZone = 'UTC'")
        first, last = observation_window(con)
        days = con.execute("""
            SELECT f.district_key, d.district, d.governorate, dt.date, dt.year_month, f.image_key,
                   f.day_coverage, f.day_cloud, f.is_covered_day, f.weather_cloud, f.n_items_day, i.platform
            FROM fact_image_district f
            JOIN dim_district d USING (district_key) JOIN dim_date dt USING (date_key)
            JOIN dim_image i USING (image_key)
            WHERE f.is_day_representative""").df()
        images = con.execute("""SELECT image_key, platform, tile, acquired, created, delay_h, processing_h,
                                       strftime(acquired, '%Y-%m') AS year_month FROM dim_image""").df()
        pairs = con.execute("SELECT DISTINCT image_key, district_key FROM fact_image_district").df()
        districts = con.execute("SELECT district_key, district, governorate, area_km2 FROM dim_district "
                                "ORDER BY district").df()
        dates = con.execute("SELECT date, year_month FROM dim_date ORDER BY date").df()
        runs = con.execute("""
            SELECT run_id, mode, status, strftime(started_utc, '%Y-%m-%d %H:%M') AS started,
                   strftime(ended_utc, '%Y-%m-%d %H:%M') AS ended,
                   CAST(round(epoch(ended_utc) - epoch(started_utc)) AS INTEGER) AS seconds,
                   items_extracted, items_loaded, quarantined, items_left_out, fact_rows, message
            FROM run_log ORDER BY started_utc DESC""").df()
        quarantine = con.execute("SELECT source, check_name, reason, count(*) AS records FROM quarantine "
                                 "GROUP BY ALL ORDER BY records DESC").df()
        quality = _df(con, "SELECT * FROM quality_results")
        join_metrics = _df(con, "SELECT * FROM join_metrics")
        profile = _df(con, "SELECT * FROM source_profile")
        n_staging = con.execute("SELECT count(*) FROM stg_s2_items").fetchone()[0]
        n_outside_window = con.execute("SELECT count(*) FROM stg_s2_items WHERE CAST(acquired AS DATE) NOT BETWEEN ? "
                                       "AND ?", [first, last]).fetchone()[0]
        n_weather = _one(con, "SELECT count(*) FROM stg_weather", default=(0,))[0]
        n_polygons, n_cadastres = _one(con, "SELECT count(*), sum(is_valid::INT) FROM stg_cadastres", default=(0, 0))
        latest_image = con.execute("SELECT max(acquired) FROM dim_image").fetchone()[0]
    days["date"] = pd.to_datetime(days["date"])
    dates["date"] = pd.to_datetime(dates["date"])
    return dict(days=days, images=images, pairs=pairs, districts=districts, dates=dates, runs=runs,
                quarantine=quarantine, quality=quality, joins=join_metrics, profile=profile,
                n_staging=n_staging, n_outside_window=n_outside_window, n_weather=n_weather,
                n_polygons=n_polygons, n_cadastres=n_cadastres or 0, latest_image=latest_image, window=(first, last))


D = load()
DAYS, IMAGES, PAIRS, DISTRICTS, DATES, RUNS = D["days"], D["images"], D["pairs"], D["districts"], D["dates"], D["runs"]
WINDOW_START, WINDOW_END = D["window"]
GEOJSON = json.loads((PROCESSED / "districts.geojson").read_text())
MONTHS = sorted(DATES["year_month"].unique())
NAMES = DISTRICTS.set_index("district_key")["district"]
GOV = DISTRICTS.set_index("district_key")["governorate"]
PARTIAL = month_status(MONTHS, WINDOW_START, WINDOW_END)
LABEL = {m: f"{pd.Timestamp(m + '-01'):%b %Y}" + ("*" if PARTIAL[m] else "") for m in MONTHS}
SHORT = {m: f"{pd.Timestamp(m + '-01'):%b}" + ("*" if PARTIAL[m] else "") for m in MONTHS}
PERIOD = f"{WINDOW_START.day} {WINDOW_START:%b} – {WINDOW_END.day} {WINDOW_END:%b %Y}"
N_DAYS = len(DATES)
SUCCESS = RUNS[RUNS["status"] == "success"]
LAST_REFRESH = f"{SUCCESS.iloc[0]['ended']} UTC" if len(SUCCESS) else "no successful run"
LATEST_IMAGE = f"{pd.Timestamp(D['latest_image']).tz_convert('UTC'):%d %b %Y}" if D["latest_image"] is not None else "–"


def _bounds(geojson):
    xs, ys = [], []

    def walk(c):
        if isinstance(c[0], (int, float)):
            xs.append(c[0]), ys.append(c[1])
        else:
            for part in c:
                walk(part)
    for feature in geojson["features"]:
        walk(feature["geometry"]["coordinates"])
    return min(xs), min(ys), max(xs), max(ys)


_x0, _y0, _x1, _y1 = _bounds(GEOJSON)
MAP_CENTER = {"lon": (_x0 + _x1) / 2, "lat": (_y0 + _y1) / 2}
MAP_HEIGHT = 520
# zoom so that Lebanon fills the map height (MapLibre: 512 * 2^zoom px per 360 degrees of longitude)
MAP_ZOOM = math.log2((MAP_HEIGHT - 50) / (max(_y1 - _y0, 0.01) / math.cos(math.radians(MAP_CENTER["lat"])) * 512 / 360))


# ---------------------------------------------------------------- selections
def pick(frame, month=ALL, district=ALL, month_col="year_month"):
    out = frame
    if month and month != ALL:
        out = out[out[month_col] == month]
    if district and district != ALL and "district_key" in out:
        out = out[out["district_key"] == district]
    return out


def flags(days, cloud_limit):
    """Covered = an image covers >= 50 % of the district; usable = covered and its cloud <= the limit."""
    return days.assign(covered=days["is_covered_day"], usable=days["is_covered_day"] & (days["day_cloud"] <= cloud_limit))


def ordinal(n):
    n = int(n)
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def district_counts(month, cloud_limit):
    """Every district (0 when none): usable days, covered days, acquisition days, in the month or the window."""
    d = flags(pick(DAYS, month), cloud_limit)
    counts = d.groupby("district_key").agg(usable=("usable", "sum"), covered=("covered", "sum"),
                                           acquisitions=("date", "count"))
    out = DISTRICTS.set_index("district_key").join(counts).fillna(0).reset_index()
    for c in ["usable", "covered", "acquisitions"]:
        out[c] = out[c].astype(int)
    out["rank"] = out["usable"].rank(method="min", ascending=False).astype(int)
    tied = out.groupby("usable")["district_key"].transform("count") > 1
    out["rank_text"] = [("tied for " if t else "") + ordinal(r) for r, t in zip(out["rank"], tied)]
    out["share"] = out["usable"] / out["covered"].where(out["covered"] > 0)
    return out


def images_for(month=ALL, district=ALL):
    img = pick(IMAGES, month)
    if district and district != ALL:
        img = img[img["image_key"].isin(PAIRS.loc[PAIRS["district_key"] == district, "image_key"])]
    return img


def compared(month, district):
    """Covered district-days with a weather value (missing weather is left out, never read as 0 %)."""
    d = pick(DAYS, month, district)
    covered = d[d["is_covered_day"]]
    return covered[covered["weather_cloud"].notna()], int(covered["weather_cloud"].isna().sum())


# ---------------------------------------------------------------- building blocks
def style(fig, height=320, legend=False):
    fig.update_layout(
        font={"family": FONT, "color": INK_2, "size": 12}, paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)", margin={"l": 8, "r": 8, "t": 8, "b": 8}, height=height,
        barcornerradius=4, showlegend=legend, clickmode="event", dragmode=False,
        legend={"orientation": "h", "y": 1.02, "yanchor": "bottom", "x": 0, "xanchor": "left", "title": None,
                "font": {"size": 12}},
        hoverlabel={"bgcolor": NAVY, "bordercolor": NAVY, "font": {"family": FONT, "color": "white", "size": 13}})
    fig.update_xaxes(showgrid=False, zeroline=False, linecolor=GRID, ticks="", title_font={"size": 12, "color": MUTED},
                     fixedrange=True)
    fig.update_yaxes(gridcolor=GRID, zeroline=False, showline=False, ticks="", title_font={"size": 12, "color": MUTED},
                     fixedrange=True)
    return fig


def empty(text="No data for this selection", height=320):
    fig = go.Figure()
    fig.add_annotation(text=text, showarrow=False, font={"color": MUTED, "size": 14}, x=0.5, y=0.5,
                       xref="paper", yref="paper")
    fig.update_xaxes(visible=False)
    fig.update_yaxes(visible=False)
    return style(fig, height)


def graph(graph_id=None, figure=None):
    args = {"config": {"displayModeBar": False, "scrollZoom": False, "responsive": True}, "className": "graph"}
    if graph_id:
        args["id"] = graph_id
    if figure is not None:
        args["figure"] = figure
    return dcc.Graph(**args)


def panel(title, *children, grow=1, hint=None, panel_id=None):
    head = [html.Div(title, className="panel-title", **({"id": f"{panel_id}-title"} if panel_id else {}))]
    if hint:
        head.append(html.Div(hint, className="panel-hint"))
    return html.Div([html.Div(head, className="panel-head"), *children], className="panel",
                    style={"flex": f"{grow} 1 0"})


def kpi(label, kpi_id, tip=None):
    return html.Div([html.Div(label, className="kpi-label", title=tip or ""),
                     html.Div(id=kpi_id, className="kpi-value"),
                     html.Div(id=f"{kpi_id}-note", className="kpi-note")], className="kpi")


def row(*children, cls="row"):
    return html.Div([c for c in children if c is not None], className=cls)


def table(frame, page_size=10, table_id=None, status_col=None):
    conditional = []
    if status_col:
        for value, colour in [("✓ pass", GOOD), ("! warn", WARN), ("✗ fail", BAD), ("i info", MUTED)]:
            conditional.append({"if": {"filter_query": f'{{{status_col}}} = "{value}"', "column_id": status_col},
                                "color": colour, "fontWeight": 600})
    args = dict(
        data=frame.to_dict("records"), columns=[{"name": c.replace("_", " "), "id": c} for c in frame.columns],
        page_size=page_size, style_as_list_view=True, style_table={"overflowX": "auto"},
        style_header={"fontWeight": 600, "backgroundColor": "white", "color": MUTED, "fontSize": "11px",
                      "textTransform": "uppercase", "letterSpacing": "0.04em", "borderBottom": f"1px solid {GRID}"},
        style_cell={"fontFamily": FONT, "fontSize": "13px", "padding": "8px 10px", "textAlign": "left", "color": INK,
                    "border": "none", "borderBottom": f"1px solid {GRID}", "whiteSpace": "normal", "maxWidth": "420px",
                    "backgroundColor": "white"},
        style_data_conditional=[{"if": {"state": "active"}, "backgroundColor": "white", "border": "none"},
                                {"if": {"state": "selected"}, "backgroundColor": "white", "border": "none"},
                                *conditional],
        cell_selectable=False)
    if table_id:
        args["id"] = table_id
    return dash_table.DataTable(**args)


# ---------------------------------------------------------------- pipeline health (fixed at start)
def latest(frame):
    if frame.empty:
        return frame
    ids = [r for r in RUNS["run_id"] if r in set(frame["run_id"])]
    return frame[frame["run_id"] == ids[0]] if ids else frame.iloc[0:0]


LAST_RUN = RUNS.iloc[0] if len(RUNS) else None
LAST_OK = SUCCESS.iloc[0] if len(SUCCESS) else None
QUALITY = D["quality"][D["quality"]["run_id"] == LAST_OK["run_id"]] if LAST_OK is not None and len(D["quality"]) else pd.DataFrame()
TESTS = QUALITY[QUALITY["severity"] != "info"] if len(QUALITY) else QUALITY
N_PASS = int(TESTS["passed"].sum()) if len(TESTS) else 0
N_WARN = int((~TESTS["passed"] & (TESTS["severity"] == "warn")).sum()) if len(TESTS) else 0
N_FAIL = int((~TESTS["passed"] & (TESTS["severity"] != "warn")).sum()) if len(TESTS) else 0
JOINS = latest(D["joins"])
PROFILE = latest(D["profile"])
QUAR = D["quarantine"]
SOURCE_NAMES = {"hdx": "HDX boundaries", "earth_search": "Earth Search", "open_meteo": "Open-Meteo"}


def status_text(passed, severity):
    if severity == "info":
        return "i info"
    return "✓ pass" if passed else ("! warn" if severity == "warn" else "✗ fail")


def quality_table():
    if TESTS.empty and QUALITY.empty:
        return html.P("No test results in this warehouse yet.", className="note")
    q = QUALITY.assign(status=[status_text(p, s) for p, s in zip(QUALITY["passed"], QUALITY["severity"])])
    q = q[["step", "test", "severity", "status", "detail"]].rename(columns={"detail": "observed"})
    order = {"✗ fail": 0, "! warn": 1, "✓ pass": 2, "i info": 3}
    q = q.iloc[q["status"].map(order).argsort(kind="stable")]
    return table(q, page_size=12, table_id="quality-table", status_col="status")


JOIN_LABELS = {
    "join1_items_x_districts": "Join 1 · items × districts", "join2_weather": "Join 2 · weather (nearest UTC hour)"}
METRIC_LABELS = {
    "items_in": "items in", "districts_in": "districts in", "candidate_pairs": "intersecting pairs",
    "pairs_slivers": "border slivers removed (< 0.1 %)", "pairs_kept": "pairs kept", "items_matched": "items matched",
    "items_no_district": "items touching no district", "rows_out": "rows out", "duplicate_keys": "duplicate keys",
    "images_out": "distinct images out", "districts_out": "distinct districts out", "district_days": "district-days",
    "representative_rows": "representative rows", "rows_in": "rows in", "weather_rows": "weather rows",
    "duplicate_weather_keys": "repeated weather keys", "matched": "matched", "unmatched": "unmatched",
    "rows_lost": "rows lost", "rows_added": "rows added", "governorate_link_missing": "without governorate link"}


def join_tables():
    if JOINS.empty:
        return [html.P("No join counts in this warehouse yet.", className="note")]
    out = []
    for name, part in JOINS.groupby("join_name", sort=True):
        t = part[part["metric"] != "expected"][["metric", "value"]].copy()
        t["metric"] = t["metric"].map(lambda m: METRIC_LABELS.get(m, m))
        out.append(panel(JOIN_LABELS.get(name, name), table(t, page_size=14)))
    return out


def profile_table():
    if PROFILE.empty:
        return html.P("No profile in this warehouse yet.", className="note")
    wanted = {("earth_search", "raw"): ["features saved (re-reads included)", "distinct item ids",
                                         "repeated reads of an id", "items missing a required field",
                                         "items with a missing or invalid footprint", f"items {MAX_NODATA:.0f} % or more empty"],
              ("earth_search", "staging"): ["rows", "items quarantined by an item test"],
              ("open_meteo", "raw"): ["hourly rows saved (re-reads included)", "distinct governorate-hours",
                                      "rows with no cloud cover value", "rows with cloud cover outside 0-100"],
              ("open_meteo", "staging"): ["rows", "rows quarantined", "missing cloud_cover (not published)"],
              ("hdx lbn_admin3", "raw"): ["polygons", "invalid geometries",
                                          "placeholder polygons (code 0 or name 'Conflict')"],
              ("hdx lbn_admin3", "staging"): ["real cadastres", "placeholders (quarantined)", "districts referenced"]}
    rows = []
    for (source, stage), metrics in wanted.items():
        part = PROFILE[(PROFILE["source"] == source) & (PROFILE["stage"] == stage)].set_index("metric")["value"]
        for m in metrics:
            if m in part:
                rows.append({"source": source.replace("_", " "), "stage": stage, "metric": m, "value": part[m]})
    return table(pd.DataFrame(rows), page_size=20)


def watermark_text():
    if WATERMARK_FILE.exists():
        wm = json.loads(WATERMARK_FILE.read_text())
        return wm.get("created", "–")[:19].replace("T", " "), f"saved by run {wm.get('run_id', '')}"
    return "–", "none yet (period runs only)"


# ---------------------------------------------------------------- fixed figures
DELAY_BINS = [(0, 6, "0–6 h"), (6, 12, "6–12 h"), (12, 24, "12–24 h"), (24, 72, "1–3 days"),
              (72, 168, "3–7 days"), (168, float("inf"), "> 7 days")]


# ---------------------------------------------------------------- layout
def filter_bar():
    months = [{"label": "Whole period", "value": ALL}] + [{"label": LABEL[m], "value": m} for m in MONTHS]
    districts = [{"label": "All districts", "value": ALL}] + [{"label": n, "value": k} for k, n in NAMES.items()]
    return html.Div(className="filters", children=[
        html.Div([html.Label("Month", className="f-label"),
                  dcc.Dropdown(months, ALL, id="month", clearable=False, searchable=False, className="dd")],
                 className="f f-month"),
        html.Div([html.Label("District", className="f-label"),
                  dcc.Dropdown(districts, ALL, id="district", clearable=False, className="dd")], className="f f-district"),
        html.Div([html.Label("Cloud limit", className="f-label",
                             title=f"Highest cloud cover for a usable image. {MAX_CLOUD:.0f} % is the approved rule; "
                                   "the other limits are exploratory."),
                  html.Div([dcc.RadioItems([{"label": f"{v} %", "value": v} for v in CLOUD_CHOICES], int(MAX_CLOUD),
                                           id="cloud", className="pills", inline=True),
                            html.Span(id="cloud-tag", className="tag")], className="cloud-wrap")],
                 className="f f-cloud"),
        html.Button("Reset", id="reset", className="reset", n_clicks=0),
    ])


overview_page = [
    row(kpi("Usable district-days", "o-usable",
            tip=f"District-days with an image covering ≥ {MIN_COVERAGE:.0%} of the district and cloud ≤ the limit. "
                "Each district counts once per date."),
        kpi("Median catalogue delay", "o-delay", tip="Earth Search record created − acquisition, one value per image."),
        html.Div(id="o-answer", className="answer")),
    row(panel("Usable district-days by district", graph("map"), grow=3, hint="click a district", panel_id="map"),
        panel("District ranking", graph("ranking"), grow=2, hint="usable / covered days · click a bar")),
    row(panel("Monthly image availability", graph("monthly"), hint="* partial month", panel_id="monthly")),
]

explorer_page = [
    html.Div(id="x-empty", className="empty-state",
             children="Choose a district on the map or in the filter bar."),
    html.Div(id="x-body", children=[
        html.Div([html.H2(id="x-name"), html.Span(id="x-gov", className="x-gov")], className="x-head"),
        row(kpi("Usable days", "x-usable"), kpi("Covered days", "x-covered",
                                                       tip=f"An image covers ≥ {MIN_COVERAGE:.0%} of the district."),
            kpi("Acquisition days", "x-acq", tip="Dates with any image over the district."),
            kpi("National rank", "x-rank")),
        row(panel("Acquisition calendar", graph("calendar"), grow=3, hint="every day of the period"),
            panel("Cloud on covered days", graph("x-cloud"), grow=2, hint="dashed = cloud limit")),
    ]),
]

delay_page = [
    row(kpi("Median catalogue delay", "d-median"), kpi("90th percentile", "d-p90"), kpi("In catalogue within 24 h", "d-24"),
        kpi("Catalogue items", "d-n", tip="Each unique STAC item counted once, however many districts it covers.")),
    row(panel("Catalogue delay", graph("d-hist"), grow=3, hint="catalogue items by hours to appear in Earth Search"),
        panel("Median by month", graph("d-month"), grow=2, hint="bars = median · line = 90th percentile")),
    row(panel("Catalogue items over 72 hours", html.Div(id="d-outliers"), hint="kept in every statistic")),
]

weather_page = [
    row(kpi("Compared district-days", "w-n"), kpi("Agree", "w-agree"), kpi("Disagree", "w-disagree"),
        kpi("Missing weather", "w-missing", tip="Covered district-days without a weather value: left out, never 0 %.")),
    row(panel("Sentinel-2 vs Open-Meteo verdict", graph("w-matrix"), grow=2, hint="clear = cloud ≤ limit"),
        panel("Cloud cover: image vs weather model", graph("w-density"), grow=3, hint="dotted = same value")),
    html.Details([html.Summary("About these values"), html.P(
        "Sentinel-2: eo:cloud_cover of the image that represents the district-day (a value for the whole tile). "
        "Open-Meteo: modelled cloud cover at one point per governorate, at the UTC hour nearest to that image. "
        "Different measurements at different scales: agreement describes how often they match, nothing more.")],
        className="details"),
]

# ---------------------------------------------------------------- pipeline health: where every record went
RULE = QUAR["check_name"].str.startswith("rule:") if len(QUAR) else pd.Series(dtype=bool)
EXCLUDED = QUAR[RULE] if len(QUAR) else QUAR          # valid records that the business rules leave out
QUARANTINED = QUAR[~RULE] if len(QUAR) else QUAR      # records that failed a data test
N_EXCLUDED = int(EXCLUDED["records"].sum()) + int(D["n_outside_window"]) if len(QUAR) else int(D["n_outside_window"])
N_QUARANTINED = int(QUARANTINED["records"].sum()) if len(QUARANTINED) else 0


def _records(frame, source, rule=None):
    part = frame[frame["source"] == source] if len(frame) else frame
    if rule is not None and len(part):
        part = part[part["check_name"].str.contains(rule, regex=False)]
    return int(part["records"].sum()) if len(part) else 0


def accounting():
    """Per source: total records = used + excluded by a rule + quarantined (failed a test)."""
    es_q = _records(QUARANTINED, "earth_search")
    return [
        ("Earth Search items", [("in the star schema", len(IMAGES), "used"),
                                ("outside Lebanon", _records(EXCLUDED, "earth_search", "no Lebanese district"), "excluded"),
                                (f"≥ {MAX_NODATA:.0f} % empty", _records(EXCLUDED, "earth_search", "almost-empty"), "excluded"),
                                ("acquired outside the window", int(D["n_outside_window"]), "excluded"),
                                ("failed a test", es_q, "quarantined")]),
        ("Open-Meteo hourly rows", [("in staging", int(D["n_weather"]), "used"),
                                    ("failed a test", _records(QUARANTINED, "open_meteo"), "quarantined")]),
        ("HDX polygons", [("real cadastres", int(D["n_cadastres"]), "used"),
                          ("placeholders (code 0)", _records(QUARANTINED, "hdx"), "quarantined")]),
    ]


FLOW_COLOURS = {"used": TEAL, "excluded": "#b9c4cf", "quarantined": ACCENT}


def flow_card(title, parts):
    total = sum(n for _, n, _ in parts)
    bar = [html.Div(className="seg", title=f"{label}: {n:,}",
                    style={"flex": f"{n} 0 0", "minWidth": "3px", "background": FLOW_COLOURS[kind]})
           for label, n, kind in parts if n]
    legend = [html.Div([html.Span(className="dot", style={"background": FLOW_COLOURS[kind]}),
                        html.Span(label, className="flow-label"), html.Span(f"{n:,}", className="flow-n")],
                       className="flow-row" + ("" if n else " zero")) for label, n, kind in parts]
    return html.Div([html.Div(title, className="kpi-label"), html.Div(f"{total:,}", className="kpi-value"),
                     html.Div(bar, className="flow-bar"), html.Div(legend, className="flow-legend")],
                    className="kpi flow")


def tests_by_step():
    if TESTS.empty:
        return html.P("No test results in this warehouse yet.", className="note")
    tiles = []
    for step, g in TESTS.groupby("step", sort=False):
        ok = int(g["passed"].sum())
        bad = len(g) - ok
        tiles.append(html.Div([html.Div(step.replace("_", " "), className="step-name"),
                               html.Div(f"{ok}/{len(g)}", className="step-n"),
                               html.Div("✓" if bad == 0 else f"{bad} ✗", className="step-mark" + ("" if bad == 0 else " bad"))],
                              className="step"))
    return html.Div(tiles, className="steps")


def join_summary():
    if JOINS.empty:
        return html.P("No join counts in this warehouse yet.", className="note")
    m = {(r.join_name, r.metric): r.value for r in JOINS.itertuples()}
    j1, j2 = (lambda k: m.get(("join1_items_x_districts", k), "–")), (lambda k: m.get(("join2_weather", k), "–"))

    def fmt(v):
        try:
            return f"{int(v):,}"
        except (TypeError, ValueError):
            return str(v)

    def line(*parts):
        return html.Div([html.Span(fmt(p) if i % 2 == 0 else p, className="eq-n" if i % 2 == 0 else "eq-t")
                         for i, p in enumerate(parts)], className="eq")
    return html.Div([
        html.Div([html.Div("Join 1 · items × districts (≥ 0.1 % overlap)", className="eq-title"),
                  line(j1('candidate_pairs'), "intersecting pairs −", j1("pairs_slivers"), "border slivers =",
                       j1('rows_out'), "rows"),
                  line(j1("district_days"), "district-days ·", j1("representative_rows"), "representative rows ·",
                       j1("duplicate_keys"), "duplicate keys")], className="eq-block"),
        html.Div([html.Div("Join 2 · weather at the nearest UTC hour", className="eq-title"),
                  line(j2('rows_in'), "rows in →", j2('rows_out'), "rows out ·",
                       j2("rows_lost"), "lost ·", j2("rows_added"), "added"),
                  line(j2('matched'), "matched ·", j2("unmatched"), "without weather ·",
                       j2("duplicate_weather_keys"), "repeated weather keys")], className="eq-block"),
    ], className="eqs")


def reasons_table(frame, extra=None):
    rows = [{"source": SOURCE_NAMES.get(r.source, r.source), "reason": r.reason, "records": int(r.records)}
            for r in frame.itertuples()] if len(frame) else []
    rows += extra or []
    if not rows:
        return html.P("None.", className="note")
    return table(pd.DataFrame(rows), page_size=6)


_wm, _wm_note = watermark_text()
_last_ok = f"{LAST_OK['ended']} UTC · {LAST_OK['mode']}" if LAST_OK is not None else ""
health_page = [
    row(html.Div([html.Div("Latest run", className="kpi-label"),
                  html.Div(str(LAST_RUN["status"]).capitalize() if LAST_RUN is not None else "–",
                           className=f"kpi-value status-{LAST_RUN['status'] if LAST_RUN is not None else 'none'}"),
                  html.Div(f"{LAST_RUN['started']} UTC · {LAST_RUN['mode']}" if LAST_RUN is not None else "",
                           className="kpi-note")], className="kpi"),
        html.Div([html.Div("Data tests passed", className="kpi-label",
                           title="Pass/fail data tests of the latest successful run (info counts excluded)."),
                  html.Div(f"{N_PASS} / {len(TESTS)}", className="kpi-value"),
                  html.Div(f"{N_WARN} warning{'s' * (N_WARN != 1)} · {N_FAIL} failed", className="kpi-note")],
                 className="kpi"),
        html.Div([html.Div("Excluded by rules", className="kpi-label",
                           title="Valid records outside the question: outside Lebanon, almost empty, or acquired "
                                 "after the observation window."),
                  html.Div(f"{N_EXCLUDED:,}", className="kpi-value"),
                  html.Div("valid, out of scope", className="kpi-note")], className="kpi"),
        html.Div([html.Div("Quarantined", className="kpi-label", title="Records that failed a data test, kept with "
                                                                       "the reason."),
                  html.Div(f"{N_QUARANTINED:,}", className="kpi-value"),
                  html.Div(" · ".join(f"{SOURCE_NAMES.get(s, s)} {int(n)}" for s, n in
                                      QUARANTINED.groupby("source")["records"].sum().items()) or "none",
                           className="kpi-note")], className="kpi"),
        html.Div([html.Div("Watermark (created)", className="kpi-label"), html.Div(_wm, className="kpi-value small"),
                  html.Div(_wm_note, className="kpi-note")], className="kpi")),
    row(*[flow_card(title, parts) for title, parts in accounting()], cls="row flows"),
    row(panel("Data tests by step", tests_by_step(), grow=2, hint=f"latest successful run · {_last_ok}"),
        panel("Join row counts", join_summary(), grow=3, hint="latest run")),
    html.Details([html.Summary("All data tests"), quality_table()], className="details block"),
    html.Details([html.Summary("Excluded and quarantined records by reason"),
                  row(panel("Excluded by rules", reasons_table(
                      EXCLUDED, [{"source": "Earth Search", "reason": "acquired outside the observation window "
                                  "(kept in staging)", "records": int(D["n_outside_window"])}]
                      if D["n_outside_window"] else None)),
                      panel("Quarantined (failed a test)", reasons_table(QUARANTINED)))], className="details block"),
    html.Details([html.Summary("Join metrics"), row(*join_tables())], className="details block"),
    html.Details([html.Summary("Source profile (raw files and staging)"), profile_table()], className="details block"),
    html.Details([html.Summary("Run history"),
                  table(RUNS[["started", "mode", "status", "seconds", "items_extracted", "items_loaded",
                              "quarantined", "items_left_out", "fact_rows"]], page_size=8)], className="details block"),
]


def page(label, value, children):
    return dcc.Tab(label=label, value=value, className="nav-tab", selected_className="nav-tab--on",
                   children=html.Div([c for c in children if c is not None], className="page"))


app = Dash(__name__, title="Clear Sky Lebanon")
app.layout = html.Div(className="app", children=[
    html.Header(className="top", children=html.Div(className="top-inner", children=[
        html.Div([html.Div("Clear Sky Lebanon", className="brand"),
                  html.Div("Sentinel-2 availability monitor", className="sub")]),
        html.Div([html.Span(PERIOD, className="chip"), html.Span(f"{len(NAMES)} districts", className="chip"),
                  html.Span(f"Latest image {LATEST_IMAGE}", className="chip",
                            title="Most recent acquisition in the warehouse (UTC)"),
                  html.Span(f"Data refreshed {LAST_REFRESH}", className="chip faint",
                            title="End of the latest successful pipeline run")], className="chips"),
    ])),
    html.Div(id="filter-bar", className="bar", children=html.Div(className="bar-inner", children=[
        filter_bar(), html.Div(id="scope", className="scope")])),
    html.Main(className="main", children=[
        dcc.Tabs(id="tabs", value="overview", className="nav", mobile_breakpoint=0, parent_className="nav-wrap",
                 children=[page("Overview", "overview", overview_page),
                           page("District explorer", "explorer", explorer_page),
                           page("Catalogue delay", "delay", delay_page),
                           page("Weather comparison", "weather", weather_page),
                           page("Pipeline health", "health", health_page)]),
        html.Footer(CREDIT, className="credit"),
    ]),
])


# ---------------------------------------------------------------- callbacks
@app.callback(Output("district", "value"), Output("month", "value"), Output("cloud", "value"),
              Input("map", "clickData"), Input("ranking", "clickData"), Input("reset", "n_clicks"),
              prevent_initial_call=True)
def filters(map_click, rank_click, _reset):
    return resolve_filters(ctx.triggered_id, map_click, rank_click)


def resolve_filters(trigger, map_click, rank_click):
    """(district, month, cloud) after a click on the map or the ranking, or after reset."""
    if trigger == "reset":
        return ALL, ALL, int(MAX_CLOUD)
    click = map_click if trigger == "map" else rank_click
    if not click or not click.get("points"):
        return no_update, no_update, no_update
    point = click["points"][0]
    key = point.get("location") or (point.get("customdata") or [None])[0]
    return (key if key in NAMES.index else no_update), no_update, no_update


SCOPES = {"overview": ("month", "district", "cloud limit"), "explorer": ("month", "district", "cloud limit"),
          "delay": ("month", "district"), "weather": ("month", "district", "cloud limit"), "health": ()}


@app.callback(Output("scope", "children"), Output("cloud-tag", "children"), Output("cloud-tag", "className"),
              Output("filter-bar", "style"), Input("tabs", "value"), Input("cloud", "value"))
def scope(tab, cloud_limit):
    used = SCOPES.get(tab, ())
    hidden = {"display": "none"} if not used else {}      # Pipeline health: no filter applies, so no filter bar
    parts = [html.Span(name, className="on" if name in used else "off") for name in ("month", "district", "cloud limit")]
    text = [html.Span("Filters used here:" if used else "Filters not used on this page", className="lead"), *parts]
    tag = "approved rule" if cloud_limit == int(MAX_CLOUD) else "exploratory"
    return text, tag, "tag " + ("tag-rule" if cloud_limit == int(MAX_CLOUD) else "tag-explore"), hidden


@app.callback(Output("o-usable", "children"), Output("o-usable-note", "children"),
              Output("o-delay", "children"), Output("o-delay-note", "children"), Output("o-answer", "children"),
              Output("map", "figure"), Output("ranking", "figure"), Output("monthly", "figure"),
              Output("monthly-title", "children"),
              Input("month", "value"), Input("district", "value"), Input("cloud", "value"))
def overview(month, district, cloud_limit):
    counts = district_counts(month, cloud_limit)
    where = LABEL[month] if month != ALL else PERIOD
    if district == ALL:
        usable, covered = int(counts["usable"].sum()), int(counts["covered"].sum())
        usable_note = f"of {covered:,} covered · {where}"
    else:
        me = counts.set_index("district_key").loc[district]
        usable, covered = int(me["usable"]), int(me["covered"])
        usable_note = f"of {covered} covered · {NAMES[district]}"
    delay = images_for(month, district)["delay_h"]
    kpis = (f"{usable:,}", usable_note,
            f"{delay.median():.1f} h" if len(delay) else "–", f"{len(delay):,} catalogue items" if len(delay) else "no catalogue item",
            answer_text(counts, month, district, cloud_limit, delay))
    return (*kpis, map_figure(counts, district), ranking_figure(counts, district),
            *monthly_figure(district, cloud_limit, month))


def answer_text(counts, month, district, cloud_limit, delay):
    """The result of the current selection in two sentences (follows every filter)."""
    when = f"In {LABEL[month].rstrip('*')}, " if month != ALL else ""
    limit = "" if cloud_limit == int(MAX_CLOUD) else f" (cloud ≤ {cloud_limit} %, exploratory)"
    days = lambda n: f"{n} usable day{'s' * (n != 1)}"
    if district != ALL:
        me = counts.set_index("district_key").loc[district]
        first = f"{when}{NAMES[district]} had {days(int(me['usable']))}{limit}, {me['rank_text']} of {len(NAMES)} districts."
    else:
        top = int(counts["usable"].max()) if len(counts) else 0
        leaders = counts[counts["usable"] == top].sort_values("district")["district"].tolist()
        if top == 0:
            first = f"{when}no district had a usable day{limit}."
        elif len(leaders) == 1:
            first = f"{when}{leaders[0]} led with {days(top)}{limit}."
        elif len(leaders) == len(NAMES):
            first = f"{when}all {len(NAMES)} districts tied with {days(top)}{limit}."
        elif len(leaders) <= 3:
            first = f"{when}{', '.join(leaders[:-1])} and {leaders[-1]} tied for the lead with {days(top)}{limit}."
        else:
            first = f"{when}{len(leaders)} districts tied for the lead with {days(top)}{limit}."
    second = (f"The median catalogue delay{' of its images' if district != ALL else ''} was {delay.median():.1f} hours." if len(delay)
              else "No image appeared in the catalogue for this selection.")
    return first[0].upper() + first[1:] + " " + second


def map_figure(counts, district):
    has = counts[counts["acquisitions"] > 0]
    # the colour scale starts at 0, so equal steps of colour are equal numbers of days and small differences
    # between districts look small; the ranking next to the map gives the exact values
    top = max(1, int(has["usable"].max()) if len(has) else 1)
    none = counts[counts["acquisitions"] == 0]
    share = has["share"].map(lambda v: f"{v:.0%} of covered days usable" if v == v else "no covered day")
    custom = pd.DataFrame({"name": has["district"], "gov": has["governorate"], "cov": has["covered"],
                           "acq": has["acquisitions"], "share": share, "rank": has["rank_text"]})
    fig = go.Figure(go.Choroplethmap(
        geojson=GEOJSON, featureidkey="properties.adm2_pcode", locations=has["district_key"], z=has["usable"],
        zmin=0, zmax=top, colorscale=RAMP, marker={"line": {"color": "white", "width": 1.2}, "opacity": 1},
        selected={"marker": {"opacity": 1}}, unselected={"marker": {"opacity": 1}}, customdata=custom,
        colorbar={"title": {"text": "usable<br>days", "side": "top", "font": {"size": 11}}, "thickness": 10, "len": 0.55,
                  "outlinewidth": 0, "x": 0.97, "tickfont": {"size": 11}, "tickformat": "d",
                  "tick0": 0, "dtick": max(1, math.ceil(top / 4))},
        hovertemplate="<b>%{customdata[0]}</b> · %{customdata[1]}<br>%{z} usable days (%{customdata[5]})<br>"
                      "%{customdata[2]} covered · %{customdata[3]} acquisition days<br>%{customdata[4]}<extra></extra>"))
    if len(none):                       # no image at all in the selection: grey, not the colour of 0
        fig.add_trace(go.Choroplethmap(
            geojson=GEOJSON, featureidkey="properties.adm2_pcode", locations=none["district_key"], z=[0] * len(none),
            colorscale=[[0, NO_DATA], [1, NO_DATA]], showscale=False, marker={"line": {"color": "white", "width": 1.2}},
            customdata=none[["district"]], hovertemplate="<b>%{customdata[0]}</b><br>no image<extra></extra>"))
    if district != ALL:
        fig.add_trace(go.Choroplethmap(geojson=GEOJSON, featureidkey="properties.adm2_pcode", locations=[district],
                                       z=[1], showscale=False, colorscale=[[0, "rgba(0,0,0,0)"], [1, "rgba(0,0,0,0)"]],
                                       marker={"line": {"color": ACCENT, "width": 3.5}}, hoverinfo="skip"))
    fig.update_layout(map={"style": "white-bg", "center": MAP_CENTER, "zoom": MAP_ZOOM})
    return style(fig, MAP_HEIGHT)


def ranking_figure(counts, district):
    """All 26 districts, most usable days at the top; usable / covered days at the end of each bar; the rank
    (districts with the same value share it, written 2=) in the hover."""
    ranked = counts.sort_values(["usable", "district"], ascending=[True, False])
    top = max(1, int(ranked["usable"].max()))
    labels = [f"<b>{r.district}</b>" if r.district_key == district else r.district for r in ranked.itertuples()]
    colour = [ACCENT if k == district else (NO_DATA if a == 0 else RAMP[4])
              for k, a in zip(ranked["district_key"], ranked["acquisitions"])]
    text = [f"{u}" if c == 0 else f"{u} <span style='color:{MUTED}'>/ {c}</span>"
            for u, c in zip(ranked["usable"], ranked["covered"])]
    fig = go.Figure(go.Bar(
        x=ranked["usable"], y=labels, orientation="h", text=text, textposition="outside",
        cliponaxis=False, textfont={"color": INK, "size": 11}, marker_color=colour,
        customdata=ranked[["district_key", "covered", "rank_text"]],
        hovertemplate="%{y}<br>%{x} usable of %{customdata[1]} covered days · %{customdata[2]}<extra></extra>"))
    fig.update_xaxes(visible=False, range=[0, top * 1.28])
    fig.update_yaxes(type="category", tickfont={"size": 11.5, "color": INK_2}, showgrid=False)
    style(fig, MAP_HEIGHT)
    fig.update_layout(bargap=0.3, margin={"l": 8, "r": 8, "t": 4, "b": 4})
    return fig


def monthly_figure(district, cloud_limit, month):
    d = flags(DAYS, cloud_limit)
    per = d.groupby(["district_key", "year_month"])["usable"].sum()
    full = pd.MultiIndex.from_product([DISTRICTS["district_key"], MONTHS], names=["district_key", "year_month"])
    per = per.reindex(full, fill_value=0).reset_index()
    avg = per.groupby("year_month")["usable"].agg(["mean", "min", "max"]).reindex(MONTHS)
    x = [SHORT[m] for m in MONTHS]
    highlight = [(m == month) or month == ALL for m in MONTHS]
    if district == ALL:
        colours = [GREY if PARTIAL[m] else (TEAL if h else RAMP[2]) for m, h in zip(MONTHS, highlight)]
        fig = go.Figure(go.Bar(
            x=x, y=avg["mean"], marker_color=colours, text=avg["mean"].map("{:.1f}".format), textposition="outside",
            cliponaxis=False, textfont={"color": INK}, customdata=avg[["min", "max"]].values,
            hovertemplate="%{x}: %{y:.1f} usable days per district<br>lowest %{customdata[0]} · highest "
                          "%{customdata[1]}<extra></extra>"))
        title = "Monthly image availability · average usable days per district"
    else:
        mine = per[per["district_key"] == district].set_index("year_month")["usable"].reindex(MONTHS)
        colours = [GREY if PARTIAL[m] else (TEAL if h else RAMP[2]) for m, h in zip(MONTHS, highlight)]
        fig = go.Figure(go.Bar(x=x, y=mine.values, name=NAMES[district], marker_color=colours, text=mine.values,
                               textposition="outside", cliponaxis=False, textfont={"color": INK},
                               hovertemplate="%{x}: %{y} usable days<extra></extra>"))
        fig.add_trace(go.Scatter(x=x, y=avg["mean"], name="average of 26 districts", mode="markers",
                                 marker={"symbol": "line-ew", "size": 34, "line": {"width": 2.5, "color": ACCENT}},
                                 hovertemplate="%{x}: average %{y:.1f}<extra></extra>"))
        title = f"Monthly image availability · {NAMES[district]}"
    fig.update_xaxes(type="category")
    fig.update_yaxes(title="Usable days", rangemode="tozero")
    style(fig, 270, legend=district != ALL)
    return fig, title


@app.callback(Output("x-empty", "style"), Output("x-body", "style"),
              Output("x-name", "children"), Output("x-gov", "children"),
              Output("x-usable", "children"), Output("x-usable-note", "children"),
              Output("x-covered", "children"), Output("x-covered-note", "children"),
              Output("x-acq", "children"), Output("x-acq-note", "children"),
              Output("x-rank", "children"), Output("x-rank-note", "children"),
              Output("calendar", "figure"), Output("x-cloud", "figure"),
              Input("district", "value"), Input("month", "value"), Input("cloud", "value"))
def explorer(district, month, cloud_limit):
    if district == ALL or district not in NAMES.index:
        blank = empty("Choose a district")
        return ({}, {"display": "none"}, "", "", *["–"] * 8, blank, blank)
    counts = district_counts(month, cloud_limit).set_index("district_key")
    me = counts.loc[district]
    where = LABEL[month] if month != ALL else PERIOD
    info = DISTRICTS.set_index("district_key").loc[district]
    return ({"display": "none"}, {}, NAMES[district], f"{info['governorate']} · {info['area_km2']:,.0f} km²",
            f"{int(me['usable'])}", where,
            f"{int(me['covered'])}", f"≥ {MIN_COVERAGE:.0%} of the area",
            f"{int(me['acquisitions'])}", "dates with an image",
            me["rank_text"][0].upper() + me["rank_text"][1:], f"of {len(NAMES)} districts · {where}",
            calendar_figure(district, cloud_limit, month), cloud_figure(district, cloud_limit, month))


STATUS = ["no image", "image, < 50 % covered", "covered, too cloudy", "usable"]
STATUS_COLOURS = [NO_DATA, RAMP[1], RAMP[3], RAMP[6]]


def calendar_figure(district, cloud_limit, month):
    d = flags(DAYS[DAYS["district_key"] == district], cloud_limit).set_index("date")
    cal = DATES.copy()
    cal["state"] = 0
    cal = cal.set_index("date")
    cal.loc[cal.index.isin(d.index), "state"] = 1
    covered = d.index[d["covered"]]
    cal.loc[cal.index.isin(covered), "state"] = 2
    cal.loc[cal.index.isin(d.index[d["usable"]]), "state"] = 3
    cal = cal.reset_index()
    cal["day"] = cal["date"].dt.day
    grid = cal.pivot(index="year_month", columns="day", values="state").reindex(MONTHS)
    cloud = d["day_cloud"].reindex(cal["date"]).values
    cal["cloud"] = cloud
    hover = cal.pivot(index="year_month", columns="day", values="cloud").reindex(MONTHS)
    text = [[("" if pd.isna(s) else STATUS[int(s)]) + ("" if pd.isna(c) else f" · cloud {c:.0f} %")
             for s, c in zip(srow, crow)] for srow, crow in zip(grid.values, hover.values)]
    scale = []
    for i, c in enumerate(STATUS_COLOURS):
        scale += [[i / 4, c], [(i + 1) / 4, c]]
    fig = go.Figure(go.Heatmap(
        z=grid.values, x=list(grid.columns), y=[SHORT[m] for m in MONTHS], zmin=-0.5, zmax=3.5, colorscale=scale,
        xgap=3, ygap=3, showscale=False, customdata=text,
        hovertemplate="%{y} %{x}: %{customdata}<extra></extra>"))
    for i, (name, c) in enumerate(zip(STATUS, STATUS_COLOURS)):             # legend
        fig.add_trace(go.Scatter(x=[None], y=[None], mode="markers", name=name,
                                 marker={"symbol": "square", "size": 12, "color": c}))
    fig.update_xaxes(dtick=1, tickfont={"size": 10}, title="Day of month")
    fig.update_yaxes(autorange="reversed", showgrid=False, type="category")
    if month != ALL:
        fig.add_shape(type="rect", xref="paper", x0=0, x1=1, yref="y", y0=MONTHS.index(month) - 0.5,
                      y1=MONTHS.index(month) + 0.5, line={"color": ACCENT, "width": 2})
    return style(fig, 300, legend=True)


def cloud_figure(district, cloud_limit, month):
    d = pick(DAYS, month, district)
    d = d[d["is_covered_day"]]
    if d.empty:
        return empty("No covered day in this selection", 300)
    fig = go.Figure(go.Histogram(x=d["day_cloud"], xbins={"start": 0, "end": 100.001, "size": 10},
                                 marker_color=[TEAL], hovertemplate="cloud %{x} %: %{y} days<extra></extra>"))
    fig.update_traces(marker={"color": RAMP[5]})
    fig.add_vline(x=cloud_limit, line={"color": ACCENT, "dash": "dash", "width": 2})
    fig.update_xaxes(title="Cloud cover of the image (%)", range=[0, 100])
    fig.update_yaxes(title="Covered days")
    style(fig, 300)
    fig.update_layout(bargap=0.12)
    return fig


@app.callback(Output("d-median", "children"), Output("d-median-note", "children"),
              Output("d-p90", "children"), Output("d-p90-note", "children"),
              Output("d-24", "children"), Output("d-24-note", "children"),
              Output("d-n", "children"), Output("d-n-note", "children"),
              Output("d-hist", "figure"), Output("d-month", "figure"), Output("d-outliers", "children"),
              Input("month", "value"), Input("district", "value"))
def delay(month, district):
    img = images_for(month, district)
    d = img["delay_h"]
    where = (LABEL[month] if month != ALL else PERIOD) + (f" · {NAMES[district]}" if district != ALL else "")
    if img.empty:
        e = empty()
        return ("–", where, "–", "", "–", "", "0", "catalogue items", e, e, html.P("No catalogue item.", className="note"))
    counts = [int(((d >= lo) & (d < hi)).sum()) for lo, hi, _ in DELAY_BINS]
    hist = go.Figure(go.Bar(x=[n for *_, n in DELAY_BINS], y=counts, marker_color=RAMP[5], text=counts,
                            textposition="outside", cliponaxis=False, textfont={"color": INK},
                            hovertemplate="%{x}: %{y} catalogue items<extra></extra>"))
    hist.update_xaxes(type="category", title="Hours after acquisition")
    hist.update_yaxes(title="Catalogue items")
    style(hist, 300)

    allimg = images_for(ALL, district)
    g = allimg.groupby("year_month")["delay_h"]
    stats = pd.DataFrame({"median": g.median(), "p90": g.quantile(0.9), "n": g.size()}).reindex(MONTHS)
    colours = [ACCENT if m == month else (GREY if PARTIAL[m] else RAMP[5]) for m in MONTHS]
    by_month = go.Figure(go.Bar(x=[SHORT[m] for m in MONTHS], y=stats["median"], marker_color=colours, showlegend=False,
                                customdata=stats[["n"]].fillna(0).values,
                                hovertemplate="%{x}: median %{y:.1f} h (%{customdata[0]} catalogue items)<extra></extra>"))
    by_month.add_trace(go.Scatter(x=[SHORT[m] for m in MONTHS], y=stats["p90"], mode="lines+markers", showlegend=False,
                                  line={"color": NAVY, "width": 2}, marker={"size": 8},
                                  hovertemplate="%{x}: 90 % within %{y:.1f} h<extra></extra>"))
    by_month.update_xaxes(type="category")
    by_month.update_yaxes(title="Hours", rangemode="tozero")
    style(by_month, 300)

    ext = img[img["delay_h"] > 72].sort_values("delay_h", ascending=False)
    outliers = (html.P("No catalogue item took more than 72 hours.", className="note") if ext.empty else table(pd.DataFrame({
        "image": ext["image_key"], "acquired (UTC)": ext["acquired"].astype(str).str[:16],
        "in catalogue (UTC)": ext["created"].astype(str).str[:16], "delay h": ext["delay_h"].round(1),
        "ESA processing h": ext["processing_h"].round(1)}), page_size=6))
    return (f"{d.median():.1f} h", where, f"{d.quantile(0.9):.1f} h", "90 % appear sooner",
            f"{(d <= 24).mean():.0%}", f"{int((d <= 24).sum()):,} catalogue items", f"{len(img):,}", "each counted once",
            hist, by_month, outliers)


@app.callback(Output("w-n", "children"), Output("w-n-note", "children"),
              Output("w-agree", "children"), Output("w-agree-note", "children"),
              Output("w-disagree", "children"), Output("w-disagree-note", "children"),
              Output("w-missing", "children"), Output("w-missing-note", "children"),
              Output("w-matrix", "figure"), Output("w-density", "figure"),
              Input("month", "value"), Input("district", "value"), Input("cloud", "value"))
def weather(month, district, cloud_limit):
    comp, missing = compared(month, district)
    where = (LABEL[month] if month != ALL else PERIOD) + (f" · {NAMES[district]}" if district != ALL else "")
    if comp.empty:
        e = empty()
        return ("0", where, "–", "", "–", "", f"{missing}", "left out", e, e)
    img, mod = comp["day_cloud"] <= cloud_limit, comp["weather_cloud"] <= cloud_limit
    z = [[int((img & mod).sum()), int((img & ~mod).sum())], [int((~img & mod).sum()), int((~img & ~mod).sum())]]
    total = len(comp)
    n_agree = z[0][0] + z[1][1]
    agree_cell = [[True, False], [False, True]]
    matrix = go.Figure(go.Heatmap(
        z=z, x=["Open-Meteo clear", "Open-Meteo cloudy"], y=["Sentinel-2 clear", "Sentinel-2 cloudy"],
        text=[[f"<b>{v:,}</b><br>{v / total:.0%}<br>{'agree' if a else 'disagree'}" for v, a in zip(r, ar)]
              for r, ar in zip(z, agree_cell)],
        texttemplate="%{text}", textfont={"size": 14}, colorscale=RAMP[:6], showscale=False, xgap=4, ygap=4,
        hovertemplate="%{y} · %{x}: %{z} district-days<extra></extra>"))
    matrix.update_xaxes(side="top", showgrid=False)
    matrix.update_yaxes(showgrid=False, autorange="reversed")
    style(matrix, 360)

    density = go.Figure(go.Histogram2d(
        x=comp["weather_cloud"], y=comp["day_cloud"], colorscale=RAMP, xbins={"start": 0, "end": 100.001, "size": 10},
        ybins={"start": 0, "end": 100.001, "size": 10}, xgap=2, ygap=2,
        colorbar={"title": {"text": "days", "side": "top", "font": {"size": 11}}, "thickness": 10, "len": 0.8,
                  "outlinewidth": 0},
        hovertemplate="Open-Meteo %{x} %<br>Sentinel-2 %{y} %<br>%{z} district-days<extra></extra>"))
    density.add_shape(type="line", x0=0, y0=0, x1=100, y1=100, line={"color": MUTED, "dash": "dot", "width": 1})
    for v in (cloud_limit,):
        density.add_shape(type="line", x0=v, x1=v, y0=0, y1=100, line={"color": ACCENT, "dash": "dash", "width": 1})
        density.add_shape(type="line", y0=v, y1=v, x0=0, x1=100, line={"color": ACCENT, "dash": "dash", "width": 1})
    density.update_xaxes(title="Open-Meteo cloud (%)", range=[0, 100])
    density.update_yaxes(title="Sentinel-2 cloud (%)", range=[0, 100], showgrid=False)
    style(density, 360)
    return (f"{total:,}", where, f"{n_agree:,}", f"{n_agree / total:.0%} · same verdict",
            f"{total - n_agree:,}", f"{(total - n_agree) / total:.0%} · clear vs cloudy",
            f"{missing}", "left out, not 0 %", matrix, density)


if __name__ == "__main__":
    app.run(debug=False, host="127.0.0.1", port=8050)
