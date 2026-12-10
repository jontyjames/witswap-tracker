"""Reads the Port of Napier WITS page.

The page lists shared readings (wind at the Spur and Clarke's Corner, tide) and then
one block per buoy: "Buoy ID", followed by that buoy's Sig Wave / Mean Direct / Peak Period.
Each "Buoy ID" line switches which buoy the following wave lines belong to.
"""
import os
import re
import time
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import requests
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

NZ_TZ = ZoneInfo('Pacific/Auckland')
TARGET_URL = os.environ.get(
    'WITSWAP_TARGET_URL',
    'https://ponlapp.napierport.co.nz/witswap/(S(ex0x45wlnknfzxkdhdi1nbzr))/MobileWebForm1.aspx'
)

STATION_LABELS = [
    ('Wind Speed (Spur)', 'spur_speed'), ('Wind Direct (Spur)', 'spur_direction'),
    ('Max Gust (Spur)', 'spur_gust'), ('Wind Speed (Clarke', 'clarke_speed'),
    ('Wind Direct (Clarke', 'clarke_direction'), ('Max Gust (Clarke', 'clarke_gust'),
    ('Tide Height', 'tide_height'), ('Infragravity W1', 'w1'), ('Infragravity W6M', 'w6m'),
]
BUOY_LABELS = [('Sig Wave', 'wave_height'), ('Mean Direct', 'wave_direction'),
               ('Peak Period', 'peak_period')]


def _num(text):
    m = re.search(r'[-+]?\d*\.?\d+', text or '')
    return float(m.group()) if m else None


def parse_page(html):
    """Return {'observed_at': datetime, 'station': {...}, 'buoys': {id: {...}}} or None."""
    soup = BeautifulSoup(html, 'html.parser')
    date_s = time_s = None
    station, buoys, current = {}, {}, None

    for li in soup.find_all('li'):
        text = li.get_text(' ', strip=True).replace('\xa0', ' ')
        if ':' not in text:
            continue
        label, value = (s.strip() for s in text.split(':', 1))
        if label.endswith('Date') or label == 'Date':
            date_s = value
        elif label.endswith('Time'):
            time_s = value
        elif label.startswith('Buoy ID'):
            current = value.split()[0] if value else None
            if current:
                buoys.setdefault(current, {})
        else:
            for key, field in BUOY_LABELS:
                if label.startswith(key) and current:
                    buoys[current][field] = _num(value)
                    break
            else:
                for key, field in STATION_LABELS:
                    if label.startswith(key):
                        station[field] = _num(value)
                        break

    if not (date_s and time_s):
        return None
    try:
        observed = datetime.strptime(f'{date_s} {time_s}', '%d/%m/%Y %H:%M:%S')
    except ValueError:
        observed = datetime.strptime(f'{date_s} {time_s}', '%d/%m/%Y %H:%M')
    return {'observed_at': fix_date(observed.replace(tzinfo=NZ_TZ)), 'station': station, 'buoys': buoys}


def fix_date(observed, fetched=None):
    """Around midnight the page shows the new day's date with the previous evening's time
    (e.g. 10/12 23:40 when it is really 9/12 23:40). A time in the future means the date is a day ahead."""
    fetched = fetched or datetime.now(NZ_TZ)
    if observed - fetched > timedelta(minutes=15):
        observed -= timedelta(days=1)
    return observed


def fetch(attempts=3, delay=5):
    for attempt in range(1, attempts + 1):
        try:
            r = requests.get(TARGET_URL, timeout=15)
            r.raise_for_status()
            parsed = parse_page(r.content)
            if parsed:
                return parsed
            logger.warning('Page had no date/time (attempt %d/%d)', attempt, attempts)
        except requests.RequestException as e:
            logger.warning('Fetch failed (attempt %d/%d): %s', attempt, attempts, e)
        if attempt < attempts:
            time.sleep(delay)
    return None
