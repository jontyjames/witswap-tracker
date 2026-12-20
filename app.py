"""Marine Buoy Tracker: Port of Napier buoys, wind and tide, with spot alerts."""
import atexit
import logging
import math
import os
import threading
import time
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
from storage import make_store

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(message)s',
                    datefmt='%Y-%m-%d %H:%M:%S')
logger = logging.getLogger(__name__)

app = Flask(__name__)
NZ_TZ = ZoneInfo('Pacific/Auckland')
store = make_store()

status = {'last_success': None, 'last_attempt': None, 'consecutive_errors': 0,
          'total_fetches': 0, 'total_errors': 0, 'last_forecast': None,
          'pid': os.getpid(), 'started': datetime.now(ZoneInfo('Pacific/Auckland')).isoformat()}
poll_lock = threading.Lock()   # one poll at a time in this process
last_kick = [float('-inf')]   # when a web request last checked for stale data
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
    if not poll_lock.acquire(blocking=False):
        return  # a poll is already running in this process
    try:
        _poll()
    finally:
        poll_lock.release()


def _poll():
    status['last_attempt'] = now_nz().isoformat()
    status['total_fetches'] += 1
    try:
        data = scraper.fetch()
        if not data:
            raise RuntimeError('no data from the port feed')
        fetched = iso_utc(now_nz())
        store.save_station({'observed_at': iso_utc(data['observed_at']), 'fetched_at': fetched,
                            **data['station']})
        # The feed lists all of today's buoy readings; saving them all fills any gaps.
        store.save_buoys([{**b, 'observed_at': iso_utc(b['observed_at']), 'fetched_at': fetched}
                          for b in data['buoys']])
        status['last_success'] = now_nz().isoformat()
        status['consecutive_errors'] = 0
    except Exception as e:
        status['consecutive_errors'] += 1
        status['total_errors'] += 1
        logger.warning('Poll failed: %s', e)
    for job in (check_feed, check_alerts):
        try:
            job()
        except Exception as e:
            logger.warning('%s failed: %s', job.__name__, e)


def check_feed():
    """Phone alert when no new data has arrived for FEED_ALERT_MINUTES, and again when it's back."""
    h = tracker_health()
    down = h['age_minutes'] is None or h['age_minutes'] > config.FEED_ALERT_MINUTES
    prev = store.get_spot_state('_feed')
    was_down = bool(prev and prev['status'] == 'down')
    daylight = config.DAYLIGHT[0] <= now_nz().hour < config.DAYLIGHT[1]
    if down and not was_down and daylight:  # overnight outages are reported at first light
        alerts.send('Surf tracker: no data', f"No readings from the port feed since "
                    f"{hour_label(parse_ts(h['last_reading'])) if h['last_reading'] else 'over 3 hours ago'}. "
                    f"Spot alerts are paused until it's back.", priority='default', tags='warning')
        store.set_spot_state('_feed', 'down', iso_utc(now_nz()), iso_utc(now_nz()))
    elif was_down and not down:
        alerts.send('Surf tracker: data is back', 'Readings are coming in again.', tags='white_check_mark')
        store.set_spot_state('_feed', 'ok', iso_utc(now_nz()), None)
    elif not prev:
        store.set_spot_state('_feed', 'ok', iso_utc(now_nz()), None)


def catch_up():
    poll()
    if not forecast_cache or not status['last_forecast'] or \
            now_nz() - datetime.fromisoformat(status['last_forecast']) > timedelta(hours=1):
        refresh_forecast()


@app.before_request
def catch_up_if_stale():
    """Safety net: if the saved data is stale (e.g. the background scheduler has stopped), any
    web request, such as Uptime Robot's check on any URL, starts a catch-up poll in the
    background. Checked at most once per poll interval, and never breaks the request."""
    if time.monotonic() - last_kick[0] < config.POLL_MINUTES * 60 or poll_lock.locked():
        return
    last_kick[0] = time.monotonic()
    try:
        age = tracker_health()['age_minutes']
        if age is None or age > config.POLL_MINUTES * 2:
            logger.info('Data is stale (%s min): starting a catch-up poll', age)
            threading.Thread(target=catch_up, daemon=True).start()
    except Exception as e:
        logger.warning('Catch-up check failed: %s', e)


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

def is_swell_reading(r):
    """A buoy reading that looks like real swell: long period, from inside the swell window."""
    return ((r.get('peak_period') or 0) >= config.SWELL_MIN_PERIOD
            and rules.in_range(r.get('wave_direction'), *config.SWELL_WINDOW))


def forecast_now(t):
    """The forecast hour closest to t (within 90 min), or None."""
    rows = [r for r in current_forecast()
            if abs((r['valid_time'] - t).total_seconds()) <= 90 * 60]
    return min(rows, key=lambda r: abs((r['valid_time'] - t).total_seconds()), default=None)


def _fmt(v, unit, n):
    return f'{v:.{n}f} {unit}' if v is not None else f'? {unit}'


def pick_swell(rows_by_buoy, fc_swell, t):
    """Decide what swell the spot calls should use.

    The buoy gives three numbers that don't describe one wave train: height is everything
    on the water, peak period is the strongest band (often a small swell under the chop),
    and direction is an average that a strong wind drags towards the chop. So:
      - long period AND direction inside the swell window   -> trust the buoy ('buoy')
      - long period, direction outside, forecast shows real swell
            -> chop on top of real swell: buoy period, forecast height + direction ('chop-skewed')
      - otherwise the buoy is reading wind chop             -> use the forecast swell ('forecast')
    """
    real = rules.is_real_swell(fc_swell)
    best = None
    for bid, rows in rows_by_buoy.items():
        latest = rows[-1]
        if parse_ts(latest['observed_at']) < t - timedelta(hours=3):
            continue  # buoy has gone quiet
        cutoff = parse_ts(latest['observed_at']) - timedelta(minutes=90)
        recent = [r for r in rows if parse_ts(r['observed_at']) >= cutoff]
        clean = [r for r in recent if is_swell_reading(r)]
        long_p = [r for r in recent if (r.get('peak_period') or 0) >= config.SWELL_MIN_PERIOD]
        if clean:
            r = clean[-1]
            cand = {'kind': 'buoy', 'height': r['wave_height'], 'period': r['peak_period'],
                    'direction': r['wave_direction']}
        elif long_p and real:
            r = long_p[-1]
            cand = {'kind': 'chop-skewed', 'height': fc_swell['height'], 'period': r['peak_period'],
                    'direction': fc_swell['direction'], 'buoy_direction': r['wave_direction']}
        else:
            continue
        cand['buoy_id'] = bid
        rank = (cand['kind'] == 'buoy', cand['period'] or 0, bid == config.PRIMARY_BUOY)
        if not best or rank > best[0]:
            best = (rank, cand)
    if best:
        return best[1]
    if fc_swell:
        fresh = [rows[-1] for rows in rows_by_buoy.values()
                 if parse_ts(rows[-1]['observed_at']) >= t - timedelta(hours=3)]
        chop_dirs = sorted({rules.compass(r.get('wave_direction')) for r in fresh})
        return {'kind': 'forecast', 'buoy_id': None, **fc_swell, 'buoys_fresh': bool(fresh),
                'buoy_direction_text': '/'.join(chop_dirs)}
    return None


def describe_swell(sw):
    if not sw:
        return None
    if sw['kind'] == 'forecast':
        chop = f" ({sw['buoy_direction_text']})" if sw.get('buoy_direction_text') else ''
        why = (f"The buoy is reading wind chop{chop}, not swell." if sw.get('buoys_fresh', True)
               else "No recent buoy reading.")
        if not sw['period']:
            return f"No swell from the NE to S window in the forecast. {why}"
        return (f"Forecast swell: {_fmt(sw['height'], 'm', 1)}, {_fmt(sw['period'], 's', 0)} "
                f"from {rules.compass(sw['direction'])}. {why}")
    label = config.BUOYS.get(sw['buoy_id'], {'label': sw['buoy_id']})['label']
    if sw['kind'] == 'chop-skewed':
        return (f"{label} period {_fmt(sw['period'], 's', 1)}, with height and direction from the "
                f"forecast ({_fmt(sw['height'], 'm', 1)} from {rules.compass(sw['direction'])}): wind chop "
                f"is pulling the buoy's direction to {rules.compass(sw.get('buoy_direction'))}.")
    return (f"{label} ({sw['buoy_id']}): {_fmt(sw['period'], 's', 1)} from "
            f"{rules.compass(sw['direction'])}, {_fmt(sw['height'], 'm', 2)}")


def live_conditions():
    t = now_nz()
    station = store.station_since(t - timedelta(minutes=30))
    buoys = store.buoys_since(t - timedelta(hours=6))
    recent = [r for r in station if parse_ts(r['observed_at']) >= t - timedelta(minutes=20)]
    by_buoy, rows_by_buoy = {}, {}
    for r in buoys:
        by_buoy[r['buoy_id']] = r
        rows_by_buoy.setdefault(r['buoy_id'], []).append(r)

    fc = forecast_now(t)
    swell = pick_swell(rows_by_buoy, rules.forecast_swell(fc) if fc else None, t)
    return {
        'time': t,
        'station': station[-1] if station else None,
        'buoys': by_buoy,
        'source': describe_swell(swell),
        'source_kind': swell and swell['kind'],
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
    live = live_conditions()
    note = {'forecast': ' (from the forecast: buoys are reading wind chop)',
            'chop-skewed': ' (buoy period, forecast direction: wind chop on the buoy)'
            }.get(live['source_kind'], '')
    for spot in spots_now(live):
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
                detail = ', '.join(c['detail'] for c in spot['checks']) + note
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
    # Show the buoys reporting now; if none are, show the main one as "no reading".
    for bid in (list(live['buoys']) or [config.PRIMARY_BUOY]):
        r = live['buoys'].get(bid)
        meta = config.BUOYS.get(bid, {'label': 'Buoy', 'colour': '#90cdf4'})
        buoys[bid] = {**meta, 'id': bid, 'primary': bid == config.PRIMARY_BUOY,
                      'latest': r and {**r, 'compass': rules.compass(r.get('wave_direction')),
                                       'swell': is_swell_reading(r)}}
    st = live['station']
    return jsonify({
        'now': t.isoformat(),
        'station': st and {**st, 'clarke_compass': rules.compass(st.get('clarke_direction'))},
        'buoys': buoys,
        'tide': tides.state_at(t),
        'tide_events': tides.events_between(t - timedelta(hours=1), t + timedelta(hours=26)),
        'spots': spots_now(live),
        'swell_source': live['source'],
        'swell_source_kind': live['source_kind'],
        'config': {
            'swell_min_period': config.SWELL_MIN_PERIOD, 'swell_window': config.SWELL_WINDOW,
            'offshore_wind': config.OFFSHORE_WIND, 'light_wind': config.LIGHT_WIND_KN,
            'swell_dir': config.SPOTS[0]['swell_dir'], 'min_period': config.SPOTS[0]['min_period'],
            'history_hours': config.HISTORY_HOURS, 'forecast_hours': config.FORECAST_HOURS,
            'poll_minutes': config.POLL_MINUTES, 'primary_buoy': config.PRIMARY_BUOY,
            'forecast_period_factor': config.FORECAST_PERIOD_FACTOR,
        },
        'status': {**status, **tracker_health()},
    })


@app.route('/api/history')
def history():
    t = now_nz()
    since = t - timedelta(hours=config.HISTORY_HOURS)
    station = store.station_since(since)
    for r in station:
        r['_t'] = parse_ts(r['observed_at'])
    wind = rolling(station, 20, ['clarke_speed', 'tide_height', 'clarke_gust'],
                   dir_fields=['clarke_direction'])

    buoy_series = {}
    for r in store.buoys_since(since):
        r['_t'] = parse_ts(r['observed_at'])
        buoy_series.setdefault(r['buoy_id'], []).append(r)
    # Height changes smoothly, so smooth it. Period and direction flip between swell and
    # wind chop, so averaging them would invent values: send the raw readings instead.
    buoys = {bid: with_gaps(rolling(rows, 60, ['wave_height']), 120)
             for bid, rows in buoy_series.items()}
    buoy_raw = {bid: [{'t': r['_t'].isoformat(), 'peak_period': r['peak_period'],
                       'wave_direction': r['wave_direction'], 'wave_height': r['wave_height'],
                       'swell': is_swell_reading(r)}
                      for r in rows] for bid, rows in buoy_series.items()}

    fc = [{**r, 'valid_time': parse_ts(r['valid_time']).isoformat()}
          for r in store.forecast_between(since, t + timedelta(hours=config.FORECAST_HOURS))]
    if not fc and forecast_cache:
        fc = [{**r, 'valid_time': r['valid_time'].isoformat()} for r in forecast_cache]
    for r in fc:  # the swell the rules see: in-window trains only, period as estimated peak
        sw = rules.forecast_swell(r)
        r.update({'fc_swell_height': sw['height'], 'fc_swell_period': sw['period'],
                  'fc_swell_direction': sw['direction']})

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


def tracker_health():
    """Health from the saved data (how old the newest port reading is), not this process's
    counters: on Render the polling can run in a different process from the web requests."""
    rows = store.station_since(now_nz() - timedelta(hours=3))
    last = rows[-1]['observed_at'] if rows else None
    age = round((now_nz() - parse_ts(last)).total_seconds() / 60, 1) if last else None
    health = ('healthy' if age is not None and age <= config.POLL_MINUTES * 3
              else 'degraded' if age is not None and age <= config.FEED_ALERT_MINUTES else 'unhealthy')
    return {'health': health, 'last_reading': last, 'age_minutes': age, 'storage': store.name}


def status_body():
    health = tracker_health()
    sched = globals().get('scheduler')
    job = sched.get_job('poll') if sched and sched.running else None
    return {**status, **health, 'scheduler': bool(sched and sched.running),
            'next_poll': job.next_run_time.isoformat() if job and job.next_run_time else None}


@app.route('/api/status')
def api_status():
    """Always 200 while the app is up (safe for Render's own health check)."""
    return jsonify(status_body())


@app.route('/api/health')
def api_health():
    """For Uptime Robot: 503 when no port data has arrived for an hour, so it emails you."""
    body = status_body()
    return jsonify(body), (503 if body['health'] == 'unhealthy' else 200)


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
