"""Read-only data layer for the public demo: serves the Parquet snapshot in data/."""

from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import pandas as pd
import streamlit as st

DATA_DIR = Path(__file__).parent / "data"

SPP_COLS = ["SettlementPointName", "SettlementPointType", "IntervalStart", "Price", "RepeatedHourFlag", "Points"]
NZH_COLS = ["SettlementPointName", "SettlementPointType", "IntervalStart", "LMP", "RepeatedHourFlag", "Points"]
BUS_COLS = ["BusName", "IntervalStart", "LMP", "RepeatedHourFlag", "Points"]


def data_available() -> bool:
    return (DATA_DIR / "manifest.json").exists()


@st.cache_data(show_spinner=False)
def manifest() -> dict:
    return json.loads((DATA_DIR / "manifest.json").read_text())


@st.cache_resource(show_spinner=False)
def _table(name: str) -> pd.DataFrame:
    path = DATA_DIR / name
    if not path.exists():
        return pd.DataFrame()
    df = pd.read_parquet(path)
    if "IntervalStart" in df.columns:
        df["IntervalStart"] = pd.to_datetime(df["IntervalStart"])
    return df


def _str_cols(df: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    out = df.copy()
    for c in cols:
        if c in out.columns:
            out[c] = out[c].astype(str)
    return out


@st.cache_data(show_spinner=False)
def _range(name: str) -> tuple[dt.date | None, dt.date | None]:
    df = _table(name)
    if df.empty or "IntervalStart" not in df.columns:
        return None, None
    return df["IntervalStart"].min().date(), df["IntervalStart"].max().date()


def spp_range() -> tuple[dt.date | None, dt.date | None]:
    return _range("spp.parquet")


def nzh_range() -> tuple[dt.date | None, dt.date | None]:
    return _range("lmp_nzh.parquet")


def bus_range() -> tuple[dt.date | None, dt.date | None]:
    return _range("lmp_bus.parquet")


# ---- directories -------------------------------------------------------------
def spp_directory() -> pd.DataFrame:
    return _str_cols(_table("dir_spp.parquet"), ["SettlementPointName", "SettlementPointType"])


def nzh_directory() -> pd.DataFrame:
    return _str_cols(_table("dir_lmp_nzh.parquet"), ["SettlementPointName", "SettlementPointType"])


def bus_directory() -> pd.DataFrame:
    df = _table("bus_directory.parquet").copy()
    for col in ["ELECTRICAL_BUS", "NODE_NAME", "PSSE_BUS_NAME", "SUBSTATION", "SETTLEMENT_LOAD_ZONE", "RESOURCE_NODE", "HUB_BUS_NAME", "HUB"]:
        if col in df.columns:
            df[col] = df[col].where(df[col].notna(), "").astype(str).str.strip()
    return df


def overlay_points_for_buses(buses: tuple[str, ...]) -> pd.DataFrame:
    df = _table("bus_overlay.parquet")
    if df.empty or not buses:
        return pd.DataFrame(columns=["BusName", "LoadZonePointName", "HubPointName"])
    return df[df["BusName"].astype(str).isin(set(buses))].copy()


# ---- time series ---------------------------------------------------------------
def _filter_points(df: pd.DataFrame, pairs: list[tuple[str, str]], start: dt.datetime, end: dt.datetime, interval: str) -> pd.DataFrame:
    if df.empty or not pairs:
        return df.iloc[0:0]
    keys = {f"{n}|{t}" for n, t in pairs}
    mask = (
        (df["Interval"].astype(str) == interval)
        & (df["IntervalStart"] >= start)
        & (df["IntervalStart"] <= end)
    )
    sub = df[mask]
    sub = sub[(sub["SettlementPointName"].astype(str) + "|" + sub["SettlementPointType"].astype(str)).isin(keys)]
    return _str_cols(sub, ["SettlementPointName", "SettlementPointType"]).reset_index(drop=True)


def spp_series(pairs: list[tuple[str, str]], start: dt.datetime, end: dt.datetime, interval: str) -> pd.DataFrame:
    df = _filter_points(_table("spp.parquet"), pairs, start, end, interval)
    return df[SPP_COLS] if not df.empty else pd.DataFrame(columns=SPP_COLS)


def nzh_series(pairs: list[tuple[str, str]], start: dt.datetime, end: dt.datetime, interval: str) -> pd.DataFrame:
    df = _filter_points(_table("lmp_nzh.parquet"), pairs, start, end, interval)
    return df[NZH_COLS] if not df.empty else pd.DataFrame(columns=NZH_COLS)


def bus_series(buses: list[str], start: dt.datetime, end: dt.datetime, interval: str) -> pd.DataFrame:
    df = _table("lmp_bus.parquet")
    if df.empty or not buses:
        return pd.DataFrame(columns=BUS_COLS)
    mask = (
        (df["Interval"].astype(str) == interval)
        & (df["IntervalStart"] >= start)
        & (df["IntervalStart"] <= end)
        & (df["BusName"].astype(str).isin(set(buses)))
    )
    return _str_cols(df.loc[mask, BUS_COLS], ["BusName"]).reset_index(drop=True)
