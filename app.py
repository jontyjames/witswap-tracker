"""Hawke's Bay surf tracker: port buoy, wind stations, tide and forecast, with spot alerts."""
import atexit
import json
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
import winds
import words
from storage import make_store

logging.basicConfig(level=logging.INFO, format='%(asctime)s [%(levelname)s] %(message)s',
                    datefmt='%Y-%m-%d %H:%M:%S')
logger = logging.getLogger(__name__)

app = Flask(__name__)
NZ_TZ = ZoneInfo('Pacific/Auckland')
store = make_store()
with open(os.path.join(app.root_path, 'data', 'coast.json')) as f:
    COAST = json.load(f)   # [lon, lat] points, simplified from OpenStreetMap

status = {'last_success': None, 'last_attempt': None, 'consecutive_errors': 0,
          'total_fetches': 0, 'total_errors': 0, 'last_forecast': None,
          'pid': os.getpid(), 'started': datetime.now(ZoneInfo('Pacific/Auckland')).isoformat()}
poll_lock = threading.Lock()   # one poll at a time in this process
last_kick = [float('-inf')]   # when a web request last checked for stale data
# Hourly forecast rows per point, with aware datetimes. Each process keeps its own copy and
# refreshes it when it's over an hour old, because on Render the page and the background jobs
# can run in different processes.
forecasts = {'rows': {}, 'tried': float('-inf')}
forecast_lock = threading.Lock()


def now_nz():
    return datetime.now(NZ_TZ)


def iso_utc(dt):
    return dt.astimezone(timezone.utc).isoformat()


def parse_ts(s):
    return datetime.fromisoformat(s.replace('Z', '+00:00')).astimezone(NZ_TZ)


# ── Averages ─────────────────────────────────────────────────────────────────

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
                    f"{words.hour(parse_ts(h['last_reading'])) if h['last_reading'] else 'over 3 hours ago'}. "
                    f"Spot alerts are paused until it's back.", priority='default', tags='warning')
        store.set_spot_state('_feed', 'down', iso_utc(now_nz()), iso_utc(now_nz()))
    elif was_down and not down:
        alerts.send('Surf tracker: data is back', 'Readings are coming in again.', tags='white_check_mark')
        store.set_spot_state('_feed', 'ok', iso_utc(now_nz()), None)
    elif not prev:
        store.set_spot_state('_feed', 'ok', iso_utc(now_nz()), None)


def reset_after_fork():
    """On Render the server loads this file, starts the jobs below, then splits off the process
    that answers the page. If a job is running at that moment, the new process gets a copy of its
    lock that nothing will ever release, so it starts with fresh locks and fetches for itself."""
    global poll_lock, forecast_lock
    poll_lock, forecast_lock = threading.Lock(), threading.Lock()
    forecasts.update(rows={}, tried=float('-inf'))
    status['last_forecast'] = None


if hasattr(os, 'register_at_fork'):   # not on Windows
    os.register_at_fork(after_in_child=reset_after_fork)


def catch_up():
    poll()
    current_forecast()  # refreshes itself if it's old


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
    if not forecast_lock.acquire(blocking=False):
        return  # already refreshing in this process
    try:
        forecasts['tried'] = time.monotonic()
        rows = forecast.fetch()
        forecasts['rows'] = rows
        status['last_forecast'] = now_nz().isoformat()
        issued = now_nz().date().isoformat()
        store.save_forecast([{**r, 'valid_time': iso_utc(r['valid_time']), 'issued_on': issued}
                             for r in rows['bay']])
    except Exception as e:
        logger.warning('Forecast refresh failed: %s', e)
    finally:
        forecast_lock.release()


# ── Live conditions + spots ──────────────────────────────────────────────────

def is_swell_reading(r):
    """A buoy reading that looks like real swell: long period, from inside the swell window."""
    return ((r.get('peak_period') or 0) >= config.SWELL_MIN_PERIOD
            and rules.in_range(r.get('wave_direction'), *config.SWELL_WINDOW))


def forecast_now(t, point='bay'):
    """The forecast hour closest to t (within 90 min), or None."""
    rows = [r for r in current_forecast(point)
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
    """Which source the spot calls are using, in plain English."""
    if not sw:
        return None
    line = words.swell_line(sw['height'], sw['period'], sw['direction'])
    if sw['kind'] == 'buoy':
        return f'{line}, measured by the port buoy.'
    if sw['kind'] == 'chop-skewed':
        return (f"{line}. The buoy gives the timing; size and direction come from the forecast, "
                f"because wind chop is throwing the buoy's direction off.")
    if sw.get('sheltered'):
        return f"{line}, from the forecast. The port buoy is tucked behind the Cape and can't see all of it."
    why = ('The buoy is only picking up wind chop right now.' if sw.get('buoys_fresh', True)
           else 'No recent buoy reading.')
    return f'{line}, from the forecast. {why}'


def live_conditions():
    """What the port's instruments say now."""
    t = now_nz()
    station = store.station_since(t - timedelta(minutes=30))
    recent = [r for r in station if parse_ts(r['observed_at']) >= t - timedelta(minutes=20)]
    rows_by_buoy = {}
    for r in store.buoys_since(t - timedelta(hours=6)):
        rows_by_buoy.setdefault(r['buoy_id'], []).append(r)
    return {
        'time': t,
        'station': station[-1] if station else None,
        'buoys': rows_by_buoy,
        'wind': {'wind_speed': mean(r.get('clarke_speed') for r in recent),
                 'wind_direction': circ_mean(r.get('clarke_direction') for r in recent)},
    }


def spot_swell(spot, live):
    """The swell to judge a spot by right now: the buoy where it can be trusted, else the forecast."""
    fc = forecast_now(live['time'], spot['point'])
    fc_swell = rules.forecast_swell(fc, spot) if fc else None
    sw = pick_swell(live['buoys'], fc_swell, live['time'])
    # The port buoy sits inside the bay, sheltered from the south by the Cape. On the open
    # coast, believe the forecast when it shows more swell than the buoy can see.
    if (spot['point'] != 'bay' and sw and sw['kind'] == 'buoy' and rules.is_real_swell(fc_swell)
            and fc_swell['height'] > (sw['height'] or 0)):
        sw = {'kind': 'forecast', 'buoy_id': None, 'sheltered': True, **fc_swell}
    return sw


def current_forecast(point='bay'):
    """Hourly forecast rows for a point. Refreshes itself when over an hour old: waits for the
    first one, later ones load in the background. Falls back to the saved forecast."""
    age = time.monotonic() - forecasts['tried']
    if age > (3900 if forecasts['rows'] else 300):
        if forecasts['rows']:
            threading.Thread(target=refresh_forecast, daemon=True).start()
        else:
            refresh_forecast()
    if not forecasts['rows']:
        t = now_nz()
        try:
            rows = store.forecast_between(t - timedelta(hours=2), t + timedelta(hours=config.FORECAST_HOURS))
            return [{**r, 'valid_time': parse_ts(r['valid_time'])} for r in rows]
        except Exception as e:
            logger.warning('Stored forecast unavailable: %s', e)
    return forecasts['rows'].get(point, [])


def spot_now(spot, live):
    """The live call for one spot: {'t', 'status', 'cond', 'checks', 'source'}"""
    sw = spot_swell(spot, live) or {}
    cond = {k: sw.get(k) for k in ('height', 'period', 'direction')} | live['wind']
    return {'t': live['time'].replace(minute=0, second=0, microsecond=0), 'cond': cond,
            **rules.evaluate(spot, cond, live['time']), 'source': describe_swell(sw)}


def spot_hours(spot, live):
    """Every daylight hour from now to the end of the forecast, graded. This hour uses live readings."""
    now = spot_now(spot, live)
    out = [now] if rules.is_daylight(now['t']) else []
    for r in current_forecast(spot['point']):
        t = r['valid_time']
        if t > now['t'] and rules.is_daylight(t):
            cond = rules.forecast_conditions(r, spot)
            out.append({'t': t, 'cond': cond, **rules.evaluate(spot, cond, t)})
    return out


def spot_day(hours):
    """One spot, one day, boiled down to a call: status, when, and why (or why not)."""
    if not hours:
        return None
    w = rules.best_window(hours)
    if w:
        return {'status': w['status'], 'label': words.STATUS[w['status']], 'when': words.hours(w['start'], w['end']),
                'start': w['start'].isoformat(), 'reason': words.reason(w['checks']),
                'summary': words.conditions_line(w['cond'])}
    near = max(hours, key=lambda h: (sum(c['ok'] for c in h['checks']), h['cond']['height'] or 0))
    return {'status': 'no', 'label': words.STATUS['no'], 'when': None, 'start': near['t'].isoformat(),
            'reason': words.reason(near['checks']), 'summary': words.conditions_line(near['cond'])}


# ── Phone alerts ─────────────────────────────────────────────────────────────

def check_alerts():
    live = live_conditions()
    t = live['time']
    for spot in config.SPOTS:
        now = spot_now(spot, live)
        prev = store.get_spot_state(spot['id'])
        prev_status = prev['status'] if prev else None
        since = prev['since'] if prev and prev_status == now['status'] else iso_utc(t)
        last_alert = prev.get('last_alert_at') if prev else None
        if now['status'] == 'cooking':
            settled = (t - parse_ts(since)) >= timedelta(minutes=config.POLL_MINUTES * 1.5)
            cooled = not last_alert or (t - parse_ts(last_alert)) >= timedelta(
                hours=config.ALERT_COOLDOWN_HOURS)
            if settled and cooled and rules.is_daylight(t):
                if alerts.send(f"Potential at {spot['name']}", f"{words.conditions_line(now['cond'])}. {spot['watch']}",
                               priority='high', tags='ocean,surfer'):
                    last_alert = iso_utc(t)
        store.set_spot_state(spot['id'], now['status'], since, last_alert)


def morning_digest():
    live = live_conditions()
    lines = []
    for spot in config.SPOTS:
        day = spot_day([h for h in spot_hours(spot, live) if h['t'].date() == live['time'].date()])
        if day and day['status'] == 'cooking':
            lines.append(f"{spot['name']}, {day['when']}: {day['summary']}")
    if lines:
        alerts.send('Surf potential today', '\n'.join(lines), tags='sunrise,ocean')


# ── Routes ───────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    return render_template('index.html', coast=COAST)


def headline(spots):
    """The one-line answer at the top of the page: the next potential, else the next maybe."""
    calls = [(d['call'], d, s) for s in spots for d in s['days'] if d['call']]
    for status in ('cooking', 'maybe'):
        found = [c for c in calls if c[0]['status'] == status]
        if found:
            call, day, spot = min(found, key=lambda c: c[0]['start'])
            when = {'Today': 'today', 'Tomorrow': 'tomorrow'}.get(day['label'], day['label'])
            off = f"One thing is off: {call['reason'].lower()}. " if status == 'maybe' else ''
            return {'text': f"{words.STATUS[status]} at {spot['name']}, {when} {call['when']}", 'status': status,
                    'detail': f"{off}{call['summary']}.", 'spot': spot['id'], 'date': day['date']}
    return {'text': 'Nothing lining up for the next few days', 'status': 'no', 'spot': spots[0]['id'],
            'detail': 'You can still see what each day is missing below.', 'date': None}


def measured_hours(live):
    """Yesterday and today as the port's instruments saw them, averaged by the hour."""
    since = datetime.combine(live['time'].date() - timedelta(days=1), datetime.min.time(), NZ_TZ)
    wind, waves = {}, {}
    for r in store.station_since(since):
        wind.setdefault(parse_ts(r['observed_at']).replace(minute=0, second=0, microsecond=0), []).append(r)
    for r in store.buoys_since(since):
        if r['buoy_id'] == config.PRIMARY_BUOY:
            waves.setdefault(parse_ts(r['observed_at']).replace(minute=0, second=0, microsecond=0), []).append(r)
    out = {}
    for t, rows in wind.items():
        out.setdefault(t, {}).update(wind_speed=mean(r['clarke_speed'] for r in rows),
                                     wind_direction=circ_mean(r['clarke_direction'] for r in rows))
    for t, rows in waves.items():
        real = [r for r in rows if is_swell_reading(r)]
        out.setdefault(t, {}).update(height=mean(r['wave_height'] for r in rows),
                                     period=real[-1]['peak_period'] if real else None,
                                     direction=real[-1]['wave_direction'] if real else None)
    return out


def spot_timeline(spot, date, now, measured, forecast_by_hour, graded):
    """24 hours for one spot. Up to now the wind is what the port measured, and so is the swell
    for spots inside the bay. The port buoy can't see the open coast's south swell, so that
    spot's swell is always the forecast model's. Past daylight hours are rated the same way."""
    this_hour = now.replace(minute=0, second=0, microsecond=0)
    out = []
    for h in range(24):
        t = datetime(date.year, date.month, date.day, h, tzinfo=NZ_TZ)
        fc, seen = forecast_by_hour.get(t), measured.get(t, {})
        model = rules.forecast_conditions(fc, spot) if fc else {}
        cond = dict(model) if t >= this_hour else {}
        if spot['point'] != 'bay':
            cond |= {k: model.get(k) for k in ('height', 'period', 'direction')}
        elif seen.get('height') is not None:
            cond |= {k: seen[k] for k in ('height', 'period', 'direction')}
        if seen.get('wind_speed') is not None:
            cond |= {k: seen[k] for k in ('wind_speed', 'wind_direction')}
        rating = graded.get(t, {'status': None, 'reason': ''})
        if (t < this_hour and rules.is_daylight(t) and cond.get('height') is not None
                and cond.get('wind_speed') is not None):
            r = rules.evaluate(spot, cond, t)
            rating = {'status': r['status'], 'reason': words.reason(r['checks'])}
        speed, deg, height = cond.get('wind_speed'), cond.get('wind_direction'), cond.get('height')
        out.append({'hour': h, 'past': t < this_hour, **rating,
                    'wind': speed, 'wind_dir': deg, 'wind_words': words.wind(speed, deg),
                    'height': height, 'period': cond.get('period'),
                    'swell_words': (words.swell_line(height, cond.get('period'), cond.get('direction'))
                                    if height is not None else 'No wave reading')})
    return out


@app.route('/api/page')
def page_data():
    live = live_conditions()
    now = live['time']
    today = now.date()
    dates = [today + timedelta(days=n) for n in range(-1, 4)]
    measured = measured_hours(live)
    spots = []
    for spot in config.SPOTS:
        hours, call = spot_hours(spot, live), spot_now(spot, live)
        by_hour = {r['valid_time']: r for r in current_forecast(spot['point'])}
        graded = {h['t']: {'status': h['status'], 'reason': words.reason(h['checks'])} for h in hours}
        spots.append({
            'id': spot['id'], 'name': spot['name'], 'watch': spot['watch'],
            'place': config.FORECAST_POINTS[spot['point']]['label'], 'buoy_sees_it': spot['point'] == 'bay',
            'now': {'status': call['status'], 'label': words.STATUS[call['status']], 'source': call['source'],
                    'checks': [{k: c[k] for k in ('name', 'ok', 'need', 'detail')} for c in call['checks']]},
            'days': [{'date': d.isoformat(), 'label': words.day(d, today),
                      'call': spot_day([h for h in hours if h['t'].date() == d]),
                      'hours': spot_timeline(spot, d, now, measured, by_hour, graded)} for d in dates],
        })
    st = live['station'] or {}
    buoy = (live['buoys'].get(config.PRIMARY_BUOY) or [None])[-1]
    tide = tides.state_at(now)
    midnight = datetime.combine(dates[0], datetime.min.time(), NZ_TZ)
    return jsonify({
        'now': now.isoformat(), 'headline': headline(spots), 'spots': spots,
        'wind': st and {'speed': st['clarke_speed'], 'gust': st['clarke_gust'], 'direction': st['clarke_direction'],
                        'from': rules.direction_word(st['clarke_direction']), 'observed_at': st['observed_at'],
                        **words.wind(st['clarke_speed'], st['clarke_direction'])},
        'waves': buoy and {'height': buoy['wave_height'], 'period': buoy['peak_period'],
                           'direction': buoy['wave_direction'], 'from': rules.direction_word(buoy['wave_direction']),
                           'size': words.size(buoy['wave_height']), 'observed_at': buoy['observed_at'],
                           'push': words.push(buoy['peak_period']), 'swell': is_swell_reading(buoy)},
        'tide': tide,
        'tide_events': tides.events_between(midnight, midnight + timedelta(days=5)),
        'tide_curve': tides.curve(midnight, midnight + timedelta(days=5), 30),
        'daylight': config.DAYLIGHT, 'light_wind': config.LIGHT_WIND_KN,
        'health': tracker_health(),
    })


@app.route('/api/winds')
def wind_map():
    """Live wind around the bay. Separate from the page data so a slow station never holds it up."""
    live = live_conditions()
    st, found = live['station'], winds.latest()
    if st and st['clarke_speed'] is not None:
        found['port'] = {'speed': st['clarke_speed'], 'direction': st['clarke_direction'],
                         'observed_at': parse_ts(st['observed_at'])}
    out = []
    for key, meta in config.WIND_STATIONS.items():
        r = found.get(key)
        if r and live['time'] - r['observed_at'] < timedelta(hours=6):
            out.append({'id': key, 'name': meta['name'], 'at': meta['at'], 'speed': round(r['speed'], 1),
                        'direction': r['direction'], 'from': rules.direction_word(r['direction']),
                        'observed_at': r['observed_at'].isoformat(),
                        **words.wind(r['speed'], r['direction'])})
    return jsonify({'now': live['time'].isoformat(), 'stations': out})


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
