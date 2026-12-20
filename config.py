"""All the numbers you might want to tweak live here.

Directions are always "coming FROM", in degrees (0 = N, 90 = E, 180 = S, 270 = W).
Wind speeds are knots. Swell heights are metres. Periods are seconds.
"""
import os

# How often to check the port page (minutes). The buoys update about every minute,
# but 5 minutes is plenty to follow how things are shifting.
POLL_MINUTES = int(os.environ.get('POLL_MINUTES', 5))

# How much history the charts show (hours).
HISTORY_HOURS = 48
# How far ahead the forecast overlay and "coming up" windows go (hours).
FORECAST_HOURS = 72

# ── The two buoys on the Port of Napier page ──
# Labels are what the page shows. Fill in names/locations once we know which is which.
BUOYS = {
    'TAS00170': {'label': 'Port buoy', 'colour': '#4fd1c5'},
}
# The port feed currently reports one buoy (TAS00170; it also lists the same readings as
# TAB00140, which the reader drops). If more buoys report, the spot calls use whichever
# shows the longest-period swell; PRIMARY_BUOY only breaks ties and gets the "main" styling.
PRIMARY_BUOY = os.environ.get('PRIMARY_BUOY', 'TAS00170')
# Readings at or above this period count as swell (below it is wind chop).
SWELL_MIN_PERIOD = 8.0

# ── Hawke's Bay swell window ──
# Open-ocean swell only reaches Hawke's Bay from the NE round through E to the S.
# The buoy reports ONE average direction for everything on the water, so a strong
# NW wind drags that average out of this window even when there's real swell under it.
SWELL_WINDOW = (45, 185)     # NE to S, plus 5 deg because the buoy reads southerlies poorly
# The forecast "shows real swell" when a swell train inside the window is at least this big.
# Used to decide whether an out-of-window buoy reading is chop on top of swell, or just chop.
REAL_SWELL_MIN_HEIGHT = 0.4  # metres
REAL_SWELL_MIN_PERIOD = 8.0  # seconds (estimated peak)

# ── Forecast location (Open-Meteo, free, no key) ──
# A point just off Awatoto, so the model sees open ocean.
FORECAST_LAT = -39.55
FORECAST_LON = 177.00
# The forecast gives each swell train's MEAN period; the buoy reports PEAK period, which
# runs higher. Forecast swell periods are multiplied by this before the rules see them.
# NOT CALIBRATED: a starting guess. Check it against stored buoy-vs-forecast data after
# a few weeks of good easterly swell.
FORECAST_PERIOD_FACTOR = 1.3

# ── Wind groups ──
OFFSHORE_WIND = (200, 340)   # SW through W to NW
LIGHT_WIND_KN = 8            # at or below this, any direction counts as "light"
MAX_OFFSHORE_KN = 20         # offshore but stronger than this is too blown out

# Daylight hours for the "coming up" windows (local time, 24h).
DAYLIGHT = (6, 20)

# ── Spot rules ──
# Each rule needs: swell (height, period, optional direction window),
# wind (offshore or light), and an optional tide rule.
#   tide 'rising'          -> incoming tide (after low, before high)
#   tide ('high', 2.5)     -> within 2.5 h either side of high tide
SPOTS = [
    {
        'id': 'awatoto',
        'name': 'Awatoto',
        'note': 'Deep water, needs less swell for a head-high wave. Best on the push after low.',
        'min_height': 1.0,
        'min_period': 10.0,
        'good_period': 11.0,
        'swell_dir': (70, 110),
        'wind': 'offshore_or_light',
        'tide': 'rising',
    },
    {
        'id': 'waimarama',
        'name': 'Waimārama / Ocean Beach',
        'note': 'Turns on with a NW to SW wind, especially when it is light.',
        'min_height': 0.65,
        'min_period': 10.0,
        'good_period': 11.0,
        'swell_dir': None,
        'wind': 'offshore_or_light',
        'tide': None,
    },
    {
        'id': 'stingray',
        'name': 'Stingray Bay',
        'note': 'Ground swell around high tide. (Tide rule not confirmed yet: high or low?)',
        'min_height': 1.0,
        'min_period': 10.0,
        'good_period': 11.0,
        'swell_dir': None,
        'wind': None,
        'tide': ('high', 2.5),
    },
]

# ── Phone alerts (ntfy.sh) ──
# Set NTFY_TOPIC in Render's environment. Leave empty to switch alerts off.
NTFY_TOPIC = os.environ.get('NTFY_TOPIC', '').strip()
NTFY_SERVER = os.environ.get('NTFY_SERVER', 'https://ntfy.sh').rstrip('/')
ALERT_COOLDOWN_HOURS = 6     # don't re-alert the same spot within this
FEED_ALERT_MINUTES = 60      # phone alert (and Uptime Robot "down") when no data for this long
DIGEST_HOUR = 6              # morning "coming up today" message, local hour
