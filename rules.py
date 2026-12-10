"""Spot rules: is it on?

Each spot gets a status:
  'cooking' - every condition is met
  'maybe'   - one condition is off, or the swell is just under
  'no'      - otherwise
"""
from datetime import datetime, timedelta

import config
import tides

COMPASS = ['N', 'NNE', 'NE', 'ENE', 'E', 'ESE', 'SE', 'SSE',
           'S', 'SSW', 'SW', 'WSW', 'W', 'WNW', 'NW', 'NNW']


def compass(deg):
    return COMPASS[int(round(deg / 22.5)) % 16] if deg is not None else '?'


def in_range(deg, lo, hi):
    if deg is None:
        return False
    deg %= 360
    return lo <= deg <= hi if lo <= hi else (deg >= lo or deg <= hi)


def wind_ok(speed, direction):
    if speed is None:
        return False, 'no wind data'
    if speed <= config.LIGHT_WIND_KN:
        return True, f'light {speed:.0f} kn {compass(direction)}'
    if in_range(direction, *config.OFFSHORE_WIND) and speed <= config.MAX_OFFSHORE_KN:
        return True, f'offshore {compass(direction)} {speed:.0f} kn'
    if in_range(direction, *config.OFFSHORE_WIND):
        return False, f'offshore but strong, {compass(direction)} {speed:.0f} kn'
    return False, f'onshore {compass(direction)} {speed:.0f} kn'


def evaluate(spot, c, when):
    """c: height, period, direction, wind_speed, wind_direction. when: aware datetime."""
    checks, near_miss = [], False
    h, p = c.get('height'), c.get('period')

    ok = h is not None and h >= spot['min_height']
    near_miss |= (not ok and h is not None and h >= spot['min_height'] * 0.85)
    checks.append({'name': 'Swell', 'ok': ok,
                   'detail': f"{h:.2f} m (needs {spot['min_height']})" if h is not None else 'no data'})

    ok = p is not None and p >= spot['min_period']
    near_miss |= (not ok and p is not None and p >= spot['min_period'] - 1)
    checks.append({'name': 'Period', 'ok': ok,
                   'detail': f"{p:.1f} s (needs {spot['min_period']:g}+)" if p is not None else 'no data'})

    if spot.get('swell_dir'):
        lo, hi = spot['swell_dir']
        d = c.get('direction')
        checks.append({'name': 'Direction', 'ok': in_range(d, lo, hi),
                       'detail': f"{d:.0f}° {compass(d)} (needs {lo}-{hi}°)" if d is not None else 'no data'})

    if spot.get('wind'):
        ok, detail = wind_ok(c.get('wind_speed'), c.get('wind_direction'))
        checks.append({'name': 'Wind', 'ok': ok, 'detail': detail})

    tide_rule = spot.get('tide')
    if tide_rule:
        st = tides.state_at(when)
        if tide_rule == 'rising':
            ok = bool(st and st['rising'])
            checks.append({'name': 'Tide', 'ok': ok,
                           'detail': 'incoming' if ok else 'outgoing'})
        elif isinstance(tide_rule, tuple) and tide_rule[0] == 'high':
            hrs = st and st['hours_from_high']
            ok = hrs is not None and abs(hrs) <= tide_rule[1]
            detail = (f'{abs(hrs):.1f} h {"after" if hrs > 0 else "before"} high'
                      if hrs is not None else 'unknown')
            checks.append({'name': 'Tide', 'ok': ok, 'detail': detail})

    fails = [x for x in checks if not x['ok']]
    swell_fail = [x for x in fails if x['name'] in ('Swell', 'Period')]
    if not fails:
        status = 'cooking'
    elif len(fails) == 1 and (not swell_fail or near_miss):
        status = 'maybe'
    else:
        status = 'no'
    return {'status': status, 'checks': checks}


def forecast_conditions(r):
    """Forecast row -> the same shape the rules use for live buoy data."""
    p = r.get('wave_period')
    return {'height': r.get('wave_height'),
            'period': p * config.FORECAST_PERIOD_FACTOR if p is not None else None,
            'direction': r.get('wave_direction'),
            'wind_speed': r.get('wind_speed'), 'wind_direction': r.get('wind_direction')}


def windows(spot, forecast_rows, start, hours):
    """Group forecast hours (daylight only) into windows where the spot is cooking or maybe."""
    end = start + timedelta(hours=hours)
    out, cur = [], None
    for r in forecast_rows:
        t = r['valid_time']
        if t < start - timedelta(hours=1) or t > end:
            continue
        daylight = config.DAYLIGHT[0] <= t.hour < config.DAYLIGHT[1]
        res = evaluate(spot, forecast_conditions(r), t) if daylight else None
        status = res['status'] if res else 'no'
        if status in ('cooking', 'maybe'):
            if cur and cur['end'] == t and cur['status'] == status:
                cur['end'] = t + timedelta(hours=1)
            else:
                cur = {'start': t, 'end': t + timedelta(hours=1), 'status': status,
                       'swell': r['wave_height'], 'period': forecast_conditions(r)['period'],
                       'wind': f"{compass(r['wind_direction'])} {r['wind_speed']:.0f} kn"
                       if r['wind_speed'] is not None else ''}
                out.append(cur)
        else:
            cur = None
    return [{**w, 'start': w['start'].isoformat(), 'end': w['end'].isoformat()} for w in out]
