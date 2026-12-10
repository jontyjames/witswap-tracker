"""Marine Buoy Tracker: Port of Napier buoys, wind and tide, with spot alerts."""
import atexit
import logging
import math
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask, jsonify, render_template

import alerts
import config
import forecast
import rules
import scraper
import tides
from storage import make_store, BUOY_FIELDS

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(message)s',
                    datefmt='%Y-%m-%d %H:%M:%S')
logger = logging.getLogger(__name__)

app = Flask(__name__)
NZ_TZ = ZoneInfo('Pacific/Auckland')
store = make_store()

status = {'last_success': None, 'last_attempt': None, 'consecutive_errors': 0,
          'total_fetches': 0, 'total_errors': 0, 'last_forecast': None}
forecast_cache = []          # rows with aware datetimes, refreshed hourly


def now_nz():
    return datetime.now(NZ_TZ)


def iso_utc(dt):
    return dt.astimezone(timezone.utc).isoformat()


def parse_ts(s):
    return datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(NZ_TZ)


def hour_label(dt):
    h = dt.hour % 12 or 12
    return f"{h}{'am' if dt.hour < 12 else 'pm'}"


# ── Helpers for smoothing ────────────────────────────────────────────────────

def circ_mean(values):
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    s = sum(math.sin(math.radians(v)) for v in vals)
    c = sum(math.cos(math.radians(v)) for v in vals)
    return round(math.degrees(math.atan2(s, c)) % 360, 1)


def mean(values):
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def rolling(rows, window_minutes, fields, dir_fields=(), max_fields=()):
    """Centred time-window rolling average. Directions use a circular mean, gusts a max."""
    out = []
    half = timedelta(minutes=window_minutes / 2)
    times = [r['_t'] for r in rows]
    lo = 0
    for i, r in enumerate(rows):
        while times[lo] < times[i] - half:
            lo += 1
        hi = i
        while hi + 1 < len(rows) and times[hi + 1] <= times[i] + half:
            hi += 1
        win = rows[lo:hi + 1]
        item = {'t': r['_t'].isoformat()}
        for f in fields:
            item[f] = mean(w.get(f) for w in win)
        for f in dir_fields:
            item[f] = circ_mean(w.get(f) for w in win)
        for f in max_fields:
            vals = [w.get(f) for w in win if w.get(f) is not None]
            item[f] = max(vals) if vals else None
        out.append(item)
    return out


def with_gaps(series, max_gap_minutes):
    """Insert a null point where data is missing so the chart line breaks instead of bridging."""
    out, prev = [], None
    for p in series:
        t = datetime.fromisoformat(p['t'])
        if prev and (t - prev).total_seconds() > max_gap_minutes * 60:
            out.append({'t': (prev + timedelta(minutes=1)).isoformat(), 'gap': True})
        out.append(p)
        prev = t
    return out


# ── Jobs ─────────────────────────────────────────────────────────────────────

def poll():
    status['last_attempt'] = now_nz().isoformat()
    status['total_fetches'] += 1
    try:
        data = scraper.fetch()
        if not data:
            raise RuntimeError('no data from port page')
        observed = iso_utc(data['observed_at'])
        fetched = iso_utc(now_nz())
        store.save_station({'observed_at': observed, 'fetched_at': fetched, **data['station']})
        for buoy_id, vals in data['buoys'].items():
            last = store.last_buoy(buoy_id)
            if last and all(last.get(f) == vals.get(f) for f in BUOY_FIELDS):
                continue  # buoy hasn't reported anything new
            store.save_buoy({'buoy_id': buoy_id, 'observed_at': observed,
                             'fetched_at': fetched, **vals})
        status['last_success'] = now_nz().isoformat()
        status['consecutive_errors'] = 0
    except Exception as e:
        status['consecutive_errors'] += 1
        status['total_errors'] += 1
        logger.warning('Poll failed: %s', e)
        return
    try:
        check_alerts()
    except Exception as e:
        logger.warning('Alert check failed: %s', e)


def refresh_forecast():
    global forecast_cache
    try:
        rows = forecast.fetch()
    except Exception as e:
        logger.warning('Forecast fetch failed: %s', e)
        return
    forecast_cache = rows
    status['last_forecast'] = now_nz().isoformat()
    issued = now_nz().date().isoformat()
    try:
        store.save_forecast([{**r, 'valid_time': iso_utc(r['valid_time']), 'issued_on': issued}
                             for r in rows])
    except Exception as e:
        logger.warning('Forecast save failed: %s', e)


# ── Live conditions + spots ──────────────────────────────────────────────────

def live_conditions():
    t = now_nz()
    station = store.station_since(t - timedelta(minutes=30))
    buoys = store.buoys_since(t - timedelta(hours=6))
    recent = [r for r in station if parse_ts(r['observed_at']) >= t - timedelta(minutes=20)]
    by_buoy, rows_by_buoy = {}, {}
    for r in buoys:
        by_buoy[r['buoy_id']] = r
        rows_by_buoy.setdefault(r['buoy_id'], []).append(r)

    # The buoys' peak period flips between the ground swell (e.g. 14 s from E) and the
    # wind chop on top of it (3 s from NW). For the spot calls we want the swell, so use
    # the most recent long-period reading from the last 90 min, on whichever buoy shows it.
    swell = None
    for bid, rows in rows_by_buoy.items():
        latest = rows[-1]
        cutoff = parse_ts(latest['observed_at']) - timedelta(minutes=90)
        long_p = [r for r in rows if parse_ts(r['observed_at']) >= cutoff
                  and (r.get('peak_period') or 0) >= config.SWELL_MIN_PERIOD]
        pick = long_p[-1] if long_p else latest
        cand = {'buoy_id': bid, 'height': latest['wave_height'], 'period': pick['peak_period'],
                'direction': pick['wave_direction'], 'observed_at': pick['observed_at']}
        if parse_ts(latest['observed_at']) < t - timedelta(hours=3):
            continue
        if not swell or (cand['period'] or 0) > (swell['period'] or 0) or (
                bid == config.PRIMARY_BUOY and cand['period'] == swell['period']):
            swell = cand
    source = None
    if swell:
        meta = config.BUOYS.get(swell['buoy_id'], {'label': swell['buoy_id']})
        p, h = swell['period'], swell['height']
        source = (f"{meta['label']} ({swell['buoy_id']}): "
                  f"{f'{p:.1f} s' if p is not None else 'period ?'} from "
                  f"{rules.compass(swell['direction'])}, "
                  f"{f'{h:.2f} m' if h is not None else 'height ?'}")
    return {
        'time': t,
        'station': station[-1] if station else None,
        'buoys': by_buoy,
        'source': source,
        'eval': {
            'height': swell and swell['height'],
            'period': swell and swell['period'],
            'direction': swell and swell['direction'],
            'wind_speed': mean(r.get('clarke_speed') for r in recent),
            'wind_direction': circ_mean(r.get('clarke_direction') for r in recent),
        },
    }


def current_forecast():
    """The hourly forecast: from memory, or from storage if the last fetch failed (e.g. after a restart)."""
    global forecast_cache
    if not forecast_cache:
        t = now_nz()
        try:
            rows = store.forecast_between(t - timedelta(hours=2), t + timedelta(hours=config.FORECAST_HOURS))
            forecast_cache = [{**r, 'valid_time': parse_ts(r['valid_time'])} for r in rows]
        except Exception as e:
            logger.warning('Stored forecast unavailable: %s', e)
    return forecast_cache


def spots_now(live=None):
    live = live or live_conditions()
    fc = current_forecast()
    out = []
    start = now_nz().replace(minute=0, second=0, microsecond=0)
    for spot in config.SPOTS:
        res = rules.evaluate(spot, live['eval'], live['time'])
        out.append({'id': spot['id'], 'name': spot['name'], 'note': spot['note'],
                    **res, 'windows': rules.windows(spot, fc, start, config.FORECAST_HOURS)})
    return out


def check_alerts():
    t = now_nz()
    for spot in spots_now():
        prev = store.get_spot_state(spot['id'])
        prev_status = prev['status'] if prev else None
        since = prev['since'] if prev and prev_status == spot['status'] else iso_utc(t)
        last_alert = prev.get('last_alert_at') if prev else None
        if spot['status'] == 'cooking':
            settled = (t - parse_ts(since)) >= timedelta(minutes=config.POLL_MINUTES * 1.5)
            cooled = not last_alert or (t - parse_ts(last_alert)) >= timedelta(
                hours=config.ALERT_COOLDOWN_HOURS)
            daylight = config.DAYLIGHT[0] <= t.hour < config.DAYLIGHT[1]
            if settled and cooled and daylight:
                detail = ', '.join(c['detail'] for c in spot['checks'])
                if alerts.send(f"{spot['name']} could be cooking", detail,
                               priority='high', tags='ocean,surfer'):
                    last_alert = iso_utc(t)
        store.set_spot_state(spot['id'], spot['status'], since, last_alert)


def morning_digest():
    today = now_nz().date()
    lines = []
    for spot in spots_now():
        for w in spot['windows']:
            ws, we = datetime.fromisoformat(w['start']), datetime.fromisoformat(w['end'])
            if ws.date() == today and w['status'] == 'cooking':
                lines.append(f"{spot['name']}: {hour_label(ws)} to {hour_label(we)}, "
                             f"{w['swell']:.1f} m @ {w['period']:.0f} s, {w['wind']}")
    if lines:
        alerts.send('Today looks good', '\n'.join(lines), tags='sunrise,ocean')


# ── Routes ───────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    return render_template('index.html')


@app.route('/api/dashboard')
def dashboard():
    t = now_nz()
    live = live_conditions()
    buoys = {}
    for bid, meta in config.BUOYS.items():
        r = live['buoys'].get(bid)
        buoys[bid] = {**meta, 'id': bid, 'primary': bid == config.PRIMARY_BUOY,
                      'latest': r and {**r, 'compass': rules.compass(r.get('wave_direction'))}}
    st = live['station']
    return jsonify({
        'now': t.isoformat(),
        'station': st and {**st, 'clarke_compass': rules.compass(st.get('clarke_direction')),
                           'spur_compass': rules.compass(st.get('spur_direction'))},
        'buoys': buoys,
        'tide': tides.state_at(t),
        'tide_events': tides.events_between(t - timedelta(hours=1), t + timedelta(hours=26)),
        'spots': spots_now(live),
        'swell_source': live['source'],
        'config': {
            'swell_min_period': config.SWELL_MIN_PERIOD,
            'offshore_wind': config.OFFSHORE_WIND, 'light_wind': config.LIGHT_WIND_KN,
            'swell_dir': config.SPOTS[0]['swell_dir'], 'min_period': config.SPOTS[0]['min_period'],
            'history_hours': config.HISTORY_HOURS, 'forecast_hours': config.FORECAST_HOURS,
            'poll_minutes': config.POLL_MINUTES, 'primary_buoy': config.PRIMARY_BUOY,
            'forecast_period_factor': config.FORECAST_PERIOD_FACTOR,
        },
        'status': {**status, 'storage': store.name},
    })


@app.route('/api/history')
def history():
    t = now_nz()
    since = t - timedelta(hours=config.HISTORY_HOURS)
    station = store.station_since(since)
    for r in station:
        r['_t'] = parse_ts(r['observed_at'])
    wind = rolling(station, 20, ['clarke_speed', 'spur_speed', 'tide_height',
                                 'clarke_gust', 'spur_gust'],
                   dir_fields=['clarke_direction', 'spur_direction'])

    buoy_series = {}
    for r in store.buoys_since(since):
        r['_t'] = parse_ts(r['observed_at'])
        buoy_series.setdefault(r['buoy_id'], []).append(r)
    # Height changes smoothly, so smooth it. Period and direction flip between swell and
    # wind chop, so averaging them would invent values: send the raw readings instead.
    buoys = {bid: with_gaps(rolling(rows, 60, ['wave_height']), 120)
             for bid, rows in buoy_series.items()}
    buoy_raw = {bid: [{'t': r['_t'].isoformat(), 'peak_period': r['peak_period'],
                       'wave_direction': r['wave_direction'], 'wave_height': r['wave_height']}
                      for r in rows] for bid, rows in buoy_series.items()}

    fc = [{**r, 'valid_time': parse_ts(r['valid_time']).isoformat()}
          for r in store.forecast_between(since, t + timedelta(hours=config.FORECAST_HOURS))]
    if not fc and forecast_cache:
        fc = [{**r, 'valid_time': r['valid_time'].isoformat()} for r in forecast_cache]

    return jsonify({
        'now': t.isoformat(),
        'start': since.isoformat(),
        'end': (t + timedelta(hours=24)).isoformat(),
        'wind': with_gaps(wind, 30),
        'buoys': buoys,
        'buoy_raw': buoy_raw,
        'forecast': fc,
        'tide_curve': tides.curve(since, t + timedelta(hours=24)),
        'tide_events': tides.events_between(since, t + timedelta(hours=24)),
    })


@app.route('/api/status')
def api_status():
    health = 'healthy'
    if status['consecutive_errors'] >= 5:
        health = 'unhealthy'
    elif status['consecutive_errors'] >= 2:
        health = 'degraded'
    return jsonify({'health': health, 'storage': store.name, **status})


# ── Start ────────────────────────────────────────────────────────────────────

if os.environ.get('RUN_SCHEDULER', 'true').lower() == 'true':
    scheduler = BackgroundScheduler(timezone=NZ_TZ, job_defaults={
        'coalesce': True, 'max_instances': 1, 'misfire_grace_time': 300})
    # First runs happen straight away, in the background, so the web server starts instantly.
    started = now_nz()
    scheduler.add_job(refresh_forecast, 'interval', hours=1, id='forecast', next_run_time=started)
    scheduler.add_job(poll, 'interval', minutes=config.POLL_MINUTES, id='poll',
                      next_run_time=started + timedelta(seconds=5))
    scheduler.add_job(store.cleanup, 'interval', hours=6, id='cleanup')
    scheduler.add_job(morning_digest, 'cron', hour=config.DIGEST_HOUR, minute=0, id='digest')
    scheduler.start()
    atexit.register(lambda: scheduler.running and scheduler.shutdown(wait=False))
    logger.info('Scheduler: poll every %d min, forecast hourly', config.POLL_MINUTES)

if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=False, use_reloader=False)
