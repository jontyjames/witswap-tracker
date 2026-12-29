# Hawke's Bay Surf (marine buoy tracker)

Live: https://marinebuoytracker.onrender.com/ (Render, kept awake by Uptime Robot)

Reads the Port of Napier weather feed (`https://weatherapi.napierport.co.nz`, the JSON behind
the port's weather-and-tide page) every 5 minutes: the wave buoy, the port wind station and
the tide gauge.

The page is one picture, read from the top down:

- **Sky:** what's going on right now in a line or two, a wind dial with the last 8 hours of swing
  trailing behind the needle, and the swell and tide. The colours follow the real time of day.
- **Sea:** the front wave is drawn to scale beside a surfer.
- **Water:** the last two days as measured, with the next day's forecast carrying on from them. Wind
  (with its direction under the bars), swell, tide, and when each beach had potential.
- **Seabed:** a live wind map of the bay.

Point at any moment, or press **Play 2 days**, and the dial, the sky and the sea all go back to it.

ntfy sends a phone alert when a beach has potential, and when the wind drops off or swings round to
the west while a beach has the swell for it.

## Files

| File | What it does |
|---|---|
| `config.py` | **All the numbers**: spot rules, forecast points, wind groups, poll interval, alerts |
| `words.py` | **All the words** people read: Potential / Maybe / Not likely, sizes, wind, reasons |
| `scraper.py` | Reads the port's JSON feed |
| `story.py` | Turns hours of readings into sentences: how the wind has swung, what the swell is doing, what's changed |
| `sun.py` | Sunrise and sunset, so evenings count for as long as there's light |
| `winds.py` | Reads the Tangoio buoy and Te Mata ridge wind for the map |
| `rules.py` | Spot rules, how tall a swell stands up on each beach, and the good windows |
| `tides.py` | LINZ tide predictions from `data/linz_napier_YYYY.csv` |
| `forecast.py` | Open-Meteo swell + wind forecast for each point (free, no key) |
| `alerts.py` | ntfy phone notifications |
| `storage.py` | Supabase if configured, otherwise local SQLite |
| `app.py` | Flask app, scheduler, API (`/api/page` feeds the page, `/api/winds` the map) |
| `templates/index.html` | The whole page: styles, drawing and map, no libraries |
| `data/coast.json` | Coastline for the map, simplified from OpenStreetMap |

## Render environment variables

| Name | Value |
|---|---|
| `SUPABASE_URL` | `https://lggmhvyedcewuujngihy.supabase.co` (project `marine-buoy-tracker`) |
| `SUPABASE_SECRET_KEY` | Supabase → Project Settings → API Keys → secret key. Never commit it. |
| `NTFY_TOPIC` | Your private ntfy topic name (long and random). Empty = alerts off. |
| `PRIMARY_BUOY` | Optional. Defaults to `TAS00170`. |

Without the Supabase variables the app falls back to a local SQLite file, which Render wipes on every restart.

## Run locally

```
pip install -r requirements.txt
python app.py        # http://localhost:5000
python tests/test_swell.py
python tests/test_story.py   # replays a real week, saved in tests/saved_hours.txt
python tests/test_alerts.py  # runs made-up days through the phone alerts
```

## Each year

Add next year's LINZ tide table to `data/`:
`https://static.charts.linz.govt.nz/tide-tables/maj-ports/csv/Napier%20YYYY.csv` → `data/linz_napier_YYYY.csv`

## Data notes

- The old WITS page (`ponlapp.napierport.co.nz`) went offline on 11 Dec 2026; the tracker now reads the JSON feed.
- The buoy reports every 30 minutes. Each poll saves all of today's buoy readings, so short outages leave no gaps. The feed lists the same reading under two IDs (TAS00170 and TAB00140); the reader keeps one.
- **Watchdog:** `/api/health` answers 503 when no reading has arrived for an hour (point Uptime Robot at it; `/api/status` always answers 200), and ntfy sends "no data" / "data is back" alerts (daylight only). If the background scheduler ever stops, any request to `/api/status` or the page starts a catch-up poll.
- The peak period flips between ground swell (e.g. 14 s) and the wind chop on top of it (3 s). Spot calls use the latest long-period reading from the last 90 minutes.
- If the forecast site can't be reached (Render shares its address with other sites, so it sometimes gets "429, too many requests"), the tracker uses the newest saved forecast and tries again every 5 minutes. `forecast_error` in `/api/status` says why.
- **Two forecast points.** Cape Kidnappers shelters the bay from the south, so Ocean Beach and Waimārama read their own point off the open coast. South swell is cut down for the angle it hits the beach (`faces` in `config.py`). That is simple geometry, not yet checked against real days.
- The port buoy can't see that south swell either, so for the open coast the forecast is used whenever it shows more swell than the buoy.
- **Size on the beach.** Ocean Beach and Waimārama are rated by how tall the waves should stand up as they break (`min_surf` in `config.py`), not by the size at the buoy. It counts height and seconds apart together, because a small swell with a long gap carries far more water than the same height of short swell. The old rule (0.65 m at the buoy) called 29 and 30 Dec 2026 blank, and both days were surfed. **0.85 m is provisional**, set from 28 to 30 Dec against a month of quiet days. To change it, edit that one number.
- **Wind is always where it comes from, plus the angle.** The dial, the map and the beach calls all use the port's last 20 minutes averaged, so they agree. The sentence and the words under the arrows share one rule for where the wind really changed (`_spells` in `story.py`), so one odd hour doesn't count as a shift.
- **Calmer or windier than forecast** compares the port wind with the forecast made the day before (later forecasts correct themselves, so they can't be used). Over 20 to 27 Dec 2026 the port read about 2 knots above that forecast, so "calmer" needs a 3 knot gap and "windier" needs 8, two hours running.
- "Worth a look if the wind stays like this" re-rates the next four hours with the real wind in place of the forecast wind. The port isn't the beach, so treat it as a nudge to check.
- **Beach alerts:** one buzz when a beach comes on, then quiet for as long as it stays on (a reminder after 20 hours). The 6am message lists beaches with at least 2 hours of potential that day and counts as that beach's buzz if it's already on. Nothing is sent with under an hour of light left.
- **Wind alert:** sent when a messy port wind dies (down 4 knots or more, to 8 or less) or swings offshore, a beach is at least a Maybe, and there's an hour of light left. At most one per change and one every 4 hours. If it names a beach that's on, that beach's own alert stays quiet, and the other way round. Replayed over 9 to 30 Dec 2026 it would have been sent twice, on the evenings of 23 and 28 Dec.
- The Tangoio buoy's times are read as standard time (the council site doesn't use daylight saving) and it can run a couple of hours behind, so the page shows each station's age and drops anything over 6 hours old.
- "Mean Direct" is the average direction across all the waves, so wind chop pulls it away from the swell direction.
- The forecast gives mean period, and the buoy gives peak period. `FORECAST_PERIOD_FACTOR` (1.3) converts between them. Check it against the stored data after a few weeks.
