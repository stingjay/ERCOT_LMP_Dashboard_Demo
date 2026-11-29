# ERCOT Pricing Explorer

An interactive Streamlit dashboard for exploring real-time prices in the ERCOT (Texas) wholesale electricity market.

- **Overview:** hub price averages, daily price trends, the average price by hour of the day, and the West–North hub spread
- **Settlement Point Prices (SPP):** compare hubs and load zones at 15-minute or hourly resolution
- **LMP at Hubs & Zones:** locational marginal prices at ERCOT trading hubs and load zones
- **Explore by Bus:** bus-level LMP compared with the bus's load zone and hub, including average basis
- CSV download of every view

## Data

The app runs on a fixed snapshot of **ERCOT public market data for calendar year 2025**, stored as Parquet files in `data/`:

| File | Contents |
|---|---|
| `spp.parquet` | Real-time settlement point prices, hubs and load zones, 15-min and hourly |
| `lmp_nzh.parquet` | Real-time LMP at hubs and load zones, 15-min and hourly |
| `lmp_bus.parquet` | Real-time LMP for a sample of 345 kV buses across four load zones |
| `bus_directory.parquet`, `bus_overlay.parquet` | Bus metadata and each bus's load zone and hub |
| `dir_*.parquet`, `manifest.json` | Point lists and snapshot dates |

Times are ERCOT market time (Central). Repeated-hour flags mark the extra hour when daylight saving time ends.

Source: [ERCOT](https://www.ercot.com) public market reports. This project isn't affiliated with or endorsed by ERCOT. The data is provided as is, for information only. It isn't investment, trading or legal advice.

## Run locally

```bash
python -m venv .venv
.venv\Scripts\activate        # Windows
# source .venv/bin/activate   # macOS / Linux
pip install -r requirements.txt
streamlit run app.py
```

## Optional settings

Set these as environment variables or in `.streamlit/secrets.toml` (that file is git-ignored):

| Setting | Effect |
|---|---|
| `DEMO_PASSWORD` | Viewers must enter this access code before the app loads |
| `APP_BRAND` | Text shown under the title |

## Built with

Python, Streamlit, pandas, Plotly and PyArrow.
