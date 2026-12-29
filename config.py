"""All the numbers you might want to tweak live here.

Directions are always "coming FROM", in degrees (0 = N, 90 = E, 180 = S, 270 = W).
Wind speeds are knots. Swell heights are metres. Periods are seconds.
"""
import os

# How often to check the port page (minutes). The buoys update about every minute,
# but 5 minutes is plenty to follow how things are shifting.
POLL_MINUTES = int(os.environ.get('POLL_MINUTES', 5))

# How far ahead to use the saved forecast if the live one can't be reached (hours).
FORECAST_HOURS = 72

# The page shows this much of what was measured, then this much forecast (hours).
PAGE_HOURS_BACK = 48
PAGE_HOURS_AHEAD = 24

# ── The port buoy ──
# The port feed reports one buoy (TAS00170; it also lists the same readings as TAB00140,
# which the reader drops). If more buoys report, the spot calls use whichever shows the
# longest-period swell; PRIMARY_BUOY breaks ties and is the one the page shows.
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

# ── Forecast points (Open-Meteo, free, no key) ──
# 'sea' is where swell is read, 'wind' where wind is read. Cape Kidnappers shelters the bay
# from the south, so the open coast needs its own point: a south swell can be three times
# bigger off Ocean Beach than off Awatoto.
FORECAST_POINTS = {
    'bay': {'sea': (-39.55, 177.00), 'wind': (-39.55, 177.00), 'label': 'Awatoto'},
    'coast': {'sea': (-39.79, 177.12), 'wind': (-39.75, 177.02), 'label': 'Ocean Beach'},
}
# The forecast gives each swell train's MEAN period; the buoy reports PEAK period, which
# runs higher. Forecast swell periods are multiplied by this before the rules see them.
# NOT CALIBRATED: a starting guess. Check it against stored buoy-vs-forecast data after
# a few weeks of good easterly swell.
FORECAST_PERIOD_FACTOR = 1.3

# ── Wind groups ──
OFFSHORE_WIND = (200, 340)   # SW through W to NW
LIGHT_WIND_KN = 8            # at or below this, any direction counts as "light"
BREEZE_KN = 12               # up to this, a sea breeze is "so-so" rather than "messy"
MAX_OFFSHORE_KN = 20         # offshore but stronger than this is too blown out

# Hours are rated from first light to last light, worked out from the real sunrise and sunset.
FIRST_LIGHT_MIN = 30         # minutes before sunrise
LAST_LIGHT_MIN = 15          # minutes after sunset
QUIET_BEFORE = 6             # no phone alerts before this hour, even if it's light

# ── Spot rules ──
# Each rule needs: swell (height, period, optional direction window),
# wind (offshore or light), and an optional tide rule.
#   point                  -> which forecast point the spot reads
#   faces                  -> the way the beach looks out to sea. Swell coming at an angle
#                             loses size (energy along the beach falls with the angle), so a
#                             south swell counts for about half at Waimārama. None = no change.
#   min_height             -> how big the swell has to be out at the buoy
#   min_surf               -> used instead where it's set: how tall the waves have to stand up on the
#                             beach. It counts size and seconds apart together, because a small swell
#                             with a long gap still makes a real wave (see surf_height in rules.py).
#   watch                  -> what the numbers can't tell you, shown on the page
#   tide 'rising'          -> incoming tide (after low, before high)
#   tide ('high', 2.5)     -> within 2.5 h either side of high tide
SPOTS = [
    {
        'id': 'awatoto',
        'name': 'Awatoto',
        'watch': "Needs a decent sandbar, and the tracker can't see the bar. Look before you commit.",
        'point': 'bay',
        'faces': None,
        'min_height': 0.8,
        'min_period': 12.0,
        'swell_dir': (70, 110),
        'wind': 'offshore_or_light',
        'tide': 'rising',
    },
    {
        'id': 'waimarama',
        'name': 'Ocean Beach and Waimārama',
        'watch': 'South swell mostly runs past these beaches. The size shown is already cut down for that, but only roughly.',
        'point': 'coast',
        'faces': 100,
        # Set from the days it was surfed: 28 to 30 Dec 2026 were 0.9 to 1.2 m by this measure, and most
        # quiet days that month 0.5 to 0.8. Three days isn't many, so nudge it as more come in.
        'min_surf': 0.85,
        'min_period': 10.0,
        'swell_dir': None,
        'wind': 'offshore_or_light',
        'tide': None,
    },
    {
        'id': 'stingray',
        'name': 'Stingray Bay',
        'watch': 'The high tide rule is a guess until it has been checked against real days.',
        'point': 'bay',
        'faces': None,
        'min_height': 1.0,
        'min_period': 10.0,
        'swell_dir': None,
        'wind': None,
        'tide': ('high', 2.5),
    },
]

# ── Wind stations for the map ──
# The port's own station is already polled. These two are read when someone opens the page,
# at most once every WIND_STATION_MINUTES.
WIND_STATION_MINUTES = 10
WIND_STATIONS = {
    'port': {'name': 'Napier Port', 'at': (-39.475, 176.92)},
    'tangoio': {'name': 'Tangoio buoy', 'at': (-39.385, 176.949)},
    'temata': {'name': 'Te Mata ridge top', 'at': (-39.69, 176.905)},
}

# ── Phone alerts (ntfy.sh) ──
# Set NTFY_TOPIC in Render's environment. Leave empty to switch alerts off.
NTFY_TOPIC = os.environ.get('NTFY_TOPIC', '').strip()
NTFY_SERVER = os.environ.get('NTFY_SERVER', 'https://ntfy.sh').rstrip('/')
ALERT_COOLDOWN_HOURS = 6     # don't re-alert the same spot within this, even if it went off and came back
ALERT_REPEAT_HOURS = 20      # while a spot simply stays on, remind at most this often
WIND_ALERT_COOLDOWN_HOURS = 4   # same, for "the wind has dropped off" and "has swung west"
ALERT_LIGHT_MIN = 60         # no surf alerts with less daylight left than this
FEED_ALERT_MINUTES = 60      # phone alert (and Uptime Robot "down") when no data for this long
DIGEST_HOUR = 6              # morning "coming up today" message, local hour
DIGEST_MIN_HOURS = 2         # a beach needs at least this long a window to be in it
