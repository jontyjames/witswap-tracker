"""Hourly swell + wind forecast from Open-Meteo (free, no key)."""
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

import config

logger = logging.getLogger(__name__)
NZ_TZ = ZoneInfo('Pacific/Auckland')

MARINE_URL = 'https://marine-api.open-meteo.com/v1/marine'
WEATHER_URL = 'https://api.open-meteo.com/v1/forecast'


def _get(url, where, **params):
    """One request for every forecast point: Open-Meteo answers with a list, one per point."""
    at = [p[where] for p in config.FORECAST_POINTS.values()]
    r = requests.get(url, timeout=20, params={
        'latitude': ','.join(str(a) for a, _ in at), 'longitude': ','.join(str(o) for _, o in at),
        'timezone': 'Pacific/Auckland', 'past_days': 2, 'forecast_days': 4, **params})
    r.raise_for_status()
    body = r.json()
    return [b['hourly'] for b in (body if isinstance(body, list) else [body])]


def _rows(m, w):
    wind = {t: i for i, t in enumerate(w['time'])}
    rows = []
    for i, t in enumerate(m['time']):
        j = wind.get(t)
        rows.append({
            'valid_time': datetime.fromisoformat(t).replace(tzinfo=NZ_TZ),
            'swell_height': m['swell_wave_height'][i],
            'swell_period': m['swell_wave_period'][i],
            'swell_direction': m['swell_wave_direction'][i],
            'secondary_swell_height': m['secondary_swell_wave_height'][i],
            'secondary_swell_period': m['secondary_swell_wave_period'][i],
            'secondary_swell_direction': m['secondary_swell_wave_direction'][i],
            'wind_wave_height': m['wind_wave_height'][i],
            'wave_height': m['wave_height'][i],
            'wave_period': m['wave_period'][i],
            'wave_direction': m['wave_direction'][i],
            'wind_speed': w['wind_speed_10m'][j] if j is not None else None,
            'wind_direction': w['wind_direction_10m'][j] if j is not None else None,
            'wind_gust': w['wind_gusts_10m'][j] if j is not None else None,
        })
    return rows


def fetch():
    """{point: hourly rows} (valid_time as aware datetime), past 2 days + next 3."""
    marine = _get(MARINE_URL, 'sea',
                  hourly='swell_wave_height,swell_wave_period,swell_wave_direction,'
                         'secondary_swell_wave_height,secondary_swell_wave_period,'
                         'secondary_swell_wave_direction,wind_wave_height,'
                         'wave_height,wave_period,wave_direction')
    weather = _get(WEATHER_URL, 'wind', wind_speed_unit='kn',
                   hourly='wind_speed_10m,wind_direction_10m,wind_gusts_10m')
    return {name: _rows(m, w) for name, m, w in zip(config.FORECAST_POINTS, marine, weather)}
