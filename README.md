# Marine Buoy Tracker (Napier)

Live: https://marinebuoytracker.onrender.com/ (Render, kept awake by Uptime Robot)

Reads the Port of Napier WITS page every 5 minutes: both wave buoys (TAS00170, TAS06922),
wind at the Spur and Clarke's Corner, and the tide gauge. Shows 48 h of history with a
forecast overlay, calls three spots (Awatoto, Waimārama / Ocean Beach, Stingray Bay),
and sends phone alerts through ntfy when a spot switches on.

## Files

| File | What it does |
|---|---|
| `config.py` | **All the numbers**: spot rules, wind groups, buoy names, poll interval, alerts |
| `scraper.py` | Reads the port page (one block per buoy) |
| `rules.py` | Spot rules → Cooking / Maybe / Not now, and forecast windows |
| `tides.py` | LINZ tide predictions from `data/linz_napier_YYYY.csv` |
| `forecast.py` | Open-Meteo swell + wind forecast (free, no key) |
| `alerts.py` | ntfy phone notifications |
| `storage.py` | Supabase if configured, otherwise local SQLite |
| `backfill.py` | One-off: copy history from an older deployment's `/api/data` |
| `app.py` | Flask app, scheduler, API |

## Render environment variables

| Name | Value |
|---|---|
| `SUPABASE_URL` | `https://lggmhvyedcewuujngihy.supabase.co` (project `marine-buoy-tracker`) |
| `SUPABASE_SECRET_KEY` | Supabase → Project Settings → API Keys → secret key. Never commit it. |
| `NTFY_TOPIC` | Your private ntfy topic name (long and random). Empty = alerts off. |
| `PRIMARY_BUOY` | Optional. Defaults to `TAS06922`. |

Without the Supabase variables the app falls back to a local SQLite file, which Render wipes on every restart.

## Run locally

```
pip install -r requirements.txt
python app.py        # http://localhost:5000
```

## Each year

Add next year's LINZ tide table to `data/`:
`https://static.charts.linz.govt.nz/tide-tables/maj-ports/csv/Napier%20YYYY.csv` → `data/linz_napier_YYYY.csv`

## Data notes

- The buoys' wave numbers change about every 30 minutes, even though the page's clock ticks every minute. A wave reading is only stored when it changes.
- The peak period flips between ground swell (e.g. 14 s) and the wind chop on top of it (3 s). Charts show these as dots, with chop faded. Spot calls use the latest long-period reading from the last 90 minutes.
- "Mean Direct" is the average direction across all the waves, so wind chop pulls it away from the swell direction.
- Around midnight the port page shows the new date with the old time. `scraper.fix_date` corrects that.
- The forecast gives mean period, and the buoy gives peak period. `FORECAST_PERIOD_FACTOR` (1.3) converts between them. Check it against the stored data after a few weeks.
