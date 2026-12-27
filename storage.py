"""Storage: Supabase when SUPABASE_URL + SUPABASE_SECRET_KEY are set, else a local SQLite file.

Both backends expose the same small set of functions, so the rest of the app
doesn't care which one is in use.
"""
import os
import sqlite3
import logging
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logger = logging.getLogger(__name__)
NZ_TZ = ZoneInfo('Pacific/Auckland')

STATION_FIELDS = ['spur_speed', 'spur_direction', 'spur_gust',
                  'clarke_speed', 'clarke_direction', 'clarke_gust',
                  'tide_height', 'w1', 'w6m']
BUOY_FIELDS = ['wave_height', 'wave_direction', 'peak_period']
FORECAST_FIELDS = ['swell_height', 'swell_period', 'swell_direction',
                   'secondary_swell_height', 'secondary_swell_period',
                   'secondary_swell_direction', 'wind_wave_height',
                   'wave_height', 'wave_period', 'wave_direction',
                   'wind_speed', 'wind_direction', 'wind_gust']

# The bay came first, hence its plain name. Both tables have the same columns.
FORECAST_TABLES = {'bay': 'forecast_hourly', 'coast': 'forecast_coast'}


def _iso(dt):
    return dt.astimezone(timezone.utc).isoformat()


class ForecastReads:
    """Which saved forecast to read. Each hour is saved once per day it was forecast on."""

    def forecast_between(self, start, end, point='bay'):
        """The newest forecast for each hour."""
        return _latest_issue(self._forecast_rows(start, end, point))

    def forecast_day_ahead(self, start, end):
        """What was forecast for each hour the day before it happened. Newer rows are no good for
        comparing with what really happened, because the forecast keeps correcting itself."""
        return _latest_issue([r for r in self._forecast_rows(start, end) if r['issued_on'] <
                              datetime.fromisoformat(r['valid_time'].replace('Z', '+00:00'))
                              .astimezone(NZ_TZ).date().isoformat()])


class SupabaseStore(ForecastReads):
    name = 'supabase'

    def __init__(self, url, key):
        self.base = url.rstrip('/') + '/rest/v1'
        # One pooled connection, retried with backoff on blips. Every write is an upsert,
        # so repeating one is safe.
        self.http = requests.Session()
        retry = Retry(total=3, backoff_factor=0.5, status_forcelist=(429, 500, 502, 503, 504),
                      allowed_methods=None, raise_on_status=False)
        self.http.mount('https://', HTTPAdapter(max_retries=retry))
        self.http.headers.update({'apikey': key, 'Content-Type': 'application/json'})
        if key.startswith('eyJ'):  # legacy JWT service_role key
            self.http.headers['Authorization'] = f'Bearer {key}'

    def _post(self, table, rows, on_conflict, merge=False):
        if not rows:
            return
        prefer = 'resolution=merge-duplicates' if merge else 'resolution=ignore-duplicates'
        r = self.http.post(f'{self.base}/{table}', params={'on_conflict': on_conflict},
                           headers={'Prefer': f'{prefer},return=minimal'}, json=rows, timeout=15)
        r.raise_for_status()

    def _get(self, table, params):
        out, offset, page = [], 0, 1000
        while True:
            r = self.http.get(f'{self.base}/{table}', params=params,
                              headers={'Range-Unit': 'items',
                                       'Range': f'{offset}-{offset + page - 1}'}, timeout=15)
            r.raise_for_status()
            rows = r.json()
            out.extend(rows)
            if len(rows) < page:
                return out
            offset += page

    def save_station(self, row):
        self._post('station_readings', [row], 'observed_at')

    def save_buoys(self, rows):
        self._post('buoy_readings', rows, 'buoy_id,observed_at')

    def station_since(self, since):
        return self._get('station_readings', {'observed_at': f'gte.{_iso(since)}',
                                              'order': 'observed_at.asc'})

    def buoys_since(self, since):
        return self._get('buoy_readings', {'observed_at': f'gte.{_iso(since)}',
                                           'order': 'observed_at.asc'})

    def save_forecast(self, rows, point='bay'):
        self._post(FORECAST_TABLES[point], rows, 'valid_time,issued_on', merge=True)

    def _forecast_rows(self, start, end, point='bay'):
        return self._get(FORECAST_TABLES[point], {
            'and': f'(valid_time.gte.{_iso(start)},valid_time.lte.{_iso(end)})',
            'order': 'valid_time.asc,issued_on.desc'})

    def get_spot_state(self, spot):
        rows = self._get('spot_state', {'spot': f'eq.{spot}'})
        return rows[0] if rows else None

    def set_spot_state(self, spot, status, since, last_alert_at):
        self._post('spot_state', [{'spot': spot, 'status': status, 'since': since,
                                   'last_alert_at': last_alert_at}], 'spot', merge=True)

    def cleanup(self):
        pass  # keep everything in Supabase; it's tiny


class SQLiteStore(ForecastReads):
    name = 'sqlite'

    def __init__(self, path):
        self.path = path
        self.lock = threading.Lock()
        with self._conn() as c:
            c.executescript('''
            create table if not exists station_readings (
              observed_at text primary key, fetched_at text,
              spur_speed real, spur_direction real, spur_gust real,
              clarke_speed real, clarke_direction real, clarke_gust real,
              tide_height real, w1 real, w6m real);
            create table if not exists buoy_readings (
              buoy_id text, observed_at text, fetched_at text,
              wave_height real, wave_direction real, peak_period real,
              primary key (buoy_id, observed_at));
            create table if not exists spot_state (
              spot text primary key, status text, since text, last_alert_at text);
            ''')
            fields = ', '.join(f'{f} real' for f in FORECAST_FIELDS)
            for name in FORECAST_TABLES.values():
                c.execute(f'create table if not exists {name} (valid_time text, issued_on text, {fields}, '
                          'primary key (valid_time, issued_on))')
            # Columns added after the first release: add them to older local files.
            have = {r['name'] for r in c.execute('pragma table_info(forecast_hourly)')}
            for col in FORECAST_FIELDS:
                if col not in have:
                    c.execute(f'alter table forecast_hourly add column {col} real')

    @contextmanager
    def _conn(self):
        """Locked connection that commits on success and is always closed."""
        with self.lock, closing(sqlite3.connect(self.path)) as c:
            c.row_factory = sqlite3.Row
            with c:
                yield c

    def _insert(self, table, row, replace=False):
        cols = list(row.keys())
        verb = 'insert or replace' if replace else 'insert or ignore'
        with self._conn() as c:
            c.execute(f'{verb} into {table} ({",".join(cols)}) values ({",".join("?" * len(cols))})',
                      [row[k] for k in cols])

    def _select(self, sql, args=()):
        with self._conn() as c:
            return [dict(r) for r in c.execute(sql, args).fetchall()]

    def save_station(self, row):
        self._insert('station_readings', row)

    def save_buoys(self, rows):
        for r in rows:
            self._insert('buoy_readings', r)

    def station_since(self, since):
        return self._select('select * from station_readings where observed_at>=? '
                            'order by observed_at', (_iso(since),))

    def buoys_since(self, since):
        return self._select('select * from buoy_readings where observed_at>=? '
                            'order by observed_at', (_iso(since),))

    def save_forecast(self, rows, point='bay'):
        for r in rows:
            self._insert(FORECAST_TABLES[point], r, replace=True)

    def _forecast_rows(self, start, end, point='bay'):
        return self._select(f'select * from {FORECAST_TABLES[point]} where valid_time>=? and valid_time<=? '
                            'order by valid_time, issued_on desc', (_iso(start), _iso(end)))

    def get_spot_state(self, spot):
        rows = self._select('select * from spot_state where spot=?', (spot,))
        return rows[0] if rows else None

    def set_spot_state(self, spot, status, since, last_alert_at):
        self._insert('spot_state', {'spot': spot, 'status': status, 'since': since,
                                    'last_alert_at': last_alert_at}, replace=True)

    def cleanup(self):
        cutoff = _iso(datetime.now(timezone.utc) - timedelta(days=7))
        with self._conn() as c:
            c.execute('delete from station_readings where observed_at<?', (cutoff,))
            c.execute('delete from buoy_readings where observed_at<?', (cutoff,))
            for name in FORECAST_TABLES.values():
                c.execute(f'delete from {name} where valid_time<?', (cutoff,))


def _latest_issue(rows):
    """Rows are ordered by valid_time, newest issue first: keep the first per valid_time."""
    seen, out = set(), []
    for r in rows:
        key = r['valid_time']
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def make_store():
    url = os.environ.get('SUPABASE_URL', '').strip()
    key = os.environ.get('SUPABASE_SECRET_KEY', '').strip()
    if url and key:
        logger.info('Storage: Supabase (%s)', url)
        return SupabaseStore(url, key)
    path = os.environ.get('SQLITE_PATH', 'tracker.db')
    logger.info('Storage: local SQLite (%s). Set SUPABASE_URL + SUPABASE_SECRET_KEY for Supabase.', path)
    return SQLiteStore(path)
