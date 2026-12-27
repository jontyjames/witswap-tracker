"""Extra live wind stations for the map: the council's Tangoio buoy and Te Mata ridge.

Read only when someone opens the page, at most once every WIND_STATION_MINUTES, and each one
is optional: if a site is down, the map simply leaves it out."""
import html
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests

import config

logger = logging.getLogger(__name__)
NZ_TZ = ZoneInfo('Pacific/Auckland')
NZST = timezone(timedelta(hours=12))   # the council site keeps standard time all year
KMH_TO_KN = 0.539957
HEADERS = {'User-Agent': 'Mozilla/5.0 (surf tracker; reads once every 10 minutes)'}
TANGOIO_URL = ('https://data.hbrc.govt.nz/hydrotel/cgi-bin/hydwebserver.cgi/sites/details'
               '?site=2782&treecatchment=1844')
TEMATA_URL = 'https://holfuy.com/dynamic/graphs/tdarr151.js'

_cache, _tried, _lock = {}, [float('-inf')], threading.Lock()


def parse_tangoio(page):
    text = re.sub(r'\s+', ' ', html.unescape(re.sub(r'<[^>]+>', ' ', page)))

    def sensor(name):
        m = re.search(re.escape(name) + r' (-?[\d.]+) (?:deg True |knots )?(\d\d-\d\d-\d\d \d\d:\d\d:\d\d)', text)
        return (float(m[1]), datetime.strptime(m[2], '%d-%m-%y %H:%M:%S').replace(tzinfo=NZST)) if m else (None, None)

    speed, at = sensor('Avg Wind Speed')
    deg, _ = sensor('Avg Wind Direction')
    return None if speed is None or deg is None else {'speed': speed, 'direction': deg, 'observed_at': at}


def parse_temata(js):
    last = {name: body.split(',')[-1].strip("' ") for name, body in
            re.findall(r'var (\w+)\s*=\s*\[(.*?)\];', js, re.S)}
    return {'speed': float(last['gd_speed']) * KMH_TO_KN, 'direction': float(last['gd_direction']),
            'observed_at': datetime.strptime(last['unt'], '%Y/%m/%d %H:%M:%S').replace(tzinfo=NZ_TZ)}


def _read(job):
    name, url, parse = job
    try:
        r = requests.get(url, headers=HEADERS, timeout=8)
        r.raise_for_status()
        return name, parse(r.text)
    except Exception as e:
        logger.warning('Wind station %s failed: %s', name, e)
        return name, None


def latest():
    """{station: {'speed' (kn), 'direction', 'observed_at'}} for the stations that answered."""
    with _lock:
        if time.monotonic() - _tried[0] > config.WIND_STATION_MINUTES * 60:
            _tried[0] = time.monotonic()
            jobs = [('tangoio', TANGOIO_URL, parse_tangoio), ('temata', TEMATA_URL, parse_temata)]
            with ThreadPoolExecutor(2) as pool:
                _cache.update({k: v for k, v in pool.map(_read, jobs) if v})
        return dict(_cache)
