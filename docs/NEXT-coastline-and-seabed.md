# Next: coastline read + seabed (swell propagation) analysis

Saved 20 Dec 2026. Pick up from here.

## Why

South swells sometimes push up the coast. On those days Waimārama and Ocean Beach stay small, but Mohaka and Wairoa river mouths, Mahia, and sometimes Stingray Bay get waves. Mates surfed a swell that the tracker didn't flag. Goal: understand and map how each swell angle travels up the coast and which spots it reaches.

## What live data exists (checked 20 Dec 2026)

| Location | Buoy | Live? | Usable? |
|---|---|---|---|
| Napier | TAS00170 (Port of Napier), `weatherapi.napierport.co.nz` | Yes, 30 min | Already in the tracker |
| Gisborne | TAS09811 TRIAXYS (Eastland Port, off the breakwater) | Yes, refreshes every few min | Only as an image: `https://eastlandport.nz/shipping/enview/triaxis.jpg` (Hs, Hmax, mean and peak period, breakwater and Poverty Bay wind). Could ask Eastland Port for a data feed |
| Wellington / Baring Head | Several | Public feed stopped 2020–2023 (GW Hilltop `hilltop.gw.govt.nz/Data.hts`) | No; live data goes only to councils and ports |
| Hawke Bay HAWQi (HBRC) | Water-quality buoy | Wind and temp only, stalled since 15 Dec | No waves |
| Castlepoint, Mahia, Wairoa, Mohaka | None | — | — |

Surf-forecast.com lists no buoys between Tory Channel and the Bay of Plenty.

## Plan already offered (not started)

"Virtual buoys": Open-Meteo marine forecast at about 6 points (Castlepoint, Cape Turnagain, Waimārama, Mohaka/Wairoa, Mahia, Gisborne), shown as a coastline strip. Napier and Gisborne buoys act as reality checks. Gisborne image embedded. New spot cards with alerts for Mohaka, Wairoa and Stingray Bay (Jonty to give rules for each). Log it all so it can be tuned against days people actually surfed.

## Tomorrow: seabed analysis

Question: how does the seabed (shelf width, canyons, Lachlan Ridge, Mahia Peninsula, Cape Kidnappers) bend each swell angle (S, SE, E, NE) and decide which spots it reaches?

Candidate data to check (not yet verified):
- GEBCO global bathymetry grid (free, ~450 m)
- Earth Sciences NZ (ex-NIWA) NZ regional bathymetry grid
- LINZ nautical charts and depth data
- Any HBRC or Eastland seabed mapping around Hawke Bay and Poverty Bay

Possible outputs:
- A bathymetry map of the coast from Cook Strait to Gisborne, with the spots marked
- Wave rays (refraction) for each swell direction and period, showing where energy focuses or gets shadowed
- A simple table: swell direction + period → which spots light up, to feed into the alert rules

Still open from before: Stingray Bay, high or low tide?

## Live wind map idea (added 22 Dec 2026)

Wind sources found:
- Port of Napier wind station: already in the tracker.
- HAWQi buoy off Tangoio (HBRC HydroTel, site 2782): live wind average, direction and gust about every 10 min, plus buoy roll and pitch. No wave height. Page: `https://data.hbrc.govt.nz/hydrotel/cgi-bin/hydwebserver.cgi/sites/details?site=2782` (wind speed point 3290). The Hilltop Telemetry copy stalled on 15 Dec; HydroTel is current.
- Te Mata Ridge (Holfuy 151, about 414 m up): the API needs the station owner's password ("no_access"). Ask the local hang-gliding/paragliding club, or use Holfuy's embeddable widget. Ridge-top wind is the flow aloft, not beach wind.
- Eastland Port breakwater and Poverty Bay winds: image only.

Plan: a map with an arrow per station, Open-Meteo model wind as faint background arrows, and each spot coloured offshore, cross or onshore from its beach-facing angle.

## Seabed first look (27 Dec 2026)

- GEBCO 2020 depths are readable free through `https://api.opentopodata.org/v1/gebco2020` (100 points a call, 1 call a second). Grid is about 450 m, so no use for river bars or reefs.
- Shelf inside the bay slopes gently. The shelf edge runs roughly from Cape Kidnappers to south of Mahia. Deep water sits close to Waimarama and Ocean Beach.
- A shallower ridge runs south from Portland Island, with a deeper trough west of it.
- Straight-line swell windows (headlands only, no bending): see the chat of 27 Dec, or recompute from Cape Kidnappers (-39.645, 177.095) and Portland Island (-39.30, 177.87).
- Gibb 1962 drew refraction diagrams for the bay: little refraction overall except near Cape Kidnappers and Portland Island.
- Forecast height offshore is not beach height: a south swell runs along Waimarama but meets Mohaka nearly head on.
