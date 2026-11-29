# ERCOT Pricing Explorer (public demo)

A version of the internal ERCOT LMP dashboard that you can share outside the company:

- **No database connection.** It reads a Parquet snapshot in `data/`.
- **No projects, project names, bus groupings or Admin tools.**
- **Only public ERCOT market data:** SPP and LMP at hubs and load zones, plus bus LMP for an automatically chosen spread of buses.
- **Error details are hidden** from viewers (`.streamlit/config.toml`).
- **Date ranges are capped** at 93 days for 15-minute data and 366 days for hourly.
- **Optional access code** (`DEMO_PASSWORD`).

## 1. Make the snapshot (once, connected to the office network or VPN)

The export script is in the internal app folder (`C:\dev\ercot_app\export_snapshot.py`), not in this folder. That keeps the internal server and database names out of this repo.

```bat
cd C:\dev\ercot_app
.venv\Scripts\activate
pip install pyarrow
python export_snapshot.py --start 2025-01-01 --end 2025-12-31 --out C:\dev\ercot_explorer_public\data
```

All three datasets use the same window. Without `--start/--end`, the script uses the last 365 days that every dataset covers. Defaults: all hubs and load zones, 4 high-voltage buses per load zone, and project buses excluded. The script prints a WARNING if any dataset has gaps in the window. Run `python export_snapshot.py --help` to see options such as `--buses-per-zone 3` or `--buses-file extra_buses.txt`.

Expect roughly 15–40 MB of files and a few minutes of runtime. **Before you publish, look over the bus list** (`data/bus_directory.parquet`) to make sure nothing in it points to a project.

## 2. Run it locally (your laptop at the meeting)

```bat
cd C:\dev\ercot_explorer_public
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```

It runs fully offline once the data folder exists, so you don't need the VPN or venue Wi-Fi.

## 3. Deploy to Streamlit Community Cloud (optional link to share)

1. Push `C:\dev\ercot_explorer_public` to a **new private** GitHub repo, `data/` included.
2. At share.streamlit.io, create an app from that repo with main file `app.py`.
3. Under **Advanced settings → Secrets**, add:
   ```toml
   DEMO_PASSWORD = "pick-something"
   APP_BRAND = "by Conover Projects"
   ```
4. Share the URL and the access code.

Note: a Community Cloud app set to *private* makes every viewer sign in with a Google or email login, and invites can be unreliable. For an outside client, leaving the app public and turning on the access code is usually smoother.

## Files

| File | Purpose |
|---|---|
| `app.py` | Streamlit app (Overview, SPP, LMP at hubs & zones, Explore by bus, About) |
| `data_store.py` | Reads and filters the Parquet snapshot |
| `data/` | Snapshot created by `export_snapshot.py` |
| `.streamlit/config.toml` | Hides error details; theme |
