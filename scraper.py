"""Reads the Port of Napier weather feed (the JSON behind napierport.co.nz/environment/weather-and-tide/).

  /wave/today   every wave buoy reading so far today (one every 30 min)
  /weather/now  the port wind station: actual speed, gust and direction (knots)
  /tide/now     the port tide gauge

The old WITS page (ponlapp.napierport.co.nz) went offline on 11 Dec 2026.
Times in the feed are NZ local time with no offset.
"""
import logging
import os
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

import config

logger = logging.getLogger(__name__)

NZ_TZ = ZoneInfo('Pacific/Auckland')
API = os.environ.get('PORT_API_URL', 'https://weatherapi.napierport.co.nz').rstrip('/')
http = requests.Session()
http.headers['User-Agent'] = 'marine-buoy-tracker (personal surf tracker)'


def _get(path):
    r = http.get(f'{API}/{path}', timeout=15)
    r.raise_for_status()
    data = r.json()
    if not data.get('Success'):
        raise RuntimeError(f"{path}: {data.get('ErrorMessage') or 'not successful'}")
    return data


def _time(s):
    return datetime.fromisoformat(s).replace(tzinfo=NZ_TZ)


def parse_waves(rows):
    """Wave rows -> [{buoy_id, observed_at, wave_height, peak_period, wave_direction}], oldest first.

    The feed lists the same reading under more than one buoy ID (e.g. TAS00170 and TAB00140
    carry identical numbers), so a reading already seen at that time is kept only once.
    """
    known = [config.PRIMARY_BUOY, *config.BUOYS]
    # Prefer the main buoy's ID for a reading listed under several IDs.
    rows = sorted(rows, key=lambda r: known.index(r.get('CurrentBuoy'))
                  if r.get('CurrentBuoy') in known else len(known))
    out, seen = [], set()
    for r in rows:
        vals = (r.get('SignificantWaveHeight'), r.get('PeakEnergyPeriod'), r.get('MeanTrueDirection'))
        key = (r.get('DateReading'), vals)
        if not r.get('DateReading') or not r.get('CurrentBuoy') or key in seen:
            continue
        seen.add(key)
        out.append({'buoy_id': r['CurrentBuoy'], 'observed_at': _time(r['DateReading']),
                    'wave_height': vals[0], 'peak_period': vals[1], 'wave_direction': vals[2]})
    return sorted(out, key=lambda b: b['observed_at'])


def fetch_once():
    waves = parse_waves(_get('wave/today').get('WaveData') or [])
    wind = _get('weather/now').get('Wind') or {}
    if not wind.get('DateReading'):
        raise RuntimeError('wind feed has no reading')
    try:
        tide = _get('tide/now').get('Tide') or {}
    except (requests.RequestException, RuntimeError, ValueError) as e:
        logger.warning('Tide feed failed: %s', e)
        tide = {}
    station = {'clarke_speed': wind.get('WindSpeedActual'), 'clarke_gust': wind.get('WindGustActual'),
               'clarke_direction': wind.get('WindDirectionActual'), 'tide_height': tide.get('TideDefault')}
    return {'observed_at': _time(wind['DateReading']), 'station': station, 'buoys': waves}


def fetch(attempts=3, delay=5):
    """{'observed_at', 'station': {...}, 'buoys': [rows]}, or None if the feed can't be read."""
    for attempt in range(1, attempts + 1):
        try:
            return fetch_once()
        except (requests.RequestException, RuntimeError, ValueError, KeyError) as e:
            logger.warning('Port feed failed (attempt %d/%d): %s', attempt, attempts, e)
        if attempt < attempts:
            time.sleep(delay)
    return None
