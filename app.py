"""Hawke's Bay surf tracker: port buoy, wind stations, tide and forecast, with spot alerts."""
import atexit
import json
import logging
import os
import threading
import time
from datetime import datetime, timedelta, timezone
from statistics import median
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from flask import Flask, jsonify, render_template

import alerts
import config
import forecast
import rules
import scraper
import story
import sun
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
          'total_fetches': 0, 'total_errors': 0, 'last_forecast': None, 'forecast_error': None,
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


# ── Readings ─────────────────────────────────────────────────────────────────

def mean(values):
    vals = [v for v in values if v is not None]
    return round(sum(vals) / len(vals), 2) if vals else None


def port_readings(since):
    """(wind, waves) saved from the port's instruments since a time, each row with its time as 't'."""
    wind = [{'t': parse_ts(r['observed_at']), 'wind_speed': r['clarke_speed'], 'wind_direction': r['clarke_direction']}
            for r in store.station_since(since) if r['clarke_speed'] is not None]
    waves = [{**r, 't': parse_ts(r['observed_at'])} for r in store.buoys_since(since) if r['buoy_id'] == config.PRIMARY_BUOY]
    return wind, waves


def in_slots(rows, minutes=60):
    """{when each slot starts: its rows}, for slots of an hour or an even part of one."""
    out = {}
    for r in rows:
        out.setdefault(r['t'].replace(minute=r['t'].minute // minutes * minutes, second=0, microsecond=0), []).append(r)
    return out


def measured_hours(wind, waves):
    """What the port's instruments saw, hour by hour."""
    out = {t: rules.wind_mean(rows) for t, rows in in_slots(wind).items()}
    for t, rows in in_slots(waves).items():
        swell = [r['peak_period'] for r in rows if is_swell_reading(r)]
        out.setdefault(t, {}).update(height=mean(r['wave_height'] for r in rows), period=median(swell) if swell else None)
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


def can_buzz(t):
    return rules.is_daylight(t) and t.hour >= config.QUIET_BEFORE


def time_to_surf(t):
    """A fair hour to buzz, with enough light left to get there."""
    return can_buzz(t) and rules.is_daylight(t + timedelta(minutes=config.ALERT_LIGHT_MIN))


def check_feed():
    """Phone alert when no new data has arrived for FEED_ALERT_MINUTES, and again when it's back."""
    h = tracker_health()
    down = h['age_minutes'] is None or h['age_minutes'] > config.FEED_ALERT_MINUTES
    prev = store.get_spot_state('_feed')
    was_down = bool(prev and prev['status'] == 'down')
    daylight = can_buzz(now_nz())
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


def refresh_forecast(wait=False):
    """Fetch the forecast. If another request is already doing that, leave it to it, or wait for it.
    When the forecast site can't be reached, use the newest saved one."""
    asked = time.monotonic()
    if not forecast_lock.acquire(timeout=45 if wait else 0):
        return
    try:
        if forecasts['tried'] > asked:
            return  # the one we waited for has just done it
        try:
            forecasts['rows'] = forecast.fetch()
            status.update(last_forecast=now_nz().isoformat(), forecast_error=None)
        except Exception as e:
            logger.warning('Forecast refresh failed: %s', e)
            code = getattr(getattr(e, 'response', None), 'status_code', None)
            status['forecast_error'] = f'{type(e).__name__} {code or ""}'.strip()
            forecasts['rows'] = saved_forecast()
        else:
            issued = now_nz().date().isoformat()
            for point, rows in forecasts['rows'].items():
                store.save_forecast([{**r, 'valid_time': iso_utc(r['valid_time']), 'issued_on': issued}
                                     for r in rows], point)
    except Exception as e:
        logger.warning('Saved forecast unavailable: %s', e)
    finally:
        forecasts['tried'] = time.monotonic()
        forecast_lock.release()


def saved_forecast():
    """The newest saved forecast for each point. It can be newer than this process's own copy, because
    the background jobs may have reached the forecast site when the page couldn't."""
    t, out = now_nz(), {}
    for point in config.FORECAST_POINTS:
        rows = store.forecast_between(t - timedelta(hours=config.PAGE_HOURS_BACK + 2),
                                      t + timedelta(hours=config.FORECAST_HOURS), point)
        out[point] = ([{**r, 'valid_time': parse_ts(r['valid_time'])} for r in rows]
                      or forecasts['rows'].get(point, []))
    return out if any(out.values()) else {}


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


def pick_swell(rows_by_buoy, fc_swell, t, spot=None):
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
            cand = {'kind': 'buoy', 'height': r['wave_height'], 'period': r['peak_period'], 'direction': r['wave_direction'],
                    'surf': rules.surf_height([((r['wave_height'] or 0) * rules.exposure(spot, r['wave_direction']), r['peak_period'])])}
        elif long_p and real:
            r = long_p[-1]
            cand = {'kind': 'chop-skewed', 'height': fc_swell['height'], 'period': r['peak_period'],
                    'direction': fc_swell['direction'], 'surf': fc_swell['surf']}
        else:
            continue
        cand['buoy_id'] = bid
        rank = (cand['kind'] == 'buoy', cand['period'] or 0, bid == config.PRIMARY_BUOY)
        if not best or rank > best[0]:
            best = (rank, cand)
    if best:
        return best[1]
    if fc_swell:
        fresh = any(parse_ts(rows[-1]['observed_at']) >= t - timedelta(hours=3) for rows in rows_by_buoy.values())
        return {'kind': 'forecast', 'buoy_id': None, **fc_swell, 'buoys_fresh': fresh}
    return None


def describe_swell(sw, spot=None):
    """Which source the spot calls are using, in plain English."""
    if not sw:
        return None
    line = words.swell_line(sw, spot)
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
    recent = [{'wind_speed': r['clarke_speed'], 'wind_direction': r['clarke_direction']} for r in station
              if parse_ts(r['observed_at']) >= t - timedelta(minutes=20)]
    rows_by_buoy = {}
    for r in store.buoys_since(t - timedelta(hours=6)):
        rows_by_buoy.setdefault(r['buoy_id'], []).append(r)
    return {
        'time': t,
        'station': station[-1] if station else None,
        'buoys': rows_by_buoy,
        'wind': rules.wind_mean(recent),
    }


def port_wind(live):
    """The port's wind now, {'speed', 'direction', 'observed_at'} or None: the last 20 minutes averaged,
    the same as the beaches are judged on, or the newest reading if it's a little older than that."""
    st, speed, deg = live['station'], live['wind']['wind_speed'], live['wind']['wind_direction']
    if st and speed is None:
        speed, deg = st['clarke_speed'], st['clarke_direction']
    return None if speed is None else {'speed': speed, 'direction': deg, 'observed_at': st['observed_at']}


def spot_swell(spot, live):
    """The swell to judge a spot by right now: the buoy where it can be trusted, else the forecast."""
    fc = forecast_now(live['time'], spot['point'])
    fc_swell = rules.forecast_swell(fc, spot) if fc else None
    sw = pick_swell(live['buoys'], fc_swell, live['time'], spot)
    # The port buoy sits inside the bay, sheltered from the south by the Cape. On the open
    # coast, believe the forecast when it shows more swell than the buoy can see.
    if (spot['point'] != 'bay' and sw and sw['kind'] == 'buoy' and rules.is_real_swell(fc_swell)
            and fc_swell['surf'] > sw['surf']):
        sw = {'kind': 'forecast', 'buoy_id': None, 'sheltered': True, **fc_swell}
    return sw


def current_forecast(point='bay'):
    """Hourly forecast rows for a point. Refreshes itself when over an hour old, or 5 minutes after a
    failed try: in the background if it's only just old, but the page waits for the first one of the
    day rather than showing last night's. Empty if there has never been one for this point."""
    age = time.monotonic() - forecasts['tried']
    if forecasts['rows'] and age < 7200:
        if age > (300 if status['forecast_error'] else 3900):
            threading.Thread(target=refresh_forecast, daemon=True).start()
    elif age > 60:
        refresh_forecast(wait=True)
    return forecasts['rows'].get(point, [])


def spot_now(spot, live):
    """The live call for one spot: {'t', 'status', 'cond', 'checks', 'source'}"""
    sw = spot_swell(spot, live) or {}
    cond = {k: sw.get(k) for k in ('height', 'period', 'direction', 'surf')} | live['wind']
    return {'t': live['time'].replace(minute=0, second=0, microsecond=0), 'cond': cond,
            **rules.evaluate(spot, cond, live['time']), 'source': describe_swell(sw, spot)}


def spot_hours(spot, live):
    """Every daylight hour from now to the end of the forecast, graded. This hour uses live readings."""
    now = spot_now(spot, live)
    lit = rules.is_daylight(live['time']) or (live['time'] < now['t'] + timedelta(minutes=30) and rules.is_light_hour(now['t']))
    out = [now] if lit else []
    for r in current_forecast(spot['point']):
        t = r['valid_time']
        if t > now['t'] and rules.is_light_hour(t):
            cond = rules.forecast_conditions(r, spot)
            out.append({'t': t, 'cond': cond, **rules.evaluate(spot, cond, t)})
    return out


def spot_day(hours, spot=None):
    """One spot, one day, boiled down to a call: status, when, and why (or why not)."""
    if not hours:
        return None
    w = rules.best_window(hours)
    if w:
        return {'status': w['status'], 'label': words.STATUS[w['status']], 'when': words.hours(w['start'], w['end']),
                'start': w['start'], 'end': w['end'], 'reason': words.reason(w['checks']),
                'summary': words.conditions_line(w['cond'], spot)}
    near = max(hours, key=lambda h: (sum(c['ok'] for c in h['checks']), h['cond']['height'] or 0))
    return {'status': 'no', 'label': words.STATUS['no'], 'when': None,
            'reason': words.reason(near['checks']), 'summary': words.conditions_line(near['cond'], spot)}


# ── Phone alerts ─────────────────────────────────────────────────────────────

def check_wind(live, calls):
    """One alert when the wind drops off or goes offshore, if a beach has the swell for it and there's
    time to surf it. calls: see check_alerts. Returns the ids of the beaches it named."""
    t = live['time']
    shift = story.change(measured_hours(*port_readings(t - timedelta(hours=6))), {}, t, live['wind'])
    status = 'cleaner' if shift and shift['cleaner'] else 'steady'
    prev = store.get_spot_state('_wind') or {}
    since = prev['since'] if prev.get('status') == status else iso_utc(t)
    last_alert = prev.get('last_alert_at')

    def already_told(c):
        """This beach's own alert has just gone out, or went out for this same spell."""
        return c['now']['status'] == 'cooking' and c['last_alert'] and (
            parse_ts(c['last_alert']) >= parse_ts(c['since']) or t - parse_ts(c['last_alert']) < timedelta(hours=2))

    # Only beaches that care about the wind, and only when they're at least a maybe.
    worth = [c for c in calls if c['spot']['wind'] and c['now']['status'] != 'no' and not already_told(c)]
    settled = t - parse_ts(since) >= timedelta(minutes=config.POLL_MINUTES * 1.5)
    cooled = not last_alert or (parse_ts(last_alert) < parse_ts(since) and t - parse_ts(last_alert)
                                >= timedelta(hours=config.WIND_ALERT_COOLDOWN_HOURS))
    named = set()
    if status == 'cleaner' and worth and settled and cooled and time_to_surf(t):
        lines = [f"{shift['detail']} That's at the port."] + [words.beach_line(c['spot'], c['now']) for c in worth]
        if alerts.send(shift['title'], '\n'.join(lines), priority='high', tags='dash,ocean'):
            last_alert = iso_utc(t)
            named = {c['spot']['id'] for c in worth}
    store.set_spot_state('_wind', status, since, last_alert)
    return named


def check_alerts():
    live = live_conditions()
    t = live['time']
    calls = []
    for spot in config.SPOTS:
        if not current_forecast(spot['point']):
            continue   # can't judge this beach until the forecast is back, so leave its last call alone
        now, prev = spot_now(spot, live), store.get_spot_state(spot['id']) or {}
        calls.append({'spot': spot, 'now': now, 'last_alert': prev.get('last_alert_at'),
                      'since': prev['since'] if prev.get('status') == now['status'] else iso_utc(t)})
    try:
        named = check_wind(live, calls)
    except Exception as e:   # never let this one stop the beach alerts below
        logger.warning('Wind alert check failed: %s', e)
        named = set()
    for c in calls:
        spot, now, last_alert = c['spot'], c['now'], c['last_alert']
        if now['status'] == 'cooking' and spot['id'] in named:
            last_alert = iso_utc(t)   # the wind alert has just said so, don't buzz twice
        elif now['status'] == 'cooking':
            settled = (t - parse_ts(c['since'])) >= timedelta(minutes=config.POLL_MINUTES * 1.5)
            told = last_alert and parse_ts(last_alert) >= parse_ts(c['since'])   # still the same good spell
            cooled = not last_alert or (t - parse_ts(last_alert)) >= timedelta(
                hours=config.ALERT_REPEAT_HOURS if told else config.ALERT_COOLDOWN_HOURS)
            if settled and cooled and time_to_surf(t):
                if alerts.send(f"Potential at {spot['name']}", f"{words.conditions_line(now['cond'], spot)}. {spot['watch']}",
                               priority='high', tags='ocean,surfer'):
                    last_alert = iso_utc(t)
        store.set_spot_state(spot['id'], now['status'], c['since'], last_alert)


def morning_digest():
    live = live_conditions()
    lines, on_now = [], []
    for spot in config.SPOTS:
        day = spot_day([h for h in spot_hours(spot, live) if h['t'].date() == live['time'].date()], spot)
        if day and day['status'] == 'cooking' and day['end'] - day['start'] >= timedelta(hours=config.DIGEST_MIN_HOURS):
            lines.append(f"{spot['name']}, {day['when']}: {day['summary']}")
            if spot_now(spot, live)['status'] == 'cooking':
                on_now.append(spot['id'])
    if lines and alerts.send('Surf potential today', '\n'.join(lines), tags='sunrise,ocean'):
        for spot_id in on_now:   # that was this beach's message, so its own alert stays quiet
            prev = store.get_spot_state(spot_id) or {}
            if prev.get('status') == 'cooking':
                store.set_spot_state(spot_id, 'cooking', prev['since'], iso_utc(live['time']))


# ── Routes ───────────────────────────────────────────────────────────────────

@app.route('/')
def index():
    return render_template('index.html', coast=COAST, night=not rules.is_daylight(now_nz()))


def day_start(date):
    return datetime(date.year, date.month, date.day, tzinfo=NZ_TZ)


def later(t, hours):
    """That many real hours later, even over a weekend when the clocks change."""
    return (t.astimezone(timezone.utc) + timedelta(hours=hours)).astimezone(NZ_TZ)


def forecast_hours(now):
    """The hours still to come, in the same shape as measured_hours. Height is everything on the
    water, chop included, because that's what the buoy measures."""
    out = {}
    for r in current_forecast('bay'):
        if r['valid_time'] > now:
            out[r['valid_time']] = {'wind_speed': r['wind_speed'], 'wind_direction': r['wind_direction'],
                                    'height': r['wave_height'], 'period': rules.ground_swell_period(r)}
    return out


def day_ahead_wind(start, end):
    """{hour: knots} as it was forecast the day before."""
    try:
        return {parse_ts(r['valid_time']): r['wind_speed'] for r in store.forecast_day_ahead(start, end)}
    except Exception as e:
        logger.warning('Day-ahead forecast unavailable: %s', e)
        return {}


def past_status(spot, t, seen, model):
    """How a past hour rated: the port's real wind, with the buoy's swell inside the bay and the
    forecast model's on the open coast, where the buoy can't see."""
    swell = seen if spot['point'] == 'bay' else model
    cond = {k: swell.get(k) for k in ('height', 'period', 'direction', 'surf')}
    cond |= {k: seen.get(k) for k in ('wind_speed', 'wind_direction')}
    if not rules.is_light_hour(t) or cond['height'] is None or cond['wind_speed'] is None:
        return None
    return rules.evaluate(spot, cond, t)['status']


def next_look(calls, today):
    """The next day with potential, plus any maybe before the end of today. Empty if there's nothing."""
    def on(date, status):
        found = [(spot['name'], call) for spot, days in calls for d, call in days
                 if d == date and call and call['status'] == status]
        return ', '.join(f"{name} {call['when']}" + (f" ({call['reason'].lower()})" if status == 'maybe' else '')
                         for name, call in found)

    def line(d, status):
        day = words.day(d, today)
        return f"{words.STATUS[status]} {day if (d - today).days > 1 else day.lower()}: {on(d, status)}."

    dates = [today + timedelta(days=n) for n in range(4)]
    good = next((d for d in dates if on(d, 'cooking')), None)
    maybe = next((d for d in dates if on(d, 'maybe')), None)
    lines = []
    if maybe and (not good or maybe == today < good):
        lines.append(line(maybe, 'maybe'))
    if good:
        lines.append(line(good, 'cooking'))
    return ' '.join(lines)


def if_wind_holds(graded, live):
    """{beach: hours} for any that get longer, or come on at all, if the real wind lasts instead of the
    forecast wind arriving. This is how a sea breeze that never comes, or dies early, shows up."""
    if words.wind(live['wind']['wind_speed'], live['wind']['wind_direction'])['level'] != 'clean':
        return {}
    out = {}
    for spot in config.SPOTS:
        soon = [h for h in graded[spot['id']] if h['t'] <= live['time'] + timedelta(hours=4)]
        holds = rules.best_window([{**h, **rules.evaluate(spot, {**h['cond'], **live['wind']}, h['t'])} for h in soon])
        planned = rules.best_window(soon)
        if (holds and holds['status'] == 'cooking'
                and (planned['status'] != 'cooking' or planned['end'] < holds['end'] if planned else True)):
            out[spot['name']] = words.hours(holds['start'], holds['end'])
    return out


def how_long(graded, on_now, holds):
    """How long the beaches that are on now should stay that way: 'Should last until 4pm.'"""
    ends = {}
    for spot in config.SPOTS:
        if spot['name'] in on_now:   # its first window is the one we're in
            ends.setdefault(words.hour(rules.windows(graded[spot['id']])[0]['end']), []).append(spot['name'])
    until = [when if len(ends) == 1 else f"{when} at {' and '.join(names)}" for when, names in ends.items()]
    longer = ', longer if the wind stays like this' if any(name in holds for name in on_now) else ''
    return f"Should last until {', '.join(until)}{longer}."


def later_days(calls, today):
    """One short line per day after tomorrow."""
    out = []
    for n in (2, 3):
        date = today + timedelta(days=n)
        if any(call is None for _, days in calls for d, call in days if d == date):
            continue   # the forecast in hand doesn't reach that far for every beach
        good = [f"{call['label'].lower()} at {spot['name']} {call['when']}" for spot, days in calls
                for d, call in days if d == date and call and call['status'] != 'no']
        out.append({'day': words.day(date, today), 'text': ', '.join(good) or 'nothing lining up'})
    return out


@app.route('/api/page')
def page_data():
    """Everything on the page except the map: the last two days as measured, and the next as forecast."""
    live = live_conditions()
    now = live['time']
    this_hour, today = now.replace(minute=0, second=0, microsecond=0), now.date()
    start, end = later(this_hour, 1 - config.PAGE_HOURS_BACK), later(this_hour, 1 + config.PAGE_HOURS_AHEAD)
    wind_rows, wave_rows = port_readings(start)
    measured, ahead, expected = measured_hours(wind_rows, wave_rows), forecast_hours(now), day_ahead_wind(start, now)
    points = {p: {r['valid_time']: r for r in current_forecast(p)} for p in config.FORECAST_POINTS}
    coast_spot = next(s for s in config.SPOTS if s['point'] == 'coast')

    spots, calls, graded, status_at = [], [], {}, {}
    for spot in config.SPOTS:
        hours, call = spot_hours(spot, live), spot_now(spot, live)
        graded[spot['id']] = hours
        status_at[spot['id']] = {h['t']: h['status'] for h in hours}
        calls.append((spot, [(today + timedelta(days=n), spot_day([h for h in hours if h['t'].date() ==
                                                                  today + timedelta(days=n)], spot)) for n in range(4)]))
        spots.append({'id': spot['id'], 'name': spot['name'], 'watch': spot['watch'],
                      'now': {'status': call['status'], 'label': words.STATUS[call['status']], 'source': call['source'],
                              'checks': [{k: c[k] for k in ('name', 'ok', 'need', 'detail')} for c in call['checks']]}})

    timeline, t = [], start
    while t < end:
        past, sea = t <= this_hour, points['coast'].get(t)
        r = (measured if past else ahead).get(t, {})
        model = rules.forecast_conditions(sea, coast_spot) if sea else {}
        timeline.append({
            't': t.isoformat(), 'past': past, 'wind': r.get('wind_speed'), 'wind_dir': r.get('wind_direction'),
            'level': words.wind(r.get('wind_speed'), r.get('wind_direction'))['level'], 'expected': expected.get(t) if past else None,
            'height': r.get('height'), 'period': r.get('period'), 'surf': model.get('surf'),
            'spots': {s['id']: past_status(s, t, measured.get(t, {}), model) if t < this_hour else status_at[s['id']].get(t)
                      for s in config.SPOTS}})
        t = later(t, 1)

    wind = port_wind(live)
    buoy = (live['buoys'].get(config.PRIMARY_BUOY) or [None])[-1]
    height, gap = buoy and buoy['wave_height'], story.swell_gap(measured, now)
    shift = story.change({t: r for t, r in measured.items() if t <= now}, expected, now, live['wind'])
    on_now = [s['name'] for s in spots if s['now']['status'] == 'cooking'] if rules.is_daylight(now) else []
    title = shift['title'] if shift else story.now_title(live['wind'], height, gap)
    detail = shift['detail'] if shift else ''
    holds, coming = if_wind_holds(graded, live), next_look(calls, today)
    if on_now:   # nothing matters more than a beach that's on right now
        title, detail = f"Potential now at {' and '.join(on_now)}", f'{title}. {detail}'.strip()
        again = [(spot, days[:1]) for spot, days in calls if days[0][1] and days[0][1]['status'] == 'cooking' and days[0][1]['start'] > now]
        coming = f'{how_long(graded, on_now, holds)} {next_look(again, today)}'.strip()
        holds = {name: when for name, when in holds.items() if name not in on_now}
    if not points['coast']:   # say so, rather than "nothing is lining up"
        coming = "Can't load the Ocean Beach forecast right now. Trying again in a minute."
    if holds:
        coming = f"Worth a look if the wind stays like this: {', '.join(f'{k} {v}' for k, v in holds.items())}. {coming}".strip()
    coming = coming or 'No beach is lining up for the next few days.'
    left_edge = start.astimezone(timezone.utc)
    minutes = lambda t: round((t - left_edge).total_seconds() / 60)
    return jsonify({
        'forecast_ok': bool(points['coast']),
        'now': now.isoformat(), 'start': start.isoformat(), 'end': end.isoformat(),
        'title': title, 'detail': detail, 'next': coming,
        'story': {'wind': story.wind_story(measured, now), 'swell': story.swell_trend(measured, now, height)},
        'later': later_days(calls, today) if points['coast'] else [],
        'hours': timeline, 'spots': spots,
        # Finer than the hours, to draw: [minutes from the start, knots, degrees, level] each half hour,
        # and [minutes from the start, metres, seconds apart (null for chop), degrees] for each buoy reading.
        'wind_marks': [[minutes(t), r['wind_speed'], r['wind_direction'], words.wind(r['wind_speed'], r['wind_direction'])['level'],
                        r['steady']] for t, r in ((t, rules.wind_mean(rows)) for t, rows in in_slots(wind_rows, 30).items())],
        'swell_marks': [[minutes(r['t']), r['wave_height'], r['peak_period'] if is_swell_reading(r) else None, r['wave_direction']]
                        for r in wave_rows if r['wave_height'] is not None],
        'shifts': [{**s, 'from': minutes(s['from']), 'to': minutes(s['to']), 'past': past} for past, hours in ((True, measured), (False, {
            t: r for t, r in ahead.items() if t < end})) for s in story.shifts(hours)],
        'wind': wind and {**wind, **words.wind(wind['speed'], wind['direction'])},
        'waves': buoy and {'height': height, 'period': gap, 'observed_at': buoy['observed_at']},
        'tide': tides.state_at(now),
        'tide_events': tides.events_between(start, end),
        'tide_curve': tides.curve(start, end, 30),
        'sun': [[x.isoformat() for x in sun.times(start.date() + timedelta(days=n))] for n in range((end.date() - start.date()).days + 1)],
        'health': tracker_health(),
    })


@app.route('/api/winds')
def wind_map():
    """Live wind around the bay. Separate from the page data so a slow station never holds it up."""
    live = live_conditions()
    port, found = port_wind(live), winds.latest()
    if port:
        found['port'] = {**port, 'observed_at': parse_ts(port['observed_at'])}
    out = []
    for key, meta in config.WIND_STATIONS.items():
        r = found.get(key)
        if r and live['time'] - r['observed_at'] < timedelta(hours=6):
            out.append({'id': key, 'name': meta['name'], 'at': meta['at'], 'speed': r['speed'],
                        'direction': r['direction'], 'observed_at': r['observed_at'].isoformat(),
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
