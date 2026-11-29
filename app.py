"""ERCOT Pricing Explorer, public demo edition.

Runs entirely on the Parquet snapshot in data/ (no database connection).
Optional settings (environment variables or .streamlit/secrets.toml):
  APP_BRAND       text shown under the title, e.g. "by Conover Projects"
  DEMO_PASSWORD   if set, viewers must enter it before the app loads
"""

from __future__ import annotations

import datetime as dt
import hmac
import logging
import os

import pandas as pd
import plotly.express as px
import streamlit as st

import data_store as ds

st.set_page_config(page_title="ERCOT Pricing Explorer", page_icon="⚡", layout="wide")
log = logging.getLogger("ercot_demo")

INTERVAL_OPTIONS = ["Hourly average", "15-min average"]
INTERVAL_CODES = {"Hourly average": "HOUR", "15-min average": "MIN15"}
MAX_DAYS = {"HOUR": 366, "MIN15": 93}
DATE_PRESET_OPTIONS = ["Last 30 days", "Last 7 days", "Last month", "Month-to-date", "This calendar year", "Full snapshot", "Custom"]
HUB_COLORS = px.colors.qualitative.Safe


def _setting(name: str, default: str = "") -> str:
    try:
        if name in st.secrets:
            return str(st.secrets[name])
    except Exception:
        pass
    return os.getenv(name, default)


# ---- access gate ------------------------------------------------------------------
def _password_gate() -> None:
    expected = _setting("DEMO_PASSWORD")
    if not expected or st.session_state.get("authed"):
        return
    st.title("ERCOT Pricing Explorer")
    pw = st.text_input("Access code", type="password")
    if st.button("Enter"):
        if hmac.compare_digest(pw.encode(), expected.encode()):
            st.session_state["authed"] = True
            st.rerun()
        st.error("That access code isn't right.")
    st.stop()


# ---- helpers ------------------------------------------------------------------------
def _fmt_value(v) -> str:
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return ""
    return str(v).strip()


def _kv(v) -> str:
    t = _fmt_value(v)
    return t[:-2] if t.endswith(".0") else t


def _money(v: float) -> str:
    return f"-${abs(v):,.2f}" if v < 0 else f"${v:,.2f}"


def _friendly_bus_label(row: pd.Series) -> str:
    kv = _kv(row.get("VOLTAGE_LEVEL", ""))
    return (
        f"{_fmt_value(row.get('ELECTRICAL_BUS', ''))} | "
        f"{_fmt_value(row.get('SETTLEMENT_LOAD_ZONE', '')) or 'N/A'} | "
        f"{_fmt_value(row.get('SUBSTATION', '')) or 'N/A'} | "
        f"{(kv + ' kV') if kv else 'N/A'}"
    )


def _pair_to_label(name: str, point_type: str) -> str:
    return f"{_fmt_value(name)} ({_fmt_value(point_type).upper()})"


def _extract_overlay_names(df: pd.DataFrame, col_name: str) -> list[str]:
    if df.empty or col_name not in df.columns:
        return []
    names = {_fmt_value(v) for v in df[col_name].dropna().tolist()}
    return sorted(n for n in names if n and n.upper() not in {"NULL", "NONE", "NAN", "<NA>"})


def _directory_name_to_types(points_dir_df: pd.DataFrame) -> dict[str, set[str]]:
    mapping: dict[str, set[str]] = {}
    for name, ptype in zip(points_dir_df["SettlementPointName"], points_dir_df["SettlementPointType"]):
        mapping.setdefault(_fmt_value(name), set()).add(_fmt_value(ptype).upper())
    return mapping


def _preset_range(preset: str, min_date: dt.date, max_date: dt.date) -> tuple[dt.date, dt.date]:
    end = max_date
    if preset == "Last 7 days":
        start = end - dt.timedelta(days=6)
    elif preset == "Last 30 days":
        start = end - dt.timedelta(days=29)
    elif preset == "Last month":
        first_this_month = dt.date(max_date.year, max_date.month, 1)
        end = first_this_month - dt.timedelta(days=1)
        start = dt.date(end.year, end.month, 1)
    elif preset == "Month-to-date":
        start = dt.date(max_date.year, max_date.month, 1)
    elif preset == "This calendar year":
        start = dt.date(max_date.year, 1, 1)
    elif preset == "Full snapshot":
        start = min_date
    else:
        start = end - dt.timedelta(days=6)
    return max(start, min_date), max(min(end, max_date), min_date)


def _date_controls(prefix: str, date_range: tuple[dt.date | None, dt.date | None], interval_code: str):
    min_d, max_d = date_range
    max_d = max_d or dt.date.today()
    min_d = min_d or (max_d - dt.timedelta(days=365))
    preset_key, date_key = f"preset_{prefix}", f"dates_{prefix}"
    c1, c2 = st.columns([1, 2])
    with c1:
        preset = st.selectbox("Date range", options=DATE_PRESET_OPTIONS, key=preset_key)
    if preset != "Custom":
        st.session_state[date_key] = _preset_range(preset, min_d, max_d)
    elif date_key not in st.session_state:
        st.session_state[date_key] = _preset_range("Last 30 days", min_d, max_d)
    with c2:
        picked = st.date_input("Dates", key=date_key, min_value=min_d, max_value=max_d, disabled=(preset != "Custom"))
    if not isinstance(picked, tuple) or len(picked) != 2:
        st.info("Pick a start and an end date.")
        st.stop()
    start, end = picked
    if start > end:
        st.warning("The start date must be before the end date.")
        st.stop()
    limit = MAX_DAYS[interval_code]
    if (end - start).days + 1 > limit:
        start = end - dt.timedelta(days=limit - 1)
        st.info(f"Showing the last {limit} days of that range. For longer ranges, switch to hourly.")
    st.caption(f"Snapshot covers {min_d:%b %d, %Y} to {max_d:%b %d, %Y}.")
    return dt.datetime.combine(start, dt.time.min), dt.datetime.combine(end, dt.time.max), start, end


def _hover(df: pd.DataFrame) -> pd.Series:
    flag = df["RepeatedHourFlag"].astype("string").fillna("") if "RepeatedHourFlag" in df.columns else pd.Series("", index=df.index)
    return flag.map(lambda f: "Repeated hour (DST)" if f.strip().upper() in {"Y", "1", "TRUE"} else "")


def _chart_frame(df: pd.DataFrame, value_col: str, label: pd.Series) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=["IntervalStart", "Series", "Value", "Note"])
    return pd.DataFrame({"IntervalStart": df["IntervalStart"], "Series": label, "Value": df[value_col], "Note": _hover(df)})


def _point_labels(df: pd.DataFrame, prefix: str = "") -> pd.Series:
    return prefix + df["SettlementPointName"].astype(str) + " (" + df["SettlementPointType"].astype(str) + ")"


def _line_chart(frames: list[pd.DataFrame], title: str):
    chart_df = pd.concat([f for f in frames if not f.empty], ignore_index=True)
    fig = px.line(chart_df, x="IntervalStart", y="Value", color="Series", custom_data=["Note"], title=title,
                  color_discrete_sequence=HUB_COLORS)
    fig.update_traces(hovertemplate="%{fullData.name}: $%{y:,.2f}<extra>%{customdata[0]}</extra>", line_width=1.6)
    fig.update_layout(hovermode="x unified", yaxis_title="$/MWh", xaxis_title=None, legend_title=None,
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0), margin=dict(t=80))
    return fig


def _metric_row(df: pd.DataFrame, value_col: str):
    c1, c2, c3, c4 = st.columns(4)
    c1.metric("Intervals", f"{len(df):,}")
    c2.metric("Average", _money(df[value_col].mean()))
    c3.metric("Max", _money(df[value_col].max()))
    c4.metric("Min", _money(df[value_col].min()))


def _summary(df: pd.DataFrame, value_col: str, label: pd.Series) -> pd.DataFrame:
    if df.empty:
        return pd.DataFrame(columns=["Series", "Intervals", "Average", "Max", "Min", "Start", "End"])
    out = df.assign(Series=label.values)
    return (
        out.groupby("Series", as_index=False)
        .agg(Intervals=(value_col, "size"), Average=(value_col, "mean"), Max=(value_col, "max"), Min=(value_col, "min"),
             Start=("IntervalStart", "min"), End=("IntervalStart", "max"))
        .round({"Average": 2, "Max": 2, "Min": 2})
    )


def _export(frames: list[tuple[pd.DataFrame, str, pd.Series, str]]) -> pd.DataFrame:
    parts = []
    for df, value_col, label, series_type in frames:
        if not df.empty:
            parts.append(pd.DataFrame({"SeriesType": series_type, "Series": label.values, "IntervalStart": df["IntervalStart"].values,
                                       "RepeatedHourFlag": df["RepeatedHourFlag"].values, "Value": df[value_col].values}))
    if not parts:
        return pd.DataFrame(columns=["SeriesType", "Series", "IntervalStart", "RepeatedHourFlag", "Value"])
    return pd.concat(parts, ignore_index=True).sort_values(["SeriesType", "Series", "IntervalStart"])


def _download(df: pd.DataFrame, name: str):
    st.download_button("Download CSV", data=df.to_csv(index=False).encode("utf-8"), file_name=name, mime="text/csv")


def _wide(long_df: pd.DataFrame) -> pd.DataFrame:
    """One row per interval, one column per series ($/MWh)."""
    if long_df.empty:
        return pd.DataFrame(columns=["Interval start", "Repeated hour"])
    keyed = long_df.assign(RepeatedHourFlag=long_df["RepeatedHourFlag"].astype("string").fillna("N"))
    wide = keyed.pivot_table(index=["IntervalStart", "RepeatedHourFlag"], columns="Series", values="Value", aggfunc="mean", observed=True)
    order = list(dict.fromkeys(long_df["Series"]))  # keep bus columns first, then overlays
    wide = wide[[c for c in order if c in wide.columns]].round(2).reset_index().sort_values(["IntervalStart", "RepeatedHourFlag"])
    wide.columns.name = None
    return wide.rename(columns={"IntervalStart": "Interval start", "RepeatedHourFlag": "Repeated hour"})


def _data_section(long_df: pd.DataFrame, interval: str, file_stem: str):
    label = "Hourly" if interval == "HOUR" else "15-minute"
    wide = _wide(long_df)
    st.markdown(f"**{label} data** · {len(wide):,} intervals · $/MWh")
    st.dataframe(
        wide, width="stretch", hide_index=True, height=360,
        column_config={"Interval start": st.column_config.DatetimeColumn(format="YYYY-MM-DD HH:mm")},
    )
    c1, c2 = st.columns(2)
    c1.download_button(f"Download {label.lower()} data (CSV)", data=wide.to_csv(index=False).encode("utf-8"),
                       file_name=f"{file_stem}.csv", mime="text/csv", key=f"dl_wide_{file_stem}",
                       help="One row per interval, one column per series. Opens neatly in Excel.")
    c2.download_button("Download in long format (CSV)", data=long_df.to_csv(index=False).encode("utf-8"),
                       file_name=f"{file_stem}_long.csv", mime="text/csv", key=f"dl_long_{file_stem}",
                       help="One row per interval per series. Better for pivot tables and databases.")


def _point_picker(directory: pd.DataFrame, key: str, default_types: tuple[str, ...] = ("HU",), default_names: tuple[str, ...] = ()) -> list[tuple[str, str]]:
    if directory.empty:
        st.warning("No settlement points are in this snapshot.")
        st.stop()
    types = sorted(directory["SettlementPointType"].unique().tolist())
    type_names = {"HU": "Hub", "LZ": "Load zone", "LZEW": "Load zone (energy weighted)"}
    c1, c2 = st.columns([1, 2])
    with c1:
        sel_types = st.multiselect("Point type", options=types, default=types, format_func=lambda t: type_names.get(t, t), key=f"{key}_types")
    filtered = directory[directory["SettlementPointType"].isin(sel_types)]
    labels = {_pair_to_label(n, t): (n, t) for n, t in zip(filtered["SettlementPointName"], filtered["SettlementPointType"])}
    defaults = [lbl for lbl, (n, t) in labels.items() if (t in default_types and (not default_names or n in default_names))]
    with c2:
        chosen = st.multiselect("Settlement points", options=sorted(labels), default=sorted(defaults)[:4], key=f"{key}_points")
    return [labels[c] for c in chosen if c in labels]


def _nzh_overlay(prefix: str, start, end, interval: str) -> pd.DataFrame:
    directory = ds.nzh_directory()
    with st.expander("Add LMP at hubs / load zones", expanded=False):
        if directory.empty:
            st.caption("No LMP points in this snapshot.")
            return pd.DataFrame(columns=ds.NZH_COLS)
        labels = {_pair_to_label(n, t): (n, t) for n, t in zip(directory["SettlementPointName"], directory["SettlementPointType"])}
        chosen = st.multiselect("LMP points", options=sorted(labels), key=f"{prefix}_nzh_overlay")
    if not chosen:
        return pd.DataFrame(columns=ds.NZH_COLS)
    return ds.nzh_series([labels[c] for c in chosen], start, end, interval)


# ---- pages ---------------------------------------------------------------------------
def page_overview():
    st.subheader("ERCOT market snapshot")
    directory = ds.spp_directory()
    hubs = directory[directory["SettlementPointType"] == "HU"]
    if hubs.empty:
        st.info("No hub prices in this snapshot.")
        return
    _, end_d = ds.spp_range()
    end = dt.datetime.combine(end_d, dt.time.max)
    start = end - dt.timedelta(days=30) + dt.timedelta(microseconds=1)
    prior_start, prior_end = start - dt.timedelta(days=30), start - dt.timedelta(microseconds=1)
    pairs = list(zip(hubs["SettlementPointName"], hubs["SettlementPointType"]))
    cur = ds.spp_series(pairs, start, end, "HOUR")
    prev = ds.spp_series(pairs, prior_start, prior_end, "HOUR")
    if cur.empty:
        st.info("No recent hub prices in this snapshot.")
        return

    st.caption(f"Real-time settlement point prices at ERCOT trading hubs, 30 days ending {end_d:%B %d, %Y}.")
    focus = [h for h in ["HB_NORTH", "HB_WEST", "HB_SOUTH", "HB_HOUSTON"] if h in set(cur["SettlementPointName"])]
    focus = focus or sorted(cur["SettlementPointName"].unique())[:4]
    cols = st.columns(len(focus))
    for col, hub in zip(cols, focus):
        h_cur = cur.loc[cur["SettlementPointName"] == hub, "Price"]
        h_prev = prev.loc[prev["SettlementPointName"] == hub, "Price"]
        delta = f"{h_cur.mean() - h_prev.mean():+,.2f} vs prior 30 days" if not h_prev.empty else None
        col.metric(f"{hub} average", _money(h_cur.mean()), delta=delta, delta_color="off")
        col.caption(f"Peak ${h_cur.max():,.0f} · {int((h_cur >= 100).sum())} hours ≥ $100")

    daily = (
        cur[cur["SettlementPointName"].isin(focus)]
        .assign(Day=lambda d: d["IntervalStart"].dt.floor("D"))
        .groupby(["Day", "SettlementPointName"], as_index=False)["Price"].mean()
    )
    fig = px.line(daily, x="Day", y="Price", color="SettlementPointName", title="Daily average price",
                  color_discrete_sequence=HUB_COLORS)
    fig.update_traces(hovertemplate="%{fullData.name}: $%{y:,.2f}<extra></extra>", line_width=2)
    fig.update_layout(hovermode="x unified", yaxis_title="$/MWh", xaxis_title=None, legend_title=None,
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0), margin=dict(t=80))

    shape = (
        cur[cur["SettlementPointName"].isin(focus)]
        .assign(Hour=lambda d: d["IntervalStart"].dt.hour + 1)
        .groupby(["Hour", "SettlementPointName"], as_index=False)["Price"].mean()
    )
    fig2 = px.line(shape, x="Hour", y="Price", color="SettlementPointName", markers=True, title="Average price by hour ending",
                   color_discrete_sequence=HUB_COLORS)
    fig2.update_traces(hovertemplate="HE %{x}: $%{y:,.2f}<extra>%{fullData.name}</extra>")
    fig2.update_layout(yaxis_title="$/MWh", xaxis_title="Hour ending", showlegend=False, xaxis=dict(dtick=2), margin=dict(t=80))

    left, right = st.columns([3, 2])
    left.plotly_chart(fig, width="stretch")
    right.plotly_chart(fig2, width="stretch")

    names = set(cur["SettlementPointName"])
    if {"HB_WEST", "HB_NORTH"} <= names:
        piv = cur.pivot_table(index="IntervalStart", columns="SettlementPointName", values="Price", aggfunc="mean")
        spread = (piv["HB_WEST"] - piv["HB_NORTH"]).rename("Spread").reset_index()
        spread["Day"] = spread["IntervalStart"].dt.floor("D")
        spread = spread.groupby("Day", as_index=False)["Spread"].mean()
        fig3 = px.bar(spread, x="Day", y="Spread", title="West minus North hub spread (daily average)")
        fig3.update_traces(marker_color=["#0072B2" if v >= 0 else "#D55E00" for v in spread["Spread"]],
                           hovertemplate="%{x|%b %d}: $%{y:,.2f}<extra></extra>")
        fig3.update_layout(yaxis_title="$/MWh", xaxis_title=None)
        st.plotly_chart(fig3, width="stretch")
        st.caption("Negative values mean West traded below North, which usually points to congestion when West Texas wind and solar output is high.")

    st.markdown("Use the pages on the left to explore other settlement points and buses, compare prices and download the data.")


def page_spp():
    st.subheader("Settlement Point Prices (SPP)")
    interval = INTERVAL_CODES[st.columns([1, 2])[0].selectbox("Interval", INTERVAL_OPTIONS, key="spp_interval")]
    start, end, sd, ed = _date_controls("spp", ds.spp_range(), interval)
    pairs = _point_picker(ds.spp_directory(), "spp", default_types=("HU",))
    if not pairs:
        st.info("Pick at least one settlement point.")
        return
    spp = ds.spp_series(pairs, start, end, interval)
    if spp.empty:
        st.warning("No prices for those points and dates.")
        return
    nzh = _nzh_overlay("spp", start, end, interval)
    _metric_row(spp, "Price")
    spp_lbl, nzh_lbl = _point_labels(spp, "SPP: "), _point_labels(nzh, "LMP: ")
    st.plotly_chart(_line_chart([_chart_frame(spp, "Price", spp_lbl), _chart_frame(nzh, "LMP", nzh_lbl)], "Settlement point prices"), width="stretch")
    st.markdown("**Summary**")
    st.dataframe(pd.concat([_summary(spp, "Price", spp_lbl), _summary(nzh, "LMP", nzh_lbl)]), width="stretch", hide_index=True)
    _download(_export([(spp, "Price", spp_lbl, "SPP"), (nzh, "LMP", nzh_lbl, "LMP")]), f"spp_{interval.lower()}_{sd}_{ed}.csv")
    with st.expander("Show data"):
        st.dataframe(spp, width="stretch", hide_index=True)


def page_nzh():
    st.subheader("LMP at hubs and load zones")
    interval = INTERVAL_CODES[st.columns([1, 2])[0].selectbox("Interval", INTERVAL_OPTIONS, key="nzh_interval")]
    start, end, sd, ed = _date_controls("nzh", ds.nzh_range(), interval)
    pairs = _point_picker(ds.nzh_directory(), "nzh", default_types=("HU",))
    if not pairs:
        st.info("Pick at least one settlement point.")
        return
    nzh = ds.nzh_series(pairs, start, end, interval)
    if nzh.empty:
        st.warning("No prices for those points and dates.")
        return
    _metric_row(nzh, "LMP")
    lbl = _point_labels(nzh)
    st.plotly_chart(_line_chart([_chart_frame(nzh, "LMP", lbl)], "Locational marginal price (LMP)"), width="stretch")
    st.markdown("**Summary**")
    st.dataframe(_summary(nzh, "LMP", lbl), width="stretch", hide_index=True)
    _download(_export([(nzh, "LMP", lbl, "LMP")]), f"lmp_{interval.lower()}_{sd}_{ed}.csv")
    with st.expander("Show data"):
        st.dataframe(nzh, width="stretch", hide_index=True)


def _legend_top(fig, title_margin: int = 80):
    fig.update_layout(legend_title=None, legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0), margin=dict(t=title_margin))
    return fig


def _basis_section(selected: list[str], start: dt.datetime, end: dt.datetime):
    """Basis by month and hour, negative-price hours and a price duration curve (hourly data)."""
    st.markdown("### Basis analysis")
    st.caption("Basis = bus LMP minus a reference hub or load zone price. Negative basis means the bus sells below the reference.")

    spp_dir = ds.spp_directory()
    ref_dir = spp_dir[spp_dir["SettlementPointType"].isin(["HU", "LZ"])]
    if ref_dir.empty:
        st.info("No hub or load zone prices in this snapshot to compare against.")
        return
    ref_labels = {_pair_to_label(n, t): (n, t) for n, t in zip(ref_dir["SettlementPointName"], ref_dir["SettlementPointType"])}

    # Default reference: the first bus's hub, else its load zone, else the first hub listed.
    mapping = ds.overlay_points_for_buses((selected[0],))
    default_ref = None
    for col, ptype in (("HubPointName", "HU"), ("LoadZonePointName", "LZ")):
        names = _extract_overlay_names(mapping, col)
        if names and _pair_to_label(names[0], ptype) in ref_labels:
            default_ref = _pair_to_label(names[0], ptype)
            break
    options = sorted(ref_labels)
    default_ref = default_ref or next((o for o in options if o.endswith("(HU)")), options[0])

    c1, c2 = st.columns([1, 1])
    ref_label = c1.selectbox("Compare against", options, index=options.index(default_ref), key=f"basis_ref_{selected[0]}",
                             help="Defaults to the first selected bus's hub, or its load zone if it has no hub.")
    full = c2.toggle("Use the full snapshot (hourly)", value=True, key="basis_full",
                     help="Off: use the date range picked at the top of the page.")
    if full:
        b_start, b_end = ds.bus_range()
        a_start, a_end = dt.datetime.combine(b_start, dt.time.min), dt.datetime.combine(b_end, dt.time.max)
    else:
        a_start, a_end = start, end

    ref_name, ref_type = ref_labels[ref_label]
    bus_h = ds.bus_series(selected, a_start, a_end, "HOUR")
    ref_h = ds.spp_series([(ref_name, ref_type)], a_start, a_end, "HOUR")
    if bus_h.empty or ref_h.empty:
        st.info("Not enough overlapping hourly data for this comparison.")
        return

    key = ["IntervalStart", "RepeatedHourFlag"]
    ref_h = ref_h.assign(RepeatedHourFlag=ref_h["RepeatedHourFlag"].astype("string").fillna("N"))
    bus_h = bus_h.assign(RepeatedHourFlag=bus_h["RepeatedHourFlag"].astype("string").fillna("N"))
    merged = bus_h.merge(ref_h[key + ["Price"]], on=key, how="inner")
    merged["Basis"] = merged["LMP"] - merged["Price"]
    merged["Month"] = merged["IntervalStart"].dt.to_period("M").dt.to_timestamp()
    merged["HE"] = merged["IntervalStart"].dt.hour + 1
    span = f"{merged['IntervalStart'].min():%b %d, %Y} to {merged['IntervalStart'].max():%b %d, %Y}"
    st.caption(f"{int(merged.groupby('BusName').size().max()):,} matched hours per bus · {span} · reference {ref_label}")

    t_month, t_hour, t_neg, t_pdc = st.tabs(["By month", "By hour of day", "Negative prices", "Price duration curve"])

    with t_month:
        monthly = merged.groupby(["Month", "BusName"], as_index=False)["Basis"].mean()
        fig = px.bar(monthly, x="Month", y="Basis", color="BusName", barmode="group",
                     title=f"Average monthly basis vs {ref_name}", color_discrete_sequence=HUB_COLORS)
        fig.update_traces(hovertemplate="%{x|%b %Y}: %{y:$,.2f}<extra>%{fullData.name}</extra>")
        fig.add_hline(y=0, line_width=1, line_color="#888")
        fig.update_layout(yaxis_title="Basis ($/MWh)", xaxis_title=None, xaxis=dict(dtick="M1", tickformat="%b"))
        st.plotly_chart(_legend_top(fig), width="stretch")
        worst = monthly.loc[monthly.groupby("BusName")["Basis"].idxmin()]
        st.caption("Weakest month: " + " · ".join(f"{r.BusName} {r.Month:%b} ({_money(r.Basis)})" for r in worst.itertuples()))

    with t_hour:
        hourly = merged.groupby(["HE", "BusName"], as_index=False)["Basis"].mean()
        fig = px.line(hourly, x="HE", y="Basis", color="BusName", markers=True,
                      title=f"Average basis by hour ending vs {ref_name}", color_discrete_sequence=HUB_COLORS)
        fig.update_traces(hovertemplate="HE %{x}: %{y:$,.2f}<extra>%{fullData.name}</extra>")
        fig.add_hline(y=0, line_width=1, line_color="#888")
        fig.update_layout(yaxis_title="Basis ($/MWh)", xaxis_title="Hour ending", xaxis=dict(dtick=2))
        st.plotly_chart(_legend_top(fig), width="stretch")

        first = selected[0]
        heat = (merged[merged["BusName"] == first]
                .assign(MonthLabel=lambda d: d["IntervalStart"].dt.strftime("%b"), MonthNum=lambda d: d["IntervalStart"].dt.month)
                .groupby(["MonthNum", "MonthLabel", "HE"], as_index=False)["Basis"].mean())
        if heat["MonthNum"].nunique() > 1:
            grid = heat.pivot_table(index=["MonthNum", "MonthLabel"], columns="HE", values="Basis").sort_index()
            lim = float(max(abs(grid.min().min()), abs(grid.max().max()), 1))
            fig = px.imshow(grid.values, x=[str(h) for h in grid.columns], y=[m for _, m in grid.index],
                            color_continuous_scale="RdBu", zmin=-lim, zmax=lim, aspect="auto",
                            labels=dict(x="Hour ending", y="", color="$/MWh"),
                            title=f"{first}: average basis by month and hour (red = below {ref_name})")
            fig.update_traces(hovertemplate="%{y}, HE %{x}: %{z:$,.2f}<extra></extra>")
            st.plotly_chart(fig, width="stretch")

    with t_neg:
        series = [(b, g["LMP"]) for b, g in merged.groupby("BusName")] + [(ref_label, ref_h.loc[ref_h["IntervalStart"].between(a_start, a_end), "Price"])]
        rows = []
        for name, s in series:
            s = s.dropna()
            rows.append({"Series": name, "Hours": len(s), "Negative hours": int((s < 0).sum()),
                         "% of hours negative": round(100 * (s < 0).mean(), 1),
                         "Hours below -$25": int((s < -25).sum()), "Lowest ($/MWh)": round(float(s.min()), 2),
                         "Average when negative ($/MWh)": round(float(s[s < 0].mean()), 2) if (s < 0).any() else None})
        st.dataframe(pd.DataFrame(rows), hide_index=True, width="stretch")
        neg_m = (merged.assign(Neg=merged["LMP"] < 0).groupby(["Month", "BusName"], as_index=False)["Neg"].sum())
        fig = px.bar(neg_m, x="Month", y="Neg", color="BusName", barmode="group", title="Negative-price hours by month",
                     color_discrete_sequence=HUB_COLORS)
        fig.update_traces(hovertemplate="%{x|%b %Y}: %{y} hours<extra>%{fullData.name}</extra>")
        fig.update_layout(yaxis_title="Hours", xaxis_title=None, xaxis=dict(dtick="M1", tickformat="%b"))
        st.plotly_chart(_legend_top(fig), width="stretch")
        st.caption("Negative prices usually mean more generation than the grid can move out of the area, so projects there may be curtailed or paid little.")

    with t_pdc:
        curves, values = [], []
        for name, s in series:
            s = s.dropna().sort_values(ascending=False).reset_index(drop=True)
            if s.empty:
                continue
            values.append(s)
            curves.append(pd.DataFrame({"Percent of hours": (s.index + 1) / len(s) * 100, "Price": s.values, "Series": name}))
        pdc = pd.concat(curves, ignore_index=True)
        allv = pd.concat(values)
        lo, hi = float(allv.quantile(0.005)), float(allv.quantile(0.99))
        fig = px.line(pdc, x="Percent of hours", y="Price", color="Series", title="Price duration curve (hourly)",
                      color_discrete_sequence=HUB_COLORS)
        fig.update_traces(hovertemplate="%{x:.1f}% of hours at or above %{y:$,.2f}<extra>%{fullData.name}</extra>", line_width=2)
        fig.add_hline(y=0, line_width=1, line_color="#888")
        pad = (hi - lo) * 0.05
        fig.update_layout(yaxis_title="$/MWh", xaxis_title="Percent of hours (highest price first)", yaxis=dict(range=[lo - pad, hi + pad]))
        st.plotly_chart(_legend_top(fig), width="stretch")
        st.caption("Zoomed to the middle 98.5% of prices so the shape is readable. Double-click the chart to see the extremes.")

    out = merged[["IntervalStart", "RepeatedHourFlag", "BusName", "LMP", "Price", "Basis"]].rename(
        columns={"IntervalStart": "Interval start", "RepeatedHourFlag": "Repeated hour", "BusName": "Bus",
                 "LMP": "Bus LMP", "Price": f"{ref_name} price"}).round({"Bus LMP": 2, f"{ref_name} price": 2, "Basis": 2})
    st.download_button("Download hourly basis data (CSV)", data=out.to_csv(index=False).encode("utf-8"),
                       file_name=f"basis_hourly_vs_{ref_name}.csv", mime="text/csv", key="dl_basis")


def page_bus():
    st.subheader("Explore by bus")
    interval = INTERVAL_CODES[st.columns([1, 2])[0].selectbox("Interval", INTERVAL_OPTIONS, key="bus_interval")]
    start, end, sd, ed = _date_controls("bus", ds.bus_range(), interval)
    buses = ds.bus_directory()
    if buses.empty:
        st.warning("No buses are in this snapshot.")
        return

    st.sidebar.markdown("### Bus filters")
    zones = sorted(z for z in buses["SETTLEMENT_LOAD_ZONE"].unique() if z)
    sel_zone = st.sidebar.multiselect("Load zone", options=zones)
    kv_vals = sorted({_kv(v) for v in buses["VOLTAGE_LEVEL"].dropna()} - {""}, key=lambda x: (len(x), x))
    sel_kv = st.sidebar.multiselect("Voltage (kV)", options=kv_vals)
    filtered = buses
    if sel_zone:
        filtered = filtered[filtered["SETTLEMENT_LOAD_ZONE"].isin(sel_zone)]
    if sel_kv:
        filtered = filtered[filtered["VOLTAGE_LEVEL"].map(_kv).isin(sel_kv)]
    if filtered.empty:
        st.warning("No buses match those filters.")
        return
    label_map = {r["ELECTRICAL_BUS"]: _friendly_bus_label(r) for _, r in filtered.iterrows()}
    selected = st.multiselect("Buses (bus | load zone | substation | voltage)", options=sorted(label_map), default=sorted(label_map)[:1],
                              format_func=lambda b: label_map.get(b, b), key="bus_selected", max_selections=8)
    if not selected:
        st.info("Pick at least one bus.")
        return

    bus_df = ds.bus_series(selected, start, end, interval)
    if bus_df.empty:
        st.warning("No prices for those buses and dates.")
        return

    # Load zone / hub overlay
    spp = pd.DataFrame(columns=ds.SPP_COLS)
    if st.checkbox("Compare with the bus's load zone and hub prices", value=True, key="bus_overlay"):
        dir_types = _directory_name_to_types(ds.spp_directory())
        mapping = ds.overlay_points_for_buses(tuple(selected))
        c1, c2 = st.columns(2)
        use_lz = c1.checkbox("Load zone", value=True, key="bus_ov_lz")
        use_hub = c2.checkbox("Hub", value=True, key="bus_ov_hub")
        pairs: list[tuple[str, str]] = []
        if use_lz:
            pairs += [(n, "LZ") for n in _extract_overlay_names(mapping, "LoadZonePointName") if "LZ" in dir_types.get(n, set())]
        if use_hub:
            pairs += [(n, "HU") for n in _extract_overlay_names(mapping, "HubPointName") if "HU" in dir_types.get(n, set())]
        if pairs:
            spp = ds.spp_series(sorted(set(pairs)), start, end, interval)
        elif use_lz or use_hub:
            st.caption("No matching load zone or hub prices are in the snapshot for these buses.")
    nzh = _nzh_overlay("bus", start, end, interval)

    _metric_row(bus_df, "LMP")
    bus_lbl, spp_lbl, nzh_lbl = bus_df["BusName"].astype(str), _point_labels(spp, "SPP: "), _point_labels(nzh, "LMP: ")
    st.plotly_chart(_line_chart([_chart_frame(bus_df, "LMP", bus_lbl), _chart_frame(spp, "Price", spp_lbl), _chart_frame(nzh, "LMP", nzh_lbl)],
                                "Bus LMP compared with zone and hub prices"), width="stretch")
    if not spp.empty and len(selected) == 1:
        merged = bus_df[["IntervalStart", "LMP"]].merge(spp[["IntervalStart", "SettlementPointName", "Price"]], on="IntervalStart")
        basis = merged.assign(Basis=merged["LMP"] - merged["Price"]).groupby("SettlementPointName")["Basis"].mean()
        cols = st.columns(len(basis))
        for col, (name, val) in zip(cols, basis.items()):
            col.metric(f"Average basis vs {name}", _money(val), help="Bus LMP minus the settlement point price, averaged over the period.")
    st.markdown("**Summary**")
    st.dataframe(pd.concat([_summary(bus_df, "LMP", bus_lbl), _summary(spp, "Price", spp_lbl), _summary(nzh, "LMP", nzh_lbl)]),
                 width="stretch", hide_index=True)
    st.divider()
    _basis_section(selected, start, end)
    st.divider()
    long_df = _export([(bus_df, "LMP", bus_lbl, "Bus LMP"), (spp, "Price", spp_lbl, "SPP"), (nzh, "LMP", nzh_lbl, "LMP")])
    long_df = long_df.sort_values(["IntervalStart", "SeriesType", "Series"]) if not long_df.empty else long_df
    _data_section(long_df, interval, f"bus_lmp_{interval.lower()}_{sd}_{ed}")

    with st.sidebar.expander("Selected bus details", expanded=False):
        meta = buses[buses["ELECTRICAL_BUS"].isin(selected)][["ELECTRICAL_BUS", "SETTLEMENT_LOAD_ZONE", "SUBSTATION", "VOLTAGE_LEVEL", "NODE_NAME", "PSSE_BUS_NUMBER"]]
        st.dataframe(meta.rename(columns=lambda c: c.replace("_", " ").title()), hide_index=True, width="stretch")


def page_about():
    st.subheader("About this dashboard")
    m = ds.manifest()
    st.markdown(
        f"""
This dashboard explores **ERCOT real-time market prices**: settlement point prices (SPP) at hubs and load zones,
and locational marginal prices (LMP) at hubs, load zones and individual electrical buses.

**Data in this demo**
- SPP: {m['spp']['start']} to {m['spp']['end']}, {m['spp']['points']} hubs and load zones
- LMP at hubs and load zones: {m['lmp_nzh']['start']} to {m['lmp_nzh']['end']}
- Bus LMP: {m['lmp_bus']['start']} to {m['lmp_bus']['end']}, a sample of {m['lmp_bus']['buses']} buses across load zones
- Intervals: 15-minute and hourly averages. Times are ERCOT market time (Central); repeated-hour flags mark the
  extra hour when daylight saving time ends.

**Source:** ERCOT public market data, compiled from ERCOT reports. This is a fixed snapshot for demonstration.
It isn't updated live and isn't an official ERCOT product.

**Disclaimer:** Provided for information only. Not investment, trading or legal advice. Check figures against
ERCOT's published data before relying on them.
"""
    )
    st.caption(f"Snapshot exported {m.get('exported_at', '')[:10]}.")


PAGES = {
    "Overview": page_overview,
    "Settlement Point Prices (SPP)": page_spp,
    "LMP at Hubs & Zones": page_nzh,
    "Explore by Bus": page_bus,
    "About": page_about,
}


def main():
    _password_gate()
    st.title("ERCOT Pricing Explorer")
    brand = _setting("APP_BRAND")
    st.caption(brand or "Real-time ERCOT settlement point and locational marginal prices")
    if not ds.data_available():
        st.error("No data snapshot found in the data folder.")
        st.stop()
    with st.sidebar:
        page = st.radio("Page", list(PAGES), key="nav_page")
        st.divider()
        st.caption("Data: ERCOT public market data (fixed snapshot).")
    try:
        PAGES[page]()
    except Exception:
        log.exception("Page %s failed", page)
        st.error("Something went wrong loading this view. Try a different date range or selection.")


main()
