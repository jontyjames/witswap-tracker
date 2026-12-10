"""One-off: copy wind/tide/buoy history from the old live site (/api/data) into the current store.

The old scraper overwrote buoy 1 with buoy 2, so its wave readings all belong to the
LAST buoy on the page (the buoy_id it saved). Usage: python backfill.py https://old-site/
"""
import sys
from datetime import datetime
from zoneinfo import ZoneInfo

import requests

from scraper import fix_date
from storage import make_store, BUOY_FIELDS

NZ = ZoneInfo('Pacific/Auckland')
STATION = ['spur_speed', 'spur_direction', 'spur_gust', 'clarke_speed', 'clarke_direction',
           'clarke_gust', 'tide_height', 'w1', 'w6m']


def main(base):
    rows = requests.get(base.rstrip('/') + '/api/data', params={'limit': 5000}, timeout=60).json()
    store = make_store()
    last = {}
    n_station = n_buoy = 0
    for r in rows:
        try:
            obs = datetime.strptime(r['timestamp'], '%d/%m/%Y %H:%M:%S').replace(tzinfo=NZ)
            obs = fix_date(obs, datetime.fromisoformat(r['recorded_at']))
        except (TypeError, ValueError, KeyError):
            continue
        iso = obs.astimezone(ZoneInfo('UTC')).isoformat()
        store.save_station({'observed_at': iso, 'fetched_at': r.get('recorded_at') or iso,
                            **{k: r.get(k) for k in STATION}})
        n_station += 1
        bid = r.get('buoy_id')
        vals = {k: r.get(k) for k in BUOY_FIELDS}
        if bid and last.get(bid) != vals:
            store.save_buoy({'buoy_id': bid, 'observed_at': iso, 'fetched_at': iso, **vals})
            last[bid] = vals
            n_buoy += 1
    print(f'{store.name}: {n_station} station rows, {n_buoy} buoy changes from {len(rows)} old rows')


if __name__ == '__main__':
    main(sys.argv[1])
