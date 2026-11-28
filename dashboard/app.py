"""Clear Sky Lebanon dashboard: python dashboard/app.py, then open http://127.0.0.1:8050

Reads only the DuckDB warehouse built by run_pipeline.py (read only) and the district outlines.
Styling is in dashboard/assets/style.css (Dash loads it automatically).
Pages: Overview | Districts | Catalogue delay | Satellite vs weather | Pipeline health.
Callbacks:
    cloud limit                      -> overview numbers and charts, weather comparison
    month + cloud limit + district   -> map and ranking
    click on the map                 -> chosen district
    district + cloud limit           -> district numbers, monthly bars, timeline
"""
import json
import math
import sys
from pathlib import Path

import duckdb
import pandas as pd
import plotly.graph_objects as go
from dash import Dash, Input, Output, State, dash_table, dcc, html, no_update

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.config import MAX_CLOUD, MAX_NODATA, MIN_COVERAGE, PROCESSED, WAREHOUSE  # noqa: E402
from src.results import first_full_day, month_status, observation_window, since_text  # noqa: E402

CREDIT = ("Contains modified Copernicus Sentinel data 2026 (Element 84 Earth Search) · "
          "Weather: Open-Meteo.com, CC BY 4.0 · Boundaries: OCHA / CDR via HDX, CC BY-IGO")

# Colours: one blue for amounts (light to dark), a soft grey for "not usable" or partial months,
# one amber accent for the chosen district. Checked with the dataviz palette validator (CVD and contrast).
RAMP = ["#eef4fa", "#cfe0f1", "#a6c6e6", "#74a5d6", "#4686c6", "#2b6cb0", "#1f5390", "#173a63"]
BLUE, NAVY, ACCENT, GREY = "#2b6cb0", "#173a63", "#c9822a", "#d3dae3"
INK, INK_2, MUTED, GRID = "#1b2b41", "#4b5a6e", "#8593a6", "#edf1f6"
FONT = "-apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, Helvetica, Arial, sans-serif"
CLOUD_CHOICES = [10, 20, 30, 50]
SOURCE_NAMES = {"hdx": "boundary polygons", "earth_search": "satellite items", "open_meteo": "weather rows"}


# ---------------------------------------------------------------- data (warehouse only)
def load():
    with duckdb.connect(str(WAREHOUSE), read_only=True) as con:
        con.execute("SET TimeZone = 'UTC'")
        runs = con.execute("""
            SELECT run_id, mode, status, started_utc,
                   strftime(started_utc, '%Y-%m-%d %H:%M') AS started,
                   CAST(round(epoch(ended_utc) - epoch(started_utc)) AS INTEGER) AS seconds,
                   items_extracted, fact_rows, quarantined, message
            FROM run_log ORDER BY started_utc DESC""").df()
        since = since_text(observation_window(runs)[0])        # the question: the last six months
        days = con.execute("""
            SELECT f.district_key, d.district, d.governorate, dt.date, dt.year_month,
                   f.day_coverage, f.day_cloud, f.weather_cloud, f.n_items_day, i.platform
            FROM fact_image_district f
            JOIN dim_district d USING (district_key) JOIN dim_date dt USING (date_key)
            JOIN dim_image i USING (image_key)
            WHERE f.is_day_representative AND i.acquired >= CAST(? AS TIMESTAMPTZ)""", [since]).df()
        images = con.execute("""SELECT image_key, platform, tile, acquired, created, generation_time, delay_h,
                                       processing_h, strftime(acquired, '%Y-%m') AS year_month FROM dim_image
                                WHERE acquired >= CAST(? AS TIMESTAMPTZ)""", [since]).df()
        districts = con.execute("SELECT district_key, district, governorate, area_km2 FROM dim_district "
                                "ORDER BY district").df()
        quarantine = con.execute("SELECT source, check_name, reason, count(*) AS rows FROM quarantine "
                                 "GROUP BY ALL ORDER BY rows DESC").df()
        n_staging = con.execute("SELECT count(*) FROM stg_s2_items").fetchone()[0]
    days["date"] = pd.to_datetime(days["date"])
    return days, images, districts, runs, quarantine, n_staging


DAYS, IMAGES, DISTRICTS, RUNS, QUARANTINE, N_STAGING = load()
GEOJSON = json.loads((PROCESSED / "districts.geojson").read_text())
MONTHS = sorted(DAYS["year_month"].unique())
NAMES = DISTRICTS.set_index("district_key")["district"]
WINDOW_START, WINDOW_END = observation_window(RUNS)
PARTIAL = month_status(MONTHS, WINDOW_START, WINDOW_END)
FULL_MONTHS = [m for m in MONTHS if not PARTIAL[m]]
LABEL = {m: f"{pd.Timestamp(m + '-01'):%b %Y}" + ("*" if PARTIAL[m] else "") for m in MONTHS}
SHORT = {m: f"{pd.Timestamp(m + '-01'):%b}" + ("*" if PARTIAL[m] else "") for m in MONTHS}
_first = first_full_day(WINDOW_START)
PERIOD = f"{_first.day} {_first:%b %Y} – {WINDOW_END.day} {WINDOW_END:%b %Y}"
PARTIAL_TEXT = "; ".join(f"{LABEL[m]} {PARTIAL[m]}" for m in MONTHS if PARTIAL[m])
NO_WEATHER = DAYS[DAYS["weather_cloud"].isna()]
COMPARED = DAYS[(DAYS["day_coverage"] >= MIN_COVERAGE) & DAYS["weather_cloud"].notna()]
DELAY = IMAGES["delay_h"]
EXTREME = IMAGES[IMAGES["delay_h"] > 72].sort_values("delay_h", ascending=False)
DEFAULT_MONTH = FULL_MONTHS[-1] if FULL_MONTHS else MONTHS[-1]
FULL_RANGE = f"{SHORT[FULL_MONTHS[0]]}–{SHORT[FULL_MONTHS[-1]]}" if FULL_MONTHS else "no complete month"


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
# zoom so the country fills about 430 px of height (MapLibre: 512 * 2^zoom px per 360 degrees)
MAP_ZOOM = math.log2(430 / (max(_y1 - _y0, 0.01) / math.cos(math.radians(MAP_CENTER["lat"])) * 512 / 360))


def with_usable(cloud_limit):
    return DAYS.assign(covered=DAYS["day_coverage"] >= MIN_COVERAGE,
                       usable=(DAYS["day_coverage"] >= MIN_COVERAGE) & (DAYS["day_cloud"] <= cloud_limit))


def usable_table(cloud_limit):
    """Usable days, covered days and dates with an image, for every district and month (0 when none)."""
    d = with_usable(cloud_limit)
    counts = d.groupby(["district_key", "year_month"]).agg(usable_days=("usable", "sum"), covered_days=("covered", "sum"),
                                                          image_days=("date", "count"))
    full = pd.MultiIndex.from_product([DISTRICTS["district_key"], MONTHS], names=["district_key", "year_month"])
    out = counts.reindex(full, fill_value=0).reset_index().merge(DISTRICTS, on="district_key")
    out["month"] = out["year_month"].map(LABEL)
    return out


def complete_month_ranks(cloud_limit):
    """Usable days per district over the complete months, with a rank that marks ties ("1=")."""
    data = usable_table(cloud_limit)
    totals = data[data["year_month"].isin(FULL_MONTHS)].groupby("district_key")["usable_days"].sum()
    rank = totals.rank(method="min", ascending=False).astype(int)
    ties = totals.map(totals.value_counts())
    return totals, "#" + rank.astype(str) + ties.gt(1).map({True: "=", False: ""})


def names_short(names, limit=3):
    names = sorted(names)
    return " · ".join(names) if len(names) <= limit else f"{len(names)} districts tied"


# ---------------------------------------------------------------- building blocks
def style(fig, height=320, legend=False):
    fig.update_layout(
        font={"family": FONT, "color": INK_2, "size": 12}, paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)", margin={"l": 8, "r": 8, "t": 8, "b": 8}, height=height,
        barcornerradius=4, showlegend=legend, clickmode="event",
        legend={"orientation": "h", "y": 1.02, "yanchor": "bottom", "x": 0, "xanchor": "left", "title": None,
                "font": {"size": 12}},
        hoverlabel={"bgcolor": NAVY, "bordercolor": NAVY, "font": {"family": FONT, "color": "white", "size": 13}})
    fig.update_xaxes(showgrid=False, zeroline=False, linecolor=GRID, ticks="", title_font={"size": 12, "color": MUTED})
    fig.update_yaxes(gridcolor=GRID, zeroline=False, showline=False, ticks="", title_font={"size": 12, "color": MUTED})
    return fig


def graph(graph_id=None, figure=None):
    args = {"config": {"displayModeBar": False, "scrollZoom": False}, "className": "graph"}
    if graph_id:
        args["id"] = graph_id
    if figure is not None:
        args["figure"] = figure
    return dcc.Graph(**args)


def panel(title, *children, grow=1, hint=None):
    head = [html.Div(title, className="panel-title")]
    if hint:
        head.append(html.Div(hint, className="panel-hint"))
    return html.Div([html.Div(head, className="panel-head"), *children], className="panel",
                    style={"flex": f"{grow} 1 0"})


def tile(label, value_id, note_id, tip=None, accent=False):
    return html.Div([html.Div(label, className="tile-label", title=tip or ""),
                     html.Div(id=value_id, className="tile-value"),
                     html.Div(id=note_id, className="tile-note")],
                    className="tile accent" if accent else "tile")


def row(*children, cls="row"):
    return html.Div(list(children), className=cls)


def footnote(text):
    return html.P(text, className="footnote") if text else None


def table(frame, page_size=10):
    return dash_table.DataTable(
        data=frame.to_dict("records"), columns=[{"name": c.replace("_", " "), "id": c} for c in frame.columns],
        page_size=page_size, style_as_list_view=True, style_table={"overflowX": "auto"},
        style_header={"fontWeight": 600, "backgroundColor": "white", "color": MUTED, "fontSize": "12px",
                      "textTransform": "uppercase", "letterSpacing": "0.03em", "borderBottom": f"1px solid {GRID}"},
        style_cell={"fontFamily": FONT, "fontSize": "13px", "padding": "9px 10px", "textAlign": "left", "color": INK,
                    "border": "none", "borderBottom": f"1px solid {GRID}", "whiteSpace": "normal", "maxWidth": "360px"})


# ---------------------------------------------------------------- fixed figures (one row per image)
DELAY_BINS = [(0, 6, "0–6 h"), (6, 12, "6–12 h"), (12, 24, "12–24 h"), (24, 72, "1–3 days"),
              (72, 168, "3–7 days"), (168, float("inf"), "> 7 days")]


def delay_histogram():
    counts = [int(((DELAY >= lo) & (DELAY < hi)).sum()) for lo, hi, _ in DELAY_BINS]
    fig = go.Figure(go.Bar(x=[n for *_, n in DELAY_BINS], y=counts, marker_color=BLUE, text=counts,
                           textposition="outside", cliponaxis=False, textfont={"color": INK},
                           hovertemplate="%{x}: %{y} images<extra></extra>"))
    fig.update_yaxes(title="Images")
    return style(fig, 300)


def delay_by_tile():
    g = IMAGES.groupby("tile")["delay_h"]
    stats = pd.DataFrame({"median": g.median(), "n": g.size()}).reset_index().sort_values("median")
    stats["tile"] = stats["tile"].str.replace("MGRS-", "", regex=False)
    fig = go.Figure(go.Bar(x=stats["median"], y=stats["tile"], orientation="h", marker_color=BLUE,
                           text=stats["median"].map("{:.1f} h".format), textposition="outside", cliponaxis=False,
                           textfont={"color": INK}, customdata=stats["n"],
                           hovertemplate="tile %{y}: median %{x:.1f} h (%{customdata} images)<extra></extra>"))
    fig.update_xaxes(title="Median hours", range=[0, stats["median"].max() * 1.2], showgrid=True, gridcolor=GRID)
    fig.update_yaxes(type="category", showgrid=False)
    return style(fig, 300)


def extreme_table():
    if EXTREME.empty:
        return html.P("No image took more than 72 hours.", className="footnote")
    t = pd.DataFrame({"image": EXTREME["image_key"], "acquired (UTC)": EXTREME["acquired"].astype(str).str[:16],
                      "in catalogue (UTC)": EXTREME["created"].astype(str).str[:16],
                      "delay h": EXTREME["delay_h"].round(1), "ESA processing h": EXTREME["processing_h"].round(1)})
    return table(t)


def cloud_density():
    d = COMPARED
    fig = go.Figure(go.Histogram2d(x=d["weather_cloud"], y=d["day_cloud"], colorscale=RAMP,
                                   xbins={"start": 0, "end": 100.001, "size": 10},
                                   ybins={"start": 0, "end": 100.001, "size": 10}, xgap=2, ygap=2,
                                   colorbar={"title": {"text": "days", "side": "top"}, "thickness": 8, "len": 0.8,
                                             "outlinewidth": 0},
                                   hovertemplate="Open-Meteo %{x} %<br>Sentinel-2 %{y} %<br>%{z} district-days"
                                                 "<extra></extra>"))
    fig.add_shape(type="line", x0=0, y0=0, x1=100, y1=100, line={"color": MUTED, "dash": "dot", "width": 1})
    fig.update_xaxes(title="Open-Meteo cloud (%)", range=[0, 100])
    fig.update_yaxes(title="Sentinel-2 cloud (%)", range=[0, 100], showgrid=False)
    return style(fig, 380)


# ---------------------------------------------------------------- pages
overview_page = [
    row(tile("Satellite images", "kpi-images", "kpi-images-note"),
        tile("Acquisition dates", "kpi-dates", "kpi-dates-note"),
        tile("Usable district-days", "kpi-usable", "kpi-usable-note",
             tip=f"A district-day is usable when that day's images cover ≥ {MIN_COVERAGE:.0%} of the district "
                 f"and their cloud cover is at most the limit. Each district counts once per date."),
        tile("Median catalogue delay", "kpi-delay", "kpi-delay-note")),
    row(tile(f"Most usable days ({FULL_RANGE})", "ans-top", "ans-top-note", accent=True),
        tile(f"Fewest ({FULL_RANGE})", "ans-low", "ans-low-note", accent=True),
        tile("Best month", "ans-best", "ans-best-note", accent=True),
        tile("Cloudiest month", "ans-worst", "ans-worst-note", accent=True)),
    row(panel("Usable days per district, by month", graph("trend"),
              hint="average of the 26 districts · grey = partial month")),
    row(panel("Every district, every month", graph("heatmap"), hint="sorted by the complete-month total")),
    footnote(f"* Partial month ({PARTIAL_TEXT}), not compared with complete months." if PARTIAL_TEXT else ""),
]

districts_page = [
    row(html.Div([html.Label("Month", className="control-label"),
                  dcc.Dropdown([{"label": LABEL[m], "value": m} for m in MONTHS], DEFAULT_MONTH, id="month",
                               clearable=False, searchable=False)], className="control"),
        html.Div([html.Label("District", className="control-label"),
                  dcc.Dropdown([{"label": n, "value": k} for k, n in NAMES.items()], NAMES.index[0], id="district",
                               clearable=False)], className="control"),
        html.Div("Click a district on the map to choose it.", className="control-hint"), cls="row controls"),
    row(panel("Usable days in the month", graph("map"), grow=3, hint="amber outline = chosen district"),
        panel("Ranking", graph("ranking"), grow=2, hint="#4= means tied 4th")),
    html.H2(id="district-name", className="section-title"),
    row(tile("Usable days", "d-usable", "d-usable-note"),
        tile("Covered days", "d-covered", "d-covered-note",
             tip=f"Dates when that day's images cover ≥ {MIN_COVERAGE:.0%} of the district, whatever the cloud."),
        tile(f"Rank ({FULL_RANGE})", "d-rank", "d-rank-note"),
        tile("Governorate", "d-gov", "d-gov-note")),
    row(panel("By month", graph("monthly"), hint="line = average of the 26 districts"),
        panel("Every acquisition date", graph("timeline"), grow=2, hint="dashed line = cloud limit")),
]

delay_page = [
    row(tile("Median", "kpi-d-median", "kpi-d-median-note"),
        tile("90th percentile", "kpi-d-p90", "kpi-d-p90-note"),
        tile("Within 24 hours", "kpi-d-24", "kpi-d-24-note"),
        tile("Over 72 hours", "kpi-d-max", "kpi-d-max-note")),
    row(panel("Images by delay", graph(figure=delay_histogram()), hint="each image counted once"),
        panel("Median delay by tile", graph(figure=delay_by_tile()), hint="Sentinel-2 tiles (MGRS) over Lebanon")),
    row(panel("Images that took more than 72 hours", extreme_table(),
              hint="kept in every statistic; short ESA processing means the wait was in the catalogue")),
    footnote("Delay = time the Earth Search record was created − acquisition time. "
             "It is this catalogue's delay, not the first moment the image could be downloaded anywhere."),
]

weather_page = [
    row(tile("Compared district-days", "w-n", "w-n-note"),
        tile("Same verdict", "w-same", "w-same-note"),
        tile("Correlation", "w-r", "w-r-note"),
        tile("Weather not yet available", "w-missing", "w-missing-note")),
    row(panel("Clear or cloudy?", graph("agreement"), grow=2, hint="covered district-days"),
        panel("Both cloud values", graph(figure=cloud_density()), grow=3, hint="dotted line = same value")),
    footnote("Sentinel-2: cloud % of each image tile, combined over the district. "
             "Open-Meteo: modelled cloud at one point per governorate, nearest UTC hour. "
             "They measure different things in different places, so disagreement is expected; "
             "it does not show that either source is wrong."),
    footnote(f"Missing weather ({len(NO_WEATHER)} district-days, "
             f"{', '.join(sorted(NO_WEATHER['date'].dt.strftime('%d %b').unique()))}) is left out, never counted as 0 %: "
             f"it is either not published yet (only complete past UTC days are requested) or its value is in "
             f"quarantine. The next run asks for it again." if len(NO_WEATHER) else ""),
]

health_page = [
    row(tile("Runs logged", "kpi-runs", "kpi-runs-note"),
        tile("Last run", "kpi-last", "kpi-last-note"),
        tile("Quarantined records", "kpi-q", "kpi-q-note"),
        tile("Items in staging", "kpi-window", "kpi-window-note")),
    row(panel("Run log", table(RUNS[["started", "mode", "status", "seconds", "items_extracted", "fact_rows",
                                     "quarantined"]].rename(columns={"quarantined": "items_quarantined"})),
              hint="newest first, from run_log")),
    row(panel("Quarantine", table(QUARANTINE), hint="records set aside by a data test or a rule, with the reason")),
]


def page(label, value, children):
    return dcc.Tab(label=label, value=value, className="nav-tab", selected_className="nav-tab--on",
                   children=html.Div([c for c in children if c is not None], className="page"))


app = Dash(__name__, title="Clear Sky Lebanon")
app.layout = html.Div(className="app", children=[
    html.Header(className="top", children=html.Div(className="top-inner", children=[
        html.Div([html.H1("Clear Sky Lebanon"),
                  html.Div([html.Span("Sentinel-2", className="chip"), html.Span("26 districts", className="chip"),
                            html.Span(PERIOD, className="chip")], className="chips")]),
        html.Div([html.Div("Cloud limit", className="control-label",
                           title=f"Highest cloud cover for a usable day. The project rule is {MAX_CLOUD:.0f} %. "
                                 f"Items {MAX_NODATA:.0f} % or more empty are always left out."),
                  dcc.RadioItems([{"label": f"{v} %", "value": v} for v in CLOUD_CHOICES], int(MAX_CLOUD),
                                 id="cloud", className="pills", inline=True)], className="cloud"),
    ])),
    html.Main(className="main", children=[
        dcc.Tabs(id="tabs", value="overview", className="nav", mobile_breakpoint=0, parent_className="nav-wrap",
                 children=[page("Overview", "overview", overview_page), page("Districts", "districts", districts_page),
                           page("Catalogue delay", "delay", delay_page),
                           page("Satellite vs weather", "weather", weather_page),
                           page("Pipeline health", "health", health_page)]),
        html.Footer(CREDIT, className="credit"),
    ]),
])


# ---------------------------------------------------------------- callbacks
@app.callback(Output("trend", "figure"), Output("heatmap", "figure"),
              Output("kpi-images", "children"), Output("kpi-images-note", "children"),
              Output("kpi-dates", "children"), Output("kpi-dates-note", "children"),
              Output("kpi-usable", "children"), Output("kpi-usable-note", "children"),
              Output("kpi-delay", "children"), Output("kpi-delay-note", "children"),
              Output("ans-top", "children"), Output("ans-top-note", "children"),
              Output("ans-low", "children"), Output("ans-low-note", "children"),
              Output("ans-best", "children"), Output("ans-best-note", "children"),
              Output("ans-worst", "children"), Output("ans-worst-note", "children"),
              Input("cloud", "value"))
def overview(cloud_limit):
    data = usable_table(cloud_limit)
    per_month = data.groupby("year_month")["usable_days"].agg(["mean", "min", "max"]).reset_index()
    per_month["label"] = per_month["year_month"].map(LABEL)
    trend = go.Figure(go.Bar(
        x=per_month["label"], y=per_month["mean"], text=per_month["mean"].map("{:.1f}".format),
        textposition="outside", cliponaxis=False, textfont={"color": INK},
        marker_color=[GREY if PARTIAL[m] else BLUE for m in per_month["year_month"]],
        customdata=per_month[["min", "max"]],
        hovertemplate="%{x}: %{y:.1f} days on average<br>lowest district %{customdata[0]}, "
                      "highest %{customdata[1]}<extra></extra>"))
    trend.update_xaxes(type="category")
    trend.update_yaxes(title="Days", rangemode="tozero")
    style(trend, 280)

    grid = data.pivot(index="district", columns="month", values="usable_days")[[LABEL[m] for m in MONTHS]]
    full_cols = [LABEL[m] for m in FULL_MONTHS]
    order = grid[full_cols].sum(axis=1) if full_cols else grid.sum(axis=1)
    grid = grid.loc[order.sort_values(kind="stable").index]
    zmax = max(1, int(grid.values.max()))
    heat = go.Figure(go.Heatmap(
        z=grid.values, x=list(grid.columns), y=list(grid.index), colorscale=RAMP[:7], zmin=0, zmax=zmax, xgap=3, ygap=3,
        text=grid.values, texttemplate="%{text}", showscale=False,
        hovertemplate="%{y} · %{x}: %{z} usable days<extra></extra>"))
    heat.update_traces(textfont={"size": 12})
    heat.update_xaxes(side="top", type="category", showgrid=False, linecolor="rgba(0,0,0,0)")
    heat.update_yaxes(type="category", showgrid=False)
    style(heat, 26 * 25 + 40)

    answers = ["–"] * 8
    if FULL_MONTHS:
        totals, _ = complete_month_ranks(cloud_limit)
        totals.index = totals.index.map(NAMES)
        full = data[data["year_month"].isin(FULL_MONTHS)]
        means = full.groupby("year_month")["usable_days"].mean()
        hi, lo = int(totals.max()), int(totals.min())
        answers = [f"{hi} days", names_short(totals[totals == hi].index),
                   f"{lo} days", names_short(totals[totals == lo].index),
                   LABEL[means.idxmax()], f"{means.max():.1f} usable days per district",
                   LABEL[means.idxmin()], f"{means.min():.1f} usable days per district"]

    return (trend, heat,
            f"{len(IMAGES):,}", f"{IMAGES['platform'].nunique()} satellites · {IMAGES['tile'].nunique()} tiles",
            f"{DAYS['date'].nunique():,}", PERIOD,
            f"{int(data['usable_days'].sum()):,}", f"cloud ≤ {cloud_limit} %",
            f"{DELAY.median():.1f} h", f"{(DELAY <= 24).mean():.0%} within 24 h",
            *answers)


@app.callback(Output("map", "figure"), Output("ranking", "figure"),
              Input("month", "value"), Input("cloud", "value"), Input("district", "value"))
def by_month(month, cloud_limit, district_key):
    data = usable_table(cloud_limit)
    data = data[data["year_month"] == month].copy()
    data["rank"] = data["usable_days"].rank(method="min", ascending=False).astype(int)
    data["ties"] = data.groupby("usable_days")["district_key"].transform("count")
    data["rank_text"] = data["rank"].astype(str) + data["ties"].map(lambda n: "=" if n > 1 else "")
    top = max(1, int(data["usable_days"].max()))
    hover = data[["district", "rank_text", "covered_days"]]
    fig_map = go.Figure(go.Choroplethmap(
        geojson=GEOJSON, featureidkey="properties.adm2_pcode", locations=data["district_key"], z=data["usable_days"],
        zmin=0, zmax=top, colorscale=RAMP, marker={"line": {"color": "white", "width": 1}, "opacity": 1},
        selected={"marker": {"opacity": 1}}, unselected={"marker": {"opacity": 1}}, customdata=hover,
        colorbar={"title": {"text": "days", "side": "top"}, "thickness": 8, "len": 0.6, "outlinewidth": 0, "x": 0.98},
        hovertemplate="<b>%{customdata[0]}</b><br>%{z} usable days · rank %{customdata[1]}<br>"
                      "%{customdata[2]} covered days<extra></extra>"))
    chosen = data[data["district_key"] == district_key]
    fig_map.add_trace(go.Choroplethmap(geojson=GEOJSON, featureidkey="properties.adm2_pcode",
                                       locations=chosen["district_key"], z=[1] * len(chosen), showscale=False,
                                       colorscale=[[0, "rgba(0,0,0,0)"], [1, "rgba(0,0,0,0)"]],
                                       marker={"line": {"color": ACCENT, "width": 3}}, hoverinfo="skip"))
    fig_map.update_layout(map={"style": "white-bg", "center": MAP_CENTER, "zoom": MAP_ZOOM})
    style(fig_map, 500)

    ranked = data.sort_values(["usable_days", "district"], ascending=[True, False])
    labels = [f"{r.district}  <span style='color:{MUTED}'>#{r.rank_text}</span>" for r in ranked.itertuples()]
    fig_rank = go.Figure(go.Bar(
        x=ranked["usable_days"], y=labels, orientation="h", text=ranked["usable_days"], textposition="outside",
        cliponaxis=False, textfont={"color": INK, "size": 11},
        marker_color=[ACCENT if k == district_key else RAMP[3] for k in ranked["district_key"]],
        customdata=ranked[["covered_days"]],
        hovertemplate="%{y}: %{x} usable of %{customdata[0]} covered days<extra></extra>"))
    fig_rank.update_xaxes(visible=False, range=[0, top * 1.15])
    fig_rank.update_yaxes(type="category", tickfont={"size": 11, "color": INK_2}, showgrid=False)
    style(fig_rank, 500)
    fig_rank.update_layout(bargap=0.3)
    return fig_map, fig_rank


@app.callback(Output("district", "value"), Input("map", "clickData"), State("district", "value"))
def pick_district(click, current):
    if not click or "location" not in click["points"][0]:
        return no_update
    return click["points"][0]["location"]


@app.callback(Output("district-name", "children"),
              Output("d-usable", "children"), Output("d-usable-note", "children"),
              Output("d-covered", "children"), Output("d-covered-note", "children"),
              Output("d-rank", "children"), Output("d-rank-note", "children"),
              Output("d-gov", "children"), Output("d-gov-note", "children"),
              Output("monthly", "figure"), Output("timeline", "figure"),
              Input("district", "value"), Input("cloud", "value"))
def by_district(district_key, cloud_limit):
    info = DISTRICTS.set_index("district_key").loc[district_key]
    d = with_usable(cloud_limit)
    d = d[d["district_key"] == district_key].sort_values("date")
    totals, ranks = complete_month_ranks(cloud_limit)

    table_all = usable_table(cloud_limit)
    mine = table_all[table_all["district_key"] == district_key]
    lebanon = table_all.groupby("year_month")["usable_days"].mean()
    monthly = go.Figure(go.Bar(x=mine["month"], y=mine["usable_days"], name=info["district"],
                               marker_color=[GREY if PARTIAL[m] else BLUE for m in mine["year_month"]],
                               text=mine["usable_days"], textposition="inside", insidetextanchor="start",
                               textfont={"color": [INK if PARTIAL[m] else "white" for m in mine["year_month"]]},
                               hovertemplate="%{x}: %{y} usable days<extra></extra>"))
    monthly.add_trace(go.Scatter(x=[LABEL[m] for m in lebanon.index], y=lebanon.values, name="26-district average",
                                 mode="markers", marker={"symbol": "line-ew", "size": 30,
                                                         "line": {"width": 2.5, "color": ACCENT}},
                                 hovertemplate="%{x}: average %{y:.1f}<extra></extra>"))
    monthly.update_xaxes(type="category", tickangle=0, tickvals=[LABEL[m] for m in MONTHS],
                         ticktext=[SHORT[m] for m in MONTHS])
    monthly.update_yaxes(title="Days", rangemode="tozero")
    style(monthly, 300)

    timeline = go.Figure()
    for usable, colour, name in [(False, GREY, "not usable"), (True, BLUE, "usable")]:
        part = d[d["usable"] == usable]
        timeline.add_trace(go.Scatter(
            x=part["date"], y=part["day_cloud"], mode="markers", name=name,
            marker={"size": 9, "color": colour, "line": {"color": "white", "width": 1}},
            customdata=part[["day_coverage"]],
            hovertemplate="%{x|%d %b %Y}: cloud %{y:.0f} %, images cover %{customdata[0]:.0%}<extra></extra>"))
    timeline.add_hline(y=cloud_limit, line={"color": ACCENT, "dash": "dash", "width": 1.5})
    timeline.update_yaxes(title="Cloud (%)", range=[-4, 104])
    style(timeline, 300, legend=True)

    n_full = len(FULL_MONTHS)
    return (info["district"],
            f"{int(d['usable'].sum())}", f"of {len(d)} dates with an image",
            f"{int(d['covered'].sum())}", f"≥ {MIN_COVERAGE:.0%} of the area",
            ranks.get(district_key, "–"), f"{int(totals.get(district_key, 0))} days in {n_full} complete months",
            info["governorate"], f"{info['area_km2']:,.0f} km²",
            monthly, timeline)


@app.callback(Output("agreement", "figure"),
              Output("w-n", "children"), Output("w-n-note", "children"),
              Output("w-same", "children"), Output("w-same-note", "children"),
              Output("w-r", "children"), Output("w-r-note", "children"),
              Output("w-missing", "children"), Output("w-missing-note", "children"),
              Input("cloud", "value"))
def weather(cloud_limit):
    d = COMPARED
    img, mod = d["day_cloud"] <= cloud_limit, d["weather_cloud"] <= cloud_limit
    z = [[int((~img & mod).sum()), int((~img & ~mod).sum())], [int((img & mod).sum()), int((img & ~mod).sum())]]
    total = max(1, len(d))
    agree = go.Figure(go.Heatmap(
        z=z, x=["Open-Meteo clear", "Open-Meteo cloudy"], y=["Sentinel-2 cloudy", "Sentinel-2 clear"],
        text=[[f"<b>{v:,}</b><br>{v / total:.0%}" for v in r] for r in z], texttemplate="%{text}",
        textfont={"size": 15}, colorscale=RAMP[:6], showscale=False, xgap=4, ygap=4,
        hovertemplate="%{y} · %{x}: %{z} district-days<extra></extra>"))
    agree.update_xaxes(side="top", showgrid=False)
    agree.update_yaxes(showgrid=False)
    style(agree, 380)
    same = (z[0][1] + z[1][0]) / total
    r = d["day_cloud"].corr(d["weather_cloud"]) if len(d) > 2 else float("nan")
    return (agree,
            f"{len(d):,}", f"covered, with weather · limit {cloud_limit} %",
            f"{same:.0%}", "both clear or both cloudy",
            f"{r:.2f}" if r == r else "–", "Pearson r, both cloud %",
            f"{len(NO_WEATHER)}", "district-days, left out (not 0 %)")


@app.callback(Output("kpi-d-median", "children"), Output("kpi-d-median-note", "children"),
              Output("kpi-d-p90", "children"), Output("kpi-d-p90-note", "children"),
              Output("kpi-d-24", "children"), Output("kpi-d-24-note", "children"),
              Output("kpi-d-max", "children"), Output("kpi-d-max-note", "children"),
              Output("kpi-runs", "children"), Output("kpi-runs-note", "children"),
              Output("kpi-last", "children"), Output("kpi-last-note", "children"),
              Output("kpi-q", "children"), Output("kpi-q-note", "children"),
              Output("kpi-window", "children"), Output("kpi-window-note", "children"), Input("tabs", "value"))
def fixed_numbers(_tab):
    last = RUNS.iloc[0]
    return (f"{DELAY.median():.1f} h", f"{len(DELAY):,} images, each once",
            f"{DELAY.quantile(0.9):.1f} h", "90 % appear sooner",
            f"{(DELAY <= 24).mean():.0%}", f"{int((DELAY <= 24).sum()):,} images",
            f"{len(EXTREME)}", f"longest {DELAY.max():.0f} h" if len(EXTREME) else "none",
            f"{len(RUNS)}", f"{int((RUNS['status'] == 'success').sum())} successful",
            str(last["status"]).capitalize(), f"{last['started']} UTC",
            f"{int(QUARANTINE['rows'].sum()) if len(QUARANTINE) else 0}",
            " · ".join(f"{SOURCE_NAMES.get(r.source, r.source)}: {r.rows}" for r in QUARANTINE.itertuples()) or "none",
            f"{N_STAGING:,}", "unique Sentinel-2 items")


if __name__ == "__main__":
    app.run(debug=False)
